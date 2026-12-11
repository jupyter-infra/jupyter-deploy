"""E2E tests for remote access (VS Code, Cursor or Kiro over SSH) on the EKS OIDC template.

The cases run in order as one enable_default_vscode_app off->on->off window, each change a jd config
plus jd up: the flag lists the preset's vscode card on the cpu pool, and the window also
declares a pool-bound VS Code config (remote access exists while a pool lists a card with
app = "vscode"). The window is CPU-only: enable_default_gpu_pool stays off, so no vscode-gpu
card renders (test_workspace_remote_gpu covers it). A deployment with remote access or the GPU
pool on has them turned off first, and
remote_access_window restores the deployment's variables at the end, or if a case leaves them
changed. One case maps two extra namespaces to show the card is offered only where listed; the
restoring apply drops them.
"""

import base64
import contextlib
import http.client
import json
import re
import secrets
from collections.abc import Generator
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from pytest_jupyter_deploy.cli import JDCliError
from pytest_jupyter_deploy.deployment import EndToEndDeployment
from pytest_jupyter_deploy.kubernetes.kubectl import resource_absent, run_kubectl
from pytest_jupyter_deploy.kubernetes.namespace import temporary_namespace
from pytest_jupyter_deploy.kubernetes.nodes import get_node_allocatable_gpu_count
from pytest_jupyter_deploy.polling import poll
from pytest_jupyter_deploy.workspaces.kubectl import (
    kubectl_apply_workspace,
    kubectl_delete_workspace,
    kubectl_delete_workspaces_of_templates,
    kubectl_get_workspace_pod,
    kubectl_poll_workspace_status,
    kubectl_request_workspace_connection,
)
from pytest_jupyter_deploy.workspaces.network_probe import probe_service, probe_workspace, probe_workspace_allowed
from pytest_jupyter_deploy.workspaces.template import get_template, list_template_names

from .constants import (
    CPU_NODEPOOL,
    DEFAULT_WORKSPACE_TEMPLATE,
    GPU_POOL_FLAG,
    IMPERSONATED_USER,
    OPERATOR_NAMESPACE,
    ORDER_REMOTE_ACCESS,
    REMOTE_ACCESS_FLAG,
    ROUTER_NAMESPACE,
    ROUTER_POD_LABELS,
    SIDECAR_CONTAINER,
    SIDECAR_IMAGE_NAME,
    SIDECAR_PORT,
    VSCODE_GPU_TEMPLATE_NAME,
    VSCODE_IMAGE_NAME,
    VSCODE_SMALL_TEMPLATE,
    VSCODE_SMALL_TEMPLATE_CONFIG,
    VSCODE_TEMPLATE_CONFIG,
    VSCODE_TEMPLATE_NAME,
    VSCODE_WORKSPACE,
    WEBSOCKET_STRATEGY,
    WORKSPACE_APP_PORT,
    WORKSPACE_NAMESPACE,
    WORKSPACES_DIR,
)
from .overrides import offered_cards, pools_offering, with_cards, with_names, without_cards, without_names

pytestmark = [
    pytest.mark.mutating,
    pytest.mark.usefixtures("kubernetes_cluster_login", "remote_access_window"),
]

# The plan's refusal to delete a template a live workspace uses (engine/workspaces.tf).
TEMPLATE_IN_USE_REFUSAL = "still used by live workspaces"
# The variables the window rewrites: the flags, the cards, and the mapping that offers them.
WINDOW_VARIABLES = [
    REMOTE_ACCESS_FLAG,
    GPU_POOL_FLAG,
    "workspace_templates",
    "workspace_nodepools",
    "workspace_namespaces",
]
VSCODE_TEMPLATES = (VSCODE_TEMPLATE_NAME, VSCODE_SMALL_TEMPLATE)
# Bound for the operator to finalize a removed template or strategy.
REMOVAL_TIMEOUT_S = 120
# The tools the VS Code image promises: the coding agents, and what an editor's remote server
# install needs (applications/vscode/Dockerfile).
IMAGE_TOOLS = ("claude", "codex", "git", "curl")


