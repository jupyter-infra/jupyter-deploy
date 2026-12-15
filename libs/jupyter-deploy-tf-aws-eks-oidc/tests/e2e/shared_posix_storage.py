"""The E2E suite of a POSIX shared file system of the EKS OIDC template (EFS, FSx, S3 Files).

PosixStorageSuite is the suite of one file system type; each test_workspace_shared_<type>
module runs it. One workspace_volumes_<type> window: the first case declares two volumes, has the
cards mount them and maps a second namespace (jd config + jd up), the ordered cases give each of
two users a private and a shared workspace against them, plus Alice's other workspaces in both
namespaces, and the last case restores the deployment's values. The private card mounts the
user's own directory (linked at ~/private) and the namespace's (~/shared); the shared card the
namespace's only. The suite's guard restores the variables if a case leaves the window open.

The assertions are the same for every type; PosixStorageType carries what differs.
"""

import contextlib
import json
import os
import types
from collections.abc import Callable, Generator
from dataclasses import dataclass
from typing import Any

import boto3
import pytest
from pytest_jupyter_deploy.cli import JDCliError
from pytest_jupyter_deploy.deployment import EndToEndDeployment
from pytest_jupyter_deploy.jupyterlab.terminal import (
    close_jupyterlab_terminal,
    open_jupyterlab_terminal,
    type_in_jupyterlab_terminal,
)
from pytest_jupyter_deploy.kubernetes.kubectl import run_kubectl
from pytest_jupyter_deploy.kubernetes.namespace import get_namespace_labels
from pytest_jupyter_deploy.oauth2_proxy.dex import DexGitHubOAuth2ProxyApplication
from pytest_jupyter_deploy.plugin import skip_if_testvars_not_set
from pytest_jupyter_deploy.polling import poll
from pytest_jupyter_deploy.workspaces.kubectl import (
    ensure_workspace_no_longer_exists,
    kubectl_apply_workspace,
    kubectl_delete_workspace,
    kubectl_get_posix_identity_uid,
    kubectl_get_workspace_access_url,
    kubectl_poll_workspace_status,
)

from .constants import (
    JD_UID,
    POSIX_GID_LABEL,
    SHARED_STORAGE_NAMESPACE_MOUNT,
    SHARED_STORAGE_PRIVATE_LINK,
    SHARED_STORAGE_USERS_MOUNT,
    SHARED_WORKSPACE_TEMPLATE,
    STORAGE_NAMESPACE_B,
    STORAGE_NAMESPACE_VOLUME,
    STORAGE_TERMINATION_PROTECTION,
    STORAGE_USER_A,
    STORAGE_USER_B,
    STORAGE_USERS_VOLUME,
    STORAGE_VOLUMES,
    STORAGE_WORKSPACE_A,
    STORAGE_WORKSPACE_A_NS_B,
    STORAGE_WORKSPACE_B,
    STORAGE_WORKSPACE_SHARED_A,
    STORAGE_WORKSPACE_SHARED_A_2,
    STORAGE_WORKSPACE_SHARED_A_NS_B,
    STORAGE_WORKSPACE_SHARED_B,
    STORAGE_WORKSPACE_UI_PRIVATE,
    WORKSPACE_NAMESPACE,
    WORKSPACES_DIR,
)


@dataclass(frozen=True)
class PosixStorageType:
    """A POSIX file system type, and what its suite expects of it."""

    # The type's prefix: workspace_volumes_<name>, <name>-<volume> claims, workspace_<name>_file_system_id.
    name: str
    # The uid owning each namespace's directory: root where an access point creates it (EFS, S3
    # Files), the deployment's own where a scaffold Job does (FSx).
    namespace_root_owner: str
    # Whether a workspace can hard-link files (S3 Files cannot).
    hard_links: bool
    # The output naming the bucket files sync to, for a file system backed by one (S3 Files).
    bucket_output: str = ""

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


EFS = PosixStorageType(name="efs", namespace_root_owner="0", hard_links=True)
FSX = PosixStorageType(name="fsx", namespace_root_owner=JD_UID, hard_links=True)
S3FILES = PosixStorageType(
    name="s3files", namespace_root_owner="0", hard_links=False, bucket_output="workspace_s3files_bucket_name"
)

