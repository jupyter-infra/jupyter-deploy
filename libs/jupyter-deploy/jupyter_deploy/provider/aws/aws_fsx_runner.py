import json
from datetime import datetime
from enum import Enum

import boto3
from mypy_boto3_fsx.client import FSxClient
from mypy_boto3_fsx.literals import BackupLifecycleType
from mypy_boto3_fsx.type_defs import BackupTypeDef

from jupyter_deploy.api.aws.fsx import fsx_file_system
from jupyter_deploy.engine.supervised_execution import DisplayManager
from jupyter_deploy.exceptions import InstructionNotFoundError
from jupyter_deploy.provider.instruction_runner import InstructionRunner
from jupyter_deploy.provider.resolved_argdefs import (
    ResolvedInstructionArgument,
    StrResolvedInstructionArgument,
    require_arg,
    retrieve_optional_arg,
)
from jupyter_deploy.provider.resolved_resultdefs import (
    ResolvedInstructionResult,
    StrResolvedInstructionResult,
)

# FSx backup lifecycles mapped to the backup states core speaks, the same words as an EBS snapshot's:
# only a `completed` backup can seed a file system.
_BACKUP_STATES: dict[BackupLifecycleType, str] = {
    "AVAILABLE": "completed",
    "CREATING": "pending",
    "TRANSFERRING": "pending",
    "PENDING": "pending",
    "COPYING": "pending",
    "FAILED": "error",
    "DELETED": "deleted",
}


def _backup_state(lifecycle: BackupLifecycleType | None) -> str:
    if lifecycle is None:
        return ""
    return _BACKUP_STATES.get(lifecycle, lifecycle.lower())


def _tag_args(resolved_arguments: dict[str, ResolvedInstructionArgument], prefix: str) -> dict[str, str]:
    """Collect `<prefix><key>=<value>` instruction arguments into a tag map; the template names the keys."""
    tags: dict[str, str] = {}
    for arg_name, arg in resolved_arguments.items():
        if arg_name.startswith(prefix) and isinstance(arg, StrResolvedInstructionArgument):
            key = arg_name.removeprefix(prefix)
            if key and arg.value:
                tags[key] = arg.value
    return tags


def _isoformat_or_empty(value: datetime | None) -> str:
    return value.isoformat() if value is not None else ""


def _backup_entry(backup: BackupTypeDef) -> dict[str, str]:
    tags = {t.get("Key", ""): t.get("Value", "") for t in backup.get("Tags", [])}
    return {
        "backup_id": backup.get("BackupId", ""),
        "volume_id": backup.get("FileSystem", {}).get("FileSystemId", ""),
        "state": _backup_state(backup.get("Lifecycle")),
        "created_at": _isoformat_or_empty(backup.get("CreationTime")),
        "volume_name": tags.get(fsx_file_system.VOLUME_IDENTITY_TAG, ""),
    }


class AwsFsxInstruction(str, Enum):
    """AWS FSx instructions accessible from manifest.commands[].sequence[].api-name."""

    DESCRIBE_FILE_SYSTEMS = "describe-file-systems"
    CREATE_BACKUP = "create-backup"
    WAIT_BACKUP_AVAILABLE = "wait-backup-available"
    DESCRIBE_BACKUPS = "describe-backups"
    DELETE_BACKUP = "delete-backup"


