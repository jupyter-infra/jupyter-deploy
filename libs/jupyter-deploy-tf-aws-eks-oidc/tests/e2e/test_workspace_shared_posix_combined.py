"""E2E tests for the three POSIX shared file systems of the EKS OIDC template mounted together.

The per-type suites (shared_posix_storage) cover each file system alone; this window covers what
only shows when one card mounts them all: the entrypoint gives the user a directory on every user
volume, a pod starts with three CSI drivers' volumes, and each mount stays its own file system.
The first case declares a user and a namespace volume of each type and has the private card mount
all six, the shared card the three namespace volumes; the last restores the deployment's values.
"""

import contextlib
from collections.abc import Generator
from typing import Any

import pytest
from pytest_jupyter_deploy.deployment import EndToEndDeployment
from pytest_jupyter_deploy.plugin import skip_if_testvars_not_set

from .constants import (
    ORDER_SHARED_POSIX_COMBINED,
    SHARED_WORKSPACE_TEMPLATE,
    STORAGE_NAMESPACE_VOLUME,
    STORAGE_TERMINATION_PROTECTION,
    STORAGE_USER_A,
    STORAGE_USER_B,
    STORAGE_USERS_VOLUME,
    STORAGE_WORKSPACE_A,
    STORAGE_WORKSPACE_B,
    STORAGE_WORKSPACE_SHARED_A,
    WORKSPACE_NAMESPACE,
)
from .shared_posix_storage import (
    EFS,
    FSX,
    PRIVATE_CARD,
    S3FILES,
    PosixStorageType,
    assert_claims_bound,
    assert_no_claims_left,
    await_running,
    cards,
    create,
    delete_storage,
    delete_workspaces,
    fails,
    namespace_gid,
    run,
    uid_of,
)

STORAGES = [EFS, FSX, S3FILES]
WORKSPACES = {
    STORAGE_WORKSPACE_A: STORAGE_USER_A,
    STORAGE_WORKSPACE_B: STORAGE_USER_B,
    STORAGE_WORKSPACE_SHARED_A: STORAGE_USER_A,
}
WINDOW_VARIABLES = [*(s.variable for s in STORAGES), "workspace_templates"]


def _volumes(name: str) -> list[dict[str, str]]:
    """A user and a namespace volume, mounted at distinct points per type: ~/<type>-private, ~/<type>."""
    return [
        {"name": STORAGE_USERS_VOLUME, "sharing": "user", "default_mount_point": f"{name}-private"},
        {"name": STORAGE_NAMESPACE_VOLUME, "default_mount_point": name},
    ]


def _card_volumes() -> dict[str, str]:
    return {
        PRIVATE_CARD: ",".join(c for s in STORAGES for c in (s.users_claim, s.namespace_claim)),
        SHARED_WORKSPACE_TEMPLATE: ",".join(s.namespace_claim for s in STORAGES),
    }


def _team(name: str) -> str:
    return f"/home/jovyan/{name}"


def _private_link(name: str) -> str:
    return f"/home/jovyan/{name}-private"


def _private_root(name: str) -> str:
    return f"/mnt/shared-storage/{name}-private"


pytestmark = [
    pytest.mark.mutating,
    pytest.mark.usefixtures("kubernetes_cluster_login", "combined_storage_guard"),
]


@pytest.fixture(scope="module")
def combined_storage_guard(e2e_deployment: EndToEndDeployment) -> Generator[dict[str, Any], None, None]:
    """The deployment's own window variables, which the last case restores; restored here if a case left them.

    The window ends by deleting the three file systems, so it only runs on a deployment without any.
    """
    e2e_deployment.ensure_deployed()
    for storage in STORAGES:
        if e2e_deployment.get_list_of_maps_variable_value(storage.variable):
            pytest.skip(f"{storage.variable} is already set: this module would delete its files")
    overrides = e2e_deployment.snapshot_overrides(WINDOW_VARIABLES)
    yield overrides
    if any(e2e_deployment.get_list_of_maps_variable_value(s.variable) for s in STORAGES):
        with contextlib.suppress(Exception):
            delete_workspaces(dict.fromkeys(WORKSPACES, WORKSPACE_NAMESPACE))
        delete_storage(e2e_deployment, overrides)


@pytest.mark.order(ORDER_SHARED_POSIX_COMBINED)
@skip_if_testvars_not_set(["JD_E2E_RBAC_TEAM"])
def test_enable_all_posix_storage(e2e_deployment: EndToEndDeployment, impersonation_group: str) -> None:
    """Declaring the three file systems binds the six claims, and a pod mounting all of them starts."""
    overrides: dict[str, Any] = {s.variable: _volumes(s.name) for s in STORAGES}
    overrides["workspace_templates"] = cards(e2e_deployment, _card_volumes())
    e2e_deployment.ensure_deployed_with_overrides(overrides)

    for storage in STORAGES:
        assert e2e_deployment.cli.get_str_output(storage.file_system_output) != "", storage.name
    assert_claims_bound([c for s in STORAGES for c in (s.users_claim, s.namespace_claim)], [WORKSPACE_NAMESPACE])

    for name, user in WORKSPACES.items():
        create(name, user, impersonation_group)
    for name in WORKSPACES:
        await_running(e2e_deployment, name)


