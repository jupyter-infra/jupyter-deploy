"""E2E tests for the shared EFS storage of the EKS OIDC template.

One workspace_volumes_efs window: the first case declares two volumes and has the cards
mount them (jd config + jd up), the ordered cases give each of two users a private and a
shared workspace against them, and the last case removes them. The private card
mounts the user's own directory (linked at ~/private) and the namespace's (~/shared); the
shared card mounts the namespace's only. shared_storage_flag_guard restores the variables
if a case leaves the window open.
"""

import contextlib
import json
from collections.abc import Generator

import pytest
from pytest_jupyter_deploy.cli import JDCliError
from pytest_jupyter_deploy.deployment import EndToEndDeployment
from pytest_jupyter_deploy.kubernetes.kubectl import run_kubectl
from pytest_jupyter_deploy.kubernetes.namespace import get_namespace_labels
from pytest_jupyter_deploy.plugin import skip_if_testvars_not_set
from pytest_jupyter_deploy.workspaces.kubectl import (
    ensure_workspace_no_longer_exists,
    kubectl_apply_workspace,
    kubectl_delete_workspace,
    kubectl_poll_workspace_status,
)

from .constants import (
    ORDER_SHARED_STORAGE,
    POSIX_GID_LABEL,
    SHARED_STORAGE_NAMESPACE_CLAIM,
    SHARED_STORAGE_NAMESPACE_MOUNT,
    SHARED_STORAGE_PRIVATE_LINK,
    SHARED_STORAGE_USERS_CLAIM,
    SHARED_STORAGE_USERS_MOUNT,
    SHARED_WORKSPACE_TEMPLATE,
    STORAGE_PRIVATE_CARD_VOLUMES,
    STORAGE_SHARED_CARD_VOLUMES,
    STORAGE_USER_A,
    STORAGE_USER_B,
    STORAGE_VOLUMES,
    STORAGE_WORKSPACE_A,
    STORAGE_WORKSPACE_B,
    STORAGE_WORKSPACE_SHARED_A,
    STORAGE_WORKSPACE_SHARED_B,
    WORKSPACE_NAMESPACE,
    WORKSPACES_DIR,
)

PRIVATE_WORKSPACES = {"alice": STORAGE_WORKSPACE_A, "bob": STORAGE_WORKSPACE_B}
SHARED_WORKSPACES = {"alice": STORAGE_WORKSPACE_SHARED_A, "bob": STORAGE_WORKSPACE_SHARED_B}
STORAGE_WORKSPACES = [*PRIVATE_WORKSPACES.values(), *SHARED_WORKSPACES.values()]
STORAGE_VARIABLES = ["workspace_volumes_efs", "workspace_templates"]
# The default (private) card and the shared card the workspaces use.
PRIVATE_CARD = "jupyterlab"
RUNNING_TIMEOUT_S = 600
PRIVATE_FILE = "e2e-private.txt"


def _shared_file(author: str, card: str) -> str:
    """The file an author writes to ~/shared from their private or shared workspace."""
    return f"e2e-{author}-{card}.txt"


pytestmark = [
    pytest.mark.mutating,
    pytest.mark.usefixtures("kubernetes_cluster_login", "shared_storage_flag_guard"),
]


def _delete_storage_workspaces() -> None:
    for name in STORAGE_WORKSPACES:
        kubectl_delete_workspace(name, WORKSPACE_NAMESPACE)
    for name in STORAGE_WORKSPACES:
        ensure_workspace_no_longer_exists(name, WORKSPACE_NAMESPACE, timeout_s=300)


def _cards(e2e_deployment: EndToEndDeployment, mounting: bool) -> list[dict[str, str]]:
    """The deployment's cards, the private and the shared one mounting the window's volumes or none."""
    volumes = {PRIVATE_CARD: STORAGE_PRIVATE_CARD_VOLUMES, SHARED_WORKSPACE_TEMPLATE: STORAGE_SHARED_CARD_VOLUMES}
    cards = []
    for card in e2e_deployment.get_list_of_maps_variable_value("workspace_templates"):
        card = {k: v for k, v in card.items() if k != "volumes"}
        if mounting and card["name"] in volumes:
            card["volumes"] = volumes[card["name"]]
        cards.append(card)
    return cards


@pytest.fixture(scope="module")
def shared_storage_flag_guard(e2e_deployment: EndToEndDeployment) -> Generator[None, None, None]:
    """Restore workspace_volumes_efs and the cards if a case left the window open.

    The window ends by deleting the file system, so it only runs on a deployment without EFS
    volumes: declaring them again would not bring the files back.
    """
    e2e_deployment.ensure_deployed()
    if e2e_deployment.get_list_of_maps_variable_value("workspace_volumes_efs"):
        pytest.skip("workspace_volumes_efs is already set: this module would delete its files")
    overrides = e2e_deployment.snapshot_overrides(STORAGE_VARIABLES)
    yield
    if e2e_deployment.get_list_of_maps_variable_value("workspace_volumes_efs"):
        # The removal guard refuses while a workspace mounts a volume.
        with contextlib.suppress(Exception):
            _delete_storage_workspaces()
        e2e_deployment.restore_overrides(overrides)