# Throwaway namespaces for the cross-namespace probes of the sidecar port.
PROBE_NAMESPACE = "e2e-ra-probe"
SPOOF_NAMESPACE = "e2e-ra-spoof"
# Two throwaway workspace namespaces of the opt-in case: one lists the vscode card, one does not.
LISTED_NAMESPACE = "e2e-ra-listed"
UNLISTED_NAMESPACE = "e2e-ra-unlisted"


def _flat(text: str) -> str:
    """The command output on one line, without colors or the box terraform draws around errors."""
    return " ".join(re.sub(r"\x1b\[[0-9;]*m", "", text).replace("│", " ").split())


def _refused_by_config_or_up(e2e_deployment: EndToEndDeployment, overrides: dict[str, Any]) -> str:
    """Write the overrides and return the refusal of `jd config`, else of `jd up`; then put them back.

    The guards read the live workspaces at plan, so `jd config` refuses; they defer to apply only
    in the rare run that also changes the admin access entries, so a refusal from `jd up` passes
    too, and the restore then redeploys.
    """
    previous = e2e_deployment.snapshot_overrides(list(overrides))
    for key, value in overrides.items():
        e2e_deployment.update_override_value(key, value)
    applied = False
    try:
        try:
            e2e_deployment.cli.run_command(["jupyter-deploy", "config"])
        except JDCliError as e:
            return _flat(str(e))
        applied = True
        return e2e_deployment.cli.run_command_expecting_failure(
            ["jupyter-deploy", "up", "-y"], timeout_seconds=e2e_deployment.deploy_timeout_seconds
        )
    finally:
        if applied:
            e2e_deployment.restore_overrides(previous)
        else:
            for key, value in previous.items():
                if value is None:
                    e2e_deployment.delete_override_value(key)
                else:
                    e2e_deployment.update_override_value(key, value)


def _vscode_on(e2e_deployment: EndToEndDeployment) -> bool:
    """Whether a pool or the flag lists a card that runs VS Code, which turns remote access on."""
    listed = offered_cards(e2e_deployment)
    cards = e2e_deployment.get_list_of_maps_variable_value("workspace_templates")
    return any(card.get("app") == "vscode" and card["name"] in listed for card in cards)


def _assert_remote_access_images(e2e_deployment: EndToEndDeployment, *, built: bool, detail: str = "") -> None:
    """Both remote-access images read alike in `jd health --images`: Available if built, else skipped with `detail`."""
    result = e2e_deployment.cli.run_command(["jupyter-deploy", "health", "--images", "--json"])
    rows = {row["name"]: row for row in json.loads(result.stdout)["layers"]}
    for name in (VSCODE_IMAGE_NAME, SIDECAR_IMAGE_NAME):
        row = rows[name]
        if built:
            assert row["status"] == "Available" and not row["skipped"], row
        else:
            assert row["skipped"] and row["detail"] == detail, row


def _sidecar_port_closed_to_traefik(workspace: str) -> bool:
    """Whether the policy drops a Traefik-labeled router pod's probe of the sidecar port, at the pod address.

    The workspace Service publishes the sidecar port only on the WebSocket strategy, so a probe through
    the Service of another workspace is refused by kube-proxy; the pod address shows the policy alone.
    """
    pod_ip = kubectl_get_workspace_pod(workspace, WORKSPACE_NAMESPACE)["status"]["podIP"]
    return not probe_service(pod_ip, SIDECAR_PORT, from_namespace=ROUTER_NAMESPACE, pod_labels=ROUTER_POD_LABELS)


def _ingress_policy_ports(namespace: str) -> dict[str, set[int]]:
    """The ports the namespace's workspace-ingress NetworkPolicy admits, by source namespace."""
    result = run_kubectl("get", "networkpolicy", "workspace-ingress", "-n", namespace, "-o", "json", check=True)
    policy = json.loads(result.stdout)
    return {
        rule["from"][0]["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"]: {
            port["port"] for port in rule["ports"]
        }
        for rule in policy["spec"]["ingress"]
    }


def _websocket_upgrade_status(url: str, token: str | None) -> int:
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


def _window_open(e2e_deployment: EndToEndDeployment) -> bool:
    """Whether remote access is still on or the pool-bound config still configured, past the window's last case."""
    configs = e2e_deployment.get_list_of_maps_variable_value("workspace_templates")
    return _vscode_on(e2e_deployment) or any(config["name"] == VSCODE_SMALL_TEMPLATE for config in configs)


