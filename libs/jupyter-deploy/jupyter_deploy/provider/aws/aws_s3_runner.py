import json
from enum import Enum

import boto3
from mypy_boto3_s3.client import S3Client

from jupyter_deploy.api.aws.s3 import s3_bucket
from jupyter_deploy.engine.supervised_execution import DisplayManager
from jupyter_deploy.exceptions import InstructionNotFoundError
from jupyter_deploy.provider.aws.aws_efs_runner import ELASTIC_CAPACITY, REGIONAL_ZONE
from jupyter_deploy.provider.aws.aws_s3files_runner import BACKUP_NOT_SUPPORTED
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

BUCKET_AVAILABLE_STATE = "available"
# A bucket the deployment declares but cannot reach: deleted out of band, or its policy locks the caller out.
BUCKET_MISSING_STATE = "missing"


class AwsS3Instruction(str, Enum):
    """AWS S3 instructions accessible from manifest.commands[].sequence[].api-name."""

    DESCRIBE_BUCKETS = "describe-buckets"


class AwsS3Runner(InstructionRunner):
    """Runner class for AWS S3 service API instructions."""

    client: S3Client

    def __init__(self, display_manager: DisplayManager, region_name: str | None) -> None:
        """Instantiates the S3 boto3 client."""
        super().__init__(display_manager)
        self.client: S3Client = boto3.client("s3", region_name=region_name)

    def _describe_buckets(
        self,
        resolved_arguments: dict[str, ResolvedInstructionArgument],
    ) -> dict[str, ResolvedInstructionResult]:
        raw_names = require_arg(resolved_arguments, "bucket_names", StrResolvedInstructionArgument).value
        bucket_names = [name.strip() for name in raw_names.split(",") if name.strip()]
        # JSON map of bucket name => the account that must own it; a bucket it omits is not checked.
        raw_owners = retrieve_optional_arg(
            resolved_arguments, "bucket_owners", StrResolvedInstructionArgument, "{}"
        ).value
        owners = json.loads(raw_owners or "{}")
        if not isinstance(owners, dict):
            owners = {}

        # A bucket is the volume: its name is its id. Unlike a file system, a bucket the template creates
        # is reported even when gone, as `missing`, since nothing else would say so.
        entries = [
            {
                "volume_id": name,
                "zone": REGIONAL_ZONE,
                "capacity": ELASTIC_CAPACITY,
                "backup_id": BACKUP_NOT_SUPPORTED,
                "volume_type": "s3",
                "state": (
                    BUCKET_AVAILABLE_STATE
                    if s3_bucket.bucket_exists(self.client, name, str(owners.get(name, "")))
                    else BUCKET_MISSING_STATE
                ),
                # S3 encrypts every object at rest (SSE-S3 at minimum) since January 2023 and it can't be
                # turned off, so no call is needed to know it.
                "encrypted": True,
            }
            for name in bucket_names
        ]
        return {"Buckets": StrResolvedInstructionResult(result_name="Buckets", value=json.dumps(entries))}

    def execute_instruction(
        self,
        instruction_name: str,
        resolved_arguments: dict[str, ResolvedInstructionArgument],
    ) -> dict[str, ResolvedInstructionResult]:
        if instruction_name == AwsS3Instruction.DESCRIBE_BUCKETS:
            return self._describe_buckets(resolved_arguments=resolved_arguments)

        raise InstructionNotFoundError(f"No execution implementation for command: 'aws.s3.{instruction_name}'")
