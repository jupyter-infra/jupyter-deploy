"""E2E tests for the jd health command on the EKS OIDC template."""

import json
import re
import time

import pytest
from pytest_jupyter_deploy.deployment import EndToEndDeployment

# A CR sub-component renders as a non-empty "label: value" pair (e.g. "access-resources: 2").
_LABELED_VALUE_RE = re.compile(r"^\S.*: \S.*$")


@pytest.mark.usefixtures("kubernetes_cluster_login")
def test_health_all_layers(e2e_deployment: EndToEndDeployment) -> None:
    """Verify jd health runs all layers and reports status for each."""
    e2e_deployment.ensure_deployed()

    result = e2e_deployment.cli.run_command(["jupyter-deploy", "health"])
    output = result.stdout

    for layer in ["cluster", "load-balancer", "storage", "components", "images"]:
        assert layer in output, f"Expected layer '{layer}' in health output"
    assert "Connection" in output, "Expected 'Connection' in health output"


@pytest.mark.usefixtures("kubernetes_cluster_login")
def test_health_json(e2e_deployment: EndToEndDeployment) -> None:
    """Verify --json returns valid JSON with expected fields."""
    e2e_deployment.ensure_deployed()

    result = e2e_deployment.cli.run_command(["jupyter-deploy", "health", "--json"])
    data = json.loads(result.stdout)

    assert "layers" in data, f"Expected 'layers' key, got: {list(data.keys())}"
    assert "connection" in data, f"Expected 'connection' key, got: {list(data.keys())}"

    layers = data["layers"]
    assert len(layers) >= 3, f"Expected at least 3 layer rows, got {len(layers)}"

    for entry in layers:
        assert "layer" in entry
        assert "name" in entry
        assert "status" in entry
        assert "status_category" in entry
        assert "detail" in entry
        assert "sub_component" in entry
        assert "skipped" in entry
        assert entry["status_category"] in ("healthy", "in-progress", "degraded")

    conn = data["connection"]
    assert "status_category" in conn
    assert "detail" in conn
    assert "skipped" in conn
    assert conn["status_category"] in ("healthy", "degraded")


def test_health_cluster_layer(e2e_deployment: EndToEndDeployment) -> None:
    """Verify --cluster reports healthy with version."""
    e2e_deployment.ensure_deployed()

    result = e2e_deployment.cli.run_command(["jupyter-deploy", "health", "--cluster", "--json"])
    data = json.loads(result.stdout)

    layers = data["layers"]
    assert len(layers) == 1
    assert layers[0]["layer"] == "cluster"
    assert layers[0]["status_category"] == "healthy"
    assert layers[0]["name"] != ""
    assert layers[0]["status"] == "Active"
    assert layers[0]["detail"].startswith("v")
    assert layers[0]["skipped"] is False


@pytest.mark.usefixtures("kubernetes_cluster_login")
def test_health_components_layer(e2e_deployment: EndToEndDeployment) -> None:
    """Verify --components returns one row per manifest component."""
    e2e_deployment.ensure_deployed()

    manifest = e2e_deployment.get_manifest()
    manifest_components = manifest.get_components()

    result = e2e_deployment.cli.run_command(["jupyter-deploy", "health", "--components", "--json"])
    data = json.loads(result.stdout)

    layers = data["layers"]
    assert len(layers) == len(manifest_components), f"Expected {len(manifest_components)} components, got {len(layers)}"

    names = {entry["name"] for entry in layers}
    for name in manifest_components:
        assert name in names, f"Expected component '{name}' in health output"

    # Components whose health is existence-based, keyed by manifest type.
    crd_names = {n for n, c in manifest_components.items() if c.type == "CustomResourceDefinition"}
    cr_names = {n for n, c in manifest_components.items() if c.type == "CustomResourceWithoutStatus"}
    helm_names = {n for n, c in manifest_components.items() if c.type == "HelmRelease"}
    daemonset_names = {n for n, c in manifest_components.items() if c.type == "DaemonSet"}
    cronjob_names = {n for n, c in manifest_components.items() if c.type == "CronJob"}
    # The eks-oidc template declares the 3 Workspace CRDs + the access-strategy and template CRs.
    assert len(crd_names) >= 3, f"Expected >= 3 CustomResourceDefinition components, got {sorted(crd_names)}"
    assert len(cr_names) >= 2, f"Expected >= 2 CustomResourceWithoutStatus components, got {sorted(cr_names)}"
    # The 10 platform charts are surfaced as HelmRelease components: five core charts
    # (traefik-crds, workspace-defaults, workspace-operator, workspace-router, github-rbac)
    # plus cluster-autoscaler, fluent-bit (logging defaults on), and the three Karpenter
    # autoscaling charts (karpenter-chart, keda-chart, prometheus-chart).
    assert len(helm_names) == 10, f"Expected 10 HelmRelease components, got {sorted(helm_names)}"
    # Core add-on DaemonSets (aws-node, kube-proxy, efs-csi-node) are surfaced as DaemonSet components (#298).
    assert {"aws-node", "kube-proxy", "efs-csi-node"} <= daemonset_names, (
        f"Expected aws-node + kube-proxy + efs-csi-node DaemonSet components, got {sorted(daemonset_names)}"
    )

    def _validate_entries(entries: list) -> None:
        for entry in entries:
            assert entry["layer"] == "components"
            name = entry["name"]
            if name in cronjob_names:
                assert entry["status_category"] in ("healthy", "in-progress"), (
                    f"CronJob '{name}' unexpected status_category: {entry['status_category']}"
                )
            else:
                assert entry["status_category"] == "healthy", (
                    f"Component '{name}' not healthy: status_category={entry['status_category']}"
                )
            assert entry["status"] != ""

            if name in crd_names:
                # CRD rows surface the served API version (e.g. v1alpha1) in details.
                assert entry["status"] == "Present", f"CRD '{name}' status: {entry['status']}"
                assert entry["detail"] == "v1alpha1", f"CRD '{name}' detail: {entry['detail']}"

            if name in cr_names:
                # Access-strategy / template rows surface their namespace in details and a labeled
                # value (access-resources count / access-strategy ref) in the sub-component cell.
                assert entry["status"] == "Present", f"CR '{name}' status: {entry['status']}"
                assert entry["detail"] != "", f"CR '{name}' should surface its namespace in detail"
                assert _LABELED_VALUE_RE.match(entry["sub_component"]), (
                    f"CR '{name}' sub-component should be a 'label: value' pair, got: {entry['sub_component']!r}"
                )

            if name in helm_names:
                # HelmRelease rows report the release status, the target namespace in details,
                # and a "resources: <count>" sub-component with a positive object count. In JSON
                # output sub_component is the raw payload; the table renders it as "resources: N".
                assert entry["status"] == "deployed", f"HelmRelease '{name}' status: {entry['status']}"
                assert entry["detail"] != "", f"HelmRelease '{name}' should surface its namespace in detail"
                sub = json.loads(entry["sub_component"])
                assert sub["name"] == "resources", f"HelmRelease '{name}' sub-component label: {sub['name']!r}"
                assert int(sub["status"]) > 0, f"HelmRelease '{name}' should track at least one resource: {sub!r}"

    # Core add-on DaemonSets (aws-node, kube-proxy) can transiently report 'degraded' while
    # Karpenter scales nodes and their pods start on a newly-joined node — not a deploy failure.
    # Retry the per-component validation (re-fetching health) to let them settle; the final
    # attempt re-raises, so a component that stays unhealthy still fails the test.
    # 5 attempts x 45s = ~3 min window, enough to cover a Karpenter node provision +
    # CNI (aws-node) pod init cycle, which can take 1-2 min.
    max_attempts = 5
    retry_interval_s = 45
    for attempt in range(1, max_attempts + 1):
        try:
            _validate_entries(layers)
            break
        except AssertionError:
            if attempt == max_attempts:
                raise
            time.sleep(retry_interval_s)
            result = e2e_deployment.cli.run_command(["jupyter-deploy", "health", "--components", "--json"])
            layers = json.loads(result.stdout)["layers"]


