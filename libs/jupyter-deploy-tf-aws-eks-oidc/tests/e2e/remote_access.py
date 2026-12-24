"""What the modules of the cards reached over SSH (VS Code, Kiro Crew) share: their window and their checks."""

import base64
import contextlib
import http.client
import json
import re
import secrets
from collections.abc import Callable, Generator, Sequence
from typing import Any
from urllib.parse import urlparse

import pytest
from pytest_jupyter_deploy.cli import JDCliError
from pytest_jupyter_deploy.deployment import EndToEndDeployment
from pytest_jupyter_deploy.kubernetes.kubectl import run_kubectl
from pytest_jupyter_deploy.workspaces.kubectl import kubectl_delete_workspaces_of_templates

from .constants import GPU_POOL_FLAG, WORKSPACE_NAMESPACE
from .overrides import overrides_without_remote_access, remote_access_on, write_overrides

# The plan's refusal to delete a template a live workspace uses (engine/workspaces.tf).
TEMPLATE_IN_USE_REFUSAL = "still used by live workspaces"
# Bound for the operator to finalize a removed template or strategy.
REMOVAL_TIMEOUT_S = 120


def flat(text: str) -> str:
    """The command output on one line, without colors or the box terraform draws around errors."""
    return " ".join(re.sub(r"\x1b\[[0-9;]*m", "", text).replace("│", " ").split())


def window_without_remote_access(
    e2e_deployment: EndToEndDeployment,
    variables: list[str],
    templates: Sequence[str],
    *,
    keep_gpu_pool: bool = False,
    left_open: Callable[[], bool] = lambda: False,
) -> Generator[dict[str, Any], None, None]:
    """Yield the overrides with remote access off, which a window's last case restores, then the deployment's own.

    Skips the module when a workspace_namespaces mapping has no default entry, since only that
    entry offers cards in the namespace the cases use. A deployment with remote access on, or the
    GPU pool unless the window keeps it, has them turned off first; while a workspace of their
    cards lives, that is refused and the module skips. Any workspace of `templates` past that
    point is the window's, deleted before the restoring apply. `left_open` tells what else, beside
    remote access, a window that did not reach its last case leaves behind.
    """
    e2e_deployment.ensure_deployed()
    namespaces = e2e_deployment.get_list_of_maps_variable_value("workspace_namespaces")
    if namespaces and not any(entry["name"] == WORKSPACE_NAMESPACE for entry in namespaces):
        pytest.skip(f"the workspace_namespaces mapping has no {WORKSPACE_NAMESPACE} entry to offer the cards in")
    original = e2e_deployment.snapshot_overrides(variables)
    gpu_pool_on = not keep_gpu_pool and e2e_deployment.get_bool_variable_value(GPU_POOL_FLAG)
    started_on = remote_access_on(e2e_deployment) or gpu_pool_on
    if started_on:
        try:
            e2e_deployment.ensure_deployed_with_overrides(
                overrides_without_remote_access(e2e_deployment, keep_gpu_pool=keep_gpu_pool)
            )
        except JDCliError as e:
            write_overrides(e2e_deployment, original)
            # Only the in-use guard is the deployment's own state; any other failure is the test's.
            if TEMPLATE_IN_USE_REFUSAL not in flat(str(e)):
                raise
            pytest.skip(f"the deployment's remote access or GPU pool cannot be turned off, a workspace lives: {e}")
    yield {"overrides": e2e_deployment.snapshot_overrides(variables)}
    if started_on or remote_access_on(e2e_deployment) or left_open():
        # The workspaces of the cards the restoring apply removes pin their templates.
        with contextlib.suppress(Exception):
            kubectl_delete_workspaces_of_templates(templates, WORKSPACE_NAMESPACE)
        e2e_deployment.restore_overrides(original)


def ingress_policy_ports(namespace: str) -> dict[str, set[int]]:
    """The ports the namespace's workspace-ingress NetworkPolicy admits, by source namespace."""
    result = run_kubectl("get", "networkpolicy", "workspace-ingress", "-n", namespace, "-o", "json", check=True)
    policy = json.loads(result.stdout)
    return {
        rule["from"][0]["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"]: {
            port["port"] for port in rule["ports"]
        }
        for rule in policy["spec"]["ingress"]
    }


def websocket_upgrade_status(url: str, token: str | None) -> int:
    """HTTP status of the WebSocket upgrade on the connection URL, the request the plugin makes.

    The token travels in the Authorization header as the plugin sends it. The response is not read
    past its status line; after a 101 the client closes the session without using it.
    """
    parsed = urlparse(url)
    headers = {
        "Connection": "Upgrade",
        "Upgrade": "websocket",
        "Sec-WebSocket-Version": "13",
        "Sec-WebSocket-Key": base64.b64encode(secrets.token_bytes(16)).decode(),
    }
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    connection = http.client.HTTPSConnection(parsed.netloc, timeout=30)
    try:
        connection.request("GET", parsed.path, headers=headers)
        return connection.getresponse().status
    finally:
        connection.close()
