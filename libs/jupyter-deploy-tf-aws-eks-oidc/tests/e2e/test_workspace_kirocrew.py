"""E2E tests for Kiro Crew workspaces on the EKS OIDC template.

The cases run in order as one enable_default_kirocrew_app off->on->off window, each change a jd config
plus jd up: the flag lists the preset's kirocrew card on the cpu pool. enable_default_vscode_app and the
GPU pool stay off, so the Kiro Crew card alone turns remote access on: it runs the VS Code image and
connects through the WebSocket strategy. A deployment with remote access or the GPU pool on has them
turned off first, and kirocrew_window restores the deployment's variables at the end, or if a case leaves
them changed.
"""

import contextlib
import re
import shlex
from collections.abc import Generator
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from pytest_jupyter_deploy.cli import JDCliError
from pytest_jupyter_deploy.deployment import EndToEndDeployment
from pytest_jupyter_deploy.kubernetes.kubectl import resource_absent
from pytest_jupyter_deploy.polling import poll
from pytest_jupyter_deploy.workspaces.kubectl import (
    kubectl_apply_workspace,
    kubectl_delete_workspace,
    kubectl_delete_workspaces_of_templates,
    kubectl_get_workspace_pod,
    kubectl_patch_workspace,
    kubectl_poll_workspace_status,
    kubectl_request_workspace_connection,
)
from pytest_jupyter_deploy.workspaces.network_probe import probe_service
from pytest_jupyter_deploy.workspaces.template import get_template, list_template_names

from .constants import (
    GPU_POOL_FLAG,
    IMPERSONATED_USER,
    KIROCREW_FLAG,
    KIROCREW_GATEWAY_PORT,
    KIROCREW_TEMPLATE_CONFIG,
    KIROCREW_TEMPLATE_NAME,
    KIROCREW_WORKSPACE,
    ORDER_KIROCREW,
    REMOTE_ACCESS_FLAG,
    ROUTER_NAMESPACE,
    ROUTER_POD_LABELS,
    SIDECAR_CONTAINER,
    VSCODE_TEMPLATE_NAME,
    WEBSOCKET_STRATEGY,
    WORKSPACE_NAMESPACE,
    WORKSPACE_START_PATCH,
    WORKSPACE_STOP_PATCH,
    WORKSPACES_DIR,
)
from .overrides import remote_access_off, remote_access_on, with_cards, with_names

pytestmark = [
    pytest.mark.mutating,
    pytest.mark.usefixtures("kubernetes_cluster_login", "kirocrew_window"),
]

# The plan's refusal to delete a template a live workspace uses (engine/workspaces.tf).
TEMPLATE_IN_USE_REFUSAL = "still used by live workspaces"
# The variables the window rewrites: the flags, the cards, the mapping that offers them, and the image tag.
IMAGE_BUILD = "workspace_app_vscode_image_build"
WINDOW_VARIABLES = [
    KIROCREW_FLAG,
    REMOTE_ACCESS_FLAG,
    GPU_POOL_FLAG,
    "workspace_templates",
    "workspace_nodepools",
    "workspace_namespaces",
    IMAGE_BUILD,
]
# The card needs the image built from this template: under the deployment's own tag, a node that ran
# an earlier build of it would start the workspace from the copy it holds.
WINDOW_IMAGE_BUILD = "kirocrew-e2e"
# Bound for the operator to finalize a removed template or strategy.
REMOVAL_TIMEOUT_S = 120
# A first start downloads Kiro Crew onto the home volume before its gateway starts.
FIRST_START_TIMEOUT_S = 600
# `kirocrew restart` starts its own gateway; after a gateway is gone, the start script waits half a minute
# for such a successor before it starts one (applications/vscode/kirocrew-start.py).
GATEWAY_BACK_TIMEOUT_S = 180

