"""Unit tests for EndToEndDeployment: project-dir resolution and the variables.yaml override writers."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import yaml
from jupyter_deploy import constants as jd_constants

from pytest_jupyter_deploy.cli import JDCliError
from pytest_jupyter_deploy.deployment import (
    UP_CHART_FETCH_RETRY_ATTEMPTS,
    UP_CHART_FETCH_RETRY_DELAY_SECONDS,
    EndToEndDeployment,
)
from pytest_jupyter_deploy.suite_config import SuiteConfig


class TestGetVariablesYamlPath(unittest.TestCase):
    def test_loads_the_suite_config_first(self) -> None:
        # spec=SuiteConfig: `project_dir` is only set by load(), so reading it earlier raises, as it
        # did when an override writer was the first call on a fresh deployment.
        suite_config = Mock(spec=SuiteConfig)
        suite_config.load.side_effect = lambda: setattr(suite_config, "project_dir", Path("/proj"))

        path = EndToEndDeployment(suite_config).get_variables_yaml_path()

        suite_config.load.assert_called_once_with()
        self.assertEqual(path, Path("/proj") / jd_constants.VARIABLES_FILENAME)


class TestOverrideValues(unittest.TestCase):
    def test_restore_writes_back_set_keys_and_resets_unset_ones(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            variables_yaml = Path(tmp) / jd_constants.VARIABLES_FILENAME
            variables_yaml.write_text(
                "schema_version: 2\nrequired:\n  domain: example.com\nrequired_sensitive: {}\noverrides:\n  a: 1\n"
            )
            suite_config = Mock(spec=SuiteConfig)
            suite_config.project_dir = Path(tmp)
            deployment = EndToEndDeployment(suite_config)
            deployment.ensure_deployed_with = Mock()  # type: ignore[method-assign]

            snapshot = deployment.snapshot_overrides(["a", "b"])
            deployment.update_override_value("a", 2)
            deployment.update_override_value("b", True)
            deployment.restore_overrides(snapshot)

            self.assertEqual(snapshot, {"a": 1, "b": None})
            self.assertEqual(deployment.read_override_value("a"), 1)
            deployment.ensure_deployed_with.assert_called_once_with(["--reset-variable", "b"], timeout_seconds=None)

    def test_config_refused_with_override_restores_the_file_either_way(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            variables_yaml = Path(tmp) / jd_constants.VARIABLES_FILENAME
            variables_yaml.write_text(
                "schema_version: 2\nrequired:\n  domain: example.com\nrequired_sensitive: {}\noverrides:\n  a: 1\n"
            )
            suite_config = Mock(spec=SuiteConfig)
            suite_config.project_dir = Path(tmp)
            deployment = EndToEndDeployment(suite_config)
            deployment._cli = Mock()
            deployment._cli.run_command_expecting_failure.return_value = "refused"

            self.assertEqual(deployment.config_refused_with_override("a", 2), "refused")
            self.assertEqual(deployment.config_refused_with_override("b", True), "refused")

            deployment._cli.run_command_expecting_failure.assert_called_with(["jupyter-deploy", "config"])
            self.assertEqual(deployment.read_override_value("a"), 1)
            self.assertIsNone(deployment.read_override_value("b"))

    def test_update_then_delete_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            variables_yaml = Path(tmp) / jd_constants.VARIABLES_FILENAME
            variables_yaml.write_text(
                "schema_version: 2\nrequired:\n  domain: example.com\nrequired_sensitive: {}\n"
                "overrides:\n  a: 1\n  b: 2\n"
            )
            suite_config = Mock(spec=SuiteConfig)
            suite_config.project_dir = Path(tmp)
            deployment = EndToEndDeployment(suite_config)

            deployment.update_override_value("c", True)
            deployment.delete_override_value("a")
            deployment.delete_override_value("missing")

            self.assertEqual(yaml.safe_load(variables_yaml.read_text())["overrides"], {"b": 2, "c": True})
            self.assertIsNone(deployment.read_override_value("a"))
            self.assertEqual(yaml.safe_load(variables_yaml.read_text())["required"], {"domain": "example.com"})


class TestUpRetry(unittest.TestCase):
    chart_fetch_reset = (
        'Error: Error locating chart: failed to perform "Fetch" on source: '
        "read tcp 10.0.0.1:12345->185.199.111.154:443: read: connection reset by peer"
    )

    def _make_deployment(self) -> EndToEndDeployment:
        deployment = EndToEndDeployment(Mock(spec=SuiteConfig))
        deployment._cli = Mock()
        return deployment

    def test_retries_transient_chart_fetch_failure(self) -> None:
        deployment = self._make_deployment()
        deployment._cli.run_command.side_effect = [JDCliError(self.chart_fetch_reset), Mock()]

        with patch("pytest_jupyter_deploy.deployment.time.sleep") as mock_sleep:
            deployment._run_up(60)

        self.assertEqual(deployment._cli.run_command.call_count, 2)
        deployment._cli.run_command.assert_called_with(["jupyter-deploy", "up", "-y"], timeout_seconds=60)
        mock_sleep.assert_called_once_with(UP_CHART_FETCH_RETRY_DELAY_SECONDS)

    def test_does_not_retry_a_permanent_chart_failure(self) -> None:
        deployment = self._make_deployment()
        deployment._cli.run_command.side_effect = JDCliError("Error locating chart: manifest unknown")

        with patch("pytest_jupyter_deploy.deployment.time.sleep") as mock_sleep, self.assertRaises(JDCliError):
            deployment._run_up(60)

        self.assertEqual(deployment._cli.run_command.call_count, 1)
        mock_sleep.assert_not_called()

    def test_does_not_retry_a_network_failure_outside_chart_fetch(self) -> None:
        deployment = self._make_deployment()
        deployment._cli.run_command.side_effect = JDCliError("AWS request failed: connection reset by peer")

        with patch("pytest_jupyter_deploy.deployment.time.sleep") as mock_sleep, self.assertRaises(JDCliError):
            deployment._run_up(60)

        self.assertEqual(deployment._cli.run_command.call_count, 1)
        mock_sleep.assert_not_called()

    def test_stops_after_the_retry_budget_is_exhausted(self) -> None:
        deployment = self._make_deployment()
        deployment._cli.run_command.side_effect = JDCliError(self.chart_fetch_reset)

        with patch("pytest_jupyter_deploy.deployment.time.sleep") as mock_sleep, self.assertRaises(JDCliError):
            deployment._run_up(60)

        self.assertEqual(deployment._cli.run_command.call_count, UP_CHART_FETCH_RETRY_ATTEMPTS)
        self.assertEqual(mock_sleep.call_count, UP_CHART_FETCH_RETRY_ATTEMPTS - 1)