def _gpu_on(e2e_deployment: EndToEndDeployment) -> bool:
    return e2e_deployment.get_bool_variable_value(GPU_POOL_FLAG)


def _remote_access_off(e2e_deployment: EndToEndDeployment) -> dict[str, Any]:
    """The window variables CPU-only with the VS Code cards dormant: both flags off, unlisted everywhere."""
    cards = e2e_deployment.get_list_of_maps_variable_value("workspace_templates")
    names = [card["name"] for card in cards if card.get("app") == "vscode"]
    overrides: dict[str, Any] = {
        REMOTE_ACCESS_FLAG: False,
        GPU_POOL_FLAG: False,
        "workspace_nodepools": [
            {**pool, "templates": without_names(pool["templates"], names)} if pool.get("templates") else pool
            for pool in e2e_deployment.get_list_of_maps_variable_value("workspace_nodepools")
        ],
    }
    namespaces = e2e_deployment.get_list_of_maps_variable_value("workspace_namespaces")
    if namespaces:
        overrides["workspace_namespaces"] = [
            {**entry, "templates": without_names(entry.get("templates", ""), names)} for entry in namespaces
        ]
    return overrides


@pytest.fixture(scope="module")
def remote_access_window(e2e_deployment: EndToEndDeployment) -> Generator[dict[str, Any], None, None]:
    """The overrides with remote access off, which the last case restores, and the deployment's own.

    Skips the module when a workspace_namespaces mapping has no default entry, since only that
    entry offers cards in the namespace the cases use. A deployment with remote access or the GPU
    pool on has them turned off first; while a workspace of their cards lives, that is refused and
    the module skips. Any VS Code workspace past that point is the window's, deleted before the
    restoring apply.
    """
    e2e_deployment.ensure_deployed()
    namespaces = e2e_deployment.get_list_of_maps_variable_value("workspace_namespaces")
    if namespaces and not any(entry["name"] == WORKSPACE_NAMESPACE for entry in namespaces):
        pytest.skip(f"the workspace_namespaces mapping has no {WORKSPACE_NAMESPACE} entry to offer the cards in")
    original = e2e_deployment.snapshot_overrides(WINDOW_VARIABLES)
    started_on = _vscode_on(e2e_deployment) or _gpu_on(e2e_deployment)
    if started_on:
        try:
            e2e_deployment.ensure_deployed_with_overrides(_remote_access_off(e2e_deployment))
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
    if started_on or _window_open(e2e_deployment):
        # The workspaces of the cards the restoring apply removes pin their templates.
        with contextlib.suppress(Exception):
            kubectl_delete_workspaces_of_templates(VSCODE_TEMPLATES, WORKSPACE_NAMESPACE)
        e2e_deployment.restore_overrides(original)


@pytest.mark.order(ORDER_REMOTE_ACCESS)
def test_remote_access_is_off_while_the_vscode_cards_are_dormant(
    e2e_deployment: EndToEndDeployment, remote_access_window: dict[str, Any], e2e_workspace: str
) -> None:
    """With the flag off the sidecar port is closed, `jd image` needs no name, and no VS Code template renders.

    A declared VS Code card no pool lists, the preset's included, builds nothing and is offered nowhere.
    """
    e2e_deployment.ensure_deployed()

    assert _sidecar_port_closed_to_traefik(e2e_workspace), f"port {SIDECAR_PORT} must stay closed while the flag is off"
    status = e2e_deployment.cli.run_command(["jupyter-deploy", "image", "status"])
    assert "jupyterlab status:" in status.stdout, (
        f"with one image built, jd image status should pick it:\n{status.stdout}"
    )
    _assert_remote_access_images(e2e_deployment, built=False, detail=f"needs {REMOTE_ACCESS_FLAG} = true")
    vscode_cards = {
        card["name"]
        for card in e2e_deployment.get_list_of_maps_variable_value("workspace_templates")
        if card.get("app") == "vscode"
    }
    assert not vscode_cards & list_template_names(WORKSPACE_NAMESPACE), "a dormant VS Code card rendered a template"