PRIVATE_WORKSPACES = {"alice": STORAGE_WORKSPACE_A, "bob": STORAGE_WORKSPACE_B}
SHARED_WORKSPACES = {"alice": STORAGE_WORKSPACE_SHARED_A, "bob": STORAGE_WORKSPACE_SHARED_B}
STORAGE_WORKSPACES = [*PRIVATE_WORKSPACES.values(), *SHARED_WORKSPACES.values()]
# Alice's other workspaces: a second shared one in default, a private and a shared one in namespace b.
ALICE_OTHER_WORKSPACES = {
    STORAGE_WORKSPACE_SHARED_A_2: WORKSPACE_NAMESPACE,
    STORAGE_WORKSPACE_A_NS_B: STORAGE_NAMESPACE_B,
    STORAGE_WORKSPACE_SHARED_A_NS_B: STORAGE_NAMESPACE_B,
}
# Every workspace of the window and its namespace; the browser user's private one starts in its own case.
NAMESPACES = {
    **dict.fromkeys(STORAGE_WORKSPACES, WORKSPACE_NAMESPACE),
    **ALICE_OTHER_WORKSPACES,
    STORAGE_WORKSPACE_UI_PRIVATE: WORKSPACE_NAMESPACE,
}
# Bound for a line typed in a JupyterLab terminal to reach the file system.
TERMINAL_WRITE_TIMEOUT_S = 60
# The default (private) card and the shared card the workspaces use.
PRIVATE_CARD = "jupyterlab"
# S3 Files syncs a file to its bucket within about a minute.
BUCKET_SYNC_TIMEOUT_S = 300
# FSx mounts install the Lustre client on a fresh node first.
RUNNING_TIMEOUT_S = 900
PRIVATE_FILE = "e2e-private.txt"


def shared_file(author: str, card: str) -> str:
    """The file an author writes to ~/shared from their private or shared workspace."""
    return f"e2e-{author}-{card}.txt"


def delete_workspaces(names: dict[str, str]) -> None:
    """Delete the workspaces (name -> namespace) and wait until they are gone."""
    for name, namespace in names.items():
        kubectl_delete_workspace(name, namespace)
    for name, namespace in names.items():
        ensure_workspace_no_longer_exists(name, namespace, timeout_s=300)


def _namespaces(e2e_deployment: EndToEndDeployment) -> list[dict[str, str]]:
    """The deployment's mapping plus namespace b, open to JD_E2E_RBAC_TEAM and offering the shared card.

    Without a mapping, default gets an entry keeping what it offers: every allowed team, every card.
    """
    rbac_team = f"{os.environ['JD_E2E_ORG']}:{os.environ['JD_E2E_RBAC_TEAM']}"
    mapping = e2e_deployment.get_list_of_maps_variable_value("workspace_namespaces")
    if not mapping:
        teams = e2e_deployment.get_list_str_variable_value("oauth_allowed_teams")
        cards = [card["name"] for card in e2e_deployment.get_list_of_maps_variable_value("workspace_templates")]
        mapping = [{"name": WORKSPACE_NAMESPACE, "teams": ",".join(teams), "templates": ",".join(cards)}]
    return [*mapping, {"name": STORAGE_NAMESPACE_B, "teams": rbac_team, "templates": SHARED_WORKSPACE_TEMPLATE}]


def cards(e2e_deployment: EndToEndDeployment, volumes: dict[str, str]) -> list[dict[str, str]]:
    """The deployment's cards, those named in volumes (card -> volume refs) mounting them, the others none."""
    result = []
    for card in e2e_deployment.get_list_of_maps_variable_value("workspace_templates"):
        card = {k: v for k, v in card.items() if k != "volumes"}
        if card["name"] in volumes:
            card["volumes"] = volumes[card["name"]]
        result.append(card)
    return result


def _card_volumes(storage: PosixStorageType) -> dict[str, str]:
    return {
        PRIVATE_CARD: f"{storage.users_claim},{storage.namespace_claim}",
        SHARED_WORKSPACE_TEMPLATE: storage.namespace_claim,
    }


def delete_storage(e2e_deployment: EndToEndDeployment, overrides: dict[str, Any]) -> None:
    """Restore the window variables with the termination protection lifted, then restore the protection."""
    protection = e2e_deployment.snapshot_overrides([STORAGE_TERMINATION_PROTECTION])
    e2e_deployment.update_override_value(STORAGE_TERMINATION_PROTECTION, "disabled")
    e2e_deployment.restore_overrides(overrides)
    e2e_deployment.restore_overrides(protection)


def create(name: str, user: str, impersonation_group: str) -> None:
    kubectl_apply_workspace(name, WORKSPACES_DIR, as_user=user, as_groups=[impersonation_group])


def await_running(e2e_deployment: EndToEndDeployment, name: str, namespace: str = WORKSPACE_NAMESPACE) -> None:
    kubectl_poll_workspace_status(name, "Running", namespace=namespace, timeout_s=RUNNING_TIMEOUT_S)
    e2e_deployment.cli.wait_for_workspace_pod_exec_ready(name, scope=namespace, timeout_s=60)


def _exec(name: str, script: str) -> list[str]:
    namespace = NAMESPACES.get(name, WORKSPACE_NAMESPACE)
    return ["jupyter-deploy", "server", "exec", "--name", name, "--scope", namespace, "--", script]


def run(e2e_deployment: EndToEndDeployment, name: str, script: str) -> str:
    """Run a bash script (no single quotes) in the workspace, as its uid; fails on a non-zero exit.

    An exec session does not inherit the entrypoint's umask, so the script sets the one the
    application runs with: group-writable files in the shared directory.
    """
    result = e2e_deployment.cli.run_exec_with_retry(_exec(name, f"bash -c 'umask 0002; {script}'"))
    return _exec_text(result.stdout)