def _groups(impersonation_group: str) -> list[str]:
    return [impersonation_group]


def _create(name: str, user: str, impersonation_group: str) -> None:
    kubectl_apply_workspace(name, WORKSPACES_DIR, as_user=user, as_groups=_groups(impersonation_group))


def _await(e2e_deployment: EndToEndDeployment, name: str) -> None:
    kubectl_poll_workspace_status(name, "Running", namespace=WORKSPACE_NAMESPACE, timeout_s=RUNNING_TIMEOUT_S)
    e2e_deployment.cli.wait_for_workspace_pod_exec_ready(name, timeout_s=60)


def _run(e2e_deployment: EndToEndDeployment, name: str, script: str) -> str:
    """Run a bash script (no single quotes) in the workspace, as its uid; fails on a non-zero exit.

    An exec session does not inherit the entrypoint's umask, so the script sets the one the
    application runs with: group-writable files in the shared directory.
    """
    result = e2e_deployment.cli.run_exec_with_retry(
        ["jupyter-deploy", "server", "exec", "--name", name, "--", f"bash -c 'umask 0002; {script}'"]
    )
    return _exec_text(result.stdout)


def _exec_text(stdout: str) -> str:
    """Return what the command printed, without the rules `jd server exec` draws around it."""
    return "\n".join(line for line in stdout.splitlines() if not line.startswith("─")).strip()


def _fails(e2e_deployment: EndToEndDeployment, name: str, script: str) -> None:
    with pytest.raises(JDCliError):
        e2e_deployment.cli.run_command(
            ["jupyter-deploy", "server", "exec", "--name", name, "--", f"bash -c '{script}'"]
        )


def _uid(e2e_deployment: EndToEndDeployment, name: str) -> str:
    return _run(e2e_deployment, name, "id -u")


def _namespace_gid() -> str:
    return get_namespace_labels(WORKSPACE_NAMESPACE)[POSIX_GID_LABEL]


def _claim_names(e2e_deployment: EndToEndDeployment, name: str) -> list[str]:
    workspace = json.loads(
        run_kubectl("get", "workspace", name, "-n", WORKSPACE_NAMESPACE, "-o", "json", check=True).stdout
    )
    return [v.get("persistentVolumeClaimName", "") for v in workspace["spec"].get("volumes", [])]


@pytest.mark.order(ORDER_SHARED_STORAGE)
def test_enable_shared_storage(e2e_deployment: EndToEndDeployment) -> None:
    """Declaring the volumes creates the file system and binds a claim per volume in the namespace."""
    e2e_deployment.ensure_deployed_with_overrides(
        {"workspace_volumes_efs": STORAGE_VOLUMES, "workspace_templates": _cards(e2e_deployment, mounting=True)}
    )

    assert e2e_deployment.cli.get_str_output("workspace_efs_file_system_id").startswith("fs-")
    for claim in (SHARED_STORAGE_USERS_CLAIM, SHARED_STORAGE_NAMESPACE_CLAIM):
        phase = run_kubectl(
            "get", "pvc", claim, "-n", WORKSPACE_NAMESPACE, "-o", "jsonpath={.status.phase}", check=True
        ).stdout
        assert phase == "Bound", f"claim {claim} is {phase!r}, not Bound"


@pytest.mark.order(ORDER_SHARED_STORAGE + 1)
@skip_if_testvars_not_set(["JD_E2E_RBAC_TEAM"])
def test_private_and_shared_cards_mount_their_directories(
    e2e_deployment: EndToEndDeployment, impersonation_group: str
) -> None:
    """Private cards mount both directories, the shared card only the namespace's."""
    users = {"alice": STORAGE_USER_A, "bob": STORAGE_USER_B}
    for who, user in users.items():
        _create(PRIVATE_WORKSPACES[who], user, impersonation_group)
        _create(SHARED_WORKSPACES[who], user, impersonation_group)
    for name in STORAGE_WORKSPACES:
        _await(e2e_deployment, name)

    for name in PRIVATE_WORKSPACES.values():
        assert _claim_names(e2e_deployment, name) == [SHARED_STORAGE_USERS_CLAIM, SHARED_STORAGE_NAMESPACE_CLAIM]
        uid = _uid(e2e_deployment, name)
        assert (
            _run(e2e_deployment, name, f"readlink {SHARED_STORAGE_PRIVATE_LINK}")
            == f"{SHARED_STORAGE_USERS_MOUNT}/{uid}"
        )
    for name in SHARED_WORKSPACES.values():
        assert _claim_names(e2e_deployment, name) == [SHARED_STORAGE_NAMESPACE_CLAIM]


