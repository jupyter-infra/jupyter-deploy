import unittest

from jupyter_deploy.engine.terraform.tf_varfiles import parse_dot_tfvars_to_dict

from jupyter_deploy_tf_aws_ec2_jupyterlab.template import TEMPLATE_PATH


class TestStoppedInstanceIsNotReplaced(unittest.TestCase):
    def test_public_ip_drift_is_ignored(self) -> None:
        main_tf = parse_dot_tfvars_to_dict(
            (TEMPLATE_PATH / "engine" / "modules" / "ec2_instance" / "main.tf").read_text()
        )
        instance = next(r["aws_instance"]["ec2_jupyter_server"] for r in main_tf["resource"] if "aws_instance" in r)
        (lifecycle,) = instance["lifecycle"]

        self.assertTrue(instance["associate_public_ip_address"])
        self.assertIn("associate_public_ip_address", str(lifecycle["ignore_changes"]))