# The launcher, by its path: `jd server exec` runs with the image's PATH, without ~/.local/bin.
KIROCREW = "$HOME/.local/bin/kirocrew"
# The scripts below print one short line per fact, without brackets: `jd server exec` prints through
# a console that wraps long lines and reads brackets as markup.
GATEWAY_HEALTH = f"""curl -s -m 5 http://127.0.0.1:{KIROCREW_GATEWAY_PORT}/api/health | python3 -c "
import json, sys
health = json.load(sys.stdin)
print('gateway', health['app'], health['version'], 'ok' if health['ok'] else 'failing')
" 2>/dev/null || echo "gateway down"
"""
GATEWAY_PID = f"""{KIROCREW} gateway-pid | python3 -c "
import json, sys
holder = json.load(sys.stdin)
print('gateway-pid', holder['pid'] if holder.get('alive') else 'none')
"
"""
# Every listening TCP socket of the pod on the gateway's port, read from the kernel's tables.
GATEWAY_LISTENERS = f"""python3 -c "
import socket
for family, table in ((socket.AF_INET, '/proc/net/tcp'), (socket.AF_INET6, '/proc/net/tcp6')):
    for line in open(table).read().splitlines()[1:]:
        fields = line.split()
        address, port = fields[1].rsplit(':', 1)
        if fields[3] == '0A' and int(port, 16) == {KIROCREW_GATEWAY_PORT}:
            words = bytes.fromhex(address)
            packed = b''.join(words[i:i + 4][::-1] for i in range(0, len(words), 4))
            print('listens-on', socket.inet_ntop(family, packed))
"
"""
PINNED_VERSION = "sed -n 's/.*--version \\([0-9.]*\\).*/pinned \\1/p' /usr/local/bin/kirocrew-install"
INSTALL_TIME = "echo installed-at $(stat -c %Y $HOME/.kiro/crew-venv/pyvenv.cfg)"
# Counts the sign-in links without printing one: a link signs its holder in to the dashboard.
TOKEN_LINKS = f"echo token-links $({KIROCREW} token | grep -c 'token=')"


def _flat(text: str) -> str:
    """The command output on one line, without colors or the box terraform draws around errors."""
    return " ".join(re.sub(r"\x1b\[[0-9;]*m", "", text).replace("│", " ").split())


def _run(e2e_deployment: EndToEndDeployment, script: str) -> str:
    """The output of a shell script run in the workspace container."""
    result = e2e_deployment.cli.run_exec_with_retry(
        ["jupyter-deploy", "server", "exec", "--name", KIROCREW_WORKSPACE, "--scope", WORKSPACE_NAMESPACE]
        + ["--", f"bash -c {shlex.quote(script)}"]
    )
    return result.stdout


def _fact(e2e_deployment: EndToEndDeployment, script: str, name: str) -> str:
    """The rest of the line that starts with name in the script's output; empty when there is none."""
    found = re.search(rf"^{re.escape(name)} (.*)$", _run(e2e_deployment, script), re.M)
    return found.group(1).strip() if found else ""


def _gateway_health(e2e_deployment: EndToEndDeployment) -> str:
    """`kirocrew <version> ok` once the gateway answers its health check, else `down`."""
    return _fact(e2e_deployment, GATEWAY_HEALTH, "gateway")


def _gateway_pid(e2e_deployment: EndToEndDeployment) -> str:
    """The pid of the gateway that holds Kiro Crew's lock, or `none`."""
    return _fact(e2e_deployment, GATEWAY_PID, "gateway-pid")


def _wait_for_another_gateway(e2e_deployment: EndToEndDeployment, previous_pid: str, what: str) -> str:
    """Wait until a gateway other than previous_pid answers its health check; return its pid."""
    poll(
        lambda: (
            _gateway_pid(e2e_deployment) not in ("none", "", previous_pid)
            and _gateway_health(e2e_deployment).endswith(" ok")
        ),
        timeout_s=GATEWAY_BACK_TIMEOUT_S,
        msg=f"no gateway answers {what}",
    )
    return _gateway_pid(e2e_deployment)


