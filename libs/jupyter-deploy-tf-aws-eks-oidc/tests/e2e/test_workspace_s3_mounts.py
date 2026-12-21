"""E2E tests for the S3 mounts of the EKS OIDC template: buckets workspaces read, never write.

One window. The first case declares two workspace_volumes_s3_owned volumes on the deployment's
default bucket, each under its own key prefix, a private card mounting both and a shared card
mounting the first, offered by namespace a (jd config + jd up). It seeds objects under each prefix
and outside both, out of band. Two users' private workspaces and a shared one then read them. A
second apply moves the second volume from the private card to the shared one; the last case
restores the deployment's values, deleting the bucket. The window fixture restores them if a case
leaves the window open. The external buckets (workspace_volumes_s3_external) have no case yet:
they need a bucket the deployment does not own.
"""

import contextlib
import json
from collections.abc import Generator
from typing import Any

import boto3
import pytest
from botocore.exceptions import ClientError
from pytest_jupyter_deploy.cli import JDCliError
from pytest_jupyter_deploy.deployment import EndToEndDeployment
from pytest_jupyter_deploy.kubernetes.kubectl import run_kubectl
from pytest_jupyter_deploy.plugin import skip_if_testvars_not_set
from pytest_jupyter_deploy.polling import poll

from .constants import (
    JD_UID,
    ORDER_S3_MOUNTS,
    S3_MOUNT,
    S3_MOUNT_FEATURES,
    S3_OWNED_VOLUMES,
    STORAGE_TERMINATION_PROTECTION,
    STORAGE_USER_A,
    STORAGE_USER_B,
    STORAGE_WORKSPACE_A,
    STORAGE_WORKSPACE_B,
    STORAGE_WORKSPACE_SHARED_A,
)
from .shared_posix_storage import (
    StorageSeries,
    assert_claims_bound,
    await_running,
    create,
    delete_workspaces,
    fails,
    head,
    namespace_gid,
    pools_offering_window_cards,
    run,
    window_namespaces,
)

S3OWN = StorageSeries(name="s3own")
VARIABLE = "workspace_volumes_s3_owned"
BUCKETS_OUTPUT = "workspace_s3_owned_bucket_names"
CLAIMS = ["s3own-models", "s3own-features"]
WORKSPACES = {
    STORAGE_WORKSPACE_A: STORAGE_USER_A,
    STORAGE_WORKSPACE_B: STORAGE_USER_B,
    STORAGE_WORKSPACE_SHARED_A: STORAGE_USER_A,
}
PRIVATE_WORKSPACES = [STORAGE_WORKSPACE_A, STORAGE_WORKSPACE_B]
WINDOW_VARIABLES = [VARIABLE, "workspace_templates", "workspace_nodepools", "workspace_namespaces"]
# Seeded out of band: under each mounted prefix, and outside both.
SEEDED = {
    "models/hello.txt": "hello",
    "models/sub/deep.txt": "deep",
    "features/f.txt": "feature",
    "outside/secret.txt": "secret",
}
# Mountpoint lists the bucket afresh: an object written out of band shows up within seconds.
OUT_OF_BAND_TIMEOUT_S = 120
# The window's namespaces go with their claims once the last apply removes them.
CLAIMS_GONE_TIMEOUT_S = 300
# A refilled workspace restarts with its card's volumes.
RESTART_TIMEOUT_S = 600


def _cards(
    e2e_deployment: EndToEndDeployment, mounts: bool = True, features_on_shared: bool = False
) -> list[dict[str, str]]:
    """The deployment's cards, followed by the window's private and shared ones (mounting nothing unless mounts).

    The private card mounts both volumes and the shared one the first, unless features_on_shared
    moves the second to the shared card.
    """
    private = {"name": S3OWN.private_card, "display_name": "E2E S3 (private)"}
    shared = {"name": S3OWN.shared_card, "access": "shared", "display_name": "E2E S3 (shared)"}
    if mounts:
        private["volumes"] = CLAIMS[0] if features_on_shared else ",".join(CLAIMS)
        shared["volumes"] = ",".join(CLAIMS) if features_on_shared else CLAIMS[0]
    names = {private["name"], shared["name"]}
    deployed = [
        c for c in e2e_deployment.get_list_of_maps_variable_value("workspace_templates") if c["name"] not in names
    ]
    return [*deployed, private, shared]


