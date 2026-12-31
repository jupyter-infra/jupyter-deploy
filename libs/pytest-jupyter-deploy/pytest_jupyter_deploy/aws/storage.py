"""Track and delete the storage `jd down` releases from the state of an EC2 template deployment.

`persist` EBS volumes and EFS file systems -- and the backups of the persisted volumes -- outlive
`jd down` by design, so a test of `jd down` must delete them itself. :func:`released_storage` wraps
such a test: it tears the deployment down if the test did not get that far, then deletes every
volume, file system and backup tagged with a deployment the test created, whether or not the
assertions passed.

Imports ``boto3`` at module scope. That is deliberate and safe: the pytest entry point
(``plugin.py``) never imports this module, so an install without the AWS extra never sees it -- the
same isolation :mod:`pytest_jupyter_deploy.auth_sidecars.aws_auth_sidecar` relies on.
"""

import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from functools import partial

import boto3
from botocore.exceptions import ClientError, WaiterError
from mypy_boto3_ec2.type_defs import FilterTypeDef

from pytest_jupyter_deploy.cli import JDCliError
from pytest_jupyter_deploy.deployment import EndToEndDeployment

RELEASE_TIMEOUT_SECONDS = 600
_POLL_SECONDS = 10


class ReleasedStorage:
    """What `jd down` releases from the state, so the test can assert on it and delete it whatever happens."""

    def __init__(self, region: str) -> None:
        self.ec2 = boto3.client("ec2", region_name=region)
        self.efs = boto3.client("efs", region_name=region)
        self.deployment_ids: list[str] = []

    def record_deployment_id(self, e2e_deployment: EndToEndDeployment) -> None:
        """Track the deployment the project currently points to, e.g. after a redeploy.

        A no-op once the outputs are gone (a destroyed deployment), or for a deployment already tracked.
        """
        try:
            deployment_id = e2e_deployment.cli.get_str_output("deployment_id")
        except JDCliError:
            return
        if deployment_id and deployment_id not in self.deployment_ids:
            self.deployment_ids.append(deployment_id)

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
        """Delete every volume, file system and backup tagged with a tracked deployment.

        By tag rather than by recorded id: a failure halfway through must not leak whatever the test
        had not recorded yet. Only safe once these deployments are destroyed.

        Raises:
            AssertionError: If any deletion failed; every other deletion is still attempted first.
        """
        errors: list[str] = []
        for deployment_id in self.deployment_ids:
            tag_filter: list[FilterTypeDef] = [{"Name": "tag:DeploymentId", "Values": [deployment_id]}]
            for snapshot in self.ec2.describe_snapshots(OwnerIds=["self"], Filters=tag_filter)["Snapshots"]:
                errors += _attempt(partial(self.ec2.delete_snapshot, SnapshotId=snapshot["SnapshotId"]))
            for volume in self.ec2.describe_volumes(Filters=tag_filter)["Volumes"]:
                errors += _attempt(partial(self._delete_volume, volume["VolumeId"]))
            for page in self.efs.get_paginator("describe_file_systems").paginate():
                for file_system in page["FileSystems"]:
                    tags = {t["Key"]: t["Value"] for t in file_system.get("Tags", [])}
                    if tags.get("DeploymentId") == deployment_id:
                        errors += _attempt(partial(self._delete_file_system, file_system["FileSystemId"]))
        assert not errors, f"Could not delete the storage this test released: {errors}"

    def _delete_volume(self, volume_id: str) -> None:
        self.ec2.get_waiter("volume_available").wait(VolumeIds=[volume_id])
        self.ec2.delete_volume(VolumeId=volume_id)

    def _delete_file_system(self, file_system_id: str) -> None:
        for target in self.efs.describe_mount_targets(FileSystemId=file_system_id)["MountTargets"]:
            self.efs.delete_mount_target(MountTargetId=target["MountTargetId"])
        deadline = time.monotonic() + RELEASE_TIMEOUT_SECONDS
        while self.efs.describe_mount_targets(FileSystemId=file_system_id)["MountTargets"]:
            if time.monotonic() > deadline:
                raise TimeoutError(f"Mount targets of {file_system_id} were never deleted")
            time.sleep(_POLL_SECONDS)
        self.efs.delete_file_system(FileSystemId=file_system_id)


def _attempt(action: Callable[[], object]) -> list[str]:
    """Run one deletion, returning its error rather than raising, so one failure cannot leak the rest."""
    try:
        action()
    except (ClientError, WaiterError, TimeoutError) as e:
        return [str(e)]
    return []


@contextmanager
def released_storage(e2e_deployment: EndToEndDeployment) -> Generator[ReleasedStorage]:
    """Deploy, yield the tracker, then destroy whatever is left and delete the storage it released.

    Tracks the current deployment on entry; call :meth:`ReleasedStorage.record_deployment_id` after
    each redeploy. On exit, deletes the store entry of every redeploy, as `jd up` pushes each under
    the new deployment's project id; the first deployment's entry is the caller's to delete.
    """
    e2e_deployment.ensure_deployed()
    tracker = ReleasedStorage(e2e_deployment.cli.get_str_output("region"))
    tracker.record_deployment_id(e2e_deployment)
    try:
        yield tracker
    finally:
        # A failure before (or during) a `jd down` would otherwise leave the persisted storage attached to
        # a live deployment, which the stale-deployment reaper then tears down -- releasing it forever.
        # Unconditional: a destroy that fails can remove the outputs and keep resources, so neither the
        # helper's flag nor the outputs tell whether anything is left. On an empty state it is a no-op.
        #
        # `terraform destroy`, NOT `jd down`: once `jd down` has released the persisted resources from the
        # state, a second `jd down` refuses at its `state rm`. And this cleanup WANTS the persisted storage
        # destroyed, should it still be in the state.
        try:
            tracker.record_deployment_id(e2e_deployment)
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


def _delete_redeploy_store_entries(e2e_deployment: EndToEndDeployment, tracker: ReleasedStorage) -> None:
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