@pytest.fixture(scope="module")
def kirocrew_window(e2e_deployment: EndToEndDeployment) -> Generator[dict[str, Any], None, None]:
    """The overrides with remote access off, which the last case restores, and the deployment's own.

    Skips the module when a workspace_namespaces mapping has no default entry, since only that entry
    offers cards in the namespace the cases use. A deployment with remote access or the GPU pool on has
    them turned off first; while a workspace of their cards lives, that is refused and the module skips.
    Any Kiro Crew workspace past that point is the window's, deleted before the restoring apply.
    """
    e2e_deployment.ensure_deployed()
    namespaces = e2e_deployment.get_list_of_maps_variable_value("workspace_namespaces")
    if namespaces and not any(entry["name"] == WORKSPACE_NAMESPACE for entry in namespaces):
        pytest.skip(f"the workspace_namespaces mapping has no {WORKSPACE_NAMESPACE} entry to offer the card in")
    original = e2e_deployment.snapshot_overrides(WINDOW_VARIABLES)
    started_on = remote_access_on(e2e_deployment) or e2e_deployment.get_bool_variable_value(GPU_POOL_FLAG)
    if started_on:
        try:
            e2e_deployment.ensure_deployed_with_overrides(remote_access_off(e2e_deployment))
        except JDCliError as e:
            for key, value in original.items():
                if value is None:
                    e2e_deployment.delete_override_value(key)
                else:
                    e2e_deployment.update_override_value(key, value)
            # Only the in-use guard is the deployment's own state; any other failure is the test's.
            if TEMPLATE_IN_USE_REFUSAL not in _flat(str(e)):
                raise
            pytest.skip(f"the deployment's remote access or GPU pool cannot be turned off, a workspace lives: {e}")
    window: dict[str, Any] = {"overrides": e2e_deployment.snapshot_overrides(WINDOW_VARIABLES)}
    yield window
    if started_on or remote_access_on(e2e_deployment):
        # The workspaces of the card the restoring apply removes pin its template.
        with contextlib.suppress(Exception):
            kubectl_delete_workspaces_of_templates((KIROCREW_TEMPLATE_NAME,), WORKSPACE_NAMESPACE)
        e2e_deployment.restore_overrides(original)


@pytest.mark.order(ORDER_KIROCREW)
def test_kirocrew_card_is_dormant_while_its_flag_is_off(e2e_deployment: EndToEndDeployment) -> None:
    """With the flag off, the preset's Kiro Crew card renders no template and builds no image."""
    e2e_deployment.ensure_deployed()

    assert KIROCREW_TEMPLATE_NAME not in list_template_names(WORKSPACE_NAMESPACE)
    assert e2e_deployment.cli.get_str_output("vscode_image_uri") == ""
    assert e2e_deployment.cli.get_str_output("ws_proxy_image_uri") == ""


@pytest.mark.order(ORDER_KIROCREW + 1)
def test_enable_default_kirocrew_app_alone_turns_remote_access_on(
    e2e_deployment: EndToEndDeployment, shared_namespace: str
) -> None:
    """Enabling the flag builds the VS Code image and the sidecar copy, and offers the Kiro Crew card on the strategy.

    The VS Code flag stays off: the Kiro Crew card runs the VS Code image with a command of its own, and
    no VS Code card renders. With a workspace_namespaces mapping, the default namespace's entry lists the card.
    """
    e2e_deployment.ensure_deployed()
    assert not e2e_deployment.get_bool_variable_value(REMOTE_ACCESS_FLAG), f"the window keeps {REMOTE_ACCESS_FLAG} off"
    overrides: dict[str, Any] = {
        KIROCREW_FLAG: True,
        IMAGE_BUILD: WINDOW_IMAGE_BUILD,
        "workspace_templates": with_cards(
            e2e_deployment.get_list_of_maps_variable_value("workspace_templates"), [KIROCREW_TEMPLATE_CONFIG]
        ),
    }
    namespaces = e2e_deployment.get_list_of_maps_variable_value("workspace_namespaces")
    if namespaces:
        overrides["workspace_namespaces"] = [
            {**entry, "templates": with_names(entry.get("templates", ""), [KIROCREW_TEMPLATE_NAME])}
            if entry["name"] == WORKSPACE_NAMESPACE
            else entry
            for entry in namespaces
        ]
    e2e_deployment.ensure_deployed_with_overrides(overrides)

    image_uri = e2e_deployment.cli.get_str_output("vscode_image_uri")
    assert ".dkr.ecr." in image_uri, f"vscode_image_uri is not an ECR image: {image_uri!r}"
    assert image_uri.endswith(f":{WINDOW_IMAGE_BUILD}"), image_uri
    sidecar_uri = e2e_deployment.cli.get_str_output("ws_proxy_image_uri")
    assert ".dkr.ecr." in sidecar_uri, f"ws_proxy_image_uri is not an ECR image: {sidecar_uri!r}"

    spec = get_template(KIROCREW_TEMPLATE_NAME, WORKSPACE_NAMESPACE)["spec"]
    assert spec["appType"] == "kirocrew"
    assert spec["defaultImage"] == image_uri
    assert spec["defaultAccessStrategy"] == {"name": WEBSOCKET_STRATEGY, "namespace": shared_namespace}
    assert spec["defaultAccessType"] == "OwnerOnly", "the gateway holds its owner's model sign-in"
    assert "defaultIdleShutdown" not in spec, "Kiro Crew workspaces have no idle shutdown yet"
    command = spec["defaultContainerConfig"]["command"]
    assert command[:2] == ["/usr/bin/tini", "--"], command
    assert "/usr/local/bin/kirocrew-start.py" in command, command
    assert VSCODE_TEMPLATE_NAME not in list_template_names(WORKSPACE_NAMESPACE), (
        f"{VSCODE_TEMPLATE_NAME} rendered with {REMOTE_ACCESS_FLAG} off"
    )
    assert not resource_absent("workspaceaccessstrategies", WEBSOCKET_STRATEGY, shared_namespace), (
        f"{WEBSOCKET_STRATEGY} missing from {shared_namespace}"
    )


