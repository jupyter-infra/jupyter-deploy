"""E2E tests for VS Code on GPU nodes (enable_default_vscode_app with enable_default_gpu_pool) on the EKS OIDC template.

One window with both flags off->on->off, each change a jd config plus jd up: with both on, the GPU
flag lists the preset's vscode-gpu card on the gpu pool. The first case turns them on (declaring
the cards if the deployment's lack them), the next runs a VS Code GPU workspace, and the last
restores the flags and checks the card goes dormant. remote_gpu_window restores the variables if a
case leaves them changed. Gated on JD_E2E_GPU_ENABLED (needs G/VT on-demand quota in the account).
"""

import contextlib
from collections.abc import Generator
from typing import Any
from urllib.parse import urlparse

import pytest
from pytest_jupyter_deploy.deployment import EndToEndDeployment
from pytest_jupyter_deploy.kubernetes.kubectl import resource_absent, run_kubectl
from pytest_jupyter_deploy.kubernetes.nodes import get_node_allocatable_gpu_count
from pytest_jupyter_deploy.plugin import skip_if_testvars_not_set
from pytest_jupyter_deploy.polling import poll
from pytest_jupyter_deploy.workspaces.kubectl import (
    kubectl_apply_workspace,
    kubectl_delete_workspace,
    kubectl_delete_workspaces_of_templates,
    kubectl_get_workspace_pod,
    kubectl_poll_workspace_status,
    kubectl_request_workspace_connection,
)
from pytest_jupyter_deploy.workspaces.template import get_template, list_template_names

from .constants import (
    GPU_NODEPOOL,
    GPU_POOL_FLAG,
    GPU_ROLE,
    GPU_SHARED_TEMPLATE_CONFIG,
    GPU_TEMPLATE_CONFIG,
    IMPERSONATED_USER,
    ORDER_REMOTE_GPU,
    REMOTE_ACCESS_FLAG,
    SIDECAR_CONTAINER,
    VSCODE_GPU_TEMPLATE_CONFIG,
    VSCODE_GPU_TEMPLATE_NAME,
    VSCODE_GPU_WORKSPACE,
    VSCODE_TEMPLATE_CONFIG,
    WEBSOCKET_STRATEGY,
    WORKSPACE_NAMESPACE,
    WORKSPACES_DIR,
)
from .overrides import with_cards, with_names

# The variables the window rewrites: both flags, the cards, and the mapping that offers them.
WINDOW_VARIABLES = [REMOTE_ACCESS_FLAG, GPU_POOL_FLAG, "workspace_templates", "workspace_namespaces"]
# The cards both flags need: each flag's own, and the GPU aliases of the other flags.
WINDOW_CARDS = [VSCODE_TEMPLATE_CONFIG, GPU_TEMPLATE_CONFIG, GPU_SHARED_TEMPLATE_CONFIG, VSCODE_GPU_TEMPLATE_CONFIG]
# Bound for the operator to finalize a removed template.
REMOVAL_TIMEOUT_S = 120

pytestmark = [
    pytest.mark.gpu,
    pytest.mark.mutating,
    pytest.mark.usefixtures("kubernetes_cluster_login", "remote_gpu_window"),
]


def _kubectl_stdout(*args: str) -> str:
    return run_kubectl(*args, check=True).stdout.strip()


@pytest.fixture(scope="module")
def remote_gpu_window(e2e_deployment: EndToEndDeployment) -> Generator[dict[str, Any], None, None]:
    """The deployment's own window variables, which the last case restores; restored here if a case left them."""
    e2e_deployment.ensure_deployed()
    original = e2e_deployment.snapshot_overrides(WINDOW_VARIABLES)
    yield original
    if e2e_deployment.snapshot_overrides(WINDOW_VARIABLES) != original:
        # A live VS Code GPU workspace pins its template and the pool.
        with contextlib.suppress(Exception):
            kubectl_delete_workspaces_of_templates([VSCODE_GPU_TEMPLATE_NAME], WORKSPACE_NAMESPACE)
        e2e_deployment.restore_overrides(original)


@pytest.mark.order(ORDER_REMOTE_GPU)
@skip_if_testvars_not_set(["JD_E2E_GPU_ENABLED"])
def test_vscode_and_gpu_flags_offer_the_vscode_gpu_card(
    e2e_deployment: EndToEndDeployment, shared_namespace: str
) -> None:
    """With both flags on, the vscode-gpu card renders on the gpu pool's role, with the VS Code image and strategy.

    With a workspace_namespaces mapping, a namespace offers only the cards its entry lists, so the
    default namespace's entry gets the VS Code cards.
    """
    e2e_deployment.ensure_deployed()
    cards = e2e_deployment.get_list_of_maps_variable_value("workspace_templates")
    overrides: dict[str, Any] = {
        REMOTE_ACCESS_FLAG: True,
        GPU_POOL_FLAG: True,
        "workspace_templates": with_cards(cards, WINDOW_CARDS),
    }
    namespaces = e2e_deployment.get_list_of_maps_variable_value("workspace_namespaces")
    if namespaces:
        offered = [VSCODE_TEMPLATE_CONFIG["name"], VSCODE_GPU_TEMPLATE_NAME]
        overrides["workspace_namespaces"] = [
            {**entry, "templates": with_names(entry.get("templates", ""), offered)}
            if entry["name"] == WORKSPACE_NAMESPACE
            else entry
            for entry in namespaces
        ]
    e2e_deployment.ensure_deployed_with_overrides(overrides)

    assert VSCODE_GPU_TEMPLATE_NAME in list_template_names(WORKSPACE_NAMESPACE)
    spec = get_template(VSCODE_GPU_TEMPLATE_NAME, WORKSPACE_NAMESPACE)["spec"]
    assert spec["defaultNodeSelector"] == {"jupyter-deploy/role": GPU_ROLE}, spec["defaultNodeSelector"]
    assert spec["defaultImage"] == e2e_deployment.cli.get_str_output("vscode_image_uri")
    assert spec["defaultAccessStrategy"] == {"name": WEBSOCKET_STRATEGY, "namespace": shared_namespace}
    assert spec["resourceBounds"]["resources"]["nvidia.com/gpu"] == {"min": "1", "max": "1"}
    assert (spec["defaultAccessType"], spec["defaultOwnershipType"]) == ("OwnerOnly", "OwnerOnly")


