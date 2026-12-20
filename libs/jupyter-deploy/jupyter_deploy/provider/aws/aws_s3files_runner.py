import json
from enum import Enum

import boto3
from mypy_boto3_s3files.client import S3FilesClient

from jupyter_deploy.api.aws.s3files import s3files_file_system
from jupyter_deploy.engine.supervised_execution import DisplayManager
from jupyter_deploy.exceptions import InstructionNotFoundError
from jupyter_deploy.provider.aws.aws_efs_runner import ELASTIC_CAPACITY, REGIONAL_ZONE
from jupyter_deploy.provider.instruction_runner import InstructionRunner
from jupyter_deploy.provider.resolved_argdefs import (
    ResolvedInstructionArgument,
    StrResolvedInstructionArgument,
    require_arg,
)
from jupyter_deploy.provider.resolved_resultdefs import (
    ResolvedInstructionResult,
    StrResolvedInstructionResult,
)

# Reported in place of a backup id for storage `jd volume backup` cannot back up.
BACKUP_NOT_SUPPORTED = "not supported"


class AwsS3FilesInstruction(str, Enum):
    """AWS S3 Files instructions accessible from manifest.commands[].sequence[].api-name."""

    DESCRIBE_FILE_SYSTEMS = "describe-file-systems"


class AwsS3FilesRunner(InstructionRunner):
    """Runner class for AWS S3 Files service API instructions."""

    client: S3FilesClient

    def __init__(self, display_manager: DisplayManager, region_name: str | None) -> None:
        """Instantiates the S3 Files boto3 client."""
        super().__init__(display_manager)
        self.client: S3FilesClient = boto3.client("s3files", region_name=region_name)

    def _describe_file_systems(
        self,
        resolved_arguments: dict[str, ResolvedInstructionArgument],
    ) -> dict[str, ResolvedInstructionResult]:
        raw_ids = require_arg(resolved_arguments, "file_system_ids", StrResolvedInstructionArgument).value
        file_system_ids = [fs_id.strip() for fs_id in raw_ids.split(",") if fs_id.strip()]

        described = s3files_file_system.describe_file_systems_allow_missing(
            self.client, file_system_ids=file_system_ids
        )

        # Regional and elastic like EFS: the data lives in its bucket, always encrypted at rest.
        entries = [
            {
                "volume_id": fs.get("fileSystemId", ""),
                "zone": REGIONAL_ZONE,
                "capacity": ELASTIC_CAPACITY,
                "backup_id": BACKUP_NOT_SUPPORTED,
                "volume_type": "s3files",
                "state": fs.get("status", ""),
                "encrypted": True,
            }
            for fs in described
        ]
        return {"FileSystems": StrResolvedInstructionResult(result_name="FileSystems", value=json.dumps(entries))}

    def execute_instruction(
        self,
        instruction_name: str,
        resolved_arguments: dict[str, ResolvedInstructionArgument],
    ) -> dict[str, ResolvedInstructionResult]:
        if instruction_name == AwsS3FilesInstruction.DESCRIBE_FILE_SYSTEMS:
            return self._describe_file_systems(resolved_arguments=resolved_arguments)

        raise InstructionNotFoundError(f"No execution implementation for command: 'aws.s3files.{instruction_name}'")
