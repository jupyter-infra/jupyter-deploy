"""Helpers of the POSIX shared storage suite (test_workspace_shared_storage): EFS, FSx and S3 Files.

The suite runs every file system type in one window, as a series per type: the type's own
namespace a and a namespace b they share, its private and shared cards, and the same set of workspaces in each. A
case runs its steps for every series at once, a process per type (each_series), so the slow waits of one type
(FSx installs the Lustre client on a fresh node) overlap with the others'.

PosixStorageType carries what differs between the types; the assertions are the same. Its base,
StorageSeries, names a series' namespaces, cards and workspaces, which the S3 mounts suite
(test_workspace_s3_mounts) reuses.
"""

import json
import multiprocessing
import os
import tempfile
import traceback
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any

import boto3
import pytest
import yaml
from pytest_jupyter_deploy.cli import JDCliError
from pytest_jupyter_deploy.deployment import EndToEndDeployment
from pytest_jupyter_deploy.kubernetes.kubectl import run_kubectl
from pytest_jupyter_deploy.kubernetes.namespace import get_namespace_labels
from pytest_jupyter_deploy.polling import poll
from pytest_jupyter_deploy.workspaces.kubectl import (
    ensure_workspace_no_longer_exists,
    kubectl_apply_workspace,
    kubectl_delete_workspace,
    kubectl_poll_workspace_status,
)

from .constants import (
    ALL_STORAGE_CARD,
    JD_UID,
    POSIX_GID_LABEL,
    SHARED_WORKSPACE_TEMPLATE,
    STORAGE_NAMESPACE_B,
    STORAGE_NAMESPACE_VOLUME,
    STORAGE_TERMINATION_PROTECTION,
    STORAGE_USERS_VOLUME,
    STORAGE_VOLUMES,
    STORAGE_WORKSPACE_A,
    STORAGE_WORKSPACE_A_NS_B,
    STORAGE_WORKSPACE_ALL_A,
    STORAGE_WORKSPACE_ALL_B,
    STORAGE_WORKSPACE_B,
    STORAGE_WORKSPACE_SHARED_A,
    STORAGE_WORKSPACE_SHARED_A_2,
    STORAGE_WORKSPACE_SHARED_A_NS_B,
    STORAGE_WORKSPACE_SHARED_B,
    STORAGE_WORKSPACE_UI_PRIVATE,
    WORKSPACE_NAMESPACE,
    WORKSPACES_DIR,
)
from .overrides import with_names


@dataclass(frozen=True)
class StorageSeries:
    """A volume type's series: its namespaces, its private and shared cards, its workspaces."""

    # The type's prefix: <name>-<volume> claims, e2e-<name>-* namespaces and cards.
    name: str

    @property
    def namespace_a(self) -> str:
        return f"e2e-{self.name}-a"

    @property
    def namespace_b(self) -> str:
        """The second namespace, which every series shares: the template drops at most 5 namespaces per change."""
        return STORAGE_NAMESPACE_B

    @property
    def private_card(self) -> str:
        return f"e2e-{self.name}-private"

    @property
    def shared_card(self) -> str:
        return f"e2e-{self.name}-shared"

    def namespace_of(self, workspace: str) -> str:
        return self.namespace_b if workspace in NAMESPACE_B_WORKSPACES else self.namespace_a

    def workspace_name(self, workspace: str) -> str:
        """The workspace's name in the cluster: suffixed with the type in the namespace the series share."""
        return f"{workspace}-{self.name}" if workspace in NAMESPACE_B_WORKSPACES else workspace

    def ref(self, workspace: str) -> tuple[str, str]:
        """The workspace's (name, namespace) in the cluster."""
        return self.workspace_name(workspace), self.namespace_of(workspace)


