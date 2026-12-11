"""Dex OIDC authentication handling for E2E testing."""

import contextlib
import logging
import time
from collections.abc import Callable
from urllib.parse import urlparse

from playwright.sync_api import expect

from pytest_jupyter_deploy.oauth2_proxy.github import GitHubOAuth2ProxyApplication

logger = logging.getLogger(__name__)


class DexGitHubOAuth2ProxyApplication(GitHubOAuth2ProxyApplication):
    """OAuth2 Proxy application behind Dex (skip-provider-button flow).

    Flow: app → oauth2-proxy (auto-redirect) → Dex → GitHub → app.
    Reuses the parent's GitHub authorize/reauthorize handling.
    """

    def _is_on_app_domain(self) -> bool:
        """Whether the page is back on the app, not mid-flow.

        Dex and oauth2-proxy run on the app's host, so a page on their paths is
        still inside the OAuth flow.
        """
        current = urlparse(self.page.url)
        app_host = urlparse(self.jupyterlab_url).hostname or ""
        if (current.hostname or "") != app_host:
            return False
        return not current.path.startswith(("/dex/", "/oauth2/"))

    def _complete_oauth_flow(self) -> bool:
        """Handle OAuth redirects after navigating to a protected URL.

        Handles: GitHub authorize/reauthorize page, cookie-based auto-completion.
        Call after page.goto() to a protected resource.

        Returns True if we end up back on the app domain.
        """
        with contextlib.suppress(Exception):
            self.page.wait_for_load_state("networkidle", timeout=10000)

        if self._is_on_app_domain():
            return True

        if "github.com/login/oauth/authorize" in self.page.url:
            try:
                self.page.wait_for_url(lambda url: urlparse(url).hostname != "github.com", timeout=5000)
            except Exception:
                self._handle_oauth_authorize_page()

        # Back on the app domain means the flow completed; otherwise we are still
        # mid-flow (GitHub/Dex) or on an error page.
        return self._is_on_app_domain()

    def _try_auth_session(self, expect_denied: bool = False) -> bool:
        """Try authenticating through the Dex OAuth flow with existing cookies.

        With skip-provider-button=true, oauth2-proxy auto-redirects to Dex,
        which auto-redirects to GitHub. If cookies are valid at each stage,
        the flow completes without user interaction. A single attempt either way,
        so expect_denied changes nothing here.
        """
        self._navigate_with_retry(self.jupyterlab_url, timeout=60000)

        if self._complete_oauth_flow():
            self.save_storage_state()
            return True
        return False

    def login_with_2fa(
        self, email: str, password: str, totp_fn: Callable[[], str], expect_denied: bool = False
    ) -> None:
        """Login with 2FA via GitHub, then save session if redirected back."""
        super().login_with_2fa(email, password, totp_fn, expect_denied)
        if self._is_on_app_domain():
            self.save_storage_state()

    def _wait_for_workspace_auth_redirect(self) -> None:
        """Wait for the workspace /auth page to set the workspace cookie and leave /auth.

        The workspace access URL ends with /auth. It triggers oauth2-proxy, which
        sets the workspace cookie via Dex → GitHub, then redirects to the workspace
        root. A page still at /auth afterwards may or may not hold the cookie, so
        the workspace root decides: an Unauthorized root means the handshake did
        not complete, and the /auth flow is retried once.
        """
        if "/auth" not in self.page.url:
            return
        auth_url = self.page.url
        workspace_root = auth_url.rsplit("/auth", 1)[0] + "/"
        logger.info(f"Page at /auth endpoint, waiting for redirect: {auth_url}")

        for attempt in (1, 2):
            self._follow_workspace_auth_redirect()
            if "/auth" in self.page.url:
                logger.info(f"Still at /auth after the redirect chain, navigating to workspace root: {workspace_root}")
                self.page.goto(workspace_root, wait_until="load", timeout=60000)
                with contextlib.suppress(Exception):
                    self.page.wait_for_load_state("networkidle", timeout=10000)
            if not self._is_unauthorized_page():
                return
            if attempt == 1:
                logger.warning(f"Workspace root returned Unauthorized: /auth set no cookie, retrying {auth_url}")
                self.page.goto(auth_url, wait_until="load", timeout=60000)
        logger.warning(f"Workspace root still Unauthorized after retrying {auth_url}")

    def _follow_workspace_auth_redirect(self) -> None:
        """Follow the /auth redirect chain, retrying once on a 502 from the auth proxy."""
        with contextlib.suppress(Exception):
            self.page.wait_for_url(lambda url: "/auth" not in urlparse(url).path, timeout=30000)

        if not self._is_on_app_domain():
            self._complete_oauth_flow()

        if "/auth" in self.page.url:
            content = self.page.content()
            if "Bad Gateway" in content or "502" in content:
                logger.info("Auth proxy returned 502, retrying /auth")
                time.sleep(5)
                self.page.reload(wait_until="load", timeout=60000)
                with contextlib.suppress(Exception):
                    self.page.wait_for_url(lambda url: "/auth" not in urlparse(url).path, timeout=30000)
                if not self._is_on_app_domain():
                    self._complete_oauth_flow()
            else:
                logger.info(f"Still at /auth ({self.page.url}), page content: {content[:300]!r}")

    def _is_unauthorized_page(self) -> bool:
        content = self.page.content()
        return "Unauthorized" in content and len(content) < 300

    def verify_workspace_accessible(self, access_url: str) -> None:
        """Navigate to a workspace URL, complete OAuth if needed, verify JupyterLab loads."""
        logger.info(f"Navigating to workspace: {access_url}")
        self.page.goto(access_url, wait_until="load", timeout=60000)

        self._wait_for_workspace_auth_redirect()

        if not self._is_on_app_domain():
            if not self._complete_oauth_flow():
                self.ensure_authenticated()
                self.page.goto(access_url, wait_until="load", timeout=60000)
                self._wait_for_workspace_auth_redirect()
            self.save_storage_state()
        elif self._is_unauthorized_page():
            logger.info("Workspace returned Unauthorized, authenticating then retrying /auth")
            self.ensure_authenticated()
            self.page.goto(access_url, wait_until="load", timeout=60000)
            self._wait_for_workspace_auth_redirect()
            if self._is_unauthorized_page():
                raise AssertionError(f"Still unauthorized after auth retry at {self.page.url}")
            self.save_storage_state()

        logger.info(f"After auth, page URL: {self.page.url}")
        jupyterlab_locator = self.page.locator("#jp-top-panel, #jp-main-dock-panel, #jp-main-content-panel")
        jupyterlab_locator.first.wait_for(state="attached", timeout=60000)
        expect(jupyterlab_locator.first).to_be_visible(timeout=30000)

    def verify_workspace_inaccessible(self, access_url: str) -> None:
        """Navigate to a workspace URL and verify access is denied."""
        logger.info(f"Verifying workspace is inaccessible: {access_url}")
        self.page.goto(access_url, wait_until="load", timeout=60000)

        self._wait_for_workspace_auth_redirect()

        if not self._is_on_app_domain():
            if not self._complete_oauth_flow():
                self.ensure_authenticated()
                self.page.goto(access_url, wait_until="load", timeout=60000)
                self._wait_for_workspace_auth_redirect()
            self.save_storage_state()

        content = self.page.content()
        denied_indicators = ["Access denied", "not authorized", "Unauthorized", "Forbidden", "403"]
        assert any(indicator in content for indicator in denied_indicators), (
            f"Expected access denied but got page at {self.page.url}: {content[:500]}"
        )