@pytest.mark.order(ORDER_SHARED_POSIX_COMBINED + 1)
@pytest.mark.parametrize("storage", STORAGES, ids=[s.name for s in STORAGES])
def test_user_gets_a_private_directory_on_every_user_volume(
    e2e_deployment: EndToEndDeployment, storage: PosixStorageType
) -> None:
    """The entrypoint links each user volume to the user's own 0700 directory, which the other user cannot read."""
    uid = uid_of(e2e_deployment, STORAGE_WORKSPACE_A)
    own = f"{_private_root(storage.name)}/{uid}"
    assert run(e2e_deployment, STORAGE_WORKSPACE_A, f"readlink {_private_link(storage.name)}") == own
    assert run(e2e_deployment, STORAGE_WORKSPACE_A, f"stat -c %u:%a {own}") == f"{uid}:700"
    run(e2e_deployment, STORAGE_WORKSPACE_A, f"echo secret-{storage.name} > {_private_link(storage.name)}/secret.txt")
    fails(e2e_deployment, STORAGE_WORKSPACE_B, f"cat {own}/secret.txt")


@pytest.mark.order(ORDER_SHARED_POSIX_COMBINED + 1)
@pytest.mark.parametrize("storage", STORAGES, ids=[s.name for s in STORAGES])
def test_team_volume_is_shared_on_every_file_system(
    e2e_deployment: EndToEndDeployment, storage: PosixStorageType
) -> None:
    """Alice writes to each namespace volume; Bob and the shared workspace read it, with the namespace group."""
    team, gid = _team(storage.name), namespace_gid()
    run(e2e_deployment, STORAGE_WORKSPACE_A, f"echo from-{storage.name} > {team}/e2e-combined.txt")
    for reader in (STORAGE_WORKSPACE_B, STORAGE_WORKSPACE_SHARED_A):
        assert run(e2e_deployment, reader, f"cat {team}/e2e-combined.txt") == f"from-{storage.name}"
    assert run(e2e_deployment, STORAGE_WORKSPACE_A, f"stat -c %g {team}/e2e-combined.txt") == gid


@pytest.mark.order(ORDER_SHARED_POSIX_COMBINED + 2)
def test_each_mount_is_its_own_file_system(e2e_deployment: EndToEndDeployment) -> None:
    """Each namespace volume holds only its own file: the mounts are three file systems, not one."""
    for storage in STORAGES:
        assert run(e2e_deployment, STORAGE_WORKSPACE_A, f"cat {_team(storage.name)}/e2e-combined.txt") == (
            f"from-{storage.name}"
        )
    devices = {run(e2e_deployment, STORAGE_WORKSPACE_A, f"stat -c %d {_team(s.name)}") for s in STORAGES}
    assert len(devices) == len(STORAGES), f"the namespace volumes share devices: {devices}"


@pytest.mark.order(ORDER_SHARED_POSIX_COMBINED + 3)
@skip_if_testvars_not_set(["JD_E2E_RBAC_TEAM"])
def test_files_survive_workspace_delete_and_recreate(
    e2e_deployment: EndToEndDeployment, impersonation_group: str
) -> None:
    """A recreated workspace mounts all six volumes again and finds the user's files on each."""
    delete_workspaces({STORAGE_WORKSPACE_A: WORKSPACE_NAMESPACE})
    create(STORAGE_WORKSPACE_A, STORAGE_USER_A, impersonation_group)
    await_running(e2e_deployment, STORAGE_WORKSPACE_A)
    for storage in STORAGES:
        secret = run(e2e_deployment, STORAGE_WORKSPACE_A, f"cat {_private_link(storage.name)}/secret.txt")
        assert secret == f"secret-{storage.name}"
        team = run(e2e_deployment, STORAGE_WORKSPACE_A, f"cat {_team(storage.name)}/e2e-combined.txt")
        assert team == f"from-{storage.name}"


@pytest.mark.order(ORDER_SHARED_POSIX_COMBINED + 4)
def test_disable_all_posix_storage(e2e_deployment: EndToEndDeployment, combined_storage_guard: dict[str, Any]) -> None:
    """With the workspaces gone, removing the volumes is refused until the termination protection is lifted."""
    delete_workspaces(dict.fromkeys(WORKSPACES, WORKSPACE_NAMESPACE))
    overrides: dict[str, Any] = {s.variable: [] for s in STORAGES}
    overrides["workspace_templates"] = cards(e2e_deployment, {})
    message = e2e_deployment.config_refused_with_overrides(overrides)
    assert STORAGE_TERMINATION_PROTECTION in message, message

    delete_storage(e2e_deployment, combined_storage_guard)

    for storage in STORAGES:
        assert e2e_deployment.cli.get_str_output(storage.file_system_output) == "", storage.name
    assert_no_claims_left()
