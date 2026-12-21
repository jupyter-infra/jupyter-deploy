"""Pin the instance status check: the status it reports, and when it saves the TLS certificates.

A replacement instance restores its certificates from that secret; when the save is skipped it
requests new ones from Let's Encrypt instead, and a few swaps a week exhaust the per-domain limit.
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from jupyter_deploy_tf_aws_ec2_base.template import TEMPLATE_PATH

SCRIPT = TEMPLATE_PATH / "services" / "commands" / "check-status-internal.sh"
SYNC_SCRIPT = TEMPLATE_PATH / "services" / "sync-acme.sh.tftpl"

IN_SERVICE = 0
INITIALIZING = 10
STARTING = 40

# Answers `docker info`, `docker ps` (every container up and healthy) and the Jupyter probe,
# which succeeds only once the test creates the `jupyter-ready` file.
DOCKER_STUB = """#!/bin/bash
case "$1" in
  info) exit 0 ;;
  ps) echo '{"Status": "Up 5 minutes (healthy)"}' ;;
  exec) [ -f "{root}/jupyter-ready" ] ;;
esac
"""

# Records each call; fails while the test keeps an `upload-fails` file around.
UPLOAD_STUB = """#!/bin/bash
echo call >> "{root}/uploads"
[ ! -f "{root}/upload-fails" ]
"""


def _acme_content(serial: str) -> str:
    cert = {"domain": {"main": "app.example.com"}, "certificate": serial * 600, "key": "k"}
    return json.dumps({"letsencrypt": {"Certificates": [cert]}})


class TestCheckStatusInternal(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        docker_dir = self.root / "opt-docker"
        docker_dir.mkdir()
        (self.root / "log").mkdir()
        (self.root / "bin").mkdir()
        self.started = docker_dir / "started.txt"
        self.started.touch()
        self.acme = docker_dir / "acme.json"
        self.hash_file = docker_dir / "acme-uploaded.sha256"

        script = SCRIPT.read_text()
        script = script.replace("/opt/docker", str(docker_dir))
        script = script.replace("/var/log/jupyter-deploy", str(self.root / "log"))
        script = script.replace("/usr/local/bin/upload-acme.sh", str(self.root / "bin" / "upload-acme.sh"))
        self.script = self.root / "check-status-internal.sh"
        self.script.write_text(script)
        self._write_stub("docker", DOCKER_STUB)
        self._write_stub("upload-acme.sh", UPLOAD_STUB)

    def _write_stub(self, name: str, body: str) -> None:
        stub = self.root / "bin" / name
        stub.write_text(body.replace("{root}", str(self.root)))
        stub.chmod(0o755)

    def _run(self) -> int:
        env = {**os.environ, "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}"}
        return subprocess.run(["bash", str(self.script)], env=env, capture_output=True, check=False).returncode

    def _uploads(self) -> int:
        uploads = self.root / "uploads"
        return len(uploads.read_text().splitlines()) if uploads.exists() else 0

    def _jupyter_ready(self) -> None:
        (self.root / "jupyter-ready").touch()

    def test_uploads_certs_fetched_before_the_services_finished_starting(self) -> None:
        """The 0.7.x regression (#525).

        docker-startup.sh writes started.txt only once `docker compose up --wait` returns, and
        Traefik fetches the certificate during that wait. The status then goes from INITIALIZING
        straight to IN_SERVICE, never through FETCHING_CERTIFICATES.
        """
        self.started.unlink()
        self.acme.write_text(_acme_content("a"))
        self.assertEqual(self._run(), INITIALIZING)

        self.started.touch()
        self._jupyter_ready()
        self.assertEqual(self._run(), IN_SERVICE)
        self.assertEqual(self._uploads(), 1)

    def test_reports_starting_while_jupyter_does_not_answer(self) -> None:
        """A failed probe used to end the script under set -e, so get-status reported UNKNOWN."""
        self.acme.write_text(_acme_content("a"))
        self.assertEqual(self._run(), STARTING)
        self.assertEqual(self._uploads(), 0)

    def test_does_not_reupload_unchanged_certs(self) -> None:
        self.acme.write_text(_acme_content("a"))
        self._jupyter_ready()
        self.assertEqual(self._run(), IN_SERVICE)
        self.assertEqual(self._run(), IN_SERVICE)
        self.assertEqual(self._uploads(), 1)

    def test_uploads_renewed_certs(self) -> None:
        self.acme.write_text(_acme_content("a"))
        self._jupyter_ready()
        self._run()
        self.acme.write_text(_acme_content("b"))
        self.assertEqual(self._run(), IN_SERVICE)
        self.assertEqual(self._uploads(), 2)

    def test_skips_certs_restored_from_the_secret(self) -> None:
        self.acme.write_text(_acme_content("a"))
        digest = subprocess.run(["sha256sum", str(self.acme)], capture_output=True, text=True, check=True)
        self.hash_file.write_text(digest.stdout.split()[0] + "\n")
        self._jupyter_ready()
        self.assertEqual(self._run(), IN_SERVICE)
        self.assertEqual(self._uploads(), 0)

    def test_retries_a_failed_upload_without_changing_the_status(self) -> None:
        self.acme.write_text(_acme_content("a"))
        self._jupyter_ready()
        (self.root / "upload-fails").touch()
        self.assertEqual(self._run(), IN_SERVICE)

        (self.root / "upload-fails").unlink()
        self.assertEqual(self._run(), IN_SERVICE)
        self.assertEqual(self._uploads(), 2)


class TestSyncAcmeSeedsUploadedHash(unittest.TestCase):
    def test_restore_writes_the_hash_file_the_status_check_reads(self) -> None:
        """Otherwise every boot re-uploads the certificates it just restored."""
        match = re.search(r'^ACME_UPLOADED_HASH_FILE="([^"]+)"', SCRIPT.read_text(), re.MULTILINE)
        assert match is not None
        self.assertIn(f"> {match.group(1)}", SYNC_SCRIPT.read_text())
