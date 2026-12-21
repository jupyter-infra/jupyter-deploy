import unittest
from unittest.mock import ANY, Mock, patch

from jupyter_deploy.engine.supervised_execution import NullDisplay
from jupyter_deploy.exceptions import InstructionNotFoundError
from jupyter_deploy.provider.aws.aws_runner import AwsApiRunner, AwsService
from jupyter_deploy.provider.resolved_argdefs import ResolvedInstructionArgument
from jupyter_deploy.provider.resolved_resultdefs import ResolvedInstructionResult


class TestAwsApiRunner(unittest.TestCase):
    def test_init_no_region(self) -> None:
        runner = AwsApiRunner(NullDisplay(), region_name=None)
        self.assertIsNone(runner.region_name)
        self.assertEqual(runner.service_runners, {})

    def test_init_with_region(self) -> None:
        runner = AwsApiRunner(NullDisplay(), region_name="us-west-2")
        self.assertEqual(runner.region_name, "us-west-2")
        self.assertEqual(runner.service_runners, {})

    @patch("jupyter_deploy.provider.aws.aws_runner.AwsSsmRunner")
    def test_execute_instantiate_ssm_runner_and_call_execute(self, mock_ssm_runner_class: Mock) -> None:
        # Setup
        mock_ssm_runner = Mock()
        mock_ssm_runner_class.return_value = mock_ssm_runner

        expected_result = {"result_key": Mock(spec=ResolvedInstructionResult)}
        mock_ssm_runner.execute_instruction.return_value = expected_result

        runner = AwsApiRunner(NullDisplay(), region_name="us-west-2")
        resolved_args: dict[str, ResolvedInstructionArgument] = {"arg1": Mock(spec=ResolvedInstructionArgument)}

        # Execute
        result = runner.execute_instruction(instruction_name="aws.ssm.command", resolved_arguments=resolved_args)

        # Assert
        mock_ssm_runner_class.assert_called_once_with(ANY, region_name="us-west-2")
        mock_ssm_runner.execute_instruction.assert_called_once_with(
            instruction_name="command", resolved_arguments=resolved_args
        )
        self.assertEqual(result, expected_result)

    @patch("jupyter_deploy.provider.aws.aws_runner.AwsEc2Runner")
    def test_execute_instantiate_ec2_runner_and_call_execute(self, mock_ec2_runner_class: Mock) -> None:
        # Setup
        mock_ec2_runner = Mock()
        mock_ec2_runner_class.return_value = mock_ec2_runner

        expected_result = {"result_key": Mock(spec=ResolvedInstructionResult)}
        mock_ec2_runner.execute_instruction.return_value = expected_result

        runner = AwsApiRunner(NullDisplay(), region_name="us-west-2")
        resolved_args: dict[str, ResolvedInstructionArgument] = {"arg1": Mock(spec=ResolvedInstructionArgument)}

        # Execute
        result = runner.execute_instruction(instruction_name="aws.ec2.start-instance", resolved_arguments=resolved_args)

        # Assert
        mock_ec2_runner_class.assert_called_once_with(ANY, region_name="us-west-2")
        mock_ec2_runner.execute_instruction.assert_called_once_with(
            instruction_name="start-instance", resolved_arguments=resolved_args
        )
        self.assertEqual(result, expected_result)

    @patch("jupyter_deploy.provider.aws.aws_runner.AwsEksRunner")
    def test_execute_instantiate_eks_runner_and_call_execute(self, mock_eks_runner_class: Mock) -> None:
        mock_eks_runner = Mock()
        mock_eks_runner_class.return_value = mock_eks_runner

        expected_result = {"result_key": Mock(spec=ResolvedInstructionResult)}
        mock_eks_runner.execute_instruction.return_value = expected_result

        runner = AwsApiRunner(NullDisplay(), region_name="us-west-2")
        resolved_args: dict[str, ResolvedInstructionArgument] = {"arg1": Mock(spec=ResolvedInstructionArgument)}

        result = runner.execute_instruction(
            instruction_name="aws.eks.describe-cluster", resolved_arguments=resolved_args
        )

        mock_eks_runner_class.assert_called_once_with(ANY, region_name="us-west-2")
        mock_eks_runner.execute_instruction.assert_called_once_with(
            instruction_name="describe-cluster", resolved_arguments=resolved_args
        )
        self.assertEqual(result, expected_result)

    @patch("jupyter_deploy.provider.aws.aws_runner.AwsSecretsManagerRunner")
    def test_execute_instantiate_secretsmanager_runner_and_call_execute(self, mock_sm_runner_class: Mock) -> None:
        mock_sm_runner = Mock()
        mock_sm_runner_class.return_value = mock_sm_runner

        expected_result = {"result_key": Mock(spec=ResolvedInstructionResult)}
        mock_sm_runner.execute_instruction.return_value = expected_result

        runner = AwsApiRunner(NullDisplay(), region_name="us-west-2")
        resolved_args: dict[str, ResolvedInstructionArgument] = {"arg1": Mock(spec=ResolvedInstructionArgument)}

        result = runner.execute_instruction(
            instruction_name="aws.secretsmanager.get-secret-value", resolved_arguments=resolved_args
        )

        mock_sm_runner_class.assert_called_once_with(ANY, region_name="us-west-2")
        mock_sm_runner.execute_instruction.assert_called_once_with(
            instruction_name="get-secret-value", resolved_arguments=resolved_args
        )
        self.assertEqual(result, expected_result)

    @patch("jupyter_deploy.provider.aws.aws_runner.AwsEcrRunner")
    def test_execute_instantiate_ecr_runner_and_call_execute(self, mock_ecr_runner_class: Mock) -> None:
        mock_ecr_runner = Mock()
        mock_ecr_runner_class.return_value = mock_ecr_runner

        expected_result = {"result_key": Mock(spec=ResolvedInstructionResult)}
        mock_ecr_runner.execute_instruction.return_value = expected_result

        runner = AwsApiRunner(NullDisplay(), region_name="us-west-2")
        resolved_args: dict[str, ResolvedInstructionArgument] = {"arg1": Mock(spec=ResolvedInstructionArgument)}

        result = runner.execute_instruction(
            instruction_name="aws.ecr.describe-repository", resolved_arguments=resolved_args
        )

        mock_ecr_runner_class.assert_called_once_with(ANY, region_name="us-west-2")
        mock_ecr_runner.execute_instruction.assert_called_once_with(
            instruction_name="describe-repository", resolved_arguments=resolved_args
        )
        self.assertEqual(result, expected_result)

    @patch("jupyter_deploy.provider.aws.aws_runner.AwsInspectorRunner")
    def test_execute_instantiate_inspector_runner_and_call_execute(self, mock_inspector_runner_class: Mock) -> None:
        mock_inspector_runner = Mock()
        mock_inspector_runner_class.return_value = mock_inspector_runner

        expected_result = {"result_key": Mock(spec=ResolvedInstructionResult)}
        mock_inspector_runner.execute_instruction.return_value = expected_result

        runner = AwsApiRunner(NullDisplay(), region_name="us-west-2")
        resolved_args: dict[str, ResolvedInstructionArgument] = {"arg1": Mock(spec=ResolvedInstructionArgument)}

        result = runner.execute_instruction(
            instruction_name="aws.inspector2.list-vulnerabilities", resolved_arguments=resolved_args
        )

        mock_inspector_runner_class.assert_called_once_with(ANY, region_name="us-west-2")
        mock_inspector_runner.execute_instruction.assert_called_once_with(
            instruction_name="list-vulnerabilities", resolved_arguments=resolved_args
        )
        self.assertEqual(result, expected_result)

    @patch("jupyter_deploy.provider.aws.aws_runner.AwsSsmRunner")
    def test_execute_recycle_service_runner(self, mock_ssm_runner_class: Mock) -> None:
        # Setup
        mock_ssm_runner = Mock()
        mock_ssm_runner_class.return_value = mock_ssm_runner

        runner = AwsApiRunner(NullDisplay(), region_name="us-west-2")
        resolved_args: dict[str, ResolvedInstructionArgument] = {"arg1": Mock(spec=ResolvedInstructionArgument)}

        # Execute first instruction
        runner.execute_instruction(instruction_name="aws.ssm.command1", resolved_arguments=resolved_args)

        # Execute second instruction
        runner.execute_instruction(instruction_name="aws.ssm.command2", resolved_arguments=resolved_args)

        # Assert
        mock_ssm_runner_class.assert_called_once_with(ANY, region_name="us-west-2")
        self.assertEqual(mock_ssm_runner.execute_instruction.call_count, 2)
        self.assertEqual(len(runner.service_runners), 1)
        self.assertIn(AwsService.SSM, runner.service_runners)
        self.assertEqual(runner.service_runners[AwsService.SSM], mock_ssm_runner)

    def test_execute_raise_not_implemented_error_on_unmatches_service(self) -> None:
        # Setup
        runner = AwsApiRunner(NullDisplay(), region_name="us-west-2")
        resolved_args: dict[str, ResolvedInstructionArgument] = {"arg1": Mock(spec=ResolvedInstructionArgument)}

        # Execute and Assert
        with self.assertRaises(InstructionNotFoundError) as context:
            runner.execute_instruction(instruction_name="aws.unknown-service.command", resolved_arguments=resolved_args)

        self.assertIn("unknown-service", str(context.exception))

    def test_execute_raise_value_error_on_invalid_instruction_name(self) -> None:
        # Setup
        runner = AwsApiRunner(NullDisplay(), region_name="us-west-2")
        resolved_args: dict[str, ResolvedInstructionArgument] = {"arg1": Mock(spec=ResolvedInstructionArgument)}

        # Test cases for invalid instruction names
        invalid_instructions = [
            "",
            "..",
            "aws",  # Missing service and instruction
            "aws.",  # Missing service and instruction
            "aws.ssm.",  # Missing instruction
            "aws.ssm....",  # Missing instruction
        ]

        for invalid_instruction in invalid_instructions:
            with self.subTest(invalid_instruction=invalid_instruction):
                # Execute and Assert
                with self.assertRaises(ValueError) as context:
                    runner.execute_instruction(instruction_name=invalid_instruction, resolved_arguments=resolved_args)

                self.assertIn(invalid_instruction, str(context.exception))