class AwsFsxRunner(InstructionRunner):
    """Runner class for AWS FSx service API instructions."""

    client: FSxClient

    def __init__(self, display_manager: DisplayManager, region_name: str | None) -> None:
        """Instantiates the FSx boto3 client."""
        super().__init__(display_manager)
        self.client: FSxClient = boto3.client("fsx", region_name=region_name)

    def _describe_file_systems(
        self,
        resolved_arguments: dict[str, ResolvedInstructionArgument],
    ) -> dict[str, ResolvedInstructionResult]:
        raw_ids = require_arg(resolved_arguments, "file_system_ids", StrResolvedInstructionArgument).value
        file_system_ids = [fs_id.strip() for fs_id in raw_ids.split(",") if fs_id.strip()]

        # An FSx file system reports its subnets, not its zone: the manifest chains an EC2 subnet lookup
        # before this step and passes its subnet -> zone map; without it the zone is left blank.
        raw_zones = retrieve_optional_arg(
            resolved_arguments, "subnet_zones", StrResolvedInstructionArgument, "{}"
        ).value
        zones = json.loads(raw_zones or "{}")
        if not isinstance(zones, dict):
            zones = {}

        described = fsx_file_system.describe_file_systems_allow_missing(self.client, file_system_ids=file_system_ids)

        # The provider-neutral fields of the block-volume and EFS listings, joined by volume_id in core.
        # A Lustre file system is single-zone and provisioned, so unlike EFS it has a zone and a capacity.
        entries = []
        for fs in described:
            subnet_ids = fs.get("SubnetIds", [])
            capacity = fs.get("StorageCapacity")
            entries.append(
                {
                    "volume_id": fs.get("FileSystemId", ""),
                    "zone": ", ".join(str(zones[s]) for s in subnet_ids if zones.get(s)),
                    "volume_type": fs.get("LustreConfiguration", {}).get("DeploymentType", ""),
                    "state": fs.get("Lifecycle", "").lower(),
                    "encrypted": bool(fs.get("KmsKeyId")),
                    **({"capacity": f"{capacity}Gi"} if capacity is not None else {}),
                }
            )
        return {"FileSystems": StrResolvedInstructionResult(result_name="FileSystems", value=json.dumps(entries))}

    def _create_backup(
        self,
        resolved_arguments: dict[str, ResolvedInstructionArgument],
    ) -> dict[str, ResolvedInstructionResult]:
        file_system_id = require_arg(resolved_arguments, "file_system_id", StrResolvedInstructionArgument).value
        volume_name = require_arg(resolved_arguments, "volume_name", StrResolvedInstructionArgument).value
        tags = {**_tag_args(resolved_arguments, "tag_"), fsx_file_system.VOLUME_IDENTITY_TAG: volume_name}

        self.display_manager.info(f"Creating backup of volume: {volume_name} ({file_system_id})")
        backup = fsx_file_system.create_backup(self.client, file_system_id=file_system_id, tags=tags)
        backup_id = backup.get("BackupId", "")
        self.display_manager.info(f"Created backup: {backup_id}")

        return {
            "BackupId": StrResolvedInstructionResult(result_name="BackupId", value=backup_id),
            "State": StrResolvedInstructionResult(result_name="State", value=_backup_state(backup.get("Lifecycle"))),
        }

    def _wait_backup_available(
        self,
        resolved_arguments: dict[str, ResolvedInstructionArgument],
    ) -> dict[str, ResolvedInstructionResult]:
        backup_id = require_arg(resolved_arguments, "backup_id", StrResolvedInstructionArgument).value

        self.display_manager.info(f"Waiting for backup {backup_id} to complete...")
        backup = fsx_file_system.wait_backup_available(self.client, backup_id=backup_id)
        self.display_manager.info(f"Backup complete: {backup_id}")

        return {
            "BackupId": StrResolvedInstructionResult(result_name="BackupId", value=backup_id),
            "State": StrResolvedInstructionResult(result_name="State", value=_backup_state(backup.get("Lifecycle"))),
        }

    def _describe_backups(
        self,
        resolved_arguments: dict[str, ResolvedInstructionArgument],
    ) -> dict[str, ResolvedInstructionResult]:
        tag_filters = _tag_args(resolved_arguments, "filter_")
        backups = fsx_file_system.describe_backups_by_tags(self.client, tag_filters=tag_filters)
        return {
            "Backups": StrResolvedInstructionResult(
                result_name="Backups", value=json.dumps([_backup_entry(b) for b in backups])
            )
        }

    def _delete_backup(
        self,
        resolved_arguments: dict[str, ResolvedInstructionArgument],
    ) -> dict[str, ResolvedInstructionResult]:
        backup_id = require_arg(resolved_arguments, "backup_id", StrResolvedInstructionArgument).value

        self.display_manager.info(f"Deleting superseded backup: {backup_id}")
        fsx_file_system.delete_backup(self.client, backup_id=backup_id)

        return {"BackupId": StrResolvedInstructionResult(result_name="BackupId", value=backup_id)}

    def execute_instruction(
        self,
        instruction_name: str,
        resolved_arguments: dict[str, ResolvedInstructionArgument],
    ) -> dict[str, ResolvedInstructionResult]:
        if instruction_name == AwsFsxInstruction.DESCRIBE_FILE_SYSTEMS:
            return self._describe_file_systems(resolved_arguments=resolved_arguments)
        if instruction_name == AwsFsxInstruction.CREATE_BACKUP:
            return self._create_backup(resolved_arguments=resolved_arguments)
        if instruction_name == AwsFsxInstruction.WAIT_BACKUP_AVAILABLE:
            return self._wait_backup_available(resolved_arguments=resolved_arguments)
        if instruction_name == AwsFsxInstruction.DESCRIBE_BACKUPS:
            return self._describe_backups(resolved_arguments=resolved_arguments)
        if instruction_name == AwsFsxInstruction.DELETE_BACKUP:
            return self._delete_backup(resolved_arguments=resolved_arguments)

        raise InstructionNotFoundError(f"No execution implementation for command: 'aws.fsx.{instruction_name}'")
