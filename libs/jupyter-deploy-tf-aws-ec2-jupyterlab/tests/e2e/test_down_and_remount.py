"""`jd down` on a deployment with `persist` storage: the persisted storage and its backups survive (#538).

TERMINAL: the test destroys the deployment it runs against, so it is opt-in. The conftest skips every
`down` test unless the marker expression selects it (`-m down`), and it still needs
`--with-mutating-cases`. Run it on its own, last:

    just test-e2e-jupyterlab <project-dir> test_down_and_remount mutate=true,marker=down

What it pins, in the order a user meets it:

  1. `jd down -y` releases the `persist` EBS volume and EFS file system from the state, then destroys
     everything else -- including the non-persisted EBS volume and EFS file system next to them.
  2. The backup of the persisted volume is released with it; the backups of the destroyed volumes are
     reaped.
  3. The released storage mounts again by `id` into a NEW deployment, data intact.

Everything the test leaves outside terraform state -- the released volume, file system and backup --
is deleted in a `finally`, whether or not the assertions passed.
"""

import time
from collections.abc import Callable, Iterator
from pathlib import Path

import boto3
import pytest
from botocore.exceptions import ClientError, WaiterError
from pytest_jupyter_deploy.cli import JDCliError
from pytest_jupyter_deploy.deployment import EndToEndDeployment
from pytest_jupyter_deploy.files import upload_file_on_server
from pytest_jupyter_deploy.volumes import get_volume_details

from .constants import HOME_VOLUME, ORDER_DOWN

_APPLY_TIMEOUT_SECONDS = 3600
_BACKUP_TIMEOUT_SECONDS = 1800
_RELEASE_TIMEOUT_SECONDS = 600

_PERSIST_EBS_MOUNT_POINT = "persist-ebs"
_DISPOSABLE_EBS_MOUNT_POINT = "disposable-ebs"
_PERSIST_EFS_MOUNT_POINT = "persist-efs"
_DISPOSABLE_EFS_MOUNT_POINT = "disposable-efs"
_PERSIST_EBS_VOLUME = f"{HOME_VOLUME}/{_PERSIST_EBS_MOUNT_POINT}"
_DISPOSABLE_EBS_VOLUME = f"{HOME_VOLUME}/{_DISPOSABLE_EBS_MOUNT_POINT}"
_PERSIST_EFS_VOLUME = f"{HOME_VOLUME}/{_PERSIST_EFS_MOUNT_POINT}"
_DISPOSABLE_EFS_VOLUME = f"{HOME_VOLUME}/{_DISPOSABLE_EFS_MOUNT_POINT}"

_MARKER_SOURCE = Path(__file__).parent / "files" / "volume_marker.txt"
_MARKER_CONTENT = "volume-marker-written-before-the-zone-swap"
_EBS_MARKER = f"{_PERSIST_EBS_MOUNT_POINT}/e2e_down_ebs.txt"
_EFS_MARKER = f"{_PERSIST_EFS_MOUNT_POINT}/e2e_down_efs.txt"