@dataclass(frozen=True)
class PosixStorageType(StorageSeries):
    """A POSIX file system type, and what its series expects of it."""

    # The uid owning each namespace's directory: root where an access point creates it (EFS, S3
    # Files), the deployment's own where a scaffold Job does (FSx).
    namespace_root_owner: str
    # Whether a workspace can hard-link files (S3 Files cannot).
    hard_links: bool
    # The TCP port its file servers listen on, which no workspace may reach.
    server_port: int
    # The output naming the bucket files sync to, for a file system backed by one (S3 Files).
    bucket_output: str = ""
    # Whether `jd volume backup` backs its volumes up (FSx).
    backup: bool = False
    # Its row in `jd health --storage`.
    health_name: str = ""

    @property
    def variable(self) -> str:
        return f"workspace_volumes_{self.name}"

    @property
    def file_system_output(self) -> str:
        return f"workspace_{self.name}_file_system_id"

    @property
    def users_claim(self) -> str:
        return f"{self.name}-{STORAGE_USERS_VOLUME}"

    @property
    def namespace_claim(self) -> str:
        return f"{self.name}-{STORAGE_NAMESPACE_VOLUME}"


EFS = PosixStorageType(name="efs", namespace_root_owner="0", hard_links=True, server_port=2049, health_name="AWS EFS")
FSX = PosixStorageType(
    name="fsx", namespace_root_owner=JD_UID, hard_links=True, server_port=988, backup=True, health_name="AWS FSx"
)
S3FILES = PosixStorageType(
    name="s3files",
    namespace_root_owner="0",
    hard_links=False,
    server_port=2049,
    bucket_output="workspace_s3files_bucket_name",
    health_name="S3Files Bucket",
)
STORAGE_TYPES = [EFS, FSX, S3FILES]
# The series hosting the cases of the card that mounts every type: EFS, the fastest series, so
# they stay off the window's critical path (FSx).
ALL_STORAGE_SERIES = EFS
# Set to a comma-separated subset of the types (e.g. "fsx") to run only their series.
STORAGE_TYPES_ENV = "JD_E2E_STORAGE_TYPES"

PRIVATE_WORKSPACES = {"alice": STORAGE_WORKSPACE_A, "bob": STORAGE_WORKSPACE_B}
SHARED_WORKSPACES = {"alice": STORAGE_WORKSPACE_SHARED_A, "bob": STORAGE_WORKSPACE_SHARED_B}
STORAGE_WORKSPACES = [*PRIVATE_WORKSPACES.values(), *SHARED_WORKSPACES.values()]
# Alice's other workspaces: a second shared one in namespace a, a private and a shared one in namespace b.
ALICE_OTHER_WORKSPACES = [STORAGE_WORKSPACE_SHARED_A_2, STORAGE_WORKSPACE_A_NS_B, STORAGE_WORKSPACE_SHARED_A_NS_B]
NAMESPACE_B_WORKSPACES = {STORAGE_WORKSPACE_A_NS_B, STORAGE_WORKSPACE_SHARED_A_NS_B}
# The workspaces on the card mounting every type, in the ALL_STORAGE_SERIES namespace a.
ALL_STORAGE_WORKSPACES = [STORAGE_WORKSPACE_ALL_A, STORAGE_WORKSPACE_ALL_B]
# Every workspace a series may create; the browser user's private one starts in its own case.
SERIES_WORKSPACES = [*STORAGE_WORKSPACES, *ALICE_OTHER_WORKSPACES, STORAGE_WORKSPACE_UI_PRIVATE]
# Bound for a line typed in a JupyterLab terminal to reach the file system.
TERMINAL_WRITE_TIMEOUT_S = 60
# S3 Files syncs a file to its bucket within about a minute.
BUCKET_SYNC_TIMEOUT_S = 300
# FSx mounts install the Lustre client on a fresh node first.
RUNNING_TIMEOUT_S = 900
# The window's namespaces go with their claims once the last apply removes them.
CLAIMS_GONE_TIMEOUT_S = 300
# FSx takes a final backup of a file system it deletes, available within minutes.
FINAL_BACKUP_TIMEOUT_S = 900
PRIVATE_FILE = "e2e-private.txt"
# Each type's workspace manifests, rendered from WORKSPACES_DIR.
RENDERED_DIR = Path(tempfile.gettempdir()) / "e2e-shared-storage"


