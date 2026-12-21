import json
import unittest
from unittest.mock import Mock, patch

from jupyter_deploy.engine.supervised_execution import NullDisplay
from jupyter_deploy.exceptions import InstructionNotFoundError
from jupyter_deploy.provider.aws.aws_efs_runner import ELASTIC_CAPACITY, REGIONAL_ZONE
from jupyter_deploy.provider.aws.aws_s3_runner import AwsS3Instruction, AwsS3Runner
from jupyter_deploy.provider.aws.aws_s3files_runner import (
    BACKUP_NOT_SUPPORTED,
    AwsS3FilesInstruction,
    AwsS3FilesRunner,
)
from jupyter_deploy.provider.resolved_argdefs import ResolvedInstructionArgument, StrResolvedInstructionArgument


def _arg(name: str, value: str) -> dict[str, ResolvedInstructionArgument]:
    return {name: StrResolvedInstructionArgument(argument_name=name, value=value)}


class TestS3FilesDescribeFileSystems(unittest.TestCase):
    @patch("boto3.client")
    def test_emits_provider_neutral_fields(self, mock_boto: Mock) -> None:
        runner = AwsS3FilesRunner(NullDisplay(), region_name="us-west-2")
        with patch(
            "jupyter_deploy.api.aws.s3files.s3files_file_system.describe_file_systems_allow_missing",
            Mock(return_value=[{"fileSystemId": "fs-1", "status": "misconfigured"}]),
        ):
            results = runner.execute_instruction(
                AwsS3FilesInstruction.DESCRIBE_FILE_SYSTEMS, _arg("file_system_ids", "fs-1")
            )

        entry = json.loads(results["FileSystems"].value)[0]
        self.assertEqual(entry["volume_id"], "fs-1")
        self.assertEqual(entry["state"], "misconfigured")
        self.assertEqual((entry["zone"], entry["capacity"]), (REGIONAL_ZONE, ELASTIC_CAPACITY))
        self.assertEqual(entry["backup_id"], BACKUP_NOT_SUPPORTED)

    @patch("boto3.client")
    def test_unknown_instruction_raises(self, mock_boto: Mock) -> None:
        with self.assertRaises(InstructionNotFoundError):
            AwsS3FilesRunner(NullDisplay(), region_name="us-west-2").execute_instruction("nope", {})


class TestS3DescribeBuckets(unittest.TestCase):
    @patch("boto3.client")
    def test_reports_each_bucket_as_available_or_missing(self, mock_boto: Mock) -> None:
        runner = AwsS3Runner(NullDisplay(), region_name="us-west-2")
        with patch(
            "jupyter_deploy.api.aws.s3.s3_bucket.bucket_exists",
            Mock(side_effect=lambda _client, name, _owner: name == "here"),
        ):
            results = runner.execute_instruction(AwsS3Instruction.DESCRIBE_BUCKETS, _arg("bucket_names", "here, gone"))

        entries = json.loads(results["Buckets"].value)
        self.assertEqual([(e["volume_id"], e["state"]) for e in entries], [("here", "available"), ("gone", "missing")])

    @patch("boto3.client")
    def test_checks_each_bucket_against_its_expected_owner(self, mock_boto: Mock) -> None:
        runner = AwsS3Runner(NullDisplay(), region_name="us-west-2")
        exists: Mock = Mock(return_value=True)
        arguments = {
            **_arg("bucket_names", "mine,unlisted"),
            **_arg("bucket_owners", json.dumps({"mine": "111122223333"})),
        }
        with patch("jupyter_deploy.api.aws.s3.s3_bucket.bucket_exists", exists):
            runner.execute_instruction(AwsS3Instruction.DESCRIBE_BUCKETS, arguments)

        self.assertEqual([c.args[1:] for c in exists.call_args_list], [("mine", "111122223333"), ("unlisted", "")])

    @patch("boto3.client")
    def test_unknown_instruction_raises(self, mock_boto: Mock) -> None:
        with self.assertRaises(InstructionNotFoundError):
            AwsS3Runner(NullDisplay(), region_name="us-west-2").execute_instruction("nope", {})
