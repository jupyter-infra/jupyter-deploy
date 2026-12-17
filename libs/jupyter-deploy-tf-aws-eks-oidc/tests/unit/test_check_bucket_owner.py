import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from jupyter_deploy_tf_aws_eks_oidc.template import TEMPLATE_PATH

SCRIPT = TEMPLATE_PATH / "engine" / "local-check-bucket-owner.sh"

# Stands in for the AWS CLI: records its arguments, answers as HeadBucket would.
FAKE_AWS = """#!/bin/bash
echo "$@" > "$(dirname "$0")/args"
if [ "$FAKE_HEAD_BUCKET" = "ok" ]; then echo "${FAKE_BUCKET_REGION:-us-west-2}"; exit 0; fi
echo "An error occurred (403) when calling the HeadBucket operation: Forbidden" >&2
exit 254
"""


class TestCheckBucketOwner(unittest.TestCase):
    """The plan-time owner check of external buckets."""

    def setUp(self) -> None:
        self.bin = tempfile.TemporaryDirectory()
        fake = Path(self.bin.name) / "aws"
        fake.write_text(FAKE_AWS)
        fake.chmod(0o755)

    def tearDown(self) -> None:
        self.bin.cleanup()

    def _run(self, head_bucket: str, bucket_region: str = "us-west-2") -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["/bin/bash", str(SCRIPT), "acme-datasets", "111122223333", "us-west-2"],
            capture_output=True,
            text=True,
            check=False,
            env={
                **os.environ,
                "PATH": f"{self.bin.name}:{os.environ['PATH']}",
                "FAKE_HEAD_BUCKET": head_bucket,
                "FAKE_BUCKET_REGION": bucket_region,
            },
        )

    def test_a_bucket_of_the_expected_owner_passes(self) -> None:
        result = self._run("ok")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"bucket": "acme-datasets", "owner": "111122223333"})

    def test_the_owner_is_sent_with_the_request(self) -> None:
        self._run("ok")
        args = (Path(self.bin.name) / "args").read_text().split()
        self.assertEqual(args[args.index("--expected-bucket-owner") + 1], "111122223333")
        self.assertEqual(args[args.index("--bucket") + 1], "acme-datasets")

    def test_a_bucket_of_another_owner_fails_and_names_both_causes(self) -> None:
        result = self._run("forbidden")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("not owned by the account 111122223333", result.stderr)
        self.assertIn("cannot read it", result.stderr)
        self.assertIn("Forbidden", result.stderr)

    def test_a_bucket_in_another_region_fails_and_names_both_regions(self) -> None:
        result = self._run("ok", bucket_region="eu-west-1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("is in eu-west-1, not in the cluster's region us-west-2", result.stderr)