def _bucket(e2e_deployment: EndToEndDeployment) -> str:
    buckets: dict[str, str] = json.loads(e2e_deployment.cli.get_str_output(BUCKETS_OUTPUT))
    assert set(buckets) == set(CLAIMS), buckets
    assert len(set(buckets.values())) == 1, f"the volumes should share the default bucket: {buckets}"
    return buckets[CLAIMS[0]]


def _s3(e2e_deployment: EndToEndDeployment) -> Any:
    return boto3.client("s3", region_name=e2e_deployment.cli.get_str_output("region"))


def _claims_left() -> list[str]:
    """The window's claims left in any namespace, as namespace/claim."""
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
    return [key for key in listing if key.split("/")[1] in CLAIMS]


def _refill_volumes(name: str) -> None:
    """Have the operator copy the card's volumes again, which restarts the workspace with them."""
    workspace, namespace = S3OWN.ref(name)
    run_kubectl(
        "patch",
        "workspace",
        workspace,
        "-n",
        namespace,
        "--type",
        "json",
        "-p",
        '[{"op":"remove","path":"/spec/volumes"}]',
        check=True,
    )


def _mount_settles(e2e_deployment: EndToEndDeployment, name: str, path: str, mounted: bool) -> bool:
    """Whether the workspace mounts the path as expected, counting a failed exec mid-restart as not yet."""
    try:
        found = bool(run(e2e_deployment, S3OWN, name, f'grep " {path} " /proc/mounts || true'))
    except JDCliError:
        return False
    return found == mounted


def _close(e2e_deployment: EndToEndDeployment, overrides: dict[str, Any]) -> None:
    """Restore the window variables with the termination protection lifted, then restore the protection."""
    protection = e2e_deployment.snapshot_overrides([STORAGE_TERMINATION_PROTECTION])
    e2e_deployment.update_override_value(STORAGE_TERMINATION_PROTECTION, "disabled")
    e2e_deployment.restore_overrides(overrides)
    e2e_deployment.restore_overrides(protection)


@pytest.fixture(scope="module")
def s3_mounts_window(e2e_deployment: EndToEndDeployment) -> Generator[dict[str, Any], None, None]:
    """The deployment's own window variables, which the last case restores; restored here if a case left them.

    The window ends by deleting the bucket, so it only runs on a deployment without owned S3 volumes.
    """
    e2e_deployment.ensure_deployed()
    if e2e_deployment.get_list_of_maps_variable_value(VARIABLE):
        pytest.skip(f"{VARIABLE} is already set: this window would delete its bucket")
    overrides = e2e_deployment.snapshot_overrides(WINDOW_VARIABLES)
    yield overrides
    if e2e_deployment.get_list_of_maps_variable_value(VARIABLE):
        with contextlib.suppress(Exception):
            delete_workspaces([S3OWN.ref(name) for name in WORKSPACES])
        _close(e2e_deployment, overrides)


