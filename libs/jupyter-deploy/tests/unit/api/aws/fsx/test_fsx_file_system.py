import unittest
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError

from jupyter_deploy.api.aws.fsx.fsx_file_system import (
    VOLUME_IDENTITY_TAG,
    create_backup,
    delete_backup,
    describe_backups_by_tags,
    describe_file_systems_allow_missing,
    wait_backup_available,
)
from jupyter_deploy.exceptions import ResourceNotFoundError, ResourcePollTimeoutError


def _client() -> Mock:
    client = Mock()
    client.exceptions.FileSystemNotFound = type("FileSystemNotFound", (Exception,), {})
    client.exceptions.BackupNotFound = type("BackupNotFound", (Exception,), {})
    return client


def _access_denied(operation: str) -> ClientError:
    return ClientError({"Error": {"Code": "AccessDeniedException", "Message": "denied"}}, operation)


class TestDescribeFileSystems(unittest.TestCase):
    def test_describes_each_file_system(self) -> None:
        client = _client()
        client.describe_file_systems.side_effect = [
            {"FileSystems": [{"FileSystemId": "fs-1"}]},
            {"FileSystems": [{"FileSystemId": "fs-2"}]},
        ]

        result = describe_file_systems_allow_missing(client, file_system_ids=["fs-1", "fs-2"])

        self.assertEqual([fs["FileSystemId"] for fs in result], ["fs-1", "fs-2"])
        self.assertEqual(
            [c.kwargs for c in client.describe_file_systems.call_args_list],
            [{"FileSystemIds": ["fs-1"]}, {"FileSystemIds": ["fs-2"]}],
        )

    def test_skips_a_file_system_that_no_longer_exists(self) -> None:
        client = _client()
        client.describe_file_systems.side_effect = [
            client.exceptions.FileSystemNotFound(),
            {"FileSystems": [{"FileSystemId": "fs-2"}]},
        ]

        result = describe_file_systems_allow_missing(client, file_system_ids=["fs-gone", "fs-2", ""])

        self.assertEqual([fs["FileSystemId"] for fs in result], ["fs-2"])
        self.assertEqual(client.describe_file_systems.call_count, 2)

    def test_other_errors_raise(self) -> None:
        client = _client()
        client.describe_file_systems.side_effect = _access_denied("DescribeFileSystems")

        with self.assertRaises(ClientError):
            describe_file_systems_allow_missing(client, file_system_ids=["fs-1"])


class TestCreateBackup(unittest.TestCase):
    def test_tags_the_backup(self) -> None:
        client = _client()
        client.create_backup.return_value = {"Backup": {"BackupId": "backup-1", "Lifecycle": "CREATING"}}

        backup = create_backup(client, file_system_id="fs-1", tags={"DeploymentId": "abc", VOLUME_IDENTITY_TAG: "fsx"})

        self.assertEqual(backup["BackupId"], "backup-1")
        client.create_backup.assert_called_once_with(
            FileSystemId="fs-1",
            Tags=[{"Key": "DeploymentId", "Value": "abc"}, {"Key": VOLUME_IDENTITY_TAG, "Value": "fsx"}],
        )

    def test_errors_raise(self) -> None:
        client = _client()
        client.create_backup.side_effect = _access_denied("CreateBackup")

        with self.assertRaises(ClientError):
            create_backup(client, file_system_id="fs-1", tags={})


class TestWaitBackupAvailable(unittest.TestCase):
    @patch("time.sleep")
    def test_returns_once_available(self, mock_sleep: Mock) -> None:
        client = _client()
        client.describe_backups.side_effect = [
            {"Backups": [{"BackupId": "backup-1", "Lifecycle": "CREATING"}]},
            {"Backups": [{"BackupId": "backup-1", "Lifecycle": "AVAILABLE"}]},
        ]

        backup = wait_backup_available(client, backup_id="backup-1")

        self.assertEqual(backup["Lifecycle"], "AVAILABLE")
        mock_sleep.assert_called_once()

    def test_a_failed_backup_raises_with_its_reason(self) -> None:
        client = _client()
        client.describe_backups.return_value = {
            "Backups": [{"BackupId": "backup-1", "Lifecycle": "FAILED", "FailureDetails": {"Message": "boom"}}]
        }

        with self.assertRaises(RuntimeError) as ctx:
            wait_backup_available(client, backup_id="backup-1")

        self.assertIn("boom", str(ctx.exception))

    def test_a_vanished_backup_raises_not_found(self) -> None:
        client = _client()
        client.describe_backups.side_effect = client.exceptions.BackupNotFound()

        with self.assertRaises(ResourceNotFoundError):
            wait_backup_available(client, backup_id="backup-1")

    @patch("time.sleep")
    def test_times_out_without_failing_the_backup(self, mock_sleep: Mock) -> None:
        client = _client()
        client.describe_backups.return_value = {"Backups": [{"BackupId": "backup-1", "Lifecycle": "CREATING"}]}

        with self.assertRaises(ResourcePollTimeoutError):
            wait_backup_available(client, backup_id="backup-1", timeout_seconds=0)

    def test_other_errors_raise(self) -> None:
        client = _client()
        client.describe_backups.side_effect = _access_denied("DescribeBackups")

        with self.assertRaises(ClientError):
            wait_backup_available(client, backup_id="backup-1")


class TestDescribeBackupsByTags(unittest.TestCase):
    def test_keeps_user_initiated_backups_with_every_tag_and_an_identity(self) -> None:
        client = _client()
        ours = {
            "BackupId": "b-ours",
            "Tags": [{"Key": "DeploymentId", "Value": "abc"}, {"Key": "VolumeName", "Value": "fsx"}],
        }
        # A final or automatic backup copies the file system's tags but has no volume identity.
        final = {"BackupId": "b-final", "Tags": [{"Key": "DeploymentId", "Value": "abc"}]}
        other = {
            "BackupId": "b-other",
            "Tags": [{"Key": "DeploymentId", "Value": "xyz"}, {"Key": "VolumeName", "Value": "fsx"}],
        }
        client.get_paginator.return_value.paginate.return_value = [{"Backups": [ours, final]}, {"Backups": [other]}]

        result = describe_backups_by_tags(client, tag_filters={"DeploymentId": "abc"})

        self.assertEqual([b["BackupId"] for b in result], ["b-ours"])
        client.get_paginator.return_value.paginate.assert_called_once_with(
            Filters=[{"Name": "backup-type", "Values": ["USER_INITIATED"]}]
        )

    def test_errors_raise(self) -> None:
        client = _client()
        client.get_paginator.return_value.paginate.side_effect = _access_denied("DescribeBackups")

        with self.assertRaises(ClientError):
            describe_backups_by_tags(client, tag_filters={"DeploymentId": "abc"})


class TestDeleteBackup(unittest.TestCase):
    def test_deletes_the_backup(self) -> None:
        client = _client()

        delete_backup(client, backup_id="backup-1")

        client.delete_backup.assert_called_once_with(BackupId="backup-1")

    def test_an_already_deleted_backup_is_success(self) -> None:
        client = _client()
        client.delete_backup.side_effect = client.exceptions.BackupNotFound()

        delete_backup(client, backup_id="backup-1")

        client.delete_backup.assert_called_once_with(BackupId="backup-1")

    def test_other_errors_raise(self) -> None:
        client = _client()
        client.delete_backup.side_effect = _access_denied("DeleteBackup")

        with self.assertRaises(ClientError):
            delete_backup(client, backup_id="backup-1")