def selected_storage_types() -> list[PosixStorageType]:
    """The types STORAGE_TYPES_ENV names, every type when it is unset."""
    names = [n.strip() for n in os.environ.get(STORAGE_TYPES_ENV, "").split(",") if n.strip()]
    if not names:
        return list(STORAGE_TYPES)
    unknown = set(names) - {s.name for s in STORAGE_TYPES}
    assert not unknown, f"{STORAGE_TYPES_ENV} names unknown types: {sorted(unknown)}"
    return [s for s in STORAGE_TYPES if s.name in names]


def runs_all_storage_cases(storages: Sequence[StorageSeries]) -> bool:
    """Whether the window declares the card mounting every type: only when every series runs."""
    return len(storages) == len(STORAGE_TYPES)


def each_series(
    storages: list[PosixStorageType], case: Callable[[PosixStorageType], Any], parallel: bool = True
) -> dict[str, Any]:
    """Run the case for each type, in one forked process per type by default; return each type's result.

    Fails with every failing type's traceback, so a report names each type that failed. A process
    per type, not a thread: the plugin's CLI runs jd from the project directory by changing the
    process's working directory, which threads would share. A forked child inherits the case as
    is; it sends back its return value (which must pickle), or its traceback. A case driving the
    browser passes parallel=False and runs the types in turn in this process: the page cannot
    cross a fork.
    """
    outcomes: dict[str, tuple[bool, Any]] = {}
    if parallel:
        context = multiprocessing.get_context("fork")
        children = []
        for storage in storages:
            receiver, sender = context.Pipe(duplex=False)
            child = context.Process(target=_run_series, args=(case, storage, sender), name=f"series-{storage.name}")
            child.start()
            # Only the child holds the sending end now: if it dies without sending, recv() ends.
            sender.close()
            children.append((storage.name, child, receiver))
        for name, child, receiver in children:
            try:
                outcomes[name] = receiver.recv()
            except EOFError:
                outcomes[name] = (False, f"the series process died without a result (exit code {child.exitcode})")
            child.join()
    else:
        for storage in storages:
            try:
                outcomes[storage.name] = (True, case(storage))
            except BaseException:
                outcomes[storage.name] = (False, traceback.format_exc())
    failures = {name: detail for name, (ok, detail) in outcomes.items() if not ok}
    if failures:
        report = "\n".join(f"[{name}] {detail}" for name, detail in failures.items())
        raise AssertionError(f"failed for {', '.join(failures)}:\n{report}")
    return {name: result for name, (_ok, result) in outcomes.items()}


def _run_series(case: Callable[[PosixStorageType], Any], storage: PosixStorageType, sender: Connection) -> None:
    """The body of a series process: run the case, send (True, result) or (False, traceback)."""
    try:
        outcome: tuple[bool, Any] = (True, case(storage))
    except BaseException:
        outcome = (False, traceback.format_exc())
    sender.send(outcome)
    sender.close()


def render_workspace(storage: StorageSeries, name: str) -> Path:
    """Write the workspace's manifest for the type: its namespace, and the type's card for the generic one.

    Returns the directory holding it, for kubectl_apply_workspace.
    """
    manifest = yaml.safe_load((WORKSPACES_DIR / f"{name}.yaml").read_text())
    manifest["metadata"]["name"], manifest["metadata"]["namespace"] = storage.ref(name)
    card = manifest["spec"].get("templateRef", {}).get("name")
    cards = {None: storage.private_card, SHARED_WORKSPACE_TEMPLATE: storage.shared_card}
    manifest["spec"]["templateRef"] = {"name": cards.get(card, card)}
    directory = RENDERED_DIR / storage.name
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{storage.workspace_name(name)}.yaml").write_text(yaml.safe_dump(manifest))
    return directory


def create(storage: StorageSeries, name: str, user: str, impersonation_group: str) -> None:
    directory = render_workspace(storage, name)
    kubectl_apply_workspace(storage.workspace_name(name), directory, as_user=user, as_groups=[impersonation_group])


