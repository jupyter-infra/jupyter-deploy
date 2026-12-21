"""E2E tests for the POSIX shared storage of the EKS OIDC template: EFS, FSx and S3 Files in one window.

The first case declares two volumes of every type, a private and a shared card per type mounting
them, a namespace a per type offering its cards and a namespace b offering every type's (jd config
+ jd up). Each type then runs the
same series of ordered cases, all types at once: each of two users gets a private and a shared
workspace, plus Alice's other workspaces in both namespaces. The private cards mount the user's
own directory (mounted at ~/private) and the namespace's (~/shared); the shared cards the
namespace's only. The EFS series also hosts a card mounting every type, for what only shows when
one pod mounts them all. The last case restores the deployment's values, deleting the file systems;
the guard restores them if a case leaves the window open.

Set JD_E2E_STORAGE_TYPES (e.g. "fsx") to run a subset of the series, without the all-types card.
"""

import contextlib
import json
import os
import re
from collections.abc import Generator
from typing import Any

import boto3
import pytest
from pytest_jupyter_deploy.deployment import EndToEndDeployment
from pytest_jupyter_deploy.jupyterlab.terminal import (
    close_jupyterlab_terminal,
    open_jupyterlab_terminal,
    type_in_jupyterlab_terminal,
)
from pytest_jupyter_deploy.kubernetes.kubectl import run_kubectl
from pytest_jupyter_deploy.oauth2_proxy.dex import DexGitHubOAuth2ProxyApplication
from pytest_jupyter_deploy.plugin import skip_if_testvars_not_set
from pytest_jupyter_deploy.polling import poll
from pytest_jupyter_deploy.workspaces.kubectl import (
    kubectl_get_posix_identity_uid,
    kubectl_get_workspace_access_url,
)

from .constants import (
    ORDER_SHARED_STORAGE,
    SHARED_STORAGE_NAMESPACE_MOUNT,
    SHARED_STORAGE_PRIVATE_MOUNT,
    SHARED_STORAGE_USERS_INIT_ROOT,
    STORAGE_NAMESPACE_VOLUME,
    STORAGE_TERMINATION_PROTECTION,
    STORAGE_USER_A,
    STORAGE_USER_B,
    STORAGE_VOLUMES,
    STORAGE_WORKSPACE_A,
    STORAGE_WORKSPACE_A_NS_B,
    STORAGE_WORKSPACE_ALL_A,
    STORAGE_WORKSPACE_ALL_B,
    STORAGE_WORKSPACE_B,
    STORAGE_WORKSPACE_SHARED_A,
    STORAGE_WORKSPACE_SHARED_A_2,
    STORAGE_WORKSPACE_SHARED_A_NS_B,
    STORAGE_WORKSPACE_UI_PRIVATE,
)
from .shared_posix_storage import (
    ALICE_OTHER_WORKSPACES,
    ALL_STORAGE_SERIES,
    ALL_STORAGE_WORKSPACES,
    BUCKET_SYNC_TIMEOUT_S,
    CLAIMS_GONE_TIMEOUT_S,
    PRIVATE_FILE,
    PRIVATE_WORKSPACES,
    SHARED_WORKSPACES,
    STORAGE_TYPES,
    STORAGE_WORKSPACES,
    TERMINAL_WRITE_TIMEOUT_S,
    PosixStorageType,
    assert_claims_bound,
    await_running,
    claim_names,
    create,
    delete_storage,
    delete_workspaces,
    each_series,
    fails,
    file_server_ips,
    head,
    namespace_gid,
    run,
    runs_all_storage_cases,
    selected_storage_types,
    shared_listing,
    storage_claims_left,
    uid_of,
    window_overrides,
    window_variables,
    window_workspaces,
    with_window_cards,
    workspace_volumes,
)

ALL_STORAGE_USERS = {STORAGE_WORKSPACE_ALL_A: STORAGE_USER_A, STORAGE_WORKSPACE_ALL_B: STORAGE_USER_B}


def shared_file(author: str, card: str) -> str:
    """The file an author writes to ~/shared from their private or shared workspace."""
    return f"e2e-{author}-{card}.txt"


def _team(name: str) -> str:
    """Where the all-types card mounts the type's namespace volume."""
    return f"/home/jovyan/{name}"


def _private(name: str) -> str:
    """Where the all-types card mounts the user's directory on the type's user volume."""
    return f"/home/jovyan/{name}-private"


def _write_from_jupyterlab(
    e2e_deployment: EndToEndDeployment,
    app: DexGitHubOAuth2ProxyApplication,
    storage: PosixStorageType,
    name: str,
    path: str,
    text: str,
) -> None:
    """Open the workspace in the browser and write text to path from a JupyterLab terminal, with the app's umask."""
    app.verify_workspace_accessible(kubectl_get_workspace_access_url(*storage.ref(name)))
    terminal = open_jupyterlab_terminal(app.page)
    try:
        type_in_jupyterlab_terminal(app.page, terminal, f"echo {text} > {path}")
        poll(
            lambda: head(e2e_deployment, storage, name, path) == text,
            timeout_s=TERMINAL_WRITE_TIMEOUT_S,
            msg=f"{path} not written from the JupyterLab terminal of {name} ({storage.name})",
        )
    finally:
        close_jupyterlab_terminal(app.page, terminal)


@pytest.fixture(scope="module")
def storages() -> list[PosixStorageType]:
    """The types whose series run: every type unless JD_E2E_STORAGE_TYPES names a subset."""
    return selected_storage_types()


def _show(e2e_deployment: EndToEndDeployment, claim: str) -> dict[str, Any]:
    """`jd volume show --json` for one volume."""
    shown: dict[str, Any] = json.loads(
        e2e_deployment.cli.run_command(["jupyter-deploy", "volume", "show", "--name", claim, "--json"]).stdout
    )
    return shown


