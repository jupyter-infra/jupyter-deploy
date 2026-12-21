from enum import Enum

from jupyter_deploy.engine.supervised_execution import DisplayManager
from jupyter_deploy.exceptions import InstructionNotFoundError
from jupyter_deploy.provider.aws.aws_ec2_runner import AwsEc2Runner
from jupyter_deploy.provider.aws.aws_ecr_runner import AwsEcrRunner
from jupyter_deploy.provider.aws.aws_efs_runner import AwsEfsRunner
from jupyter_deploy.provider.aws.aws_eks_runner import AwsEksRunner
from jupyter_deploy.provider.aws.aws_elbv2_runner import AwsElbv2Runner
from jupyter_deploy.provider.aws.aws_error_handler import aws_error_context_manager
from jupyter_deploy.provider.aws.aws_fsx_runner import AwsFsxRunner
from jupyter_deploy.provider.aws.aws_inspector_runner import AwsInspectorRunner
from jupyter_deploy.provider.aws.aws_s3_runner import AwsS3Runner
from jupyter_deploy.provider.aws.aws_s3files_runner import AwsS3FilesRunner
from jupyter_deploy.provider.aws.aws_secretsmanager_runner import AwsSecretsManagerRunner
from jupyter_deploy.provider.aws.aws_ssm_runner import AwsSsmRunner
from jupyter_deploy.provider.aws.aws_sts_runner import AwsStsRunner
from jupyter_deploy.provider.instruction_runner import InstructionRunner
from jupyter_deploy.provider.resolved_argdefs import ResolvedInstructionArgument
from jupyter_deploy.provider.resolved_resultdefs import ResolvedInstructionResult


class AwsService(str, Enum):
    """AWS services mapped to jupyter-deploy instructions."""

    EC2 = "ec2"
    ECR = "ecr"
    EFS = "efs"
    EKS = "eks"
    ELBV2 = "elbv2"
    FSX = "fsx"
    INSPECTOR2 = "inspector2"
    S3 = "s3"
    S3FILES = "s3files"
    SECRETSMANAGER = "secretsmanager"
    SSM = "ssm"
    STS = "sts"


class AwsApiRunner(InstructionRunner):
    """Wrapper class to provide access to AWS APIs.

    Requires the user to install jupyter-deploy[aws].
    """

    def __init__(self, display_manager: DisplayManager, region_name: str | None) -> None:
        """Instantiate the map of AWS services runner."""
        super().__init__(display_manager)
        self.region_name = region_name
        self.service_runners: dict[str, InstructionRunner] = {}

    @staticmethod
    def _get_service_and_sub_instruction_name(instruction_name: str) -> tuple[str, str]:
        """Return a tuple of service-name, instruction-name."""
        # expect aws.<service-name>.<instruction>

        parts = instruction_name.split(".")

        if len(parts) < 2 or not parts[1] or not parts[2]:
            raise ValueError(
                f"Invalid instruction: {instruction_name}; should be of the form aws.service-name.instruction-name"
            )
        return parts[1], ".".join(parts[2:])

    def _get_service_runner(self, service_name: str) -> InstructionRunner:
        service_runner = self.service_runners.get(service_name)

        if service_runner:
            return service_runner

        if service_name == AwsService.SSM:
            service_runner = AwsSsmRunner(self.display_manager, region_name=self.region_name)
            self.service_runners[service_name] = service_runner
            return service_runner
        elif service_name == AwsService.EC2:
            service_runner = AwsEc2Runner(self.display_manager, region_name=self.region_name)
            self.service_runners[service_name] = service_runner
            return service_runner
        elif service_name == AwsService.ECR:
            service_runner = AwsEcrRunner(self.display_manager, region_name=self.region_name)
            self.service_runners[service_name] = service_runner
            return service_runner
        elif service_name == AwsService.EFS:
            service_runner = AwsEfsRunner(self.display_manager, region_name=self.region_name)
            self.service_runners[service_name] = service_runner
            return service_runner
        elif service_name == AwsService.EKS:
            service_runner = AwsEksRunner(self.display_manager, region_name=self.region_name)
            self.service_runners[service_name] = service_runner
            return service_runner
        elif service_name == AwsService.ELBV2:
            service_runner = AwsElbv2Runner(self.display_manager, region_name=self.region_name)
            self.service_runners[service_name] = service_runner
            return service_runner
        elif service_name == AwsService.FSX:
            service_runner = AwsFsxRunner(self.display_manager, region_name=self.region_name)
            self.service_runners[service_name] = service_runner
            return service_runner
        elif service_name == AwsService.S3:
            service_runner = AwsS3Runner(self.display_manager, region_name=self.region_name)
            self.service_runners[service_name] = service_runner
            return service_runner
        elif service_name == AwsService.S3FILES:
            service_runner = AwsS3FilesRunner(self.display_manager, region_name=self.region_name)
            self.service_runners[service_name] = service_runner
            return service_runner
        elif service_name == AwsService.INSPECTOR2:
            service_runner = AwsInspectorRunner(self.display_manager, region_name=self.region_name)
            self.service_runners[service_name] = service_runner
            return service_runner
        elif service_name == AwsService.SECRETSMANAGER:
            service_runner = AwsSecretsManagerRunner(self.display_manager, region_name=self.region_name)
            self.service_runners[service_name] = service_runner
            return service_runner
        elif service_name == AwsService.STS:
            service_runner = AwsStsRunner(self.display_manager, region_name=self.region_name)
            self.service_runners[service_name] = service_runner
            return service_runner

        raise InstructionNotFoundError(f"Unrecognized AWS service name: '{service_name}'")

    def execute_instruction(
        self,
        instruction_name: str,
        resolved_arguments: dict[str, ResolvedInstructionArgument],
    ) -> dict[str, ResolvedInstructionResult]:
        with aws_error_context_manager():
            service_name, sub_instruction_name = AwsApiRunner._get_service_and_sub_instruction_name(instruction_name)
            service_runner = self._get_service_runner(service_name)
            return service_runner.execute_instruction(
                instruction_name=sub_instruction_name,
                resolved_arguments=resolved_arguments,
            )
