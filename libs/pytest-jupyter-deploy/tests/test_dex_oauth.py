"""Unit tests for DexGitHubOAuth2ProxyApplication workspace auth handling."""

import unittest
from pathlib import Path
from unittest.mock import Mock, PropertyMock, patch

from pytest_jupyter_deploy.oauth2_proxy.dex import DexGitHubOAuth2ProxyApplication

APP_URL = "https://app.example.com/"
AUTH_URL = "https://app.example.com/workspaces/default/ws1/auth"
ROOT_URL = "https://app.example.com/workspaces/default/ws1/"


def _make_app() -> tuple[DexGitHubOAuth2ProxyApplication, Mock]:
    page = Mock()
    app = DexGitHubOAuth2ProxyApplication(
        page=page, jupyterlab_url=APP_URL, storage_state_path=Path("/tmp/test-state.json")
    )
    return app, page


class TestIsOnAppDomain(unittest.TestCase):
    def test_app_pages_are_on_the_app(self) -> None:
        app, page = _make_app()
        for url in (APP_URL, ROOT_URL, AUTH_URL):
            with self.subTest(url=url):
                type(page).url = PropertyMock(return_value=url)
                self.assertTrue(app._is_on_app_domain())

    def test_dex_and_oauth2_proxy_pages_are_mid_flow(self) -> None:
        app, page = _make_app()
        for url in ("https://app.example.com/dex/auth/github?state=x", "https://app.example.com/oauth2/callback"):
            with self.subTest(url=url):
                type(page).url = PropertyMock(return_value=url)
                self.assertFalse(app._is_on_app_domain())

    def test_github_is_not_the_app(self) -> None:
        app, page = _make_app()
        type(page).url = PropertyMock(return_value="https://github.com/login/oauth/authorize")
        self.assertFalse(app._is_on_app_domain())


class TestWaitForWorkspaceAuthRedirect(unittest.TestCase):
    def _run(self, unauthorized: list[bool]) -> Mock:
        """Run the redirect wait with the page stuck at /auth; return page.goto."""
        app, page = _make_app()
        type(page).url = PropertyMock(return_value=AUTH_URL)
        with (
            patch.object(app, "_follow_workspace_auth_redirect"),
            patch.object(app, "_is_unauthorized_page", side_effect=unauthorized),
        ):
            app._wait_for_workspace_auth_redirect()
        goto: Mock = page.goto
        return goto

    def test_authorized_root_ends_the_wait(self) -> None:
        goto = self._run([False])
        self.assertEqual([c.args[0] for c in goto.call_args_list], [ROOT_URL])

    def test_unauthorized_root_retries_the_auth_url_once(self) -> None:
        goto = self._run([True, False])
        self.assertEqual([c.args[0] for c in goto.call_args_list], [ROOT_URL, AUTH_URL, ROOT_URL])

    def test_gives_up_after_one_retry(self) -> None:
        goto = self._run([True, True])
        self.assertEqual([c.args[0] for c in goto.call_args_list], [ROOT_URL, AUTH_URL, ROOT_URL])

    def test_page_off_auth_needs_no_wait(self) -> None:
        app, page = _make_app()
        type(page).url = PropertyMock(return_value=ROOT_URL)
        with patch.object(app, "_follow_workspace_auth_redirect") as follow:
            app._wait_for_workspace_auth_redirect()
        follow.assert_not_called()
        page.goto.assert_not_called()
