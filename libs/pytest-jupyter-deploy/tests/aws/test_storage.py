"""Unit tests for the storage `jd down` releases: what is tracked, what is deleted, and when."""

import unittest
from typing import Any
from unittest.mock import Mock, call, patch

from botocore.exceptions import ClientError

from pytest_jupyter_deploy.aws.storage import ReleasedStorage, released_storage
from pytest_jupyter_deploy.cli import JDCliError

_DESTROY = [
    "terraform",
    "-chdir=engine",
    "destroy",
    "-auto-approve",
    "-input=false",
    "-var-file=presets/destroy.tfvars",
]


def _client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, "Describe")


def _tracker() -> tuple[ReleasedStorage, Mock, Mock]:
    ec2 = Mock()
    efs = Mock()
    with patch("pytest_jupyter_deploy.aws.storage.boto3.client", side_effect=[ec2, efs]):
        tracker = ReleasedStorage("us-west-2")
    return tracker, ec2, efs


def _deployment(outputs: list[Any]) -> Mock:
    """A deployment whose successive `deployment_id` reads return (or raise) the given values."""
    deployment = Mock()
    deployment.cli.get_str_output.side_effect = lambda name: "us-west-2" if name == "region" else outputs.pop(0)
    deployment.get_manifest.return_value.compute_project_id.side_effect = lambda i: f"tf-aws-ec2-x-{i}"
    return deployment


class TestRecordDeploymentId(unittest.TestCase):
    def test_tracks_a_new_deployment_once(self) -> None:
        tracker, _, _ = _tracker()
        deployment = _deployment(["aaa", "aaa", "bbb"])

        for _ in range(3):
            tracker.record_deployment_id(deployment)

        self.assertEqual(tracker.deployment_ids, ["aaa", "bbb"])

    def test_skips_a_destroyed_deployment(self) -> None:
        tracker, _, _ = _tracker()
        deployment = Mock()
        deployment.cli.get_str_output.side_effect = [JDCliError("no outputs"), ""]

        tracker.record_deployment_id(deployment)
        tracker.record_deployment_id(deployment)

        self.assertEqual(tracker.deployment_ids, [])


class TestStates(unittest.TestCase):
    def test_volume_state_is_gone_once_ec2_no_longer_knows_it(self) -> None:
        tracker, ec2, _ = _tracker()
        ec2.describe_volumes.side_effect = _client_error("InvalidVolume.NotFound")

        self.assertEqual(tracker.volume_state("vol-1"), "gone")

    def test_volume_state_reads_the_state(self) -> None:
        tracker, ec2, _ = _tracker()
        ec2.describe_volumes.return_value = {"Volumes": [{"State": "available"}]}

        self.assertEqual(tracker.volume_state("vol-1"), "available")

    def test_volume_state_raises_other_errors(self) -> None:
        tracker, ec2, _ = _tracker()
        ec2.describe_volumes.side_effect = _client_error("UnauthorizedOperation")

        with self.assertRaises(ClientError):
            tracker.volume_state("vol-1")

    def test_snapshot_exists(self) -> None:
        tracker, ec2, _ = _tracker()
        ec2.describe_snapshots.return_value = {"Snapshots": [{"SnapshotId": "snap-1"}]}
        self.assertTrue(tracker.snapshot_exists("snap-1"))

        ec2.describe_snapshots.side_effect = _client_error("InvalidSnapshot.NotFound")
        self.assertFalse(tracker.snapshot_exists("snap-1"))

    def test_file_system_state(self) -> None:
        tracker, _, efs = _tracker()
        efs.describe_file_systems.return_value = {"FileSystems": [{"LifeCycleState": "available"}]}
        self.assertEqual(tracker.file_system_state("fs-1"), "available")

        efs.describe_file_systems.side_effect = _client_error("FileSystemNotFound")
        self.assertEqual(tracker.file_system_state("fs-1"), "gone")