@pytest.fixture(scope="module")
def all_storage(storages: list[PosixStorageType]) -> None:
    """Skip the case unless the window declares the card mounting every type."""
    if not runs_all_storage_cases(storages):
        pytest.skip("the all-types card needs every series to run")


@pytest.fixture(scope="module")
def shared_storage_window(
    e2e_deployment: EndToEndDeployment, storages: list[PosixStorageType]
) -> Generator[dict[str, Any], None, None]:
    """The deployment's own window variables, which the last case restores; restored here if a case left them.

    The window ends by deleting the file systems, so it only runs on a deployment without volumes
    of the selected types: declaring them again would not bring the files back.
    """
    e2e_deployment.ensure_deployed()
    for storage in storages:
        if e2e_deployment.get_list_of_maps_variable_value(storage.variable):
            pytest.skip(f"{storage.variable} is already set: this window would delete its files")
    overrides = e2e_deployment.snapshot_overrides(window_variables(storages))
    yield overrides
    # The last case restores the variables in one apply: volumes left means it did not run.
    if any(e2e_deployment.get_list_of_maps_variable_value(s.variable) for s in storages):
        # The removal guard refuses while a workspace mounts a volume.
        with contextlib.suppress(Exception):
            delete_workspaces(window_workspaces(storages))
        delete_storage(e2e_deployment, overrides)