@pytest.mark.mutating
@pytest.mark.shared_storage
@pytest.mark.usefixtures("kubernetes_cluster_login", "s3_mounts_window")
class TestS3Mounts:
    """Every case carries its own order mark, as in the POSIX shared storage suite."""

    @pytest.mark.order(ORDER_S3_MOUNTS)
    @skip_if_testvars_not_set(["JD_E2E_ORG", "JD_E2E_RBAC_TEAM"])
    def test_enable_s3_mounts(self, e2e_deployment: EndToEndDeployment, impersonation_group: str) -> None:
        """Declaring the volumes creates one bucket for both and binds a claim per volume; the workspaces start."""
        e2e_deployment.ensure_deployed_with_overrides(
            {
                VARIABLE: S3_OWNED_VOLUMES,
                "workspace_templates": _cards(e2e_deployment),
                "workspace_nodepools": pools_offering_window_cards(e2e_deployment, [S3OWN]),
                "workspace_namespaces": window_namespaces(e2e_deployment, [S3OWN]),
            }
        )
        bucket = _bucket(e2e_deployment)
        assert_claims_bound(CLAIMS, [S3OWN.namespace_a])

        s3 = _s3(e2e_deployment)
        for key, text in SEEDED.items():
            s3.put_object(Bucket=bucket, Key=key, Body=f"{text}\n".encode())

        for name, user in WORKSPACES.items():
            create(S3OWN, name, user, impersonation_group)
        for name in WORKSPACES:
            await_running(e2e_deployment, S3OWN, name)

    @pytest.mark.order(ORDER_S3_MOUNTS + 1)
    def test_workspaces_read_the_objects_under_their_prefix_only(self, e2e_deployment: EndToEndDeployment) -> None:
        """Each volume shows the objects under its key prefix, as files of the deployment readable by the namespace."""
        gid = namespace_gid(S3OWN.namespace_a)
        for name in WORKSPACES:
            assert run(e2e_deployment, S3OWN, name, f"cat {S3_MOUNT}/hello.txt") == "hello", name
            assert run(e2e_deployment, S3OWN, name, f"cat {S3_MOUNT}/sub/deep.txt") == "deep", name
            assert run(e2e_deployment, S3OWN, name, f"ls -A {S3_MOUNT}").split() == ["hello.txt", "sub"], name
            stat = run(e2e_deployment, S3OWN, name, f"stat -c %u:%g:%a {S3_MOUNT}/hello.txt")
            assert stat == f"{JD_UID}:{gid}:440", name
        for name in PRIVATE_WORKSPACES:
            assert run(e2e_deployment, S3OWN, name, f"ls -A {S3_MOUNT_FEATURES}").split() == ["f.txt"], name
        # The shared card mounts the first volume only.
        fails(e2e_deployment, S3OWN, STORAGE_WORKSPACE_SHARED_A, f"test -e {S3_MOUNT_FEATURES}")

    @pytest.mark.order(ORDER_S3_MOUNTS + 1)
    def test_workspaces_cannot_write_to_the_bucket(self, e2e_deployment: EndToEndDeployment) -> None:
        """No write reaches the bucket, from a private workspace or from the shared one.

        Refused as read-only, not only for the mode bits: no workspace runs as the owner of
        the files, so a writable mount would refuse these too, with permission denied.
        """
        for name in WORKSPACES:
            mount = run(e2e_deployment, S3OWN, name, f'grep " {S3_MOUNT} " /proc/mounts').split()
            assert mount[3].split(",")[0] == "ro", f"{name} mounts {S3_MOUNT} as {mount[3]}"
            for command in (f"echo x > {S3_MOUNT}/new.txt", f"rm {S3_MOUNT}/hello.txt", f"mkdir {S3_MOUNT}/dir"):
                out = run(e2e_deployment, S3OWN, name, f"{{ {command}; }} 2>&1 && echo WROTE || true")
                assert "Read-only file system" in out and "WROTE" not in out, f"{name}: {command} -> {out}"
        listed = _s3(e2e_deployment).list_objects_v2(Bucket=_bucket(e2e_deployment)).get("Contents", [])
        assert sorted(o["Key"] for o in listed) == sorted(SEEDED)

    @pytest.mark.order(ORDER_S3_MOUNTS + 1)
    def test_jd_health_storage_finds_the_bucket(self, e2e_deployment: EndToEndDeployment) -> None:
        """`jd health --storage` shows the bucket once for both volumes, healthy and read-only."""
        rows = json.loads(e2e_deployment.cli.run_command(["jupyter-deploy", "health", "--storage", "--json"]).stdout)[
            "layers"
        ]
        matching = [r for r in rows if set(r["sub_component"].split(", ")) == set(CLAIMS)]
        assert len(matching) == 1, rows
        assert matching[0]["name"] == "S3 Bucket", matching
        assert matching[0]["detail"] == "read-only", matching
        assert matching[0]["status_category"] == "healthy", matching

    @pytest.mark.order(ORDER_S3_MOUNTS + 1)
    def test_jd_volume_list_finds_each_volume(self, e2e_deployment: EndToEndDeployment) -> None:
        """`jd volume list` lists each S3 volume by its claim, with its type."""
        listed = json.loads(e2e_deployment.cli.run_command(["jupyter-deploy", "volume", "list", "--json"]).stdout)
        classes = {v["name"]: v["volume_class"] for v in listed}
        for claim in CLAIMS:
            assert classes.get(claim) == "s3", listed

    @pytest.mark.order(ORDER_S3_MOUNTS + 1)
    def test_jd_volume_show_describes_each_volume(self, e2e_deployment: EndToEndDeployment) -> None:
        """`jd volume show` gives each volume's bucket and default mount point."""
        bucket = _bucket(e2e_deployment)
        for volume in S3_OWNED_VOLUMES:
            claim = f"s3own-{volume['name']}"
            shown = json.loads(
                e2e_deployment.cli.run_command(["jupyter-deploy", "volume", "show", "--name", claim, "--json"]).stdout
            )
            assert shown["volume_id"] == bucket, shown
            assert shown["volume_class"] == "s3", shown
            assert shown["mount_point"] == f"~/{volume.get('default_mount_point', volume['name'])}", shown

    @pytest.mark.order(ORDER_S3_MOUNTS + 1)
    def test_jd_volume_status_reports_each_volume_available(self, e2e_deployment: EndToEndDeployment) -> None:
        """`jd volume status` reports each volume's bucket as available."""
        for claim in CLAIMS:
            status = e2e_deployment.cli.run_command(["jupyter-deploy", "volume", "status", "--name", claim])
            assert status.stdout.strip() == "Volume status: available", f"{claim}: {status.stdout}"

    @pytest.mark.order(ORDER_S3_MOUNTS + 2)
    def test_objects_written_out_of_band_show_up(self, e2e_deployment: EndToEndDeployment) -> None:
        _s3(e2e_deployment).put_object(Bucket=_bucket(e2e_deployment), Key="models/late.txt", Body=b"late\n")
        for name in WORKSPACES:

            def shows_up(name: str = name) -> bool:
                return head(e2e_deployment, S3OWN, name, f"{S3_MOUNT}/late.txt") == "late"

            poll(shows_up, timeout_s=OUT_OF_BAND_TIMEOUT_S, msg=f"models/late.txt never showed up in {name}")

    @pytest.mark.order(ORDER_S3_MOUNTS + 3)
    def test_moving_a_volume_to_another_card(self, e2e_deployment: EndToEndDeployment) -> None:
        """Moving the second volume from the private card to the shared one, then refilling both workspaces."""
        e2e_deployment.ensure_deployed_with_overrides(
            {"workspace_templates": _cards(e2e_deployment, features_on_shared=True)}
        )
        for name in (STORAGE_WORKSPACE_A, STORAGE_WORKSPACE_SHARED_A):
            _refill_volumes(name)

        poll(
            lambda: _mount_settles(e2e_deployment, STORAGE_WORKSPACE_A, S3_MOUNT_FEATURES, mounted=False),
            timeout_s=RESTART_TIMEOUT_S,
            msg=f"{STORAGE_WORKSPACE_A} still mounts {S3_MOUNT_FEATURES}",
        )
        poll(
            lambda: _mount_settles(e2e_deployment, STORAGE_WORKSPACE_SHARED_A, S3_MOUNT_FEATURES, mounted=True),
            timeout_s=RESTART_TIMEOUT_S,
            msg=f"{STORAGE_WORKSPACE_SHARED_A} never mounted {S3_MOUNT_FEATURES}",
        )
        await_running(e2e_deployment, S3OWN, STORAGE_WORKSPACE_SHARED_A)
        listing = run(e2e_deployment, S3OWN, STORAGE_WORKSPACE_SHARED_A, f"ls -A {S3_MOUNT_FEATURES}").split()
        assert listing == ["f.txt"], listing

    @pytest.mark.order(ORDER_S3_MOUNTS + 4)
    def test_disable_s3_mounts(self, e2e_deployment: EndToEndDeployment, s3_mounts_window: dict[str, Any]) -> None:
        """Removing the volumes is refused while the termination protection is on; lifted, it deletes the bucket."""
        bucket = _bucket(e2e_deployment)
        delete_workspaces([S3OWN.ref(name) for name in WORKSPACES])
        message = e2e_deployment.config_refused_with_overrides(
            {VARIABLE: [], "workspace_templates": _cards(e2e_deployment, mounts=False)}
        )
        assert STORAGE_TERMINATION_PROTECTION in message, message

        _close(e2e_deployment, s3_mounts_window)

        assert json.loads(e2e_deployment.cli.get_str_output(BUCKETS_OUTPUT)) == {}
        poll(lambda: not _claims_left(), timeout_s=CLAIMS_GONE_TIMEOUT_S, msg="S3 mount claims left behind")
        with pytest.raises(ClientError) as gone:
            _s3(e2e_deployment).head_bucket(Bucket=bucket)
        assert gone.value.response["Error"]["Code"] == "404", gone.value.response