def await_running(e2e_deployment: EndToEndDeployment, storage: StorageSeries, name: str) -> None:
    name, namespace = storage.ref(name)
    kubectl_poll_workspace_status(name, "Running", namespace=namespace, timeout_s=RUNNING_TIMEOUT_S)
    e2e_deployment.cli.wait_for_workspace_pod_exec_ready(name, scope=namespace, timeout_s=60)


def delete_workspaces(names: list[tuple[str, str]]) -> None:
    """Delete the workspaces (name, namespace) and wait until they are gone."""
    for name, namespace in names:
        kubectl_delete_workspace(name, namespace)
    for name, namespace in names:
        ensure_workspace_no_longer_exists(name, namespace, timeout_s=300)


def window_workspaces(storages: list[PosixStorageType]) -> list[tuple[str, str]]:
    """Every workspace the window may have created, as (name, namespace)."""
    names = [s.ref(name) for s in storages for name in SERIES_WORKSPACES]
    if runs_all_storage_cases(storages):
        names += [(name, ALL_STORAGE_SERIES.namespace_a) for name in ALL_STORAGE_WORKSPACES]
    return names


def _exec(storage: StorageSeries, name: str, script: str) -> list[str]:
    name, namespace = storage.ref(name)
    return ["jupyter-deploy", "server", "exec", "--name", name, "--scope", namespace, "--", script]


def run(e2e_deployment: EndToEndDeployment, storage: StorageSeries, name: str, script: str) -> str:
    """Run a bash script (no single quotes) in the type's workspace, as its uid; fails on a non-zero exit.

    An exec session does not inherit the entrypoint's umask, so the script sets the one the
    application runs with: group-writable files in the shared directory.
    """
    result = e2e_deployment.cli.run_exec_with_retry(_exec(storage, name, f"bash -c 'umask 0002; {script}'"))
    return exec_text(result.stdout)


def exec_text(stdout: str) -> str:
    """Return what the command printed, without the rules `jd server exec` draws around it."""
    return "\n".join(line for line in stdout.splitlines() if not line.startswith("─")).strip()


def fails(e2e_deployment: EndToEndDeployment, storage: StorageSeries, name: str, script: str) -> None:
    with pytest.raises(JDCliError):
        e2e_deployment.cli.run_command(_exec(storage, name, f"bash -c 'umask 0002; {script}'"))


def head(e2e_deployment: EndToEndDeployment, storage: StorageSeries, name: str, path: str) -> str:
    """The first line of the file, empty if the workspace cannot read it."""
    try:
        result = e2e_deployment.cli.run_command(_exec(storage, name, f"bash -c 'head -1 {path}'"))
    except JDCliError:
        return ""
    return exec_text(result.stdout)


def uid_of(e2e_deployment: EndToEndDeployment, storage: StorageSeries, name: str) -> str:
    return run(e2e_deployment, storage, name, "id -u")


def namespace_gid(namespace: str) -> str:
    return get_namespace_labels(namespace)[POSIX_GID_LABEL]


def shared_listing(e2e_deployment: EndToEndDeployment, storage: StorageSeries, name: str) -> set[str]:
    """The files of the workspace's ~/shared."""
    return set(run(e2e_deployment, storage, name, "ls -A ~/shared").split())


def workspace_volumes(storage: StorageSeries, name: str) -> list[dict[str, Any]]:
    name, namespace = storage.ref(name)
    workspace = json.loads(run_kubectl("get", "workspace", name, "-n", namespace, "-o", "json", check=True).stdout)
    volumes: list[dict[str, Any]] = workspace["spec"].get("volumes", [])
    return volumes


def claim_names(storage: StorageSeries, name: str) -> list[str]:
    return [v.get("persistentVolumeClaimName", "") for v in workspace_volumes(storage, name)]


def file_server_ips(region: str, file_system_id: str) -> list[str]:
    """The private IPs of the file system's network interfaces (mount targets, file servers)."""
    ec2 = boto3.client("ec2", region_name=region)
    interfaces = ec2.describe_network_interfaces(Filters=[{"Name": "description", "Values": [f"*{file_system_id}*"]}])[
        "NetworkInterfaces"
    ]
    return sorted(i["PrivateIpAddress"] for i in interfaces)


