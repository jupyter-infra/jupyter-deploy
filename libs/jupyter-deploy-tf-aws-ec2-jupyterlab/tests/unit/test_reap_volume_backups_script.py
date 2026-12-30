"""Pin which volume backups the destroy-time reaper deletes: everything but a persisted volume's.

The script is the `reap_volume_backups` destroy provisioner, rendered from the module's HCL, run as-is
with `aws` stubbed on PATH. Deleting a snapshot cannot be undone, so this runs the script rather than
reading it.
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from jupyter_deploy.engine.terraform.tf_varfiles import parse_dot_tfvars_to_dict

from jupyter_deploy_tf_aws_ec2_jupyterlab.template import TEMPLATE_PATH

_VOLUMES_MAIN_TF = TEMPLATE_PATH / "engine" / "modules" / "volumes" / "main.tf"
_DEPLOYMENT_ID = "abcd1234"
_REGION = "us-west-2"

# Fake `aws` CLI, written to `<tmpdir>/bin/aws` and put first on PATH so every `aws ec2 <subcommand>`
# call in the reaper script lands here instead of AWS; nothing real is ever listed or deleted.
# `{root}` is replaced with the test's tmpdir, where each test writes the files the stub reads:
# - `describe-snapshots` prints the rows of `snapshots`: the deployment's backups, as
#   `<snapshot-id> <volume-id> <VolumeName tag>`.
# - `describe-volumes` prints the rows of `persisted`: the volumes tagged `Persist=true`, as
#   `<volume-id> <VolumeName tag>`; while `describe-volumes-fails` exists, it fails like the real CLI
#   does on an API error instead (stderr message, exit 254).
# - `delete-snapshot` records its `--snapshot-id` in `deleted`, which the tests assert on.
# Rows mimic `--output text`: tab-separated, `None` for an absent VolumeName tag.
AWS_STUB = """#!/bin/bash
case "$2" in
  describe-snapshots) cat "{root}/snapshots" ;;
  describe-volumes)
    if [ -f "{root}/describe-volumes-fails" ]; then
      echo "An error occurred (UnauthorizedOperation)" >&2
      exit 254
    fi
    cat "{root}/persisted"
    ;;
  delete-snapshot)
    while [ $# -gt 0 ]; do
      if [ "$1" = "--snapshot-id" ]; then echo "$2" >> "{root}/deleted"; fi
      shift
    done
    ;;
esac
"""


def _reaper_script() -> str:
    module = parse_dot_tfvars_to_dict(_VOLUMES_MAIN_TF.read_text())
    (reaper,) = [
        block["null_resource"]["reap_volume_backups"]
        for block in module["resource"]
        if "reap_volume_backups" in block.get("null_resource", {})
    ]
    command = str(reaper["provisioner"][0]["local-exec"]["command"])
    return command.replace("${self.triggers.region}", _REGION).replace("${self.triggers.deployment_id}", _DEPLOYMENT_ID)


class TestReapVolumeBackups(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        (self.root / "bin").mkdir()
        stub = self.root / "bin" / "aws"
        stub.write_text(AWS_STUB.replace("{root}", str(self.root)))
        stub.chmod(0o755)
        self.script = self.root / "reap.sh"
        self.script.write_text(_reaper_script())
        self._write_rows("snapshots")
        self._write_rows("persisted")

    def _write_rows(self, name: str, *rows: tuple[str, ...]) -> None:
        (self.root / name).write_text("".join("\t".join(row) + "\n" for row in rows))

    def _run(self) -> int:
        env = {**os.environ, "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}"}
        return subprocess.run(["bash", str(self.script)], env=env, capture_output=True, check=False).returncode

    def _deleted(self) -> list[str]:
        deleted = self.root / "deleted"
        return deleted.read_text().split() if deleted.exists() else []

    def test_keeps_the_backup_of_a_persisted_volume(self) -> None:
        self._write_rows("snapshots", ("snap-kept", "vol-data", "home/data"))
        self._write_rows("persisted", ("vol-data", "home/data"))

        self.assertEqual(self._run(), 0)
        self.assertEqual(self._deleted(), [])

    def test_keeps_a_backup_taken_before_a_zone_swap_replaced_the_persisted_volume(self) -> None:
        self._write_rows("snapshots", ("snap-before-swap", "vol-old", "home/data"))
        self._write_rows("persisted", ("vol-new", "home/data"))

        self.assertEqual(self._run(), 0)
        self.assertEqual(self._deleted(), [])

    def test_deletes_the_backups_of_volumes_that_are_not_persisted(self) -> None:
        self._write_rows(
            "snapshots",
            ("snap-home", "vol-home", "home"),
            ("snap-scratch", "vol-scratch", "home/scratch"),
            ("snap-untagged", "vol-untagged", "None"),
            ("snap-kept", "vol-data", "home/data"),
        )
        self._write_rows("persisted", ("vol-data", "home/data"))

        self.assertEqual(self._run(), 0)
        self.assertEqual(sorted(self._deleted()), ["snap-home", "snap-scratch", "snap-untagged"])

    def test_deletes_nothing_when_the_persisted_volumes_cannot_be_listed(self) -> None:
        self._write_rows("snapshots", ("snap-kept", "vol-data", "home/data"), ("snap-home", "vol-home", "home"))
        (self.root / "describe-volumes-fails").touch()

        self.assertNotEqual(self._run(), 0)
        self.assertEqual(self._deleted(), [])