def _exec_text(stdout: str) -> str:
    """Return what the command printed, without the rules `jd server exec` draws around it."""
    return "\n".join(line for line in stdout.splitlines() if not line.startswith("─")).strip()


def fails(e2e_deployment: EndToEndDeployment, name: str, script: str) -> None:
    with pytest.raises(JDCliError):
        e2e_deployment.cli.run_command(_exec(name, f"bash -c 'umask 0002; {script}'"))


def uid_of(e2e_deployment: EndToEndDeployment, name: str) -> str:
    return run(e2e_deployment, name, "id -u")


def namespace_gid(namespace: str = WORKSPACE_NAMESPACE) -> str:
    return get_namespace_labels(namespace)[POSIX_GID_LABEL]


def assert_claims_bound(claims: list[str], namespaces: list[str]) -> None:
    for namespace in namespaces:
        for claim in claims:
            phase = run_kubectl(
                "get", "pvc", claim, "-n", namespace, "-o", "jsonpath={.status.phase}", check=True
            ).stdout
            assert phase == "Bound", f"claim {namespace}/{claim} is {phase!r}, not Bound"


def assert_no_claims_left() -> None:
    claims = run_kubectl(
        "get", "pvc", "-n", WORKSPACE_NAMESPACE, "-l", "workspace.jupyter.org/shared-storage", "-o", "name", check=True
    ).stdout.strip()
    assert claims == "", f"shared storage claims left behind: {claims}"


def _shared_listing(e2e_deployment: EndToEndDeployment, name: str) -> set[str]:
    """The files of the workspace's ~/shared."""
    return set(run(e2e_deployment, name, "ls -A ~/shared").split())


def _head(e2e_deployment: EndToEndDeployment, name: str, path: str) -> str:
    """The first line of the file, empty if the workspace cannot read it."""
    try:
        result = e2e_deployment.cli.run_command(_exec(name, f"bash -c 'head -1 {path}'"))
    except JDCliError:
        return ""
    return _exec_text(result.stdout)


def _write_from_jupyterlab(
    e2e_deployment: EndToEndDeployment, app: DexGitHubOAuth2ProxyApplication, name: str, path: str, text: str
) -> None:
    """Open the workspace in the browser and write text to path from a JupyterLab terminal, with the app's umask."""
    app.verify_workspace_accessible(kubectl_get_workspace_access_url(name, NAMESPACES[name]))
    terminal = open_jupyterlab_terminal(app.page)
    try:
        type_in_jupyterlab_terminal(app.page, terminal, f"echo {text} > {path}")
        poll(
            lambda: _head(e2e_deployment, name, path) == text,
            timeout_s=TERMINAL_WRITE_TIMEOUT_S,
            msg=f"{path} not written from the JupyterLab terminal of {name}",
        )
    finally:
        close_jupyterlab_terminal(app.page, terminal)


def _claim_names(name: str) -> list[str]:
    workspace = json.loads(
        run_kubectl("get", "workspace", name, "-n", NAMESPACES[name], "-o", "json", check=True).stdout
    )
    return [v.get("persistentVolumeClaimName", "") for v in workspace["spec"].get("volumes", [])]


def _step(step: int) -> Callable[[Callable[..., None]], Callable[..., None]]:
    """Mark a case of PosixStorageSuite to run at the suite's order + step."""

    def mark(case: Callable[..., None]) -> Callable[..., None]:
        case.__dict__["suite_step"] = step
        return case

    return mark


def _ordered_copy(case: Callable[..., None], order: int) -> Callable[..., None]:
    """A copy of the case, with its marks, ordered at order: each suite orders its own copy."""
    assert isinstance(case, types.FunctionType)
    copy = types.FunctionType(case.__code__, case.__globals__, case.__name__, case.__defaults__, case.__closure__)
    copy.__dict__.update(case.__dict__)
    copy.__doc__, copy.__qualname__, copy.__annotations__ = case.__doc__, case.__qualname__, case.__annotations__
    return pytest.mark.order(order)(copy)