@pytest.mark.order(ORDER_REMOTE_ACCESS + 1)
def test_enable_default_vscode_app_offers_the_vscode_cards(
    e2e_deployment: EndToEndDeployment, shared_namespace: str
) -> None:
    """Enabling the flag builds the image and offers the VS Code card and a pool-bound VS Code config on the strategy.

    The flag lists the vscode card, which the window declares if the deployment's cards lack it; with
    the GPU pool off, the vscode-gpu card stays dormant. With a workspace_namespaces mapping, a
    namespace offers only the cards its entry lists, so the default namespace's entry gets them all.
    """
    e2e_deployment.ensure_deployed()
    assert not _gpu_on(e2e_deployment), f"the window runs CPU-only, with {GPU_POOL_FLAG} off"
    configs = without_cards(
        e2e_deployment.get_list_of_maps_variable_value("workspace_templates"), [VSCODE_SMALL_TEMPLATE]
    )
    pools = e2e_deployment.get_list_of_maps_variable_value("workspace_nodepools")
    namespaces = e2e_deployment.get_list_of_maps_variable_value("workspace_namespaces")
    cards = [VSCODE_TEMPLATE_CONFIG, VSCODE_SMALL_TEMPLATE_CONFIG]
    overrides: dict[str, Any] = {
        REMOTE_ACCESS_FLAG: True,
        "workspace_templates": with_cards(configs, cards),
        "workspace_nodepools": pools_offering(pools, VSCODE_SMALL_TEMPLATE),
    }
    if namespaces:
        offered = [VSCODE_TEMPLATE_NAME, VSCODE_SMALL_TEMPLATE]
        overrides["workspace_namespaces"] = [
            {
                **entry,
                "templates": with_names(entry.get("templates", ""), offered),
            }
            if entry["name"] == WORKSPACE_NAMESPACE
            else entry
            for entry in namespaces
        ]
    for key, value in overrides.items():
        e2e_deployment.update_override_value(key, value)
    # The flag is written but not applied yet.
    _assert_remote_access_images(e2e_deployment, built=False, detail=f"{REMOTE_ACCESS_FLAG} is set, run jd up")
    e2e_deployment.ensure_deployed_with([])

    image_uri = e2e_deployment.cli.get_str_output("vscode_image_uri")
    assert ".dkr.ecr." in image_uri, f"vscode_image_uri is not an ECR image: {image_uri!r}"
    sidecar_uri = e2e_deployment.cli.get_str_output("ws_proxy_image_uri")
    assert ".dkr.ecr." in sidecar_uri, f"ws_proxy_image_uri is not an ECR image: {sidecar_uri!r}"
    templates = {name: get_template(name, WORKSPACE_NAMESPACE) for name in VSCODE_TEMPLATES}
    for template in templates.values():
        assert template["metadata"]["labels"]["workspace.jupyter.org/default-template"] == "false"
        assert template["spec"]["defaultImage"] == image_uri
        assert template["spec"]["defaultAccessStrategy"] == {"name": WEBSOCKET_STRATEGY, "namespace": shared_namespace}
        assert "defaultIdleShutdown" not in template["spec"], "VS Code workspaces have no idle shutdown yet"
    small = templates[VSCODE_SMALL_TEMPLATE]["spec"]
    assert small["displayName"] == VSCODE_SMALL_TEMPLATE_CONFIG["display_name"]
    assert small["resourceBounds"]["resources"]["cpu"] == {"min": "1", "max": "1"}
    assert small["resourceBounds"]["resources"]["memory"] == {"min": "2Gi", "max": "2Gi"}

    assert not resource_absent("workspaceaccessstrategies", WEBSOCKET_STRATEGY, shared_namespace), (
        f"{WEBSOCKET_STRATEGY} missing from {shared_namespace}"
    )
    assert VSCODE_GPU_TEMPLATE_NAME not in list_template_names(WORKSPACE_NAMESPACE), (
        f"{VSCODE_GPU_TEMPLATE_NAME} rendered with {GPU_POOL_FLAG} off"
    )
    assert _ingress_policy_ports(WORKSPACE_NAMESPACE) == {
        ROUTER_NAMESPACE: {WORKSPACE_APP_PORT, SIDECAR_PORT},
        OPERATOR_NAMESPACE: {WORKSPACE_APP_PORT},
    }
    unnamed = e2e_deployment.cli.run_command_expecting_failure(["jupyter-deploy", "image", "status"])
    assert "jd image list" in unnamed, f"with several images built, jd image status should ask for --name:\n{unnamed}"
    _assert_remote_access_images(e2e_deployment, built=True)


