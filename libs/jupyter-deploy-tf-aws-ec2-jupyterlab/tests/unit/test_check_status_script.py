"""Pin the status the instance status check reports, which the deploy waiter and `jd host status` read.

The script runs as-is, with its absolute paths moved into a temp dir and `docker` stubbed on PATH.
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from jupyter_deploy_tf_aws_ec2_jupyterlab.template import TEMPLATE_PATH

SCRIPT = TEMPLATE_PATH / "services" / "commands" / "check-status-internal.sh"

IN_SERVICE = 0
INITIALIZING = 10
STOPPED = 20
FETCHING_CERTIFICATES = 30
STARTING = 40

# `docker ps` reports every container up and healthy unless it is listed in `missing`; the Jupyter
# probe fails while `jupyter-down` exists, and for any URL listed in `broken-paths`.
DOCKER_STUB = """#!/bin/bash
case "$1" in
  info) exit 0 ;;
  ps)
    name=$(echo "$*" | sed -n 's/.*name=^\\([^$]*\\)\\$.*/\\1/p')
    grep -qsx "$name" "{root}/missing" || echo '{"Status": "Up 5 minutes (healthy)"}'
    ;;
  exec)
    [ ! -f "{root}/jupyter-down" ] || exit 1
    url="${@: -1}"
    ! grep -qsF "${url#http://localhost:8888}" "{root}/broken-paths"
    ;;
esac
"""


class TestCheckStatusInternal(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        docker_dir = self.root / "opt-docker"
        (docker_dir / "certs").mkdir(parents=True)
        (self.root / "log").mkdir()
        (self.root / "bin").mkdir()
        self.started = docker_dir / "started.txt"
        self.started.touch()
        self.cert = docker_dir / "certs" / "cert.pem"
        self.cert.write_text("-----BEGIN CERTIFICATE-----\n")
        self.env_file = docker_dir / ".env"

        script = SCRIPT.read_text()
        script = script.replace("/opt/docker", str(docker_dir))
        script = script.replace("/var/log/jupyter-deploy", str(self.root / "log"))
        self.script = self.root / "check-status-internal.sh"
        self.script.write_text(script)
        stub = self.root / "bin" / "docker"
        stub.write_text(DOCKER_STUB.replace("{root}", str(self.root)))
        stub.chmod(0o755)

    def _run(self) -> int:
        env = {**os.environ, "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}"}
        return subprocess.run(["bash", str(self.script)], env=env, capture_output=True, check=False).returncode

    def _write_lines(self, name: str, *lines: str) -> None:
        (self.root / name).write_text("".join(f"{line}\n" for line in lines))

    def test_in_service_when_everything_answers(self) -> None:
        self.assertEqual(self._run(), IN_SERVICE)

    def test_initializing_until_the_services_are_started(self) -> None:
        self.started.unlink()
        self.assertEqual(self._run(), INITIALIZING)

    def test_fetching_certificates_until_the_self_signed_cert_exists(self) -> None:
        self.cert.unlink()
        self.assertEqual(self._run(), FETCHING_CERTIFICATES)

    def test_stopped_when_a_required_container_is_missing(self) -> None:
        self._write_lines("missing", "auth-sidecar")
        self.assertEqual(self._run(), STOPPED)

    def test_bedrock_sidecar_is_required_only_when_bedrock_is_enabled(self) -> None:
        self._write_lines("missing", "bedrock-sidecar")
        self.assertEqual(self._run(), IN_SERVICE)

        self.env_file.write_text("BEDROCK_ENABLED=true\n")
        self.assertEqual(self._run(), STOPPED)

    def test_reports_starting_while_jupyter_does_not_answer(self) -> None:
        """A failed probe used to end the script under set -e, so get-status reported UNKNOWN."""
        (self.root / "jupyter-down").touch()
        self.assertEqual(self._run(), STARTING)

    def test_reports_starting_when_only_the_static_handler_is_broken(self) -> None:
        """The tornado 6.5.9 failure: /static/ returned 500 while /lab/favicon.ico still answered (#377)."""
        self._write_lines("broken-paths", "/static/favicon.ico")
        self.assertEqual(self._run(), STARTING)

    def test_reports_starting_when_only_the_kernel_api_is_broken(self) -> None:
        self._write_lines("broken-paths", "/api/kernelspecs")
        self.assertEqual(self._run(), STARTING)
