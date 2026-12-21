"""E2E tests for JupyterLab on the EKS OIDC template.

Verifies that a workspace serves a functional JupyterLab: uploads a simple
notebook, runs it via the browser, and checks all cells execute without error.
Also checks that the shared card syncs edits live (real-time collaboration).
Requires OIDC auth + playwright.
"""

import uuid
from pathlib import Path

from playwright.sync_api import Page
from pytest_jupyter_deploy.deployment import EndToEndDeployment
from pytest_jupyter_deploy.notebook import delete_notebook, run_notebook_in_jupyterlab, upload_notebook
from pytest_jupyter_deploy.notebooks.notebook_utils import dismiss_document_session_error_if_present
from pytest_jupyter_deploy.oauth2_proxy.dex import DexGitHubOAuth2ProxyApplication
from pytest_jupyter_deploy.plugin import skip_if_testvars_not_set
from pytest_jupyter_deploy.workspaces.kubectl import kubectl_get_workspace_access_url

from .constants import WORKSPACE_NAMESPACE

NOTEBOOKS_DIR = Path(__file__).parent / "notebooks"
# Bound for an edit on one page to reach another page through the server.
SYNC_TIMEOUT_MS = 30000


@skip_if_testvars_not_set(["JD_E2E_USER"])
def test_run_simple_notebook(
    e2e_deployment: EndToEndDeployment,
    dex_oauth_app: DexGitHubOAuth2ProxyApplication,
    e2e_workspace: str,
) -> None:
    """Upload and run a simple notebook in a workspace via JupyterLab UI."""
    e2e_deployment.ensure_deployed()

    # Navigate to workspace JupyterLab and authenticate
    access_url = kubectl_get_workspace_access_url(e2e_workspace, WORKSPACE_NAMESPACE)
    dex_oauth_app.verify_workspace_accessible(access_url)

    # Upload notebook
    notebook_path = NOTEBOOKS_DIR / "kernel_simple.ipynb"
    server_path = upload_notebook(
        e2e_deployment,
        notebook_path,
        "e2e-test/kernel_simple.ipynb",
        name=e2e_workspace,
        scope=WORKSPACE_NAMESPACE,
    )

    # Run the actual notebook
    run_notebook_in_jupyterlab(dex_oauth_app.page, server_path, timeout_ms=120000)

    # Cleanup
    delete_notebook(e2e_deployment, server_path, name=e2e_workspace, scope=WORKSPACE_NAMESPACE)


def _open_notebook(page: Page, lab_base_url: str, path: str) -> None:
    page.goto(f"{lab_base_url}/lab/tree/{path}", wait_until="load", timeout=60000)
    page.locator(".jp-NotebookPanel-toolbar").wait_for(state="visible", timeout=30000)
    dismiss_document_session_error_if_present(page)


@skip_if_testvars_not_set(["JD_E2E_USER"])
def test_shared_workspace_syncs_edits_live(
    e2e_deployment: EndToEndDeployment,
    dex_oauth_app: DexGitHubOAuth2ProxyApplication,
    e2e_workspace: str,
) -> None:
    """On a shared workspace, text typed in a cell on one page appears on another page of the notebook, no reload."""
    dex_oauth_app.verify_workspace_accessible(kubectl_get_workspace_access_url(e2e_workspace, WORKSPACE_NAMESPACE))
    lab_base_url = dex_oauth_app.page.url.split("/lab")[0].rstrip("/")
    path = upload_notebook(
        e2e_deployment,
        NOTEBOOKS_DIR / "kernel_simple.ipynb",
        "e2e-test/rtc.ipynb",
        name=e2e_workspace,
        scope=WORKSPACE_NAMESPACE,
    )
    page_a = dex_oauth_app.page
    # Same browser context: the second page reuses the workspace's auth cookie.
    page_b = page_a.context.new_page()
    try:
        _open_notebook(page_a, lab_base_url, path)
        _open_notebook(page_b, lab_base_url, path)

        marker = f"rtc-{uuid.uuid4().hex[:8]}"
        page_a.locator(".jp-Notebook .jp-Cell .cm-content").first.click()
        page_a.keyboard.press("Control+End")
        page_a.keyboard.type(f" # {marker}")

        page_b.locator(".jp-Notebook .jp-Cell .cm-content").filter(has_text=marker).first.wait_for(
            state="visible", timeout=SYNC_TIMEOUT_MS
        )
    finally:
        page_b.close()
        delete_notebook(e2e_deployment, path, name=e2e_workspace, scope=WORKSPACE_NAMESPACE)