@pytest.mark.order(ORDER_REMOTE_ACCESS + 2)
def test_vscode_card_is_offered_only_in_namespaces_that_list_it(
    e2e_deployment: EndToEndDeployment, remote_access_window: dict[str, Any]
) -> None:
    """With the flag on, a workspace_namespaces entry offers the VS Code card only when its templates list vscode.

    The mapping gives the default namespace every card it offers without a mapping, so the later cases keep
    their cards there; the window's restoring apply drops the two extra namespaces.
    """
    e2e_deployment.ensure_deployed()
    if e2e_deployment.get_list_of_maps_variable_value("workspace_namespaces"):
        pytest.skip("the deployment has its own workspace_namespaces mapping")
    teams = ",".join(e2e_deployment.get_list_str_variable_value("oauth_allowed_teams"))
    offered = [card["name"] for card in e2e_deployment.get_list_of_maps_variable_value("workspace_templates")]
    e2e_deployment.ensure_deployed_with_overrides(
        {
            "workspace_namespaces": [
                {"name": WORKSPACE_NAMESPACE, "teams": teams, "templates": ",".join(dict.fromkeys(offered))},
                {"name": LISTED_NAMESPACE, "teams": teams, "templates": VSCODE_TEMPLATE_NAME},
                {"name": UNLISTED_NAMESPACE, "teams": teams},
            ]
        }
    )

    assert list_template_names(LISTED_NAMESPACE) == {DEFAULT_WORKSPACE_TEMPLATE, VSCODE_TEMPLATE_NAME}
    assert list_template_names(UNLISTED_NAMESPACE) == {DEFAULT_WORKSPACE_TEMPLATE}


