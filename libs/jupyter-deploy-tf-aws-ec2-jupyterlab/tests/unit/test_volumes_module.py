import re
import unittest
from typing import Any

from jupyter_deploy.engine.terraform.tf_varfiles import parse_dot_tfvars_to_dict

from jupyter_deploy_tf_aws_ec2_jupyterlab.template import TEMPLATE_PATH

_ENGINE_PATH = TEMPLATE_PATH / "engine"
_VOLUMES_MAIN_TF = _ENGINE_PATH / "modules" / "volumes" / "main.tf"


def _volumes_module_name() -> str:
    root = parse_dot_tfvars_to_dict((_ENGINE_PATH / "main.tf").read_text())
    (name,) = [
        name for block in root["module"] for name, body in block.items() if body["source"] == "./modules/volumes"
    ]
    return name


def _volumes_module() -> dict[str, Any]:
    return parse_dot_tfvars_to_dict(_VOLUMES_MAIN_TF.read_text())


def _local(module: dict[str, Any], name: str) -> str:
    (value,) = [block[name] for block in module["locals"] if name in block]
    return str(value)


class TestPersistingResourceAddresses(unittest.TestCase):
    """`jd down` passes these addresses to `terraform state rm`, which refuses any that match nothing (#538)."""

    def test_addresses_are_full_state_addresses_of_module_resources(self) -> None:
        module_name = _volumes_module_name()
        module = _volumes_module()
        declared = {
            f"{rtype}.{rname}" for block in module["resource"] for rtype, body in block.items() for rname in body
        }

        for local_name in ("persist_ebs_volumes", "persist_efs_file_systems"):
            with self.subTest(local=local_name):
                match = re.search(r'"module\.([a-z_]+)\.([a-z_0-9]+\.[a-z_0-9]+)\[', _local(module, local_name))
                self.assertIsNotNone(match, f"{local_name} must yield 'module.<name>.<type>.<name>[...]' addresses")
                assert match is not None
                self.assertEqual(match.group(1), module_name)
                self.assertIn(match.group(2), declared)


class TestPersistedVolumeBackups(unittest.TestCase):
    """The backup reaper recognizes a persisted volume by its tags, so the volume must carry them."""

    def test_additional_volumes_carry_the_tags_the_reaper_matches(self) -> None:
        module = _volumes_module()
        (volumes,) = [
            block["aws_ebs_volume"]["additional_volumes"]
            for block in module["resource"]
            if "additional_volumes" in block.get("aws_ebs_volume", {})
        ]
        tags = str(volumes["tags"])
        self.assertIn("VolumeName", tags)
        self.assertIn("Persist", tags)

    def test_reaper_skips_backups_of_persisted_volumes(self) -> None:
        script = _VOLUMES_MAIN_TF.read_text().split('resource "null_resource" "reap_volume_backups"')[1]
        self.assertIn("Name=tag:Persist,Values=true", script)
        self.assertIn('"$KEEP_VOLUME_IDS" == *" $volume_id "*', script)
        self.assertIn('"$KEEP_VOLUME_NAMES" == *" $volume_name "*', script)