@pytest.mark.order(ORDER_REMOTE_GPU + 1)
@skip_if_testvars_not_set(["JD_E2E_GPU_ENABLED"])
def test_vscode_gpu_workspace_runs_on_a_gpu_node_with_the_sidecar(
    e2e_deployment: EndToEndDeployment, eks_domain: str, impersonation_group: str
) -> None:
    """A workspace from the vscode-gpu card lands on a gpu pool node, sees its GPU, and hands out an SSH connection."""
    e2e_deployment.ensure_deployed()
    with contextlib.suppress(Exception):
        kubectl_delete_workspace(VSCODE_GPU_WORKSPACE, namespace=WORKSPACE_NAMESPACE)

    # The card pins OwnerOnly: the team member who requests the connection owns the workspace.
    kubectl_apply_workspace(
        VSCODE_GPU_WORKSPACE, WORKSPACES_DIR, as_user=IMPERSONATED_USER, as_groups=[impersonation_group]
    )
    try:
        # First start provisions a GPU node and pulls the image; allow minutes.
        kubectl_poll_workspace_status(VSCODE_GPU_WORKSPACE, "Running", namespace=WORKSPACE_NAMESPACE, timeout_s=900)
        pod = kubectl_get_workspace_pod(VSCODE_GPU_WORKSPACE, WORKSPACE_NAMESPACE)
        ready = {status["name"]: status["ready"] for status in pod["status"].get("containerStatuses", [])}
        assert ready.get(SIDECAR_CONTAINER) is True, f"{SIDECAR_CONTAINER} missing or not ready: {ready}"

        node = pod["spec"]["nodeName"]
        nodepool = _kubectl_stdout("get", "node", node, "-o", r"jsonpath={.metadata.labels.karpenter\.sh/nodepool}")
        assert nodepool == GPU_NODEPOOL, f"VS Code GPU pod node has nodepool '{nodepool}', expected '{GPU_NODEPOOL}'"
        assert get_node_allocatable_gpu_count(node) >= 1, "Device plugin did not register nvidia.com/gpu"

        e2e_deployment.cli.wait_for_workspace_pod_exec_ready(
            VSCODE_GPU_WORKSPACE, scope=WORKSPACE_NAMESPACE, timeout_s=60
        )
        result = e2e_deployment.cli.run_exec_with_retry(
            ["jupyter-deploy", "server", "exec", "--name", VSCODE_GPU_WORKSPACE, "--scope", WORKSPACE_NAMESPACE]
            + ["--", "nvidia-smi", "-L"]
        )
        assert result.stdout.count("GPU ") == 1, f"nvidia-smi should list one GPU:\n{result.stdout}"

        connection = kubectl_request_workspace_connection(
            VSCODE_GPU_WORKSPACE, WORKSPACE_NAMESPACE, as_user=IMPERSONATED_USER, as_groups=[impersonation_group]
        )
        url = urlparse(connection["status"]["workspaceConnectionUrl"])
        assert url.scheme == "wss" and url.netloc == eks_domain, f"unexpected connection URL: {url.geturl()}"
    finally:
        kubectl_delete_workspace(VSCODE_GPU_WORKSPACE, namespace=WORKSPACE_NAMESPACE)


@pytest.mark.order(ORDER_REMOTE_GPU + 2)
@skip_if_testvars_not_set(["JD_E2E_GPU_ENABLED"])
def test_restoring_the_flags_makes_the_vscode_gpu_card_dormant(
    e2e_deployment: EndToEndDeployment, remote_gpu_window: dict[str, Any]
) -> None:
    """Restoring the deployment's flags removes the vscode-gpu template unless both were already on."""
    e2e_deployment.ensure_deployed()
    e2e_deployment.restore_overrides(remote_gpu_window)

    both_on = e2e_deployment.get_bool_variable_value(REMOTE_ACCESS_FLAG) and e2e_deployment.get_bool_variable_value(
        GPU_POOL_FLAG
    )
    if both_on:
        assert VSCODE_GPU_TEMPLATE_NAME in list_template_names(WORKSPACE_NAMESPACE)
    else:
        poll(
            lambda: resource_absent("workspacetemplates", VSCODE_GPU_TEMPLATE_NAME, WORKSPACE_NAMESPACE),
            timeout_s=REMOVAL_TIMEOUT_S,
            msg=f"{VSCODE_GPU_TEMPLATE_NAME} still rendered after restoring the flags",
        )