@pytest.mark.order(ORDER_SHARED_STORAGE + 2)
def test_users_run_as_their_own_uid_and_as_the_namespace_on_the_shared_card(
    e2e_deployment: EndToEndDeployment,
) -> None:
    """Alice and Bob each run as their own uid in their private workspace, and both as the namespace in a shared one."""
    gid = _namespace_gid()
    uid_a, uid_b = (_uid(e2e_deployment, PRIVATE_WORKSPACES[who]) for who in ("alice", "bob"))
    assert uid_a != uid_b
    assert gid not in (uid_a, uid_b)
    for name in SHARED_WORKSPACES.values():
        assert _uid(e2e_deployment, name) == gid, f"{name} does not run as the namespace"


@pytest.mark.order(ORDER_SHARED_STORAGE + 3)
def test_users_cannot_read_each_others_private_files(e2e_deployment: EndToEndDeployment) -> None:
    """From their own workspace, neither user can list the users directory or open the other's."""
    uids = {who: _uid(e2e_deployment, name) for who, name in PRIVATE_WORKSPACES.items()}
    for who, name in PRIVATE_WORKSPACES.items():
        _run(e2e_deployment, name, f"echo secret-{who} > ~/private/{PRIVATE_FILE}")
        assert _run(e2e_deployment, name, f"stat -c %u ~/private/{PRIVATE_FILE}") == uids[who]

    for who, other in (("alice", "bob"), ("bob", "alice")):
        name = PRIVATE_WORKSPACES[who]
        _fails(e2e_deployment, name, f"ls {SHARED_STORAGE_USERS_MOUNT}")
        _fails(e2e_deployment, name, f"ls {SHARED_STORAGE_USERS_MOUNT}/{uids[other]}")
        _fails(e2e_deployment, name, f"cat {SHARED_STORAGE_USERS_MOUNT}/{uids[other]}/{PRIVATE_FILE}")


@pytest.mark.order(ORDER_SHARED_STORAGE + 3)
def test_shared_card_reaches_no_private_storage(e2e_deployment: EndToEndDeployment) -> None:
    """A shared workspace mounts no users directory, so no private file is reachable from it."""
    for name in SHARED_WORKSPACES.values():
        _fails(e2e_deployment, name, f"test -e {SHARED_STORAGE_USERS_MOUNT}")
        _fails(e2e_deployment, name, f"test -e {SHARED_STORAGE_PRIVATE_LINK}")


@pytest.mark.order(ORDER_SHARED_STORAGE + 3)
def test_users_share_files_from_their_private_and_shared_workspaces(e2e_deployment: EndToEndDeployment) -> None:
    """Alice and Bob write to ~/shared from both cards, and every workspace reads and appends to every file.

    A file from a private workspace carries its author's uid, one from a shared workspace the namespace's.
    """
    gid = _namespace_gid()
    writers = {
        (who, card): (name, owner)
        for who in ("alice", "bob")
        for card, name, owner in (
            ("private", PRIVATE_WORKSPACES[who], _uid(e2e_deployment, PRIVATE_WORKSPACES[who])),
            ("shared", SHARED_WORKSPACES[who], gid),
        )
    }
    for (who, card), (name, owner) in writers.items():
        path = f"~/shared/{_shared_file(who, card)}"
        _run(e2e_deployment, name, f"echo {who}-{card} > {path}")
        assert _run(e2e_deployment, name, f"stat -c %u:%g:%a {path}") == f"{owner}:{gid}:664"

    for (who, card), _ in writers.items():
        path = f"~/shared/{_shared_file(who, card)}"
        for reader, _owner in writers.values():
            assert _run(e2e_deployment, reader, f"head -1 {path}") == f"{who}-{card}", f"{reader} cannot read {path}"
        for reader, _owner in writers.values():
            _run(e2e_deployment, reader, f"echo {reader} >> {path}")


@pytest.mark.order(ORDER_SHARED_STORAGE + 4)
def test_workspaces_never_act_as_root_on_the_storage(e2e_deployment: EndToEndDeployment) -> None:
    """The namespace root stays root-owned: no workspace can chown or chmod it."""
    _fails(e2e_deployment, STORAGE_WORKSPACE_A, f"chmod 0777 {SHARED_STORAGE_NAMESPACE_MOUNT}")
    _fails(e2e_deployment, STORAGE_WORKSPACE_SHARED_A, f"chmod 0777 {SHARED_STORAGE_NAMESPACE_MOUNT}")
    assert _run(e2e_deployment, STORAGE_WORKSPACE_A, f"stat -c %u {SHARED_STORAGE_NAMESPACE_MOUNT}") == "0"