class TestRelease(unittest.TestCase):
    def _storage(self) -> tuple[ReleasedStorage, Mock, Mock]:
        tracker, ec2, efs = _tracker()
        tracker.deployment_ids = ["aaa"]
        ec2.describe_snapshots.return_value = {"Snapshots": [{"SnapshotId": "snap-1"}, {"SnapshotId": "snap-2"}]}
        ec2.describe_volumes.return_value = {"Volumes": [{"VolumeId": "vol-1"}]}
        efs.get_paginator.return_value.paginate.return_value = [
            {
                "FileSystems": [
                    {"FileSystemId": "fs-mine", "Tags": [{"Key": "DeploymentId", "Value": "aaa"}]},
                    {"FileSystemId": "fs-other", "Tags": [{"Key": "DeploymentId", "Value": "zzz"}]},
                    {"FileSystemId": "fs-untagged"},
                ]
            }
        ]
        efs.describe_mount_targets.side_effect = [{"MountTargets": [{"MountTargetId": "mt-1"}]}, {"MountTargets": []}]
        return tracker, ec2, efs

    def test_deletes_the_storage_tagged_with_a_tracked_deployment(self) -> None:
        tracker, ec2, efs = self._storage()

        tracker.release()

        ec2.describe_snapshots.assert_called_once_with(
            OwnerIds=["self"], Filters=[{"Name": "tag:DeploymentId", "Values": ["aaa"]}]
        )
        ec2.delete_snapshot.assert_has_calls([call(SnapshotId="snap-1"), call(SnapshotId="snap-2")])
        ec2.delete_volume.assert_called_once_with(VolumeId="vol-1")
        efs.delete_mount_target.assert_called_once_with(MountTargetId="mt-1")
        efs.delete_file_system.assert_called_once_with(FileSystemId="fs-mine")

    def test_one_failed_deletion_does_not_leak_the_rest(self) -> None:
        tracker, ec2, efs = self._storage()
        ec2.delete_snapshot.side_effect = [_client_error("InvalidSnapshot.InUse"), None]

        with self.assertRaises(AssertionError) as raised:
            tracker.release()

        self.assertIn("InvalidSnapshot.InUse", str(raised.exception))
        self.assertEqual(ec2.delete_snapshot.call_count, 2)
        ec2.delete_volume.assert_called_once_with(VolumeId="vol-1")
        efs.delete_file_system.assert_called_once_with(FileSystemId="fs-mine")


@patch("pytest_jupyter_deploy.aws.storage.ReleasedStorage.release")
@patch("pytest_jupyter_deploy.aws.storage.boto3.client")
class TestReleasedStorageContext(unittest.TestCase):
    def test_destroys_releases_and_deletes_the_redeploy_entries(self, _client: Mock, release: Mock) -> None:
        deployment = _deployment(["aaa", "bbb", "bbb"])

        with released_storage(deployment) as tracker:
            tracker.record_deployment_id(deployment)

        deployment.ensure_deployed.assert_called_once_with()
        self.assertEqual(tracker.deployment_ids, ["aaa", "bbb"])
        release.assert_called_once_with()
        self.assertEqual(
            deployment.cli.run_command.call_args_list,
            [
                call(_DESTROY),
                call(["jupyter-deploy", "projects", "delete", "tf-aws-ec2-x-bbb", "--store-type", "s3-only", "-y"]),
            ],
        )

    def test_destroys_and_releases_when_the_test_fails(self, _client: Mock, release: Mock) -> None:
        deployment = _deployment(["aaa", "aaa"])

        with self.assertRaises(AssertionError), released_storage(deployment):
            raise AssertionError("test failed")

        deployment.cli.run_command.assert_called_once_with(_DESTROY)
        release.assert_called_once_with()

    def test_releases_but_keeps_the_entries_when_the_destroy_fails(self, _client: Mock, release: Mock) -> None:
        deployment = _deployment(["aaa", "bbb"])
        deployment.cli.run_command.side_effect = RuntimeError("destroy failed")

        with self.assertRaises(RuntimeError), released_storage(deployment):
            pass

        release.assert_called_once_with()
        deployment.cli.run_command.assert_called_once_with(_DESTROY)