def assert_claims_bound(claims: list[str], namespaces: list[str]) -> None:
    for namespace in namespaces:
        for claim in claims:
            phase = run_kubectl(
                "get", "pvc", claim, "-n", namespace, "-o", "jsonpath={.status.phase}", check=True
            ).stdout
            assert phase == "Bound", f"claim {namespace}/{claim} is {phase!r}, not Bound"


def storage_claims_left(storages: list[PosixStorageType]) -> list[str]:
    """The claims of the types' volumes left in any namespace, as namespace/claim."""
    listing = run_kubectl(
        "get",
        "pvc",
        "-A",
        "-l",
        "workspace.jupyter.org/shared-storage",
        "-o",
        "jsonpath={range .items[*]}{.metadata.namespace}/{.metadata.name}{'\\n'}{end}",
        check=True,
    ).stdout.split()
    claims = {c for s in storages for c in (s.users_claim, s.namespace_claim)}
    return [key for key in listing if key.split("/")[1] in claims]


# ── Window variables ──────────────────────────────────────────────────────────


def window_variables(storages: list[PosixStorageType]) -> list[str]:
    """The variables the window rewrites, which its last case restores."""
    return [*(s.variable for s in storages), "workspace_templates", "workspace_nodepools", "workspace_namespaces"]


def window_card_names(storages: Sequence[StorageSeries]) -> list[str]:
    """Each series' private and shared cards, and the card mounting every type when every series runs."""
    names = [card for s in storages for card in (s.private_card, s.shared_card)]
    return [*names, ALL_STORAGE_CARD] if runs_all_storage_cases(storages) else names


def window_cards(
    storages: list[PosixStorageType], private_mounts: bool = True, shared_mounts: bool = True
) -> list[dict[str, str]]:
    """Each type's private and shared cards, and the card mounting every type when every series runs.

    The private cards mount the user and the namespace volume of their type, the shared cards the
    namespace volume; private_mounts or shared_mounts False leaves those cards mounting nothing.
    The all-types card mounts each type's volumes at ~/<type>-private and ~/<type>.
    """
    cards: list[dict[str, str]] = []
    for s in storages:
        private = {"name": s.private_card, "display_name": f"E2E {s.name} (private)"}
        shared = {"name": s.shared_card, "access": "shared", "display_name": f"E2E {s.name} (shared)"}
        if private_mounts:
            private["volumes"] = f"{s.users_claim},{s.namespace_claim}"
        if shared_mounts:
            shared["volumes"] = s.namespace_claim
        cards += [private, shared]
    if runs_all_storage_cases(storages):
        card = {"name": ALL_STORAGE_CARD, "display_name": "E2E every file system"}
        if private_mounts:
            card["volumes"] = ",".join(
                f"{s.users_claim}:{s.name}-private,{s.namespace_claim}:{s.name}" for s in STORAGE_TYPES
            )
        cards.append(card)
    return cards


def with_window_cards(
    e2e_deployment: EndToEndDeployment, storages: list[PosixStorageType], **mounts: bool
) -> list[dict[str, str]]:
    """The deployment's cards, followed by the window's (window_cards)."""
    window = window_cards(storages, **mounts)
    names = {card["name"] for card in window}
    # Within the window, the deployed cards already include the window's.
    deployed = [
        c for c in e2e_deployment.get_list_of_maps_variable_value("workspace_templates") if c["name"] not in names
    ]
    return [*deployed, *window]


def pools_offering_window_cards(
    e2e_deployment: EndToEndDeployment, storages: Sequence[StorageSeries]
) -> list[dict[str, str]]:
    """The deployment's pools, the pool with alias cpu also listing the window's cards.

    A card no pool lists is dormant.
    """
    pools = [dict(pool) for pool in e2e_deployment.get_list_of_maps_variable_value("workspace_nodepools")]
    cpu_pool = next(pool for pool in pools if pool.get("alias") == "cpu")
    cpu_pool["templates"] = with_names(cpu_pool.get("templates", ""), window_card_names(storages))
    return pools