@pytest.mark.order(ORDER_SHARED_STORAGE + 5)
@skip_if_testvars_not_set(["JD_E2E_RBAC_TEAM"])
def test_shared_workspace_cannot_add_the_users_directory(impersonation_group: str) -> None:
    """The cards lock their volumes: a shared workspace cannot mount the users directory too."""
    volume = (
        '{"name":"users","persistentVolumeClaimName":"' + SHARED_STORAGE_USERS_CLAIM + '",'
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
        as_groups=_groups(impersonation_group),
    )
    assert result.returncode != 0, f"patch adding the users directory was admitted: {result.stdout}"
    # Refused by admission, not by RBAC: the creator may patch the workspace otherwise.
    assert "admission webhook" in result.stderr, result.stderr


@pytest.mark.order(ORDER_SHARED_STORAGE + 5)
@skip_if_testvars_not_set(["JD_E2E_RBAC_TEAM"])
def test_workspace_cannot_move_from_the_shared_card_to_a_private_one(impersonation_group: str) -> None:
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
        as_groups=_groups(impersonation_group),
    )
    assert result.returncode != 0, f"moving the workspace to the private card was admitted: {result.stdout}"
    assert "keeps the card it was created from" in result.stderr, result.stderr


@pytest.mark.order(ORDER_SHARED_STORAGE + 6)
@skip_if_testvars_not_set(["JD_E2E_RBAC_TEAM"])
def test_files_survive_workspace_delete_and_recreate(
    e2e_deployment: EndToEndDeployment, impersonation_group: str
) -> None:
    """Deleting and recreating a workspace keeps the user's private and shared files."""
    kubectl_delete_workspace(STORAGE_WORKSPACE_A, WORKSPACE_NAMESPACE)
    ensure_workspace_no_longer_exists(STORAGE_WORKSPACE_A, WORKSPACE_NAMESPACE, timeout_s=300)
    _create(STORAGE_WORKSPACE_A, STORAGE_USER_A, impersonation_group)
    _await(e2e_deployment, STORAGE_WORKSPACE_A)

    assert _run(e2e_deployment, STORAGE_WORKSPACE_A, f"cat ~/private/{PRIVATE_FILE}") == "secret-alice"
    path = f"~/shared/{_shared_file('alice', 'private')}"
    assert _run(e2e_deployment, STORAGE_WORKSPACE_A, f"head -1 {path}") == "alice-private"


@pytest.mark.order(ORDER_SHARED_STORAGE + 7)
def test_disable_is_refused_while_workspaces_mount_the_storage(e2e_deployment: EndToEndDeployment) -> None:
    """Unmounting the volumes from the cards drops the namespace's claims: refused while a workspace mounts them."""
    message = e2e_deployment.config_refused_with_override("workspace_templates", _cards(e2e_deployment, mounting=False))
    assert "still mount them" in message, message
    assert STORAGE_WORKSPACE_A in message, message


@pytest.mark.order(ORDER_SHARED_STORAGE + 7)
def test_volume_sharing_mode_change_is_refused(e2e_deployment: EndToEndDeployment) -> None:
    """A volume keeps its sharing mode: its claims pin an access point, so swapping the modes is refused.

    The shared card stops mounting the volume that turns per-user, so only the sharing guard can refuse.
    """
    swapped = [{**v, "sharing": "namespace" if v.get("sharing") == "user" else "user"} for v in STORAGE_VOLUMES]
    cards = [
        {k: v for k, v in card.items() if card["name"] != SHARED_WORKSPACE_TEMPLATE or k != "volumes"}
        for card in _cards(e2e_deployment, mounting=True)
    ]
    message = e2e_deployment.config_refused_with_overrides(
        {"workspace_volumes_efs": swapped, "workspace_templates": cards}
    )
    assert "keep their sharing mode" in message, message


@pytest.mark.order(ORDER_SHARED_STORAGE + 8)
def test_disable_shared_storage(e2e_deployment: EndToEndDeployment) -> None:
    """With the workspaces gone, removing the volumes deletes the file system and the claims."""
    _delete_storage_workspaces()
    e2e_deployment.ensure_deployed_with_overrides(
        {"workspace_volumes_efs": [], "workspace_templates": _cards(e2e_deployment, mounting=False)}
    )

    assert e2e_deployment.cli.get_str_output("workspace_efs_file_system_id") == ""
    claims = run_kubectl(
        "get", "pvc", "-n", WORKSPACE_NAMESPACE, "-l", "workspace.jupyter.org/shared-storage", "-o", "name", check=True
    ).stdout.strip()
    assert claims == "", f"shared storage claims left behind: {claims}"
