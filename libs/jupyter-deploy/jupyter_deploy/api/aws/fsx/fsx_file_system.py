from __future__ import annotations

import time

from mypy_boto3_fsx.client import FSxClient
from mypy_boto3_fsx.type_defs import BackupTypeDef, FileSystemTypeDef, FilterTypeDef

from jupyter_deploy.exceptions import ResourceNotFoundError, ResourcePollTimeoutError

# Tag recording which volume identity a backup belongs to, written and read by the CLI only. FSx copies
# the file system's own tags onto its automatic and final backups, and those never carry this key, so
# filtering on it keeps them out of `jd volume backups` and out of the destroy-time reaper.
VOLUME_IDENTITY_TAG = "VolumeName"

# The backup kind `jd volume backup` creates. AUTOMATIC backups are FSx's daily ones, AWS_BACKUP those
# of the AWS Backup service.
USER_INITIATED_BACKUP_TYPE = "USER_INITIATED"

BACKUP_AVAILABLE_STATE = "AVAILABLE"
BACKUP_FAILED_STATE = "FAILED"


def describe_file_systems_allow_missing(fsx_client: FSxClient, file_system_ids: list[str]) -> list[FileSystemTypeDef]:
    """Describe specific file systems, skipping any that no longer exist."""
    described: list[FileSystemTypeDef] = []
    for file_system_id in file_system_ids:
        if not file_system_id:
            continue
        try:
            response = fsx_client.describe_file_systems(FileSystemIds=[file_system_id])
        except fsx_client.exceptions.FileSystemNotFound:
            continue
        described.extend(response.get("FileSystems", []))
    return described


def create_backup(fsx_client: FSxClient, file_system_id: str, tags: dict[str, str]) -> BackupTypeDef:
    """Start a user-initiated backup of one file system, tagged with the caller-supplied tags.

    Returns immediately, while the backup is CREATING; use wait_backup_available().
    """
    response = fsx_client.create_backup(
        FileSystemId=file_system_id,
        Tags=[{"Key": key, "Value": value} for key, value in tags.items()],
    )
    return response["Backup"]


def wait_backup_available(
    fsx_client: FSxClient,
    backup_id: str,
    timeout_seconds: int = 3600,
    poll_interval_seconds: int = 15,
) -> BackupTypeDef:
    """Block until the backup reports AVAILABLE.

    Raises:
        ResourceNotFoundError: If the backup disappears while waiting.
        ResourcePollTimeoutError: If it is not available within timeout_seconds; it keeps being created.
        RuntimeError: If it enters the FAILED state.
    """
    deadline = time.monotonic() + timeout_seconds
    while True:
        try:
            backups = fsx_client.describe_backups(BackupIds=[backup_id]).get("Backups", [])
        except fsx_client.exceptions.BackupNotFound:
            backups = []
        if not backups:
            raise ResourceNotFoundError("backup", backup_id, "describe_backups returned no backup while waiting for it")

        backup = backups[0]
        state = backup.get("Lifecycle", "")
        if state == BACKUP_AVAILABLE_STATE:
            return backup
        if state == BACKUP_FAILED_STATE:
            reason = backup.get("FailureDetails", {}).get("Message", "no reason given")
            raise RuntimeError(f"Backup {backup_id} failed: {reason}")

        if time.monotonic() >= deadline:
            raise ResourcePollTimeoutError(
                "volume backup",
                backup_id,
                f"{state} ({backup.get('ProgressPercent', 'unknown')}% done after {timeout_seconds}s)",
                hint="The backup is still being created and nothing has been lost. Run 'jd volume show' "
                "to see when it reports 'completed'.",
            )
        time.sleep(poll_interval_seconds)


def describe_backups_by_tags(fsx_client: FSxClient, tag_filters: dict[str, str]) -> list[BackupTypeDef]:
    """Return the user-initiated backups carrying every supplied tag and a volume identity tag.

    DescribeBackups has no tag filter, so tags are matched here.
    """
    filters: list[FilterTypeDef] = [{"Name": "backup-type", "Values": [USER_INITIATED_BACKUP_TYPE]}]
    matched: list[BackupTypeDef] = []
    for page in fsx_client.get_paginator("describe_backups").paginate(Filters=filters):
        for backup in page.get("Backups", []):
            tags = {t.get("Key", ""): t.get("Value", "") for t in backup.get("Tags", [])}
            if VOLUME_IDENTITY_TAG in tags and all(tags.get(k) == v for k, v in tag_filters.items()):
                matched.append(backup)
    return matched


def delete_backup(fsx_client: FSxClient, backup_id: str) -> None:
    """Delete one backup; an already-deleted backup counts as success."""
    try:
        fsx_client.delete_backup(BackupId=backup_id)
    except fsx_client.exceptions.BackupNotFound:
        return
