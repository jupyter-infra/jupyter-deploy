"""Unit tests for the failure-artifacts helpers."""

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from pytest_jupyter_deploy.cli import JDCliError
from pytest_jupyter_deploy.deployment import EndToEndDeployment
from pytest_jupyter_deploy.failure_artifacts import (
    ServerLogCaptureBudget,
    capture_server_logs,
    save_failure_artifacts,
)


def _make_deployment(services: list[str]) -> Mock:
    deployment = Mock(spec=EndToEndDeployment)
    deployment.get_manifest.return_value.get_services.return_value = services
    return deployment


def _completed(stdout: str, stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=0, stdout=stdout, stderr=stderr)


class TestServerLogCaptureBudget(unittest.TestCase):
    def test_allows_captures_up_to_the_limit(self) -> None:
        budget = ServerLogCaptureBudget(limit=2)

        assert [budget.try_consume() for _ in range(3)] == [True, True, False]


class TestCaptureServerLogs(unittest.TestCase):
    def test_writes_one_file_per_declared_service(self) -> None:
        deployment = _make_deployment(["jupyter", "oauth"])
        deployment.cli.run_command.side_effect = [_completed("jupyter lines"), _completed("oauth lines", "warn")]

        with tempfile.TemporaryDirectory() as tmp:
            paths = capture_server_logs(deployment, Path(tmp), ServerLogCaptureBudget())

            assert [p.name for p in paths] == ["server-jupyter.log", "server-oauth.log"]
            assert (Path(tmp) / "server-jupyter.log").read_text() == "jupyter lines"
            assert "--- stderr ---\nwarn" in (Path(tmp) / "server-oauth.log").read_text()

        first_cmd = deployment.cli.run_command.call_args_list[0].args[0]
        assert first_cmd[:5] == ["jupyter-deploy", "server", "logs", "--service", "jupyter"]

    def test_records_the_error_of_an_unreadable_service_and_continues(self) -> None:
        deployment = _make_deployment(["bedrock-sidecar", "traefik"])
        deployment.cli.run_command.side_effect = [JDCliError("no such container"), _completed("traefik lines")]

        with tempfile.TemporaryDirectory() as tmp:
            paths = capture_server_logs(deployment, Path(tmp), ServerLogCaptureBudget())

            assert len(paths) == 2
            assert "no such container" in (Path(tmp) / "server-bedrock-sidecar.log").read_text()
            assert (Path(tmp) / "server-traefik.log").read_text() == "traefik lines"

    def test_skips_once_the_budget_is_spent(self) -> None:
        deployment = _make_deployment(["jupyter"])
        budget = ServerLogCaptureBudget(limit=0)

        with tempfile.TemporaryDirectory() as tmp:
            assert capture_server_logs(deployment, Path(tmp), budget) == []

        deployment.cli.run_command.assert_not_called()


class TestSaveFailureArtifacts(unittest.TestCase):
    @patch("pytest_jupyter_deploy.failure_artifacts.capture_server_logs")
    @patch("pytest_jupyter_deploy.failure_artifacts.save_page_artifacts")
    @patch("pytest_jupyter_deploy.failure_artifacts.failure_artifacts_dir")
    def test_captures_server_logs_when_the_test_uses_a_deployment(
        self, mock_dir: Mock, mock_page: Mock, mock_logs: Mock
    ) -> None:
        deployment = _make_deployment(["jupyter"])
        item = Mock(funcargs={"e2e_deployment": deployment})
        mock_dir.return_value = Path("/tmp/artifacts")

        save_failure_artifacts(item, Mock())

        mock_page.assert_called_once()
        mock_logs.assert_called_once_with(deployment, Path("/tmp/artifacts"))

    @patch("pytest_jupyter_deploy.failure_artifacts.capture_server_logs")
    @patch("pytest_jupyter_deploy.failure_artifacts.save_page_artifacts")
    @patch("pytest_jupyter_deploy.failure_artifacts.failure_artifacts_dir")
    def test_skips_server_logs_without_a_deployment(self, mock_dir: Mock, mock_page: Mock, mock_logs: Mock) -> None:
        save_failure_artifacts(Mock(funcargs={}), Mock())

        mock_page.assert_called_once()
        mock_logs.assert_not_called()

    @patch("pytest_jupyter_deploy.failure_artifacts.capture_server_logs")
    @patch("pytest_jupyter_deploy.failure_artifacts.failure_artifacts_dir")
    def test_never_raises(self, mock_dir: Mock, mock_logs: Mock) -> None:
        """Artifact collection must not mask the test's own failure."""
        mock_dir.side_effect = OSError("read-only file system")

        save_failure_artifacts(Mock(funcargs={"e2e_deployment": _make_deployment([])}), Mock())

        mock_logs.assert_not_called()