@pytest.mark.mutating
@pytest.mark.usefixtures("kubernetes_cluster_login", "posix_storage_guard")
class PosixStorageSuite:
    """The suite of one file system type: a test module subclasses it as Test<type> with its storage.

    The subclass sets `order`: each case runs at order + its step, from order to order + 9. Every
    case carries its own order mark, as a class mark would let the browser-parametrized cases move
    ahead of the window's first case.
    """

    storage: PosixStorageType
    order: int

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        for name, case in vars(PosixStorageSuite).items():
            if callable(case) and "suite_step" in getattr(case, "__dict__", {}):
                setattr(cls, name, _ordered_copy(case, cls.order + case.__dict__["suite_step"]))

    @pytest.fixture(scope="class")
    def posix_storage_guard(self, e2e_deployment: EndToEndDeployment) -> Generator[dict[str, Any], None, None]:
        """The deployment's own window variables, which the last case restores; restored here if a case left them.

        The window ends by deleting the file system, so it only runs on a deployment without
        volumes of this type: declaring them again would not bring the files back.
        """
        e2e_deployment.ensure_deployed()
        if e2e_deployment.get_list_of_maps_variable_value(self.storage.variable):
            pytest.skip(f"{self.storage.variable} is already set: this suite would delete its files")
        overrides = e2e_deployment.snapshot_overrides(
            [self.storage.variable, "workspace_templates", "workspace_namespaces"]
        )
        yield overrides
        # The last case restores the variables in one apply: volumes left means it did not run.
        if e2e_deployment.get_list_of_maps_variable_value(self.storage.variable):
            # The removal guard refuses while a workspace mounts a volume.
            with contextlib.suppress(Exception):
                delete_workspaces(NAMESPACES)
            delete_storage(e2e_deployment, overrides)

    @_step(0)
    @skip_if_testvars_not_set(["JD_E2E_ORG", "JD_E2E_RBAC_TEAM"])
    def test_enable_shared_storage(self, e2e_deployment: EndToEndDeployment) -> None:
        """Declaring the volumes creates the file system and binds a claim per volume in each namespace."""
        e2e_deployment.ensure_deployed_with_overrides(
            {
                self.storage.variable: STORAGE_VOLUMES,
                "workspace_templates": cards(e2e_deployment, _card_volumes(self.storage)),
                "workspace_namespaces": _namespaces(e2e_deployment),
            }
        )

        assert e2e_deployment.cli.get_str_output(self.storage.file_system_output) != ""
        assert_claims_bound(
            [self.storage.users_claim, self.storage.namespace_claim], [WORKSPACE_NAMESPACE, STORAGE_NAMESPACE_B]
        )

    @_step(1)
    @skip_if_testvars_not_set(["JD_E2E_RBAC_TEAM"])
    def test_private_and_shared_cards_mount_their_directories(
        self, e2e_deployment: EndToEndDeployment, impersonation_group: str
    ) -> None:
        """Private cards mount both directories, the shared card only the namespace's."""
        users = {"alice": STORAGE_USER_A, "bob": STORAGE_USER_B}
        for who, user in users.items():
            create(PRIVATE_WORKSPACES[who], user, impersonation_group)
            create(SHARED_WORKSPACES[who], user, impersonation_group)
        # Started with the others; the cases at the end of the window use them.
        for name in ALICE_OTHER_WORKSPACES:
            create(name, STORAGE_USER_A, impersonation_group)
        for name in [*STORAGE_WORKSPACES, *ALICE_OTHER_WORKSPACES]:
            await_running(e2e_deployment, name, NAMESPACES[name])

        for name in [*PRIVATE_WORKSPACES.values(), STORAGE_WORKSPACE_A_NS_B]:
            assert _claim_names(name) == [self.storage.users_claim, self.storage.namespace_claim]
            uid = uid_of(e2e_deployment, name)
            assert (
                run(e2e_deployment, name, f"readlink {SHARED_STORAGE_PRIVATE_LINK}")
                == f"{SHARED_STORAGE_USERS_MOUNT}/{uid}"
            )
        for name in [*SHARED_WORKSPACES.values(), STORAGE_WORKSPACE_SHARED_A_2, STORAGE_WORKSPACE_SHARED_A_NS_B]:
            assert _claim_names(name) == [self.storage.namespace_claim]

    @_step(2)
    def test_users_run_as_their_own_uid_and_as_the_namespace_on_the_shared_card(
        self, e2e_deployment: EndToEndDeployment
    ) -> None:
        """Alice and Bob each run as their own uid in their private workspace, both as the namespace in a shared one."""
        gid = namespace_gid()
        uid_a, uid_b = (uid_of(e2e_deployment, PRIVATE_WORKSPACES[who]) for who in ("alice", "bob"))
        assert uid_a != uid_b
        assert gid not in (uid_a, uid_b)
        for name in SHARED_WORKSPACES.values():
            assert uid_of(e2e_deployment, name) == gid, f"{name} does not run as the namespace"

    @_step(3)
    def test_users_cannot_read_each_others_private_files(self, e2e_deployment: EndToEndDeployment) -> None:
        """Each user's 0700 directory is theirs: neither can list the users directory or open the other's."""
        uids = {who: uid_of(e2e_deployment, name) for who, name in PRIVATE_WORKSPACES.items()}
        for who, name in PRIVATE_WORKSPACES.items():
            run(e2e_deployment, name, f"echo secret-{who} > ~/private/{PRIVATE_FILE}")
            assert run(e2e_deployment, name, f"stat -c %u ~/private/{PRIVATE_FILE}") == uids[who]
            directory = f"{SHARED_STORAGE_USERS_MOUNT}/{uids[who]}"
            assert run(e2e_deployment, name, f"stat -c %u:%a {directory}") == f"{uids[who]}:700"

        for who, other in (("alice", "bob"), ("bob", "alice")):
            name = PRIVATE_WORKSPACES[who]
            fails(e2e_deployment, name, f"ls {SHARED_STORAGE_USERS_MOUNT}")
            fails(e2e_deployment, name, f"ls {SHARED_STORAGE_USERS_MOUNT}/{uids[other]}")
            fails(e2e_deployment, name, f"cat {SHARED_STORAGE_USERS_MOUNT}/{uids[other]}/{PRIVATE_FILE}")

    @_step(3)
    def test_shared_card_reaches_no_private_storage(self, e2e_deployment: EndToEndDeployment) -> None:
        """A shared workspace mounts no users directory, so no private file is reachable from it."""
        for name in SHARED_WORKSPACES.values():
            fails(e2e_deployment, name, f"test -e {SHARED_STORAGE_USERS_MOUNT}")
            fails(e2e_deployment, name, f"test -e {SHARED_STORAGE_PRIVATE_LINK}")

    @_step(3)
    def test_users_share_files_from_their_private_and_shared_workspaces(
        self, e2e_deployment: EndToEndDeployment
    ) -> None:
        """Alice and Bob write to ~/shared from both cards, and every workspace reads and appends to every file.

        A file from a private workspace carries its author's uid, one from a shared workspace the namespace's.
        """
        gid = namespace_gid()
        writers = {
            (who, card): (name, owner)
            for who in ("alice", "bob")
            for card, name, owner in (
                ("private", PRIVATE_WORKSPACES[who], uid_of(e2e_deployment, PRIVATE_WORKSPACES[who])),
                ("shared", SHARED_WORKSPACES[who], gid),
            )
        }
        for (who, card), (name, owner) in writers.items():
            path = f"~/shared/{shared_file(who, card)}"
            run(e2e_deployment, name, f"echo {who}-{card} > {path}")
            assert run(e2e_deployment, name, f"stat -c %u:%g:%a {path}") == f"{owner}:{gid}:664"

        for (who, card), _ in writers.items():
            path = f"~/shared/{shared_file(who, card)}"
            for reader, _owner in writers.values():
                assert run(e2e_deployment, reader, f"head -1 {path}") == f"{who}-{card}", f"{reader} cannot read {path}"
            for reader, _owner in writers.values():
                run(e2e_deployment, reader, f"echo {reader} >> {path}")

    @_step(4)
    def test_team_files_reach_the_bucket(self, e2e_deployment: EndToEndDeployment) -> None:
        """On a file system backed by a bucket, a file of the namespace volume becomes one of its objects."""
        if not self.storage.bucket_output:
            pytest.skip(f"{self.storage.name} has no bucket")
        bucket = e2e_deployment.cli.get_str_output(self.storage.bucket_output)
        s3 = boto3.client("s3", region_name=e2e_deployment.cli.get_str_output("region"))
        # The access point roots each namespace's directory at /ns.<volume>.<namespace>.
        key = f"ns.{STORAGE_NAMESPACE_VOLUME}.{WORKSPACE_NAMESPACE}/{shared_file('alice', 'private')}"
        poll(
            lambda: bool(s3.list_objects_v2(Bucket=bucket, Prefix=key).get("Contents")),
            timeout_s=BUCKET_SYNC_TIMEOUT_S,
            msg=f"{key} never reached s3://{bucket}",
        )

    @_step(4)
    def test_hard_links_follow_the_file_system(self, e2e_deployment: EndToEndDeployment) -> None:
        """EFS and FSx link files; S3 Files refuses."""
        run(e2e_deployment, STORAGE_WORKSPACE_A, "echo x > ~/shared/e2e-link-src.txt")
        link = "ln ~/shared/e2e-link-src.txt ~/shared/e2e-link-dst.txt"
        if self.storage.hard_links:
            run(e2e_deployment, STORAGE_WORKSPACE_A, link)
            assert run(e2e_deployment, STORAGE_WORKSPACE_B, "stat -c %h ~/shared/e2e-link-dst.txt") == "2"
        else:
            fails(e2e_deployment, STORAGE_WORKSPACE_A, link)

    @_step(4)
    def test_workspaces_never_act_as_root_on_the_storage(self, e2e_deployment: EndToEndDeployment) -> None:
        """The namespace's directory belongs to no member: no workspace can chown or chmod it."""
        fails(e2e_deployment, STORAGE_WORKSPACE_A, f"chmod 0777 {SHARED_STORAGE_NAMESPACE_MOUNT}")
        fails(e2e_deployment, STORAGE_WORKSPACE_SHARED_A, f"chmod 0777 {SHARED_STORAGE_NAMESPACE_MOUNT}")
        fails(e2e_deployment, STORAGE_WORKSPACE_A, f"chown $(id -u) {SHARED_STORAGE_NAMESPACE_MOUNT}")
        owner = run(e2e_deployment, STORAGE_WORKSPACE_A, f"stat -c %u {SHARED_STORAGE_NAMESPACE_MOUNT}")
        assert owner == self.storage.namespace_root_owner

    @_step(5)
    @skip_if_testvars_not_set(["JD_E2E_RBAC_TEAM"])
    def test_shared_workspace_cannot_add_the_users_directory(self, impersonation_group: str) -> None:
        """The cards lock their volumes: a shared workspace cannot mount the users directory too."""
        volume = (
            '{"name":"users","persistentVolumeClaimName":"' + self.storage.users_claim + '",'
            '"mountPath":"/home/jovyan/users"}'
        )
        result = run_kubectl(
            "patch",
            "workspace",
            STORAGE_WORKSPACE_SHARED_A,
            "-n",
            WORKSPACE_NAMESPACE,
            "--type",
            "json",
            "-p",
            '[{"op":"add","path":"/spec/volumes/-","value":' + volume + "}]",
            as_user=STORAGE_USER_A,
            as_groups=[impersonation_group],
        )
        assert result.returncode != 0, f"patch adding the users directory was admitted: {result.stdout}"
        # Refused by admission, not by RBAC: the creator may patch the workspace otherwise.
        assert "admission webhook" in result.stderr, result.stderr

    @_step(5)
    @skip_if_testvars_not_set(["JD_E2E_RBAC_TEAM"])
    def test_workspace_cannot_move_from_the_shared_card_to_a_private_one(self, impersonation_group: str) -> None:
        """A shared workspace's home holds the team's files: it never becomes its creator's private workspace."""
        result = run_kubectl(
            "patch",
            "workspace",
            STORAGE_WORKSPACE_SHARED_A,
            "-n",
            WORKSPACE_NAMESPACE,
            "--type",
            "merge",
            "-p",
            '{"spec":{"templateRef":{"name":"jupyterlab"},"accessType":"OwnerOnly","ownershipType":"OwnerOnly",'
            '"podSecurityContext":null,"containerSecurityContext":null,"volumes":null}}',
            as_user=STORAGE_USER_A,
            as_groups=[impersonation_group],
        )
        assert result.returncode != 0, f"moving the workspace to the private card was admitted: {result.stdout}"
        assert "keeps the card it was created from" in result.stderr, result.stderr

    @_step(6)
    @skip_if_testvars_not_set(["JD_E2E_RBAC_TEAM"])
    def test_files_survive_workspace_delete_and_recreate(
        self, e2e_deployment: EndToEndDeployment, impersonation_group: str
    ) -> None:
        """Deleting and recreating a workspace keeps the user's private and shared files."""
        delete_workspaces({STORAGE_WORKSPACE_A: WORKSPACE_NAMESPACE})
        create(STORAGE_WORKSPACE_A, STORAGE_USER_A, impersonation_group)
        await_running(e2e_deployment, STORAGE_WORKSPACE_A)

        assert run(e2e_deployment, STORAGE_WORKSPACE_A, f"cat ~/private/{PRIVATE_FILE}") == "secret-alice"
        path = f"~/shared/{shared_file('alice', 'private')}"
        assert run(e2e_deployment, STORAGE_WORKSPACE_A, f"head -1 {path}") == "alice-private"

    @_step(6)
    def test_user_keeps_their_uid_and_private_directory_in_another_namespace(
        self, e2e_deployment: EndToEndDeployment
    ) -> None:
        """Alice's private workspace in namespace b runs as her uid, and reads and edits the same ~/private."""
        uid = uid_of(e2e_deployment, STORAGE_WORKSPACE_A)
        assert uid_of(e2e_deployment, STORAGE_WORKSPACE_A_NS_B) == uid
        assert (
            run(e2e_deployment, STORAGE_WORKSPACE_A_NS_B, f"readlink {SHARED_STORAGE_PRIVATE_LINK}")
            == f"{SHARED_STORAGE_USERS_MOUNT}/{uid}"
        )

        path = f"~/private/{PRIVATE_FILE}"
        assert run(e2e_deployment, STORAGE_WORKSPACE_A_NS_B, f"head -1 {path}") == "secret-alice"
        run(e2e_deployment, STORAGE_WORKSPACE_A_NS_B, f"echo edited-in-{STORAGE_NAMESPACE_B} >> {path}")
        assert run(e2e_deployment, STORAGE_WORKSPACE_A, f"tail -1 {path}") == f"edited-in-{STORAGE_NAMESPACE_B}"

    @_step(6)
    def test_second_shared_workspace_mounts_the_same_team_directory(self, e2e_deployment: EndToEndDeployment) -> None:
        """Alice's second shared workspace in default runs as the namespace, and reads and edits the same ~/shared."""
        assert uid_of(e2e_deployment, STORAGE_WORKSPACE_SHARED_A_2) == namespace_gid()
        listing = _shared_listing(e2e_deployment, STORAGE_WORKSPACE_SHARED_A)
        assert _shared_listing(e2e_deployment, STORAGE_WORKSPACE_SHARED_A_2) == listing

        path = f"~/shared/{shared_file('alice', 'shared')}"
        assert run(e2e_deployment, STORAGE_WORKSPACE_SHARED_A_2, f"head -1 {path}") == "alice-shared"
        run(e2e_deployment, STORAGE_WORKSPACE_SHARED_A_2, f"echo {STORAGE_WORKSPACE_SHARED_A_2} >> {path}")
        assert run(e2e_deployment, STORAGE_WORKSPACE_SHARED_A, f"tail -1 {path}") == STORAGE_WORKSPACE_SHARED_A_2

    @_step(6)
    def test_team_directory_is_specific_to_the_namespace(self, e2e_deployment: EndToEndDeployment) -> None:
        """Namespace b has its own gid and ~/shared: none of default's files, and its files stay out of default's."""
        gid_b = namespace_gid(STORAGE_NAMESPACE_B)
        assert gid_b != namespace_gid()
        assert uid_of(e2e_deployment, STORAGE_WORKSPACE_SHARED_A_NS_B) == gid_b
        for name in (STORAGE_WORKSPACE_SHARED_A_NS_B, STORAGE_WORKSPACE_A_NS_B):
            mode = run(e2e_deployment, name, f"stat -c %u:%g:%a {SHARED_STORAGE_NAMESPACE_MOUNT}")
            assert mode == f"{self.storage.namespace_root_owner}:{gid_b}:2770", f"{name} mounts a ~/shared owned {mode}"

        default_files = _shared_listing(e2e_deployment, STORAGE_WORKSPACE_SHARED_A)
        assert default_files, "default's ~/shared holds the files the earlier cases wrote"
        for name in (STORAGE_WORKSPACE_SHARED_A_NS_B, STORAGE_WORKSPACE_A_NS_B):
            seen = _shared_listing(e2e_deployment, name) & default_files
            assert not seen, f"{name} sees default's shared files: {seen}"

        path = f"~/shared/{shared_file('alice', STORAGE_NAMESPACE_B)}"
        run(e2e_deployment, STORAGE_WORKSPACE_SHARED_A_NS_B, f"echo alice-{STORAGE_NAMESPACE_B} > {path}")
        assert run(e2e_deployment, STORAGE_WORKSPACE_SHARED_A_NS_B, f"stat -c %u:%g {path}") == f"{gid_b}:{gid_b}"
        assert run(e2e_deployment, STORAGE_WORKSPACE_A_NS_B, f"head -1 {path}") == f"alice-{STORAGE_NAMESPACE_B}"
        for name in (STORAGE_WORKSPACE_A, STORAGE_WORKSPACE_SHARED_A):
            fails(e2e_deployment, name, f"test -e {path}")

    @_step(6)
    def test_workspaces_carry_only_their_namespace_group(self, e2e_deployment: EndToEndDeployment) -> None:
        """A workspace's groups are its own and its namespace's: Alice's namespaces never add up."""
        gid, gid_b = namespace_gid(), namespace_gid(STORAGE_NAMESPACE_B)
        for name, ns_gid in ((STORAGE_WORKSPACE_A, gid), (STORAGE_WORKSPACE_A_NS_B, gid_b)):
            groups = set(run(e2e_deployment, name, "id -G").split())
            assert groups == {uid_of(e2e_deployment, name), ns_gid}, f"{name} has the groups {groups}"
        for name, ns_gid in ((STORAGE_WORKSPACE_SHARED_A, gid), (STORAGE_WORKSPACE_SHARED_A_NS_B, gid_b)):
            groups = run(e2e_deployment, name, "id -G").split()
            assert groups == [ns_gid], f"{name} has the groups {groups}"

    @_step(6)
    @skip_if_testvars_not_set(["JD_E2E_USER"])
    def test_file_written_in_jupyterlab_from_a_shared_workspace_is_the_teams(
        self, e2e_deployment: EndToEndDeployment, dex_oauth_app: DexGitHubOAuth2ProxyApplication
    ) -> None:
        """A file written from the JupyterLab terminal of a shared workspace is the namespace's, and group-writable."""
        gid = namespace_gid()
        path = "~/shared/e2e-ui-shared.txt"
        _write_from_jupyterlab(e2e_deployment, dex_oauth_app, STORAGE_WORKSPACE_SHARED_A, path, "ui-shared")

        assert run(e2e_deployment, STORAGE_WORKSPACE_SHARED_A, f"stat -c %u:%g:%a {path}") == f"{gid}:{gid}:664"
        run(e2e_deployment, STORAGE_WORKSPACE_B, f"echo {STORAGE_WORKSPACE_B} >> {path}")
        assert run(e2e_deployment, STORAGE_WORKSPACE_SHARED_A, f"tail -1 {path}") == STORAGE_WORKSPACE_B

    @_step(6)
    @skip_if_testvars_not_set(["JD_E2E_USER", "JD_E2E_RBAC_TEAM"])
    def test_file_written_in_jupyterlab_from_a_private_workspace_is_group_writable(
        self,
        e2e_deployment: EndToEndDeployment,
        dex_oauth_app: DexGitHubOAuth2ProxyApplication,
        impersonation_group: str,
    ) -> None:
        """A file written to ~/shared from the JupyterLab terminal of a private workspace keeps the namespace group.

        The browser user owns the private workspace it opens, so it creates its own.
        """
        create(STORAGE_WORKSPACE_UI_PRIVATE, f"github:{os.environ['JD_E2E_USER']}", impersonation_group)
        await_running(e2e_deployment, STORAGE_WORKSPACE_UI_PRIVATE)
        uid, gid = uid_of(e2e_deployment, STORAGE_WORKSPACE_UI_PRIVATE), namespace_gid()
        path = "~/shared/e2e-ui-private.txt"
        _write_from_jupyterlab(e2e_deployment, dex_oauth_app, STORAGE_WORKSPACE_UI_PRIVATE, path, "ui-private")

        assert run(e2e_deployment, STORAGE_WORKSPACE_UI_PRIVATE, f"stat -c %u:%g:%a {path}") == f"{uid}:{gid}:664"
        run(e2e_deployment, STORAGE_WORKSPACE_B, f"echo {STORAGE_WORKSPACE_B} >> {path}")
        assert run(e2e_deployment, STORAGE_WORKSPACE_UI_PRIVATE, f"tail -1 {path}") == STORAGE_WORKSPACE_B

    @_step(7)
    @skip_if_testvars_not_set(["JD_E2E_RBAC_TEAM"])
    def test_user_keeps_their_uid_with_no_workspace_left(
        self, e2e_deployment: EndToEndDeployment, impersonation_group: str
    ) -> None:
        """With every workspace of Alice deleted, her PosixIdentity stays: a new workspace gets her uid and files back.

        Runs after the cases using Alice's other workspaces: it leaves her with her default private workspace only.
        """
        uid = int(uid_of(e2e_deployment, STORAGE_WORKSPACE_A))
        alice = [STORAGE_WORKSPACE_A, STORAGE_WORKSPACE_SHARED_A, *ALICE_OTHER_WORKSPACES]
        delete_workspaces({name: NAMESPACES[name] for name in alice})
        assert kubectl_get_posix_identity_uid(STORAGE_USER_A) == uid

        create(STORAGE_WORKSPACE_A, STORAGE_USER_A, impersonation_group)
        await_running(e2e_deployment, STORAGE_WORKSPACE_A)
        assert uid_of(e2e_deployment, STORAGE_WORKSPACE_A) == str(uid)
        assert run(e2e_deployment, STORAGE_WORKSPACE_A, f"head -1 ~/private/{PRIVATE_FILE}") == "secret-alice"

    @_step(8)
    def test_disable_is_refused_while_workspaces_mount_the_storage(self, e2e_deployment: EndToEndDeployment) -> None:
        """Unmounting the volumes from the cards drops the namespace's claims: refused while a workspace mounts them."""
        message = e2e_deployment.config_refused_with_override("workspace_templates", cards(e2e_deployment, {}))
        assert "still mount them" in message, message
        assert STORAGE_WORKSPACE_A in message, message

    @_step(8)
    def test_volume_sharing_mode_change_is_refused(self, e2e_deployment: EndToEndDeployment) -> None:
        """A volume keeps its sharing mode: its claims pin a directory, so swapping the modes is refused.

        The shared card stops mounting the volume that turns per-user, so only the sharing guard can refuse.
        """
        swapped = [{**v, "sharing": "namespace" if v.get("sharing") == "user" else "user"} for v in STORAGE_VOLUMES]
        volumes = {PRIVATE_CARD: _card_volumes(self.storage)[PRIVATE_CARD]}
        message = e2e_deployment.config_refused_with_overrides(
            {self.storage.variable: swapped, "workspace_templates": cards(e2e_deployment, volumes)}
        )
        assert "keep their sharing mode" in message, message

    @_step(9)
    def test_disable_shared_storage(
        self, e2e_deployment: EndToEndDeployment, posix_storage_guard: dict[str, Any]
    ) -> None:
        """With the workspaces gone, removing the last volume is refused until the termination protection is lifted.

        Then restoring the deployment's values deletes the file system and the claims, and restoring the
        protection finds no file system left to refuse on.
        """
        delete_workspaces(NAMESPACES)
        message = e2e_deployment.config_refused_with_overrides(
            {self.storage.variable: [], "workspace_templates": cards(e2e_deployment, {})}
        )
        assert STORAGE_TERMINATION_PROTECTION in message, message

        delete_storage(e2e_deployment, posix_storage_guard)

        assert e2e_deployment.cli.get_str_output(self.storage.file_system_output) == ""
        assert_no_claims_left()