def window_namespaces(e2e_deployment: EndToEndDeployment, storages: Sequence[StorageSeries]) -> list[dict[str, str]]:
    """The deployment's mapping plus each type's namespace a, offering the type's cards, and namespace b.

    Namespace a is open to every allowed team, as default is, for the browser user's cases.
    Namespace b, which the series share, offers every type's cards to JD_E2E_RBAC_TEAM. Without a
    mapping, default gets an entry keeping what it offers: every allowed team, every card.
    """
    rbac_team = f"{os.environ['JD_E2E_ORG']}:{os.environ['JD_E2E_RBAC_TEAM']}"
    teams = e2e_deployment.get_list_str_variable_value("oauth_allowed_teams")
    mapping = e2e_deployment.get_list_of_maps_variable_value("workspace_namespaces")
    if not mapping:
        cards = [card["name"] for card in e2e_deployment.get_list_of_maps_variable_value("workspace_templates")]
        mapping = [{"name": WORKSPACE_NAMESPACE, "teams": ",".join(teams), "templates": ",".join(cards)}]
    for s in storages:
        cards = [s.private_card, s.shared_card]
        if s is ALL_STORAGE_SERIES and runs_all_storage_cases(storages):
            cards.append(ALL_STORAGE_CARD)
        team_a = with_names(",".join(teams), [rbac_team])
        mapping = [*mapping, {"name": s.namespace_a, "teams": team_a, "templates": ",".join(cards)}]
    cards_b = ",".join(card for s in storages for card in (s.private_card, s.shared_card))
    return [*mapping, {"name": STORAGE_NAMESPACE_B, "teams": rbac_team, "templates": cards_b}]


def window_overrides(e2e_deployment: EndToEndDeployment, storages: list[PosixStorageType]) -> dict[str, Any]:
    """The values opening the window: the volumes of every type, the cards mounting them, their pools and namespaces."""
    return {
        **{s.variable: STORAGE_VOLUMES for s in storages},
        "workspace_templates": with_window_cards(e2e_deployment, storages),
        "workspace_nodepools": pools_offering_window_cards(e2e_deployment, storages),
        "workspace_namespaces": window_namespaces(e2e_deployment, storages),
    }


def delete_storage(e2e_deployment: EndToEndDeployment, overrides: dict[str, Any]) -> None:
    """Restore the window variables with the termination protection lifted, then restore the protection.

    Then deletes the final backup FSx keeps of the window's file system, which would otherwise
    stay in the account for good.
    """
    fsx_id = e2e_deployment.cli.get_str_output(FSX.file_system_output)
    protection = e2e_deployment.snapshot_overrides([STORAGE_TERMINATION_PROTECTION])
    e2e_deployment.update_override_value(STORAGE_TERMINATION_PROTECTION, "disabled")
    e2e_deployment.restore_overrides(overrides)
    e2e_deployment.restore_overrides(protection)
    if fsx_id and not e2e_deployment.cli.get_str_output(FSX.file_system_output):
        delete_final_backups(e2e_deployment.cli.get_str_output("region"), fsx_id)


def delete_final_backups(region: str, file_system_id: str) -> None:
    """Delete the final backup of a deleted FSx file system, once available (it cannot be deleted before)."""
    fsx = boto3.client("fsx", region_name=region)

    def backups() -> list[Any]:
        filters = [
            {"Name": "file-system-id", "Values": [file_system_id]},
            {"Name": "backup-type", "Values": ["USER_INITIATED"]},
        ]
        return list(fsx.describe_backups(Filters=filters)["Backups"])

    poll(
        lambda: bool(backups()) and all(b["Lifecycle"] == "AVAILABLE" for b in backups()),
        timeout_s=FINAL_BACKUP_TIMEOUT_S,
        msg=f"no available final backup of {file_system_id}",
    )
    for backup in backups():
        fsx.delete_backup(BackupId=backup["BackupId"])