@pytest.mark.mutating
@pytest.mark.shared_storage
@pytest.mark.usefixtures("kubernetes_cluster_login", "shared_storage_window")
class TestSharedStorage:
    """Every case carries its own order mark, as a class mark would let the browser-parametrized
    cases move ahead of the window's first case."""

    @pytest.mark.order(ORDER_SHARED_STORAGE)
    @skip_if_testvars_not_set(["JD_E2E_ORG", "JD_E2E_RBAC_TEAM"])
    def test_enable_shared_storage(self, e2e_deployment: EndToEndDeployment, storages: list[PosixStorageType]) -> None:
        """Declaring the volumes creates each file system and binds a claim per volume in each of its namespaces."""
        e2e_deployment.ensure_deployed_with_overrides(window_overrides(e2e_deployment, storages))

        for storage in storages:
            assert e2e_deployment.cli.get_str_output(storage.file_system_output) != "", storage.name
            assert_claims_bound(
                [storage.users_claim, storage.namespace_claim], [storage.namespace_a, storage.namespace_b]
            )
        if runs_all_storage_cases(storages):
            claims = [c for s in STORAGE_TYPES for c in (s.users_claim, s.namespace_claim)]
            assert_claims_bound(claims, [ALL_STORAGE_SERIES.namespace_a])

    @pytest.mark.order(ORDER_SHARED_STORAGE + 1)
    @skip_if_testvars_not_set(["JD_E2E_RBAC_TEAM"])
    def test_private_and_shared_cards_mount_their_directories(
        self, e2e_deployment: EndToEndDeployment, storages: list[PosixStorageType], impersonation_group: str
    ) -> None:
        """Private cards mount both directories, the shared cards only the namespace's.

        Starts every workspace of every series (the cases at the end of the window use Alice's other
        ones), then waits for each series' at once.
        """
        users = {"alice": STORAGE_USER_A, "bob": STORAGE_USER_B}
        all_storage = runs_all_storage_cases(storages)
        for storage in storages:
            for who, user in users.items():
                create(storage, PRIVATE_WORKSPACES[who], user, impersonation_group)
                create(storage, SHARED_WORKSPACES[who], user, impersonation_group)
            for name in ALICE_OTHER_WORKSPACES:
                create(storage, name, STORAGE_USER_A, impersonation_group)
            if all_storage and storage is ALL_STORAGE_SERIES:
                for name, user in ALL_STORAGE_USERS.items():
                    create(storage, name, user, impersonation_group)

        def series(storage: PosixStorageType) -> None:
            names = [*STORAGE_WORKSPACES, *ALICE_OTHER_WORKSPACES]
            if all_storage and storage is ALL_STORAGE_SERIES:
                names += ALL_STORAGE_WORKSPACES
            for name in names:
                await_running(e2e_deployment, storage, name)

            for name in [*PRIVATE_WORKSPACES.values(), STORAGE_WORKSPACE_A_NS_B]:
                assert claim_names(storage, name) == [storage.users_claim, storage.namespace_claim]
                uid = uid_of(e2e_deployment, storage, name)
                # The operator resolved the card's subPath to the owner's own directory.
                volumes = {v["persistentVolumeClaimName"]: v for v in workspace_volumes(storage, name)}
                assert volumes[storage.users_claim].get("subPath") == uid, volumes
                assert "subPath" not in volumes[storage.namespace_claim], volumes
                # The mount point is a real directory owned by the user, with mode 700 so
                # nobody else can enter it.
                stat = run(e2e_deployment, storage, name, f"stat -c %F:%u:%a {SHARED_STORAGE_PRIVATE_MOUNT}")
                assert stat == f"directory:{uid}:700"
            for name in [*SHARED_WORKSPACES.values(), STORAGE_WORKSPACE_SHARED_A_2, STORAGE_WORKSPACE_SHARED_A_NS_B]:
                assert claim_names(storage, name) == [storage.namespace_claim]

        each_series(storages, series)

    @pytest.mark.order(ORDER_SHARED_STORAGE + 2)
    def test_users_run_as_their_own_uid_and_as_the_namespace_on_the_shared_card(
        self, e2e_deployment: EndToEndDeployment, storages: list[PosixStorageType]
    ) -> None:
        """Alice and Bob each run as their own uid in their private workspace, both as the namespace in a shared one.

        A user's uid is the same whatever the namespace or file system: one PosixIdentity per user.
        """

        def series(storage: PosixStorageType) -> tuple[str, str]:
            gid = namespace_gid(storage.namespace_a)
            uid_a, uid_b = (uid_of(e2e_deployment, storage, PRIVATE_WORKSPACES[who]) for who in ("alice", "bob"))
            assert uid_a != uid_b
            assert gid not in (uid_a, uid_b)
            for name in SHARED_WORKSPACES.values():
                assert uid_of(e2e_deployment, storage, name) == gid, f"{name} does not run as the namespace"
            return uid_a, uid_b

        uids = each_series(storages, series)
        assert len(set(uids.values())) == 1, f"a user's uid differs between the series: {uids}"

    @pytest.mark.order(ORDER_SHARED_STORAGE + 3)
    def test_users_cannot_read_each_others_private_files(
        self, e2e_deployment: EndToEndDeployment, storages: list[PosixStorageType]
    ) -> None:
        """Each user's 0700 directory is theirs: neither can list the users directory or open the other's."""

        def series(storage: PosixStorageType) -> None:
            uids = {who: uid_of(e2e_deployment, storage, name) for who, name in PRIVATE_WORKSPACES.items()}
            for who, name in PRIVATE_WORKSPACES.items():
                run(e2e_deployment, storage, name, f"echo secret-{who} > ~/private/{PRIVATE_FILE}")
                assert run(e2e_deployment, storage, name, f"stat -c %u ~/private/{PRIVATE_FILE}") == uids[who]

            # Each mounts its own directory alone: the users directory, where the other's lives, is
            # mounted by the init container only, and ~/private holds the owner's file only.
            for who, other in (("alice", "bob"), ("bob", "alice")):
                name = PRIVATE_WORKSPACES[who]
                assert run(e2e_deployment, storage, name, f"head -1 ~/private/{PRIVATE_FILE}") == f"secret-{who}"
                fails(e2e_deployment, storage, name, f"test -e {SHARED_STORAGE_USERS_INIT_ROOT}")
                fails(e2e_deployment, storage, name, f"grep -q {uids[other]} /proc/self/mountinfo")

        each_series(storages, series)

    @pytest.mark.order(ORDER_SHARED_STORAGE + 3)
    def test_shared_card_reaches_no_private_storage(
        self, e2e_deployment: EndToEndDeployment, storages: list[PosixStorageType]
    ) -> None:
        """A shared workspace mounts no users directory, so no private file is reachable from it."""

        def series(storage: PosixStorageType) -> None:
            for name in SHARED_WORKSPACES.values():
                fails(e2e_deployment, storage, name, f"test -e {SHARED_STORAGE_USERS_INIT_ROOT}")
                fails(e2e_deployment, storage, name, f"test -e {SHARED_STORAGE_PRIVATE_MOUNT}")

        each_series(storages, series)

    @pytest.mark.order(ORDER_SHARED_STORAGE + 3)
    def test_users_share_files_from_their_private_and_shared_workspaces(
        self, e2e_deployment: EndToEndDeployment, storages: list[PosixStorageType]
    ) -> None:
        """Alice and Bob write to ~/shared from both cards, and every workspace reads and appends to every file.

        A file from a private workspace carries its author's uid, one from a shared workspace the namespace's.
        """

        def series(storage: PosixStorageType) -> None:
            gid = namespace_gid(storage.namespace_a)
            writers = {
                (who, card): (name, owner)
                for who in ("alice", "bob")
                for card, name, owner in (
                    ("private", PRIVATE_WORKSPACES[who], uid_of(e2e_deployment, storage, PRIVATE_WORKSPACES[who])),
                    ("shared", SHARED_WORKSPACES[who], gid),
                )
            }
            for (who, card), (name, owner) in writers.items():
                path = f"~/shared/{shared_file(who, card)}"
                run(e2e_deployment, storage, name, f"echo {who}-{card} > {path}")
                assert run(e2e_deployment, storage, name, f"stat -c %u:%g:%a {path}") == f"{owner}:{gid}:664"

            for who, card in writers:
                path = f"~/shared/{shared_file(who, card)}"
                for reader, _owner in writers.values():
                    text = run(e2e_deployment, storage, reader, f"head -1 {path}")
                    assert text == f"{who}-{card}", f"{reader} cannot read {path}"
                for reader, _owner in writers.values():
                    run(e2e_deployment, storage, reader, f"echo {reader} >> {path}")

        each_series(storages, series)

    @pytest.mark.order(ORDER_SHARED_STORAGE + 3)
    @pytest.mark.usefixtures("all_storage")
    def test_user_gets_a_private_directory_on_every_user_volume(self, e2e_deployment: EndToEndDeployment) -> None:
        """On the all-types card, the init container creates the user's own 0700 directory on each user volume.

        The workspace mounts that directory alone; the other user mounts their own, where the file is not.
        """
        storage = ALL_STORAGE_SERIES

        def each_type(volumes: PosixStorageType) -> None:
            uid = uid_of(e2e_deployment, storage, STORAGE_WORKSPACE_ALL_A)
            own = _private(volumes.name)
            assert (
                run(e2e_deployment, storage, STORAGE_WORKSPACE_ALL_A, f"stat -c %F:%u:%a {own}")
                == f"directory:{uid}:700"
            )
            run(e2e_deployment, storage, STORAGE_WORKSPACE_ALL_A, f"echo secret-{volumes.name} > {own}/secret.txt")
            fails(e2e_deployment, storage, STORAGE_WORKSPACE_ALL_B, f"test -e {own}/secret.txt")

        each_series(STORAGE_TYPES, each_type)

    @pytest.mark.order(ORDER_SHARED_STORAGE + 3)
    @pytest.mark.usefixtures("all_storage")
    def test_team_volume_is_shared_on_every_file_system(self, e2e_deployment: EndToEndDeployment) -> None:
        """On the all-types card, Alice writes to each namespace volume; Bob reads it, with the namespace group."""
        storage = ALL_STORAGE_SERIES
        gid = namespace_gid(storage.namespace_a)

        def each_type(volumes: PosixStorageType) -> None:
            team = _team(volumes.name)
            run(e2e_deployment, storage, STORAGE_WORKSPACE_ALL_A, f"echo from-{volumes.name} > {team}/e2e-combined.txt")
            text = run(e2e_deployment, storage, STORAGE_WORKSPACE_ALL_B, f"cat {team}/e2e-combined.txt")
            assert text == f"from-{volumes.name}"
            assert run(e2e_deployment, storage, STORAGE_WORKSPACE_ALL_A, f"stat -c %g {team}/e2e-combined.txt") == gid

        each_series(STORAGE_TYPES, each_type)

    @pytest.mark.order(ORDER_SHARED_STORAGE + 4)
    def test_team_files_reach_the_bucket(
        self, e2e_deployment: EndToEndDeployment, storages: list[PosixStorageType]
    ) -> None:
        """On a file system backed by a bucket, a file of the namespace volume becomes one of its objects."""
        backed = [s for s in storages if s.bucket_output]
        if not backed:
            pytest.skip("no selected file system has a bucket")
        s3 = boto3.client("s3", region_name=e2e_deployment.cli.get_str_output("region"))

        def series(storage: PosixStorageType) -> None:
            bucket = e2e_deployment.cli.get_str_output(storage.bucket_output)
            # The access point roots each namespace's directory at /ns.<volume>.<namespace>.
            key = f"ns.{STORAGE_NAMESPACE_VOLUME}.{storage.namespace_a}/{shared_file('alice', 'private')}"
            poll(
                lambda: bool(s3.list_objects_v2(Bucket=bucket, Prefix=key).get("Contents")),
                timeout_s=BUCKET_SYNC_TIMEOUT_S,
                msg=f"{key} never reached s3://{bucket}",
            )

        each_series(backed, series)

    @pytest.mark.order(ORDER_SHARED_STORAGE + 4)
    def test_hard_links_follow_the_file_system(
        self, e2e_deployment: EndToEndDeployment, storages: list[PosixStorageType]
    ) -> None:
        """EFS and FSx link files; S3 Files refuses."""

        def series(storage: PosixStorageType) -> None:
            run(e2e_deployment, storage, STORAGE_WORKSPACE_A, "echo x > ~/shared/e2e-link-src.txt")
            link = "ln ~/shared/e2e-link-src.txt ~/shared/e2e-link-dst.txt"
            if storage.hard_links:
                run(e2e_deployment, storage, STORAGE_WORKSPACE_A, link)
                assert run(e2e_deployment, storage, STORAGE_WORKSPACE_B, "stat -c %h ~/shared/e2e-link-dst.txt") == "2"
            else:
                fails(e2e_deployment, storage, STORAGE_WORKSPACE_A, link)

        each_series(storages, series)

    @pytest.mark.order(ORDER_SHARED_STORAGE + 4)
    def test_workspaces_never_act_as_root_on_the_storage(
        self, e2e_deployment: EndToEndDeployment, storages: list[PosixStorageType]
    ) -> None:
        """The namespace's directory belongs to no member: no workspace can chown or chmod it."""

        def series(storage: PosixStorageType) -> None:
            fails(e2e_deployment, storage, STORAGE_WORKSPACE_A, f"chmod 0777 {SHARED_STORAGE_NAMESPACE_MOUNT}")
            fails(e2e_deployment, storage, STORAGE_WORKSPACE_SHARED_A, f"chmod 0777 {SHARED_STORAGE_NAMESPACE_MOUNT}")
            fails(e2e_deployment, storage, STORAGE_WORKSPACE_A, f"chown $(id -u) {SHARED_STORAGE_NAMESPACE_MOUNT}")
            owner = run(e2e_deployment, storage, STORAGE_WORKSPACE_A, f"stat -c %u {SHARED_STORAGE_NAMESPACE_MOUNT}")
            assert owner == storage.namespace_root_owner

        each_series(storages, series)

    @pytest.mark.order(ORDER_SHARED_STORAGE + 4)
    def test_workspaces_cannot_reach_the_file_servers(
        self, e2e_deployment: EndToEndDeployment, storages: list[PosixStorageType]
    ) -> None:
        """No workspace process can talk to a file server itself, which would let it assert any uid.

        The node mounts the volumes; a workspace connection to a file server port is dropped, while the
        workspace still reaches the cluster API. Nor can it bind a port below 1024, which Lustre requires.
        """
        region = e2e_deployment.cli.get_str_output("region")

        def series(storage: PosixStorageType) -> None:
            ips = file_server_ips(region, e2e_deployment.cli.get_str_output(storage.file_system_output))
            assert ips, f"no network interface found for the {storage.name} file system"
            for name in (STORAGE_WORKSPACE_A, STORAGE_WORKSPACE_SHARED_A):
                run(e2e_deployment, storage, name, 'timeout 10 bash -c "exec 3<>/dev/tcp/kubernetes.default.svc/443"')
                for ip in ips:
                    # Dropped by workspace-egress: the attempt times out (exit 124). A refused
                    # connection would exit 1 and mean the port is reachable.
                    connect = f'timeout 10 bash -c "exec 3<>/dev/tcp/{ip}/{storage.server_port}"; echo $?'
                    assert run(e2e_deployment, storage, name, connect) == "124", (storage.name, ip)
                assert run(e2e_deployment, storage, name, "cat /proc/sys/net/ipv4/ip_unprivileged_port_start") == "1024"
                # Refused by the sysctl, not failing for another reason.
                bind = 'python3 -c "import socket; socket.socket().bind((str(), 1023))" 2>&1 | grep -o PermissionError'
                assert run(e2e_deployment, storage, name, bind) == "PermissionError", storage.name

        each_series(storages, series)

    @pytest.mark.order(ORDER_SHARED_STORAGE + 4)
    @pytest.mark.usefixtures("all_storage")
    def test_each_mount_is_its_own_file_system(self, e2e_deployment: EndToEndDeployment) -> None:
        """On the all-types card, each namespace volume holds only its own file: three file systems, not one."""
        storage = ALL_STORAGE_SERIES
        for volumes in STORAGE_TYPES:
            text = run(e2e_deployment, storage, STORAGE_WORKSPACE_ALL_A, f"cat {_team(volumes.name)}/e2e-combined.txt")
            assert text == f"from-{volumes.name}"
        devices = {
            run(e2e_deployment, storage, STORAGE_WORKSPACE_ALL_A, f"stat -c %d {_team(s.name)}") for s in STORAGE_TYPES
        }
        assert len(devices) == len(STORAGE_TYPES), f"the namespace volumes share devices: {devices}"

    @pytest.mark.order(ORDER_SHARED_STORAGE + 5)
    @skip_if_testvars_not_set(["JD_E2E_RBAC_TEAM"])
    def test_shared_workspace_cannot_add_the_users_directory(
        self, storages: list[PosixStorageType], impersonation_group: str
    ) -> None:
        """The cards lock their volumes: a shared workspace cannot mount the users directory too."""

        def series(storage: PosixStorageType) -> None:
            volume = (
                '{"name":"users","persistentVolumeClaimName":"' + storage.users_claim + '",'
                '"mountPath":"/home/jovyan/users"}'
            )
            result = run_kubectl(
                "patch",
                "workspace",
                STORAGE_WORKSPACE_SHARED_A,
                "-n",
                storage.namespace_a,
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

        each_series(storages, series)

    @pytest.mark.order(ORDER_SHARED_STORAGE + 5)
    @skip_if_testvars_not_set(["JD_E2E_RBAC_TEAM"])
    def test_workspace_cannot_move_from_the_shared_card_to_a_private_one(
        self, storages: list[PosixStorageType], impersonation_group: str
    ) -> None:
        """A shared workspace's home holds the team's files: it never becomes its creator's private workspace."""

        def series(storage: PosixStorageType) -> None:
            result = run_kubectl(
                "patch",
                "workspace",
                STORAGE_WORKSPACE_SHARED_A,
                "-n",
                storage.namespace_a,
                "--type",
                "merge",
                "-p",
                '{"spec":{"templateRef":{"name":"' + storage.private_card + '"},"accessType":"OwnerOnly",'
                '"ownershipType":"OwnerOnly","podSecurityContext":null,"containerSecurityContext":null,"volumes":null}}',
                as_user=STORAGE_USER_A,
                as_groups=[impersonation_group],
            )
            assert result.returncode != 0, f"moving the workspace to the private card was admitted: {result.stdout}"
            assert "keeps the card it was created from" in result.stderr, result.stderr

        each_series(storages, series)

    @pytest.mark.order(ORDER_SHARED_STORAGE + 6)
    @skip_if_testvars_not_set(["JD_E2E_RBAC_TEAM"])
    def test_files_survive_workspace_delete_and_recreate(
        self, e2e_deployment: EndToEndDeployment, storages: list[PosixStorageType], impersonation_group: str
    ) -> None:
        """Deleting and recreating a workspace keeps the user's private and shared files."""

        def series(storage: PosixStorageType) -> None:
            delete_workspaces([storage.ref(STORAGE_WORKSPACE_A)])
            create(storage, STORAGE_WORKSPACE_A, STORAGE_USER_A, impersonation_group)
            await_running(e2e_deployment, storage, STORAGE_WORKSPACE_A)

            assert run(e2e_deployment, storage, STORAGE_WORKSPACE_A, f"cat ~/private/{PRIVATE_FILE}") == "secret-alice"
            path = f"~/shared/{shared_file('alice', 'private')}"
            assert run(e2e_deployment, storage, STORAGE_WORKSPACE_A, f"head -1 {path}") == "alice-private"

        each_series(storages, series)

    @pytest.mark.order(ORDER_SHARED_STORAGE + 6)
    @skip_if_testvars_not_set(["JD_E2E_RBAC_TEAM"])
    @pytest.mark.usefixtures("all_storage")
    def test_all_types_workspace_finds_its_files_after_recreate(
        self, e2e_deployment: EndToEndDeployment, impersonation_group: str
    ) -> None:
        """A recreated workspace on the all-types card mounts every volume again and finds the user's files on each."""
        storage = ALL_STORAGE_SERIES
        delete_workspaces([storage.ref(STORAGE_WORKSPACE_ALL_A)])
        create(storage, STORAGE_WORKSPACE_ALL_A, STORAGE_USER_A, impersonation_group)
        await_running(e2e_deployment, storage, STORAGE_WORKSPACE_ALL_A)
        for volumes in STORAGE_TYPES:
            secret = run(e2e_deployment, storage, STORAGE_WORKSPACE_ALL_A, f"cat {_private(volumes.name)}/secret.txt")
            assert secret == f"secret-{volumes.name}"
            team = run(e2e_deployment, storage, STORAGE_WORKSPACE_ALL_A, f"cat {_team(volumes.name)}/e2e-combined.txt")
            assert team == f"from-{volumes.name}"

    @pytest.mark.order(ORDER_SHARED_STORAGE + 6)
    def test_user_keeps_their_uid_and_private_directory_in_another_namespace(
        self, e2e_deployment: EndToEndDeployment, storages: list[PosixStorageType]
    ) -> None:
        """Alice's private workspace in namespace b runs as her uid, and reads and edits the same ~/private."""

        def series(storage: PosixStorageType) -> None:
            uid = uid_of(e2e_deployment, storage, STORAGE_WORKSPACE_A)
            assert uid_of(e2e_deployment, storage, STORAGE_WORKSPACE_A_NS_B) == uid
            volumes = {v["persistentVolumeClaimName"]: v for v in workspace_volumes(storage, STORAGE_WORKSPACE_A_NS_B)}
            assert volumes[storage.users_claim].get("subPath") == uid, volumes

            path = f"~/private/{PRIVATE_FILE}"
            assert run(e2e_deployment, storage, STORAGE_WORKSPACE_A_NS_B, f"head -1 {path}") == "secret-alice"
            run(e2e_deployment, storage, STORAGE_WORKSPACE_A_NS_B, f"echo edited-in-{storage.namespace_b} >> {path}")
            assert (
                run(e2e_deployment, storage, STORAGE_WORKSPACE_A, f"tail -1 {path}")
                == f"edited-in-{storage.namespace_b}"
            )

        each_series(storages, series)

    @pytest.mark.order(ORDER_SHARED_STORAGE + 6)
    def test_second_shared_workspace_mounts_the_same_team_directory(
        self, e2e_deployment: EndToEndDeployment, storages: list[PosixStorageType]
    ) -> None:
        """Alice's second shared workspace runs as the namespace, and reads and edits the same ~/shared."""

        def series(storage: PosixStorageType) -> None:
            assert uid_of(e2e_deployment, storage, STORAGE_WORKSPACE_SHARED_A_2) == namespace_gid(storage.namespace_a)
            listing = shared_listing(e2e_deployment, storage, STORAGE_WORKSPACE_SHARED_A)
            assert shared_listing(e2e_deployment, storage, STORAGE_WORKSPACE_SHARED_A_2) == listing

            path = f"~/shared/{shared_file('alice', 'shared')}"
            assert run(e2e_deployment, storage, STORAGE_WORKSPACE_SHARED_A_2, f"head -1 {path}") == "alice-shared"
            run(e2e_deployment, storage, STORAGE_WORKSPACE_SHARED_A_2, f"echo {STORAGE_WORKSPACE_SHARED_A_2} >> {path}")
            assert (
                run(e2e_deployment, storage, STORAGE_WORKSPACE_SHARED_A, f"tail -1 {path}")
                == STORAGE_WORKSPACE_SHARED_A_2
            )

        each_series(storages, series)

    @pytest.mark.order(ORDER_SHARED_STORAGE + 6)
    def test_team_directory_is_specific_to_the_namespace(
        self, e2e_deployment: EndToEndDeployment, storages: list[PosixStorageType]
    ) -> None:
        """Namespace b has its own gid and ~/shared: none of a's files, and its files stay out of a's."""

        def series(storage: PosixStorageType) -> None:
            gid_b = namespace_gid(storage.namespace_b)
            assert gid_b != namespace_gid(storage.namespace_a)
            assert uid_of(e2e_deployment, storage, STORAGE_WORKSPACE_SHARED_A_NS_B) == gid_b
            for name in (STORAGE_WORKSPACE_SHARED_A_NS_B, STORAGE_WORKSPACE_A_NS_B):
                mode = run(e2e_deployment, storage, name, f"stat -c %u:%g:%a {SHARED_STORAGE_NAMESPACE_MOUNT}")
                assert mode == f"{storage.namespace_root_owner}:{gid_b}:2770", f"{name} mounts a ~/shared owned {mode}"

            a_files = shared_listing(e2e_deployment, storage, STORAGE_WORKSPACE_SHARED_A)
            assert a_files, "namespace a's ~/shared holds the files the earlier cases wrote"
            for name in (STORAGE_WORKSPACE_SHARED_A_NS_B, STORAGE_WORKSPACE_A_NS_B):
                seen = shared_listing(e2e_deployment, storage, name) & a_files
                assert not seen, f"{name} sees namespace a's shared files: {seen}"

            path = f"~/shared/{shared_file('alice', 'ns-b')}"
            run(e2e_deployment, storage, STORAGE_WORKSPACE_SHARED_A_NS_B, f"echo alice-ns-b > {path}")
            owner = run(e2e_deployment, storage, STORAGE_WORKSPACE_SHARED_A_NS_B, f"stat -c %u:%g {path}")
            assert owner == f"{gid_b}:{gid_b}"
            assert run(e2e_deployment, storage, STORAGE_WORKSPACE_A_NS_B, f"head -1 {path}") == "alice-ns-b"
            for name in (STORAGE_WORKSPACE_A, STORAGE_WORKSPACE_SHARED_A):
                fails(e2e_deployment, storage, name, f"test -e {path}")

        each_series(storages, series)

    @pytest.mark.order(ORDER_SHARED_STORAGE + 6)
    def test_workspaces_carry_only_their_namespace_group(
        self, e2e_deployment: EndToEndDeployment, storages: list[PosixStorageType]
    ) -> None:
        """A workspace's groups are its own and its namespace's: Alice's namespaces never add up."""

        def series(storage: PosixStorageType) -> None:
            gid, gid_b = namespace_gid(storage.namespace_a), namespace_gid(storage.namespace_b)
            for name, ns_gid in ((STORAGE_WORKSPACE_A, gid), (STORAGE_WORKSPACE_A_NS_B, gid_b)):
                groups = set(run(e2e_deployment, storage, name, "id -G").split())
                assert groups == {uid_of(e2e_deployment, storage, name), ns_gid}, f"{name} has the groups {groups}"
            for name, ns_gid in ((STORAGE_WORKSPACE_SHARED_A, gid), (STORAGE_WORKSPACE_SHARED_A_NS_B, gid_b)):
                groups_list = run(e2e_deployment, storage, name, "id -G").split()
                assert groups_list == [ns_gid], f"{name} has the groups {groups_list}"

        each_series(storages, series)

    @pytest.mark.order(ORDER_SHARED_STORAGE + 6)
    @skip_if_testvars_not_set(["JD_E2E_USER"])
    def test_file_written_in_jupyterlab_from_a_shared_workspace_is_the_teams(
        self,
        e2e_deployment: EndToEndDeployment,
        storages: list[PosixStorageType],
        dex_oauth_app: DexGitHubOAuth2ProxyApplication,
    ) -> None:
        """A file written from the JupyterLab terminal of a shared workspace is the namespace's, and group-writable."""
        path = "~/shared/e2e-ui-shared.txt"

        def series(storage: PosixStorageType) -> None:
            gid = namespace_gid(storage.namespace_a)
            _write_from_jupyterlab(
                e2e_deployment, dex_oauth_app, storage, STORAGE_WORKSPACE_SHARED_A, path, "ui-shared"
            )
            assert (
                run(e2e_deployment, storage, STORAGE_WORKSPACE_SHARED_A, f"stat -c %u:%g:%a {path}")
                == f"{gid}:{gid}:664"
            )
            run(e2e_deployment, storage, STORAGE_WORKSPACE_B, f"echo {STORAGE_WORKSPACE_B} >> {path}")
            assert run(e2e_deployment, storage, STORAGE_WORKSPACE_SHARED_A, f"tail -1 {path}") == STORAGE_WORKSPACE_B

        # One browser page: the series take turns.
        each_series(storages, series, parallel=False)

    @pytest.mark.order(ORDER_SHARED_STORAGE + 6)
    @skip_if_testvars_not_set(["JD_E2E_USER", "JD_E2E_RBAC_TEAM"])
    def test_file_written_in_jupyterlab_from_a_private_workspace_is_group_writable(
        self,
        e2e_deployment: EndToEndDeployment,
        storages: list[PosixStorageType],
        dex_oauth_app: DexGitHubOAuth2ProxyApplication,
        impersonation_group: str,
    ) -> None:
        """A file written to ~/shared from the JupyterLab terminal of a private workspace keeps the namespace group.

        The browser user owns the private workspace it opens, so it creates its own in each series.
        """
        path = "~/shared/e2e-ui-private.txt"
        for storage in storages:
            create(storage, STORAGE_WORKSPACE_UI_PRIVATE, f"github:{os.environ['JD_E2E_USER']}", impersonation_group)
        each_series(storages, lambda s: await_running(e2e_deployment, s, STORAGE_WORKSPACE_UI_PRIVATE))

        def series(storage: PosixStorageType) -> None:
            name = STORAGE_WORKSPACE_UI_PRIVATE
            uid, gid = uid_of(e2e_deployment, storage, name), namespace_gid(storage.namespace_a)
            _write_from_jupyterlab(e2e_deployment, dex_oauth_app, storage, name, path, "ui-private")
            assert run(e2e_deployment, storage, name, f"stat -c %u:%g:%a {path}") == f"{uid}:{gid}:664"
            run(e2e_deployment, storage, STORAGE_WORKSPACE_B, f"echo {STORAGE_WORKSPACE_B} >> {path}")
            assert run(e2e_deployment, storage, name, f"tail -1 {path}") == STORAGE_WORKSPACE_B

        each_series(storages, series, parallel=False)

    @pytest.mark.order(ORDER_SHARED_STORAGE + 7)
    @skip_if_testvars_not_set(["JD_E2E_RBAC_TEAM"])
    def test_user_keeps_their_uid_with_no_workspace_left(
        self, e2e_deployment: EndToEndDeployment, storages: list[PosixStorageType], impersonation_group: str
    ) -> None:
        """With every workspace of Alice deleted, her PosixIdentity stays: a new workspace gets her uid and files back.

        Runs after the cases using Alice's other workspaces: it leaves her with her private workspace
        in each namespace a only.
        """
        uid = int(uid_of(e2e_deployment, storages[0], STORAGE_WORKSPACE_A))
        alice = [STORAGE_WORKSPACE_A, STORAGE_WORKSPACE_SHARED_A, *ALICE_OTHER_WORKSPACES]
        names = [s.ref(name) for s in storages for name in alice]
        if runs_all_storage_cases(storages):
            names.append((STORAGE_WORKSPACE_ALL_A, ALL_STORAGE_SERIES.namespace_a))
        delete_workspaces(names)
        assert kubectl_get_posix_identity_uid(STORAGE_USER_A) == uid

        def series(storage: PosixStorageType) -> None:
            create(storage, STORAGE_WORKSPACE_A, STORAGE_USER_A, impersonation_group)
            await_running(e2e_deployment, storage, STORAGE_WORKSPACE_A)
            assert uid_of(e2e_deployment, storage, STORAGE_WORKSPACE_A) == str(uid)
            text = run(e2e_deployment, storage, STORAGE_WORKSPACE_A, f"head -1 ~/private/{PRIVATE_FILE}")
            assert text == "secret-alice"

        each_series(storages, series)

    @pytest.mark.order(ORDER_SHARED_STORAGE + 7)
    def test_jd_health_storage_finds_each_file_system(
        self, e2e_deployment: EndToEndDeployment, storages: list[PosixStorageType]
    ) -> None:
        """`jd health --storage` shows one healthy row for each file system."""
        rows = json.loads(e2e_deployment.cli.run_command(["jupyter-deploy", "health", "--storage", "--json"]).stdout)[
            "layers"
        ]
        for storage in storages:
            matching = [r for r in rows if r["name"] == storage.health_name]
            assert len(matching) == 1, rows
            assert matching[0]["status_category"] == "healthy", matching

    @pytest.mark.order(ORDER_SHARED_STORAGE + 7)
    def test_jd_volume_list_finds_each_volume(
        self, e2e_deployment: EndToEndDeployment, storages: list[PosixStorageType]
    ) -> None:
        """`jd volume list` lists each declared volume by its claim, with its type."""
        listed = json.loads(e2e_deployment.cli.run_command(["jupyter-deploy", "volume", "list", "--json"]).stdout)
        classes = {v["name"]: v["volume_class"] for v in listed}
        for storage in storages:
            for volume in STORAGE_VOLUMES:
                claim = f"{storage.name}-{volume['name']}"
                assert classes.get(claim) == storage.name, listed

    @pytest.mark.order(ORDER_SHARED_STORAGE + 7)
    def test_jd_volume_show_describes_each_volume(
        self, e2e_deployment: EndToEndDeployment, storages: list[PosixStorageType]
    ) -> None:
        """`jd volume show` gives each volume's file system and default mount point."""

        def series(storage: PosixStorageType) -> None:
            file_system_id = e2e_deployment.cli.get_str_output(storage.file_system_output)
            for volume in STORAGE_VOLUMES:
                shown = _show(e2e_deployment, f"{storage.name}-{volume['name']}")
                assert shown["volume_id"] == file_system_id, shown
                assert shown["volume_class"] == storage.name, shown
                assert shown["mount_point"] == f"~/{volume['default_mount_point']}", shown

        each_series(storages, series)

    @pytest.mark.order(ORDER_SHARED_STORAGE + 7)
    def test_jd_volume_status_reports_each_volume_available(
        self, e2e_deployment: EndToEndDeployment, storages: list[PosixStorageType]
    ) -> None:
        """`jd volume status` reports each volume's file system as available."""

        def series(storage: PosixStorageType) -> None:
            for volume in STORAGE_VOLUMES:
                claim = f"{storage.name}-{volume['name']}"
                status = e2e_deployment.cli.run_command(["jupyter-deploy", "volume", "status", "--name", claim])
                assert status.stdout.strip() == "Volume status: available", f"{claim}: {status.stdout}"

        each_series(storages, series)

    @pytest.mark.order(ORDER_SHARED_STORAGE + 7)
    def test_jd_volume_backup_shows_in_jd_volume_show(
        self, e2e_deployment: EndToEndDeployment, storages: list[PosixStorageType]
    ) -> None:
        """`jd volume backup` backs a volume up while workspaces use it; `jd volume show` then displays it."""

        def series(storage: PosixStorageType) -> None:
            claim = f"{storage.name}-{STORAGE_VOLUMES[0]['name']}"
            out = e2e_deployment.cli.run_command(["jupyter-deploy", "volume", "backup", "--name", claim]).stdout
            backed_up = re.search(r"to '([^']+)'", out)
            assert backed_up, out
            shown = _show(e2e_deployment, claim)
            assert shown["backup_id"] == backed_up.group(1), shown
            assert shown["backup_state"] == "completed", shown

        each_series([s for s in storages if s.backup], series)

    @pytest.mark.order(ORDER_SHARED_STORAGE + 8)
    def test_disable_is_refused_while_workspaces_mount_the_storage(
        self, e2e_deployment: EndToEndDeployment, storages: list[PosixStorageType]
    ) -> None:
        """Unmounting the volumes from the cards drops the namespaces' claims: refused while a workspace mounts them."""
        cards = with_window_cards(e2e_deployment, storages, private_mounts=False, shared_mounts=False)
        message = e2e_deployment.config_refused_with_override("workspace_templates", cards)
        assert "still mount them" in message, message
        assert "e2e-storage-" in message, message

    @pytest.mark.order(ORDER_SHARED_STORAGE + 8)
    def test_volume_sharing_mode_change_is_refused(
        self, e2e_deployment: EndToEndDeployment, storages: list[PosixStorageType]
    ) -> None:
        """A volume keeps its sharing mode: its claims pin a directory, so swapping the modes is refused.

        The shared cards stop mounting the volume that turns per-user, so only the sharing guard can refuse.
        """
        swapped = [{**v, "sharing": "namespace" if v.get("sharing") == "user" else "user"} for v in STORAGE_VOLUMES]
        overrides: dict[str, Any] = {s.variable: swapped for s in storages}
        overrides["workspace_templates"] = with_window_cards(e2e_deployment, storages, shared_mounts=False)
        message = e2e_deployment.config_refused_with_overrides(overrides)
        assert "keep their sharing mode" in message, message

    @pytest.mark.order(ORDER_SHARED_STORAGE + 9)
    def test_disable_shared_storage(
        self,
        e2e_deployment: EndToEndDeployment,
        storages: list[PosixStorageType],
        shared_storage_window: dict[str, Any],
    ) -> None:
        """With the workspaces gone, removing the last volumes is refused until the termination protection is lifted.

        Then restoring the deployment's values deletes the file systems, the window's namespaces and
        their claims, and restoring the protection finds no file system left to refuse on.
        """
        delete_workspaces(window_workspaces(storages))
        overrides: dict[str, Any] = {s.variable: [] for s in storages}
        overrides["workspace_templates"] = with_window_cards(
            e2e_deployment, storages, private_mounts=False, shared_mounts=False
        )
        message = e2e_deployment.config_refused_with_overrides(overrides)
        assert STORAGE_TERMINATION_PROTECTION in message, message

        delete_storage(e2e_deployment, shared_storage_window)

        for storage in storages:
            assert e2e_deployment.cli.get_str_output(storage.file_system_output) == "", storage.name
        poll(
            lambda: not storage_claims_left(storages),
            timeout_s=CLAIMS_GONE_TIMEOUT_S,
            msg="shared storage claims left behind",
        )