@pytest.mark.order(ORDER_REMOTE_ACCESS + 3)
def test_vscode_workspace_runs_with_the_sidecar_and_hands_out_an_ssh_connection(
    e2e_deployment: EndToEndDeployment, eks_domain: str, impersonation_group: str
) -> None:
    """A workspace from the VS Code card runs with the sidecar, and a team member gets a wss URL to it.

    The jd server commands reach the workspace container of the two-container pod. The connection
    request runs as a member of the workspace RBAC team, the identity the plugin uses.
    """
    e2e_deployment.ensure_deployed()
    with contextlib.suppress(Exception):
        kubectl_delete_workspace(VSCODE_WORKSPACE, namespace=WORKSPACE_NAMESPACE)

    # The VS Code card pins OwnerOnly: the team member who requests the connection owns the workspace.
    kubectl_apply_workspace(
        VSCODE_WORKSPACE, WORKSPACES_DIR, as_user=IMPERSONATED_USER, as_groups=[impersonation_group]
    )
    try:
        kubectl_poll_workspace_status(VSCODE_WORKSPACE, "Running", namespace=WORKSPACE_NAMESPACE, timeout_s=600)
        pod = kubectl_get_workspace_pod(VSCODE_WORKSPACE, WORKSPACE_NAMESPACE)
        ready = {status["name"]: status["ready"] for status in pod["status"].get("containerStatuses", [])}
        assert ready.get(SIDECAR_CONTAINER) is True, f"{SIDECAR_CONTAINER} missing or not ready: {ready}"
        # CPU-only: the VS Code card runs on the cpu pool, on a node without GPUs.
        node = pod["spec"]["nodeName"]
        nodepool = run_kubectl(
            "get", "node", node, "-o", r"jsonpath={.metadata.labels.karpenter\.sh/nodepool}", check=True
        ).stdout.strip()
        assert nodepool == CPU_NODEPOOL, f"VS Code pod node has nodepool '{nodepool}', expected '{CPU_NODEPOOL}'"
        assert get_node_allocatable_gpu_count(node) == 0, f"VS Code pod landed on a GPU node: {node}"
        images = {container["name"]: container["image"] for container in pod["spec"]["containers"]}
        assert images[SIDECAR_CONTAINER] == e2e_deployment.cli.get_str_output("ws_proxy_image_uri"), images
        for name in (VSCODE_IMAGE_NAME, SIDECAR_IMAGE_NAME):
            image = e2e_deployment.cli.run_command(["jupyter-deploy", "image", "status", "--name", name])
            assert "Available" in image.stdout, f"jd image status does not see the {name} image:\n{image.stdout}"

        e2e_deployment.cli.wait_for_workspace_pod_exec_ready(VSCODE_WORKSPACE, scope=WORKSPACE_NAMESPACE, timeout_s=60)
        for tool in IMAGE_TOOLS:
            e2e_deployment.cli.run_exec_with_retry(
                ["jupyter-deploy", "server", "exec", "--name", VSCODE_WORKSPACE, "--scope", WORKSPACE_NAMESPACE]
                + ["--", tool, "--version"]
            )
        e2e_deployment.cli.run_command(
            ["jupyter-deploy", "server", "logs", "--name", VSCODE_WORKSPACE, "--scope", WORKSPACE_NAMESPACE]
        )

        connection = kubectl_request_workspace_connection(
            VSCODE_WORKSPACE, WORKSPACE_NAMESPACE, as_user=IMPERSONATED_USER, as_groups=[impersonation_group]
        )
        url = urlparse(connection["status"]["workspaceConnectionUrl"])
        assert url.scheme == "wss", f"connection URL is not wss: {url.geturl()}"
        assert url.netloc == eks_domain, f"connection URL does not point at the deployment: {url.geturl()}"
        token = parse_qs(url.query).get("token", [""])[0]
        assert token, f"connection URL carries no token: {url.geturl()}"

        route = url._replace(query="").geturl()
        assert _websocket_upgrade_status(route, token) == 101
        without_token = _websocket_upgrade_status(route, None)
        assert 400 <= without_token < 500, f"the route answered {without_token} to an upgrade without a token"

        assert probe_workspace_allowed(
            VSCODE_WORKSPACE,
            from_namespace=ROUTER_NAMESPACE,
            workspace_namespace=WORKSPACE_NAMESPACE,
            port=SIDECAR_PORT,
            pod_labels=ROUTER_POD_LABELS,
        ), f"the Traefik pods should reach the sidecar port {SIDECAR_PORT}"
        for denied in (ROUTER_NAMESPACE, OPERATOR_NAMESPACE, WORKSPACE_NAMESPACE):
            assert not probe_workspace(
                VSCODE_WORKSPACE, from_namespace=denied, workspace_namespace=WORKSPACE_NAMESPACE, port=SIDECAR_PORT
            ), f"a pod without the Traefik labels in {denied} should be denied the sidecar port {SIDECAR_PORT}"
        with temporary_namespace(PROBE_NAMESPACE):
            assert not probe_workspace(
                VSCODE_WORKSPACE,
                from_namespace=PROBE_NAMESPACE,
                workspace_namespace=WORKSPACE_NAMESPACE,
                port=SIDECAR_PORT,
            ), f"an unrelated namespace should be denied the sidecar port {SIDECAR_PORT}"
        # The API server resets kubernetes.io/metadata.name to the namespace's real name.
        with temporary_namespace(SPOOF_NAMESPACE, labels={"kubernetes.io/metadata.name": ROUTER_NAMESPACE}):
            assert not probe_workspace(
                VSCODE_WORKSPACE,
                from_namespace=SPOOF_NAMESPACE,
                workspace_namespace=WORKSPACE_NAMESPACE,
                port=SIDECAR_PORT,
                pod_labels=ROUTER_POD_LABELS,
            ), f"a namespace forging the router name should be denied the sidecar port {SIDECAR_PORT}"

        # Turning every VS Code card into a JupyterLab one keeps the card names but removes the
        # strategy this workspace connects through: refused while it lives. The flag needs a VS Code
        # card with the vscode alias, so it goes off, and the cpu pool lists the vscode card by name
        # to keep its template rendered.
        cards = e2e_deployment.get_list_of_maps_variable_value("workspace_templates")
        pools = e2e_deployment.get_list_of_maps_variable_value("workspace_nodepools")
        error = _refused_by_config_or_up(
            e2e_deployment,
            {
                REMOTE_ACCESS_FLAG: False,
                "workspace_templates": [
                    {**{k: v for k, v in card.items() if k != "alias"}, "app": "jupyterlab"}
                    if card.get("app") == "vscode"
                    else card
                    for card in cards
                ],
                "workspace_nodepools": [
                    {**pool, "templates": with_names(pool.get("templates", ""), [VSCODE_TEMPLATE_NAME])}
                    if pool.get("alias") == "cpu"
                    else pool
                    for pool in pools
                ],
            },
        )
        assert "still connect through it" in error and VSCODE_WORKSPACE in error, error
        assert e2e_deployment.cli.get_str_output("ws_proxy_image_uri"), "the refused change removed the sidecar image"
    finally:
        kubectl_delete_workspace(VSCODE_WORKSPACE, namespace=WORKSPACE_NAMESPACE)


