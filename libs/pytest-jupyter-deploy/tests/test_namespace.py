"""Unit tests for the temporary_namespace helper."""

import unittest
from unittest.mock import Mock, patch

from pytest_jupyter_deploy.kubernetes.namespace import temporary_namespace


class TestTemporaryNamespace(unittest.TestCase):
    @patch("pytest_jupyter_deploy.polling.time.sleep")
    @patch("pytest_jupyter_deploy.kubernetes.namespace.delete_namespace")
    @patch("pytest_jupyter_deploy.kubernetes.namespace._service_account_exists", side_effect=[False, False, True])
    @patch("pytest_jupyter_deploy.kubernetes.namespace.create_namespace")
    def test_yields_once_the_default_service_account_exists(
        self, create: Mock, exists: Mock, delete: Mock, _sleep: Mock
    ) -> None:
        with temporary_namespace("probe") as name:
            self.assertEqual(name, "probe")
            self.assertEqual(exists.call_count, 3)
        create.assert_called_once_with("probe", labels=None)
        delete.assert_called_once_with("probe")

    @patch("pytest_jupyter_deploy.kubernetes.namespace.poll", side_effect=TimeoutError("no service account"))
    @patch("pytest_jupyter_deploy.kubernetes.namespace.delete_namespace")
    @patch("pytest_jupyter_deploy.kubernetes.namespace.create_namespace")
    def test_deletes_the_namespace_when_the_service_account_never_appears(
        self, _create: Mock, delete: Mock, _poll: Mock
    ) -> None:
        with self.assertRaises(TimeoutError), temporary_namespace("probe"):
            self.fail("the body must not run without a default service account")
        delete.assert_called_once_with("probe")