class TestAwsApiRunnerStorageServices(unittest.TestCase):
    def _dispatch(self, runner_class: str, instruction: str) -> None:
        with patch(f"jupyter_deploy.provider.aws.aws_runner.{runner_class}") as runner_cls:
            service_runner = Mock()
            runner_cls.return_value = service_runner
            expected = {"result_key": Mock(spec=ResolvedInstructionResult)}
            service_runner.execute_instruction.return_value = expected
            resolved_args: dict[str, ResolvedInstructionArgument] = {"arg1": Mock(spec=ResolvedInstructionArgument)}

            result = AwsApiRunner(NullDisplay(), region_name="us-west-2").execute_instruction(
                instruction_name=instruction, resolved_arguments=resolved_args
            )

            runner_cls.assert_called_once_with(ANY, region_name="us-west-2")
            service_runner.execute_instruction.assert_called_once_with(
                instruction_name=instruction.split(".", 2)[2], resolved_arguments=resolved_args
            )
            self.assertEqual(result, expected)

    def test_fsx_instructions_go_to_the_fsx_runner(self) -> None:
        self._dispatch("AwsFsxRunner", "aws.fsx.create-backup")

    def test_s3_instructions_go_to_the_s3_runner(self) -> None:
        self._dispatch("AwsS3Runner", "aws.s3.describe-buckets")

    def test_s3files_instructions_go_to_the_s3files_runner(self) -> None:
        self._dispatch("AwsS3FilesRunner", "aws.s3files.describe-file-systems")

    def test_the_services_are_declared(self) -> None:
        self.assertEqual({AwsService.FSX, AwsService.S3, AwsService.S3FILES}, {"fsx", "s3", "s3files"})