@pytest.mark.order(ORDER_REMOTE_ACCESS + 4)
def test_deleted_websocket_strategy_is_repaired_on_apply(
    e2e_deployment: EndToEndDeployment, shared_namespace: str
) -> None:
    """An apply re-creates the WebSocket strategy after a CRD wipe orphaned it (#270 for the OAuth one).

    The operator holds the strategy with a finalizer for the templates that reference it; a CRD
    wipe takes the finalizer with the object, so the test clears it the same way.
    """
    e2e_deployment.ensure_deployed()
    run_kubectl(
        "delete", "workspaceaccessstrategy", WEBSOCKET_STRATEGY, "-n", shared_namespace, "--wait=false", check=True
    )
    patched = run_kubectl(
        "patch",
        "workspaceaccessstrategy",
        WEBSOCKET_STRATEGY,
        "-n",
        shared_namespace,
        "--type=merge",
        "-p",
        '{"metadata":{"finalizers":null}}',
    )
    assert patched.returncode == 0 or "not found" in patched.stderr.lower(), patched.stderr
    poll(
        lambda: resource_absent("workspaceaccessstrategies", WEBSOCKET_STRATEGY, shared_namespace),
        timeout_s=REMOVAL_TIMEOUT_S,
        msg=f"{WEBSOCKET_STRATEGY} still present after its deletion",
    )

    e2e_deployment.ensure_deployed_with([])

    assert not resource_absent("workspaceaccessstrategies", WEBSOCKET_STRATEGY, shared_namespace), (
        f"{WEBSOCKET_STRATEGY} was not re-created by the apply"
    )


@pytest.mark.order(ORDER_REMOTE_ACCESS + 5)
def test_disable_remote_access_removes_the_vscode_cards(
    e2e_deployment: EndToEndDeployment, shared_namespace: str, remote_access_window: dict[str, Any], e2e_workspace: str
) -> None:
    """Disabling the flag removes the VS Code cards, the strategy and the image, and closes the sidecar port."""
    e2e_deployment.ensure_deployed()
    e2e_deployment.restore_overrides(remote_access_window["overrides"])

    for name in VSCODE_TEMPLATES:
        poll(
            lambda name=name: resource_absent("workspacetemplates", name, WORKSPACE_NAMESPACE),
            timeout_s=REMOVAL_TIMEOUT_S,
            msg=f"{name} WorkspaceTemplate still present after disabling {REMOTE_ACCESS_FLAG}",
        )
    poll(
        lambda: resource_absent("workspaceaccessstrategies", WEBSOCKET_STRATEGY, shared_namespace),
        timeout_s=REMOVAL_TIMEOUT_S,
        msg=f"{WEBSOCKET_STRATEGY} still present after disabling {REMOTE_ACCESS_FLAG}",
    )
    for output_name, name in (("vscode_image_uri", VSCODE_IMAGE_NAME), ("ws_proxy_image_uri", SIDECAR_IMAGE_NAME)):
        assert e2e_deployment.cli.get_str_output(output_name) == ""
        unbuilt = e2e_deployment.cli.run_command_expecting_failure(
            ["jupyter-deploy", "image", "status", "--name", name]
        )
        assert "not built" in unbuilt and REMOTE_ACCESS_FLAG in unbuilt, unbuilt
    _assert_remote_access_images(e2e_deployment, built=False, detail=f"needs {REMOTE_ACCESS_FLAG} = true")
    assert _ingress_policy_ports(WORKSPACE_NAMESPACE) == {
        ROUTER_NAMESPACE: {WORKSPACE_APP_PORT},
        OPERATOR_NAMESPACE: {WORKSPACE_APP_PORT},
    }
    assert _sidecar_port_closed_to_traefik(e2e_workspace), f"port {SIDECAR_PORT} must close again with the flag off"