def test_health_load_balancer_layer(e2e_deployment: EndToEndDeployment) -> None:
    """Verify --load-balancer reports active state."""
    e2e_deployment.ensure_deployed()

    result = e2e_deployment.cli.run_command(["jupyter-deploy", "health", "--load-balancer", "--json"])
    data = json.loads(result.stdout)

    layers = data["layers"]
    assert len(layers) == 1
    assert layers[0]["layer"] == "load-balancer"
    assert layers[0]["status_category"] == "healthy"
    assert layers[0]["name"] != ""
    assert layers[0]["status"] == "Active"


def test_health_images_layer(e2e_deployment: EndToEndDeployment) -> None:
    """Verify --images reports one row per image: available with its latest tag, or skipped behind its flag."""
    e2e_deployment.ensure_deployed()

    manifest = e2e_deployment.get_manifest()
    manifest_images = manifest.get_images()

    result = e2e_deployment.cli.run_command(["jupyter-deploy", "health", "--images", "--json"])
    data = json.loads(result.stdout)

    layers = data["layers"]
    assert len(layers) == len(manifest_images), f"Expected {len(manifest_images)} images, got {len(layers)}"

    names = {entry["name"] for entry in layers}
    for name in manifest_images:
        assert name in names, f"Expected image '{name}' in health output"

    for entry in layers:
        assert entry["layer"] == "images"
        if entry["skipped"]:
            # Only an image behind a template flag that is off, or a hinted condition, may be unbuilt.
            image = manifest_images[entry["name"]]
            assert image.enabled_by or image.enabled_hint, f"unbuilt image without an enabling flag or hint: {entry}"
            assert entry["status"] == "not built" and entry["status_category"] == "healthy", entry
            expected = f"needs {image.enabled_by} = true" if image.enabled_by else image.enabled_hint
            assert entry["detail"] == expected, entry
            continue
        # Status reflects ECR presence; a deployed image must be available.
        assert entry["status"] == "Available"
        assert entry["status_category"] == "healthy"
        # Detail is the latest non-'latest' tag.
        assert entry["detail"] != "latest"


def test_health_connection_flag(e2e_deployment: EndToEndDeployment) -> None:
    """Verify --connection confirms URL responds with expected status."""
    e2e_deployment.ensure_deployed()

    result = e2e_deployment.cli.run_command(["jupyter-deploy", "health", "--connection", "--json"])
    data = json.loads(result.stdout)

    assert "connection" in data, f"Expected 'connection' key, got: {list(data.keys())}"
    assert data["layers"] == [], "Expected empty 'layers' with --connection only"
    conn = data["connection"]
    assert conn["status_category"] == "healthy"
    assert "status=" in conn["detail"]


def test_health_storage_layer(e2e_deployment: EndToEndDeployment) -> None:
    """Verify --storage reports each file system and bucket of the deployment healthy, or one skipped row if none."""
    e2e_deployment.ensure_deployed()

    result = e2e_deployment.cli.run_command(["jupyter-deploy", "health", "--storage", "--json"])
    rows = json.loads(result.stdout)["layers"]

    assert rows, "Expected at least one storage row"
    assert all(r["layer"] == "storage" for r in rows), rows
    if len(rows) == 1 and rows[0]["skipped"]:
        return
    for row in rows:
        assert row["status_category"] == "healthy", row