class _Leftovers:
    """What `jd down` releases from the state, so the test can delete it whatever happens."""

    def __init__(self, region: str) -> None:
        self.ec2 = boto3.client("ec2", region_name=region)
        self.efs = boto3.client("efs", region_name=region)
        self.deployment_ids: list[str] = []

    def volume_state(self, volume_id: str) -> str:
        """The volume's state, or `gone` once EC2 no longer knows it."""
        try:
            volumes = self.ec2.describe_volumes(VolumeIds=[volume_id])["Volumes"]
        except ClientError as e:
            if e.response["Error"]["Code"] == "InvalidVolume.NotFound":
                return "gone"
            raise
        return str(volumes[0]["State"]) if volumes else "gone"

    def snapshot_exists(self, snapshot_id: str) -> bool:
        try:
            return bool(self.ec2.describe_snapshots(SnapshotIds=[snapshot_id])["Snapshots"])
        except ClientError as e:
            if e.response["Error"]["Code"] == "InvalidSnapshot.NotFound":
                return False
            raise

    def file_system_state(self, file_system_id: str) -> str:
        """The file system's lifecycle state, or `gone` once EFS no longer knows it."""
        try:
            file_systems = self.efs.describe_file_systems(FileSystemId=file_system_id)["FileSystems"]
        except ClientError as e:
            if e.response["Error"]["Code"] == "FileSystemNotFound":
                return "gone"
            raise
        return str(file_systems[0]["LifeCycleState"]) if file_systems else "gone"

    def release(self) -> None:
        """Delete every volume, file system and backup tagged with a deployment this test created.

        By tag rather than by recorded id: a failure halfway through must not leak whatever the test
        had not recorded yet. Safe because these deployments are destroyed by the time this runs.
        """
        errors: list[str] = []
        for deployment_id in self.deployment_ids:
            tag_filter = [{"Name": "tag:DeploymentId", "Values": [deployment_id]}]
            for snapshot in self.ec2.describe_snapshots(OwnerIds=["self"], Filters=tag_filter)["Snapshots"]:
                errors += _attempt(lambda s=snapshot: self.ec2.delete_snapshot(SnapshotId=s["SnapshotId"]))
            for volume in self.ec2.describe_volumes(Filters=tag_filter)["Volumes"]:
                errors += _attempt(lambda v=volume: self._delete_volume(v["VolumeId"]))
            for page in self.efs.get_paginator("describe_file_systems").paginate():
                for file_system in page["FileSystems"]:
                    tags = {t["Key"]: t["Value"] for t in file_system.get("Tags", [])}
                    if tags.get("DeploymentId") == deployment_id:
                        errors += _attempt(lambda f=file_system: self._delete_file_system(f["FileSystemId"]))
        assert not errors, f"Could not delete the storage this test released: {errors}"

    def _delete_volume(self, volume_id: str) -> None:
        self.ec2.get_waiter("volume_available").wait(VolumeIds=[volume_id])
        self.ec2.delete_volume(VolumeId=volume_id)

    def _delete_file_system(self, file_system_id: str) -> None:
        for target in self.efs.describe_mount_targets(FileSystemId=file_system_id)["MountTargets"]:
            self.efs.delete_mount_target(MountTargetId=target["MountTargetId"])
        deadline = time.monotonic() + _RELEASE_TIMEOUT_SECONDS
        while self.efs.describe_mount_targets(FileSystemId=file_system_id)["MountTargets"]:
            if time.monotonic() > deadline:
                raise TimeoutError(f"Mount targets of {file_system_id} were never deleted")
            time.sleep(10)
        self.efs.delete_file_system(FileSystemId=file_system_id)


def _attempt(action: Callable[[], object]) -> list[str]:
    """Run one deletion, returning its error rather than raising, so one failure cannot leak the rest."""
    try:
        action()
    except (ClientError, WaiterError, TimeoutError) as e:
        return [str(e)]
    return []


@pytest.fixture(scope="module")
def leftovers(e2e_deployment: EndToEndDeployment) -> Iterator[_Leftovers]:
    """Tear the deployment down if the test did not get that far, then delete what it released."""
    e2e_deployment.ensure_deployed()
    tracker = _Leftovers(e2e_deployment.cli.get_str_output("region"))
    tracker.deployment_ids.append(e2e_deployment.cli.get_str_output("deployment_id"))
    try:
        yield tracker
    finally:
        # A failure before (or during) a `jd down` would otherwise leave the persisted storage attached to
        # a live deployment, which the stale-deployment reaper then tears down -- releasing it forever.
        # Unconditional: a destroy that fails can remove the outputs and keep resources, so neither the
        # helper's flag nor the outputs tell whether anything is left. On an empty state it is a no-op.
        #
        # `terraform destroy`, NOT `jd down`: once `jd down` has released the persisted resources from the
        # state, a second `jd down` refuses at its `state rm` dry-run. And this cleanup WANTS the persisted
        # storage destroyed, should it still be in the state.
        try:
            _record_deployment_id(e2e_deployment, tracker)
            # No timeout: a destroy killed mid-run is how resources get orphaned. The job timeout bounds it.
            e2e_deployment.cli.run_command(
                [
                    "terraform",
                    "-chdir=engine",
                    "destroy",
                    "-auto-approve",
                    "-input=false",
                    "-var-file=presets/destroy.tfvars",
                ]
            )
        finally:
            tracker.release()
        # Only once nothing is left: the stale-deployment reaper finds a surviving redeploy by its entry.
        _delete_redeploy_store_entries(e2e_deployment, tracker)