@pytest.mark.order(ORDER_KIROCREW + 2)
def test_kirocrew_workspace_installs_kiro_crew_and_keeps_one_gateway_running(
    e2e_deployment: EndToEndDeployment, eks_domain: str, impersonation_group: str
) -> None:
    """A workspace from the Kiro Crew card installs the pinned release onto its volume and serves its gateway.

    The gateway listens on the pod's loopback interface only, comes back after it is ended, restarted with
    `kirocrew restart` or the workspace is stopped and started, and the second start does not install again.
    The desktop app reaches the gateway through an SSH port forward, over the connection checked last.
    """
    e2e_deployment.ensure_deployed()
    with contextlib.suppress(Exception):
        kubectl_delete_workspace(KIROCREW_WORKSPACE, namespace=WORKSPACE_NAMESPACE)

    # The card pins OwnerOnly: the team member who requests the connection owns the workspace.
    owner: dict[str, Any] = {"as_user": IMPERSONATED_USER, "as_groups": [impersonation_group]}
    kubectl_apply_workspace(KIROCREW_WORKSPACE, WORKSPACES_DIR, **owner)
    try:
        kubectl_poll_workspace_status(KIROCREW_WORKSPACE, "Running", namespace=WORKSPACE_NAMESPACE, timeout_s=600)
        pod = kubectl_get_workspace_pod(KIROCREW_WORKSPACE, WORKSPACE_NAMESPACE)
        ready = {status["name"]: status["ready"] for status in pod["status"].get("containerStatuses", [])}
        assert ready.get(SIDECAR_CONTAINER) is True, f"{SIDECAR_CONTAINER} missing or not ready: {ready}"
        e2e_deployment.cli.wait_for_workspace_pod_exec_ready(
            KIROCREW_WORKSPACE, scope=WORKSPACE_NAMESPACE, timeout_s=60
        )
        assert _fact(e2e_deployment, "echo first-process $(cat /proc/1/comm)", "first-process") == "tini"

        # The SSH server is up before Kiro Crew is installed: the workspace is Running while this waits.
        poll(
            lambda: _gateway_health(e2e_deployment).endswith(" ok"),
            timeout_s=FIRST_START_TIMEOUT_S,
            msg="the gateway never answered its health check after the first start",
        )
        pinned = _fact(e2e_deployment, PINNED_VERSION, "pinned")
        assert pinned, "the image names no pinned release in kirocrew-install"
        assert _gateway_health(e2e_deployment) == f"kirocrew {pinned} ok"
        installed_at = _fact(e2e_deployment, INSTALL_TIME, "installed-at")
        assert installed_at.isdigit(), installed_at

        listeners = set(re.findall(r"^listens-on (\S+)$", _run(e2e_deployment, GATEWAY_LISTENERS), re.M))
        assert listeners and listeners <= {"127.0.0.1", "::1"}, f"the gateway listens beyond loopback: {listeners}"
        assert not probe_service(
            pod["status"]["podIP"],
            KIROCREW_GATEWAY_PORT,
            from_namespace=ROUTER_NAMESPACE,
            pod_labels=ROUTER_POD_LABELS,
        ), f"a Traefik pod reached the gateway port {KIROCREW_GATEWAY_PORT} at the pod address"
        assert _fact(e2e_deployment, TOKEN_LINKS, "token-links") == "1", "kirocrew token printed no sign-in link"

        first = _gateway_pid(e2e_deployment)
        assert first.isdigit(), f"no gateway holds Kiro Crew's lock: {first!r}"
        _run(e2e_deployment, f"kill -9 {first}")
        second = _wait_for_another_gateway(e2e_deployment, first, "after the gateway was killed")

        # What the desktop app runs after it updated the workspace's copy.
        _run(e2e_deployment, f"{KIROCREW} restart")
        _wait_for_another_gateway(e2e_deployment, second, "after kirocrew restart")

        for patch, status in ((WORKSPACE_STOP_PATCH, "Stopped"), (WORKSPACE_START_PATCH, "Running")):
            patched = kubectl_patch_workspace(KIROCREW_WORKSPACE, patch, namespace=WORKSPACE_NAMESPACE, **owner)
            assert patched.returncode == 0, f"patch to {status} rejected:\n{patched.stderr}"
            kubectl_poll_workspace_status(KIROCREW_WORKSPACE, status, namespace=WORKSPACE_NAMESPACE, timeout_s=600)
        e2e_deployment.cli.wait_for_workspace_pod_exec_ready(
            KIROCREW_WORKSPACE, scope=WORKSPACE_NAMESPACE, timeout_s=60
        )
        poll(
            lambda: _gateway_health(e2e_deployment) == f"kirocrew {pinned} ok",
            timeout_s=GATEWAY_BACK_TIMEOUT_S,
            msg="the gateway did not come back after the workspace was stopped and started",
        )
        assert _fact(e2e_deployment, INSTALL_TIME, "installed-at") == installed_at, "the second start installed again"

        connection = kubectl_request_workspace_connection(KIROCREW_WORKSPACE, WORKSPACE_NAMESPACE, **owner)
        url = urlparse(connection["status"]["workspaceConnectionUrl"])
        assert url.scheme == "wss", f"connection URL is not wss: {url.geturl()}"
        assert url.netloc == eks_domain, f"connection URL does not point at the deployment: {url.geturl()}"
        assert parse_qs(url.query).get("token", [""])[0], "connection URL carries no token"
    finally:
        kubectl_delete_workspace(KIROCREW_WORKSPACE, namespace=WORKSPACE_NAMESPACE)