def _record_deployment_id(e2e_deployment: EndToEndDeployment, tracker: _Leftovers) -> None:
    try:
        deployment_id = e2e_deployment.cli.get_str_output("deployment_id")
    except JDCliError:
        return
    if deployment_id and deployment_id not in tracker.deployment_ids:
        tracker.deployment_ids.append(deployment_id)


def _delete_redeploy_store_entries(e2e_deployment: EndToEndDeployment, tracker: _Leftovers) -> None:
    """Delete the store entry of every redeploy: `jd up` pushes under the NEW deployment's project id.

    The first deployment's entry is the caller's to delete (the CI teardown job looks it up by id).
    """
    manifest = e2e_deployment.get_manifest()
    for deployment_id in tracker.deployment_ids[1:]:
        e2e_deployment.cli.run_command(
            [
                "jupyter-deploy",
                "projects",
                "delete",
                manifest.compute_project_id(deployment_id),
                "--store-type",
                "s3-only",
                "-y",
            ]
        )


@pytest.mark.order(ORDER_DOWN)
@pytest.mark.mutating
@pytest.mark.down
def test_down_releases_persisted_storage_and_it_remounts_by_id(
    e2e_deployment: EndToEndDeployment,
    leftovers: _Leftovers,
) -> None:
    """`jd down -y` keeps the `persist` storage and its backup, destroys the rest, and the storage mounts again."""
    # --- provision a persisted and a disposable EBS volume, and the same pair of EFS file systems --
    # Restores left by the zone swap name mounts this list drops, which the plan refuses. Only `home` is
    # kept: clearing its key would replace the home volume, for nothing.
    restores = e2e_deployment.read_override_value("ebs_snapshot_ids") or {}
    e2e_deployment.ensure_deployed_with_overrides(
        {
            "ebs_snapshot_ids": {k: v for k, v in restores.items() if k == HOME_VOLUME},
            # The mounts are keyed by LIST INDEX, not by name: after the mutating pass, index 0 of each list
            # is the volume it left (`ebs1`, 50 GiB, and `efs1`, see EBS_MOUNT / EFS_MOUNT in constants.py),
            # and these entries take them over in place -- only their tags and mount points change. So the
            # persisted EBS entry must not ask for less than 50 GiB: EBS cannot shrink, and the apply would
            # fail. Taking them over is fine here: the backups below are taken after it, under the new names.
            "additional_ebs_mounts": [
                {"name": "persist-ebs", "mount_point": _PERSIST_EBS_MOUNT_POINT, "size_gb": "50", "persist": "true"},
                {"name": "disposable-ebs", "mount_point": _DISPOSABLE_EBS_MOUNT_POINT, "size_gb": "10"},
            ],
            "additional_efs_mounts": [
                {"name": "persist-efs", "mount_point": _PERSIST_EFS_MOUNT_POINT, "persist": "true"},
                {"name": "disposable-efs", "mount_point": _DISPOSABLE_EFS_MOUNT_POINT},
            ],
        },
        timeout_seconds=_APPLY_TIMEOUT_SECONDS,
    )
    e2e_deployment.ensure_server_running(wait_after_restart=True)
    for path in (_EBS_MARKER, _EFS_MARKER):
        upload_file_on_server(e2e_deployment, _MARKER_SOURCE, path)

    # --- back up every block volume, on a stopped host ---------------------------------------------
    e2e_deployment.cli.run_command(["jupyter-deploy", "host", "stop"])
    e2e_deployment.cli.run_command(
        ["jupyter-deploy", "volume", "backup", "--all"],
        timeout_seconds=_BACKUP_TIMEOUT_SECONDS,
    )
    details = {
        name: get_volume_details(e2e_deployment, name)
        for name in (
            HOME_VOLUME,
            _PERSIST_EBS_VOLUME,
            _DISPOSABLE_EBS_VOLUME,
            _PERSIST_EFS_VOLUME,
            _DISPOSABLE_EFS_VOLUME,
        )
    }
    for name in (HOME_VOLUME, _PERSIST_EBS_VOLUME, _DISPOSABLE_EBS_VOLUME):
        assert details[name]["backup_id"].startswith("snap-"), f"{name} has no backup: {details[name]}"
    persist_ebs_id = details[_PERSIST_EBS_VOLUME]["volume_id"]
    persist_efs_id = details[_PERSIST_EFS_VOLUME]["volume_id"]
    zone = details[_PERSIST_EBS_VOLUME]["zone"]

    # --- tear down ----------------------------------------------------------------------------------
    # Not `ensure_destroyed()`: its 10-minute timeout would kill `jd down` mid-destroy.
    e2e_deployment.cli.run_command(["jupyter-deploy", "down", "-y"])

    # --- the persisted storage and its backup survived; the rest is gone ---------------------------
    assert leftovers.volume_state(persist_ebs_id) == "available", "The persisted EBS volume did not survive `jd down`"
    # Survival of the file system only. That its DATA survived too is asserted further down: the remount
    # mounts this same file system by id into a new deployment and reads back _EFS_MARKER, written above.
    assert leftovers.file_system_state(persist_efs_id) == "available", (
        "The persisted EFS file system did not survive `jd down`"
    )

    # --- and NOTHING that was not persisted survived: `persist` must not leak to its neighbours -------
    for name in (HOME_VOLUME, _DISPOSABLE_EBS_VOLUME):
        assert leftovers.volume_state(details[name]["volume_id"]) in ("gone", "deleting", "deleted"), (
            f"{name} is not persisted, yet `jd down` left it behind"
        )
    # No backup to check for EFS: `jd volume backup` refuses EFS, so it never had one.
    assert leftovers.file_system_state(details[_DISPOSABLE_EFS_VOLUME]["volume_id"]) in ("gone", "deleting"), (
        f"{_DISPOSABLE_EFS_VOLUME} is not persisted, yet `jd down` left it behind"
    )

    assert leftovers.snapshot_exists(details[_PERSIST_EBS_VOLUME]["backup_id"]), (
        "`jd down` reaped the backup of a persisted volume, which is released with that volume"
    )
    for name in (HOME_VOLUME, _DISPOSABLE_EBS_VOLUME):
        assert not leftovers.snapshot_exists(details[name]["backup_id"]), (
            f"`jd down` left the backup of {name} behind, which it destroyed"
        )

    # --- the released storage mounts again, by id, into a new deployment ---------------------------
    # No restores: the snapshots they name were reaped with the volumes they backed up.
    e2e_deployment.update_override_value("ebs_snapshot_ids", {})
    # Pinned to the volume's zone: an EBS volume cannot attach across zones.
    e2e_deployment.update_override_value("availability_zone", zone)
    e2e_deployment.update_override_value(
        "additional_ebs_mounts", [{"id": persist_ebs_id, "mount_point": _PERSIST_EBS_MOUNT_POINT}]
    )
    e2e_deployment.update_override_value(
        "additional_efs_mounts", [{"id": persist_efs_id, "mount_point": _PERSIST_EFS_MOUNT_POINT}]
    )
    # Marks the project deployed before it applies, so the fixture also tears down a redeploy that fails.
    e2e_deployment.ensure_deployed_with([], timeout_seconds=_APPLY_TIMEOUT_SECONDS)
    _record_deployment_id(e2e_deployment, leftovers)
    e2e_deployment.ensure_server_running(wait_after_restart=True)

    for path in (_EBS_MARKER, _EFS_MARKER):
        result = e2e_deployment.cli.run_exec_with_retry(["jupyter-deploy", "server", "exec", "--", "cat", path])
        assert _MARKER_CONTENT in e2e_deployment.cli.strip_ansi(result.stdout), (
            f"{path} is missing after mounting the released storage by id"
        )