@pytest.mark.order(ORDER_KIROCREW + 3)
def test_disable_kirocrew_removes_the_card_and_remote_access(
    e2e_deployment: EndToEndDeployment, shared_namespace: str, kirocrew_window: dict[str, Any]
) -> None:
    """Disabling the flag removes the Kiro Crew card, and with the last such card the strategy and both images."""
    e2e_deployment.ensure_deployed()
    e2e_deployment.restore_overrides(kirocrew_window["overrides"])

    poll(
        lambda: resource_absent("workspacetemplates", KIROCREW_TEMPLATE_NAME, WORKSPACE_NAMESPACE),
        timeout_s=REMOVAL_TIMEOUT_S,
        msg=f"{KIROCREW_TEMPLATE_NAME} WorkspaceTemplate still present after disabling {KIROCREW_FLAG}",
    )
    poll(
        lambda: resource_absent("workspaceaccessstrategies", WEBSOCKET_STRATEGY, shared_namespace),
        timeout_s=REMOVAL_TIMEOUT_S,
        msg=f"{WEBSOCKET_STRATEGY} still present after disabling {KIROCREW_FLAG}",
    )
    assert e2e_deployment.cli.get_str_output("vscode_image_uri") == ""
    assert e2e_deployment.cli.get_str_output("ws_proxy_image_uri") == ""
