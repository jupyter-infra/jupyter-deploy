"""Tests for the template module."""

import filecmp
import json
import re
import tomllib
import unittest
from pathlib import Path

import yaml

from jupyter_deploy_tf_aws_eks_oidc.template import TEMPLATE_PATH

MANDATORY_TEMPLATE_STRPATHS: list[str] = [
    "manifest.yaml",
    "variables.yaml",
    "AGENT.md.template",
    "TROUBLESHOOT.md.template",
    "engine/presets/defaults-all.tfvars",
    "engine/presets/destroy.tfvars",
    "engine/main.tf",
    "engine/outputs.tf",
    "engine/variables.tf",
    "engine/waiter.tf",
    "engine/local-await-router.sh.tftpl",
    "engine/local-destroy-workspaces.sh.tftpl",
    "charts/workspace-defaults/Chart.yaml",
    "charts/github-rbac/Chart.yaml",
    "charts/fsx-scaffold/Chart.yaml",
    "charts/workspace-isolation/Chart.yaml",
    # Existence only — its version is deliberately decoupled from the template
    # version (see CHART_DIRS), so it does not belong there.
    "charts/karpenter-nodepools/Chart.yaml",
]

CHART_DIRS: list[str] = [
    "charts/workspace-defaults",
    "charts/github-rbac",
    "charts/fsx-scaffold",
    "charts/workspace-isolation",
]


def test_template_path_exists() -> None:
    assert TEMPLATE_PATH.exists()
    assert TEMPLATE_PATH.is_dir()


def test_mandatory_template_files_exist() -> None:
    for file_str_path in MANDATORY_TEMPLATE_STRPATHS:
        relative_path = Path(*file_str_path.split("/"))
        full_path = TEMPLATE_PATH / relative_path

        assert full_path.exists(), f"missing file: {relative_path}"
        assert full_path.is_file(), f"not a file: {relative_path}"


# The vscode image installs the coding agents the way the jupyterlab image does, from copies of
# these files: the build module zips one directory per image, so the copies must not drift.
SHARED_APPLICATION_FILES: list[str] = ["claude-managed-settings.json", "codex-config.toml", "pick-codex-model.py"]


def test_vscode_image_shares_the_coding_agent_files_of_the_jupyterlab_image() -> None:
    applications = TEMPLATE_PATH / "applications"
    for name in SHARED_APPLICATION_FILES:
        assert filecmp.cmp(applications / "jupyterlab" / name, applications / "vscode" / name, shallow=False), (
            f"applications/vscode/{name} differs from applications/jupyterlab/{name}"
        )


# Real-time collaboration: the packages a shared card's seed environment adds to a private card's.
RTC_PACKAGES: list[str] = ["jupyter-server-documents"]


def test_private_seed_is_the_shared_seed_without_collaboration() -> None:
    app = TEMPLATE_PATH / "applications" / "jupyterlab"
    shared = tomllib.loads((app / "pyproject.toml").read_text())["project"]
    private = tomllib.loads((app / "pyproject-private.toml").read_text())["project"]

    def without_rtc(deps: list[str]) -> list[str]:
        return [d for d in deps if re.split(r"[<>=!~\[ ;]", d, maxsplit=1)[0] not in RTC_PACKAGES]

    assert private["dependencies"] == without_rtc(shared["dependencies"])
    assert private["dependencies"] != shared["dependencies"], "the shared seed must install collaboration"
    assert private["requires-python"] == shared["requires-python"]


def test_vscode_ssh_server_listens_on_the_port_the_template_probes() -> None:
    dockerfile = (TEMPLATE_PATH / "applications" / "vscode" / "Dockerfile").read_text()
    listens_on = re.search(r'ENTRYPOINT \[.*"--port", "(\d+)"', dockerfile)
    assert listens_on is not None, "the vscode Dockerfile must start the SSH server with --port"
    remote_access_tf = (TEMPLATE_PATH / "engine" / "workspace_remote_access.tf").read_text()
    probed = re.search(r"remote_access_ssh_port\s*=\s*(\d+)", remote_access_tf)
    assert probed is not None
    assert listens_on.group(1) == probed.group(1)


def _kirocrew_card_command() -> list[str]:
    """The command of the Kiro Crew card in workspace_remote_access.tf, with the SSH port it refers to."""
    remote_access_tf = (TEMPLATE_PATH / "engine" / "workspace_remote_access.tf").read_text()
    block = re.search(r"kirocrew_app = .*?containerConfig = \{\s*command = \[(.*?)\]", remote_access_tf, re.S)
    assert block is not None, "kirocrew_app must set containerConfig.command"
    port = re.search(r"remote_access_ssh_port\s*=\s*(\d+)", remote_access_tf)
    assert port is not None
    elements = [element.strip() for element in block.group(1).split(",") if element.strip()]
    return [
        port.group(1) if element == "tostring(local.remote_access_ssh_port)" else element.strip('"')
        for element in elements
    ]


def test_kirocrew_card_starts_the_ssh_server_the_way_the_vscode_image_does() -> None:
    """The card replaces the image's entrypoint: tini, the same entrypoint, the start script, the same server."""
    dockerfile = (TEMPLATE_PATH / "applications" / "vscode" / "Dockerfile").read_text()
    entrypoint = re.search(r"^ENTRYPOINT (\[.*\])$", dockerfile, re.M)
    assert entrypoint is not None
    image_command: list[str] = json.loads(entrypoint.group(1))

    assert _kirocrew_card_command() == [
        "/usr/bin/tini",
        "--",
        image_command[0],
        "/usr/local/bin/kirocrew-start.py",
        *image_command[1:],
    ]


def test_vscode_image_installs_what_the_kirocrew_card_starts() -> None:
    dockerfile = (TEMPLATE_PATH / "applications" / "vscode" / "Dockerfile").read_text()
    installed = re.search(r"apt-get install -y --no-install-recommends ([a-z0-9 -]+)", dockerfile)
    assert installed is not None
    # tini is the first process; openssl verifies the signature of the Kiro Crew release.
    assert {"tini", "openssl"} <= set(installed.group(1).split())
    assert re.search(r"^COPY .*\bkirocrew-start\.py /usr/local/bin/$", dockerfile, re.M)
    assert re.search(r"chmod \+x .*/usr/local/bin/kirocrew-start\.py", dockerfile)

    start_script = (TEMPLATE_PATH / "applications" / "vscode" / "kirocrew-start.py").read_text()
    installer = re.search(r'^INSTALL_COMMAND = \["([^"]+)"\]$', start_script, re.M)
    assert installer is not None
    assert f"> /usr/local/bin/{installer.group(1)}" in dockerfile, "the image must install the command the script runs"


def test_kirocrew_installer_is_pinned_to_a_release_and_checked() -> None:
    """The installer comes from the release tag, since the copy the download site serves changes between releases."""
    dockerfile = (TEMPLATE_PATH / "applications" / "vscode" / "Dockerfile").read_text()
    assert re.search(r"^ARG KIROCREW_VERSION=\d+\.\d+\.\d+$", dockerfile, re.M)
    assert re.search(r"^ARG KIROCREW_INSTALLER_SHA256=[0-9a-f]{64}$", dockerfile, re.M)
    assert "https://raw.githubusercontent.com/kirodotdev/KiroCrew/v${KIROCREW_VERSION}/cli.sh" in dockerfile
    assert 'echo "${KIROCREW_INSTALLER_SHA256}  /opt/kirocrew/cli.sh" | sha256sum -c -' in dockerfile
    assert "cli.sh --version %s" in dockerfile, "the installer must install the pinned release"


def _kirocrew_card_overrides() -> str:
    """What `kirocrew_app` sets over `vscode_app` in workspace_remote_access.tf."""
    remote_access_tf = (TEMPLATE_PATH / "engine" / "workspace_remote_access.tf").read_text()
    block = re.search(r"kirocrew_app = merge\(local\.vscode_app, \{\n(.*?)\n  \}\)", remote_access_tf, re.S)
    assert block is not None, "kirocrew_app must be the vscode_app with overrides"
    return block.group(1)


def test_kirocrew_chart_fixture_is_the_vscode_one_with_what_the_card_overrides() -> None:
    """The chart tests render a hand-written copy of the card, which this ties to the Terraform source."""
    overrides = _kirocrew_card_overrides()
    fixture = yaml.safe_load(
        (Path(__file__).parent / "chart_render_data" / "values_workspace_defaults_remote_access.yaml").read_text()
    )
    cards = {entry["name"]: entry for entry in fixture["workspaceTemplates"]}
    kirocrew, vscode = cards["kirocrew"], cards["vscode"]

    differing = {key for key in kirocrew.keys() | vscode.keys() if kirocrew.get(key) != vscode.get(key)}
    # A card's name and description come from its workspace_templates entry, not from its app.
    assert differing - {"name", "description"} == set(re.findall(r"^    (\w+)\s*=", overrides, re.M))

    sizes = re.findall(r'(requests|limits)\s*=\s*\{ cpu = "([^"]+)", memory = "([^"]+)" \}', overrides)
    assert kirocrew["defaultResources"] == {name: {"cpu": cpu, "memory": memory} for name, cpu, memory in sizes}
    memory_bounds = re.search(r'memory = \{ min = "([^"]+)", max = "([^"]+)" \}', overrides)
    assert memory_bounds is not None
    assert "cpu    = local.vscode_app.resourceBounds.cpu" in overrides
    assert kirocrew["resourceBounds"] == {
        "cpu": vscode["resourceBounds"]["cpu"],
        "memory": {"min": memory_bounds.group(1), "max": memory_bounds.group(2)},
    }
    smallest_volume = re.search(r'storageMinSize\s*=\s*"([^"]+)"', overrides)
    assert smallest_volume is not None
    assert kirocrew["storageMinSize"] == smallest_volume.group(1)
    assert kirocrew["containerConfig"]["command"] == _kirocrew_card_command()


def test_what_the_kirocrew_card_overrides_reaches_the_chart() -> None:
    """workspaces.tf copies an app's values into its cards key by key."""
    workspaces_tf = (TEMPLATE_PATH / "engine" / "workspaces.tf").read_text()
    passed_on = set(re.findall(r"^\s+(\w+)\s*=\s*a\.(?=\1\b)", workspaces_tf, re.M))
    overridden = set(re.findall(r"^    (\w+)\s*=", _kirocrew_card_overrides(), re.M))
    assert overridden <= passed_on, f"workspace_base_cards drops {sorted(overridden - passed_on)}"


def test_the_apps_reached_over_ssh_are_the_ones_the_card_rules_restrict() -> None:
    """A variable validation cannot read a local, so variables.tf repeats the list of workspaces.tf."""
    workspaces_tf = (TEMPLATE_PATH / "engine" / "workspaces.tf").read_text()
    apps = re.search(r"workspace_remote_access_apps = (\[[^\]]*\])", workspaces_tf)
    assert apps is not None
    variables_tf = (TEMPLATE_PATH / "engine" / "variables.tf").read_text()
    restricted = re.findall(r'!contains\((\[[^\]]*\]), lookup\(t, "app", "jupyterlab"\)\)', variables_tf)
    # Private only, and no idle shutdown.
    assert restricted == [apps.group(1)] * 2


def test_chart_versions_match_template_version() -> None:
    manifest_path = TEMPLATE_PATH / "manifest.yaml"
    manifest = yaml.safe_load(manifest_path.read_text())
    template_version = manifest["template"]["version"]

    for chart_dir in CHART_DIRS:
        chart_yaml_path = TEMPLATE_PATH / chart_dir / "Chart.yaml"
        chart = yaml.safe_load(chart_yaml_path.read_text())
        chart_version = chart["version"]

        assert chart_version == template_version, (
            f"{chart_dir}/Chart.yaml version ({chart_version}) does not match manifest version ({template_version})"
        )


def _extract_depends_on_names(block: str, resource_type: str) -> set[str]:
    """Return the set of `<resource_type>` names referenced in a depends_on list."""
    match = re.search(r"depends_on\s*=\s*\[(.*?)\]", block, re.DOTALL)
    assert match is not None, "no depends_on block found"
    refs = re.findall(rf"{re.escape(resource_type)}\.(\w+)", match.group(1))
    return set(refs)


def _extract_resource_block(content: str, resource_type: str, resource_name: str) -> str:
    """Return the body of a `resource "<type>" "<name>" {{ ... }}` block."""
    start = re.search(
        rf'resource\s+"{re.escape(resource_type)}"\s+"{re.escape(resource_name)}"\s*\{{',
        content,
    )
    assert start is not None, f"resource {resource_type}.{resource_name} not found"

    depth = 1
    idx = start.end()
    while idx < len(content) and depth > 0:
        if content[idx] == "{":
            depth += 1
        elif content[idx] == "}":
            depth -= 1
        idx += 1
    return content[start.end() : idx - 1]


def test_all_eks_addons_gated_by_cluster_addons() -> None:
    """Every aws_eks_addon MUST appear in null_resource.cluster_addons.depends_on.

    This is the barrier that keeps all cluster addons alive until every Helm chart
    has uninstalled (see eks_addons.tf comments). If a new addon is added but not
    wired into this aggregator, the Helm destroy ordering silently regresses and
    `jd down` can leave undeletable resources in etcd. Guard against that drift.
    """
    addons_tf = TEMPLATE_PATH / "engine" / "eks_addons.tf"
    content = addons_tf.read_text()

    declared_addons = set(re.findall(r'resource\s+"aws_eks_addon"\s+"(\w+)"', content))
    assert declared_addons, "no aws_eks_addon resources found in eks_addons.tf"

    cluster_addons_block = _extract_resource_block(content, "null_resource", "cluster_addons")
    gated_addons = _extract_depends_on_names(cluster_addons_block, "aws_eks_addon")

    missing = declared_addons - gated_addons
    assert not missing, (
        f"aws_eks_addon(s) {sorted(missing)} are not listed in "
        "null_resource.cluster_addons.depends_on — Helm chart destroy ordering will "
        "silently regress. Add them to the aggregator in eks_addons.tf."
    )


def _extract_statement_block(content: str, sid: str) -> str:
    """Return the body of the policy `statement { ... }` carrying `sid`, comment lines stripped."""
    for start in re.finditer(r"statement\s*\{", content):
        depth = 1
        idx = start.end()
        while idx < len(content) and depth > 0:
            if content[idx] == "{":
                depth += 1
            elif content[idx] == "}":
                depth -= 1
            idx += 1
        body = content[start.end() : idx - 1]
        if re.search(rf'sid\s*=\s*"{re.escape(sid)}"', body):
            return "\n".join(line for line in body.splitlines() if not line.lstrip().startswith("#"))
    raise AssertionError(f'statement with sid "{sid}" not found in content')


def test_karpenter_can_read_generated_instance_profiles() -> None:
    """Karpenter's termination reconciler probes generated <cluster>_* profile
    names with GetInstanceProfile; a 403 there blocks EC2NodeClass deletion (#349).
    """
    iam_tf = (TEMPLATE_PATH / "engine" / "iam.tf").read_text()
    statement = _extract_statement_block(iam_tf, "AllowInstanceProfileGet")
    assert "instance-profile/${module.eks_cluster.cluster_name}_*" in statement, (
        "iam:GetInstanceProfile no longer covers Karpenter's generated <cluster>_* "
        "instance profiles; deleting an EC2NodeClass will hang on a 403 probe (#349)."
    )
    assert "aws_iam_instance_profile.karpenter_node.arn" in statement, (
        "iam:GetInstanceProfile no longer covers the pre-created node profile; "
        "Karpenter's read of the profile recorded in Status.InstanceProfile will fail."
    )


def _iter_resource_blocks(content: str) -> list[tuple[str, str, str]]:
    """Yield (resource_type, resource_name, body) for every resource block in content."""
    blocks: list[tuple[str, str, str]] = []
    for m in re.finditer(r'resource\s+"([\w-]+)"\s+"([\w-]+)"\s*\{', content):
        depth = 1
        idx = m.end()
        while idx < len(content) and depth > 0:
            if content[idx] == "{":
                depth += 1
            elif content[idx] == "}":
                depth -= 1
            idx += 1
        blocks.append((m.group(1), m.group(2), content[m.end() : idx - 1]))
    return blocks


def _depends_on_refs(body: str) -> set[str]:
    """Return the set of `<type>.<name>` refs in a block's depends_on list (empty if none)."""
    m = re.search(r"depends_on\s*=\s*\[(.*?)\]", body, re.DOTALL)
    if not m:
        return set()
    return {f"{t}.{n}" for t, n in re.findall(r"([\w-]+)\.(\w+)", m.group(1))}


# Resources whose destroy needs the cluster to still be usable — they run against the
# cluster API (K8s provider) or evict pods/finalizers (Helm uninstall). Each MUST keep
# both the admin authorization AND the node groups alive until it is deleted.
_AUTH_AT_DESTROY_TYPES = ("kubernetes_", "helm_release")

# The only access-policy associations that grant a caller (human/CI, i.e. the identity
# Terraform's kubernetes/helm provider authenticates as) cluster API authorization.
_ADMIN_AUTH_NODES = frozenset(
    {
        "aws_eks_access_policy_association.admin_role",
        "aws_eks_access_policy_association.admin_user",
    }
)

# Node groups must outlive every K8s/Helm resource on destroy: Helm uninstall evicts
# pods and runs finalizers, which need nodes to schedule on (see CLAUDE.md destroy order).
_NODE_GROUP_NODES = frozenset({"aws_eks_node_group.platform"})


def _build_depends_on_graph() -> tuple[dict[str, set[str]], list[str]]:
    """Return (graph, k8s_nodes): the depends_on graph across engine/*.tf and the list
    of kubernetes_*/helm_release resource nodes within it."""
    engine_dir = TEMPLATE_PATH / "engine"
    graph: dict[str, set[str]] = {}
    k8s_nodes: list[str] = []
    for tf_file in sorted(engine_dir.glob("*.tf")):
        for rtype, rname, body in _iter_resource_blocks(tf_file.read_text()):
            node = f"{rtype}.{rname}"
            graph[node] = _depends_on_refs(body)
            if rtype.startswith(_AUTH_AT_DESTROY_TYPES):
                k8s_nodes.append(node)
    return graph, k8s_nodes


def _reaches(graph: dict[str, set[str]], start: str, targets: frozenset[str]) -> bool:
    """True if any target is reachable from start by following depends_on edges."""
    seen: set[str] = set()
    stack = [start]
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        if cur in targets:
            return True
        stack.extend(graph.get(cur, set()))
    return False


def test_k8s_resources_guard_admin_auth_through_destroy() -> None:
    """Every kubernetes_*/helm_release resource MUST reach an admin access-policy
    association via its depends_on chain, so admin authorization outlives it on destroy.

    The chain may be transitive: e.g. helm_release.jupyter_k8s depends on
    kubernetes_namespace_v1.shared, which depends on the associations directly. This is
    the invariant that broke when the fluent-bit SA and cluster-autoscaler lacked the
    guard — a concurrent/interrupted destroy tore down the access entry first and the
    provider lost authorization. Guard against that drift for any newly-added resource.
    """
    graph, k8s_nodes = _build_depends_on_graph()
    assert k8s_nodes, "no kubernetes_*/helm_release resources found in engine/*.tf"

    unguarded = sorted(n for n in k8s_nodes if not _reaches(graph, n, _ADMIN_AUTH_NODES))
    assert not unguarded, (
        f"resource(s) {unguarded} do not reach an admin access-policy association "
        f"({sorted(_ADMIN_AUTH_NODES)}) via depends_on — the K8s/Helm provider can lose "
        "authorization mid-destroy and `jd down` fails with 'Unauthorized'. Add the "
        "associations to the resource's depends_on (directly or via an already-guarded "
        "resource like kubernetes_namespace_v1.shared)."
    )


def test_k8s_resources_guard_node_group_through_destroy() -> None:
    """Every kubernetes_*/helm_release resource MUST reach a node group via its
    depends_on chain, so the nodes outlive it on destroy.

    Helm uninstall evicts pods and runs finalizers, which need a node to schedule on;
    if the node groups are torn down first the uninstall hangs and `jd down` stalls
    (see the load-bearing destroy order in CLAUDE.md). The chain may be transitive.
    """
    graph, k8s_nodes = _build_depends_on_graph()
    assert k8s_nodes, "no kubernetes_*/helm_release resources found in engine/*.tf"

    unguarded = sorted(n for n in k8s_nodes if not _reaches(graph, n, _NODE_GROUP_NODES))
    assert not unguarded, (
        f"resource(s) {unguarded} do not reach a node group ({sorted(_NODE_GROUP_NODES)}) "
        "via depends_on — the nodes can be torn down mid-destroy and the Helm uninstall "
        "hangs (pods/finalizers have nowhere to run). Add the node group to the "
        "resource's depends_on (directly or via an already-guarded resource)."
    )


def test_main_tf_version_matches_template_version() -> None:
    manifest_path = TEMPLATE_PATH / "manifest.yaml"
    manifest = yaml.safe_load(manifest_path.read_text())
    template_version = manifest["template"]["version"]

    main_tf_path = TEMPLATE_PATH / "engine" / "main.tf"
    main_tf_content = main_tf_path.read_text()
    match = re.search(r'template_version\s*=\s*"([^"]+)"', main_tf_content)

    assert match is not None, "template_version not found in main.tf"
    assert match.group(1) == template_version, (
        f"main.tf template_version ({match.group(1)}) does not match manifest version ({template_version})"
    )


def test_platform_layers_gated_by_platform_barrier() -> None:
    """Every helm_release declared in a platform_*.tf MUST be reachable from
    null_resource.platform.depends_on.

    That barrier is what every service release orders itself against, so on destroy the
    whole platform outlives them (see platform.tf). A platform layer left out of it can
    be torn down while the services that sit on it are still uninstalling — e.g. losing
    Karpenter early takes the nodes with it, so the operator dies mid-uninstall and the
    workspace CR finalizers never clear.
    Reachability may be transitive (helm_release.karpenter arrives via
    helm_release.karpenter_nodepools).
    """
    engine_dir = TEMPLATE_PATH / "engine"
    platform_releases = {
        f"helm_release.{rname}"
        for tf_file in sorted(engine_dir.glob("platform_*.tf"))
        for rtype, rname, _ in _iter_resource_blocks(tf_file.read_text())
        if rtype == "helm_release"
    }
    assert platform_releases, "no helm_release found in engine/platform_*.tf"

    graph, _ = _build_depends_on_graph()
    assert "null_resource.platform" in graph, "null_resource.platform not found in engine/*.tf"

    missing = sorted(r for r in platform_releases if not _reaches(graph, "null_resource.platform", frozenset({r})))
    assert not missing, (
        f"platform layer(s) {missing} are not reachable from null_resource.platform.depends_on — "
        "they can be destroyed while the service releases that depend on them are still "
        "uninstalling. Add them to the aggregator in platform.tf."
    )


def test_helm_releases_take_namespace_from_release_namespaces() -> None:
    """Every helm_release MUST set `namespace = local.release_namespaces.<key>`.

    workspace_namespaces refuses any name in local.release_namespaces (workspaces.tf),
    so a release installing into a namespace outside that map could be claimed as a
    workspace namespace, letting Terraform own and later delete a platform namespace.
    """
    engine_dir = TEMPLATE_PATH / "engine"
    offenders: list[str] = []
    for tf_file in sorted(engine_dir.glob("*.tf")):
        for rtype, rname, body in _iter_resource_blocks(tf_file.read_text()):
            if rtype != "helm_release":
                continue
            match = re.search(r"^\s*namespace\s*=\s*(\S+)", body, re.MULTILINE)
            if not match or not match.group(1).startswith("local.release_namespaces."):
                offenders.append(f"{tf_file.name}: helm_release.{rname}")
    assert not offenders, (
        f"helm_release(s) {offenders} must set namespace = local.release_namespaces.<key>; "
        "add the namespace to local.release_namespaces in helm.tf if it is new."
    )


def test_csi_volume_reaper_outlives_nodes_on_destroy() -> None:
    """Everything that can hold an EBS CSI volume attached MUST depend on the reaper, so
    on destroy it is torn down first; otherwise the reaper waits out its 600s deadline on
    still-attached volumes and fails `jd down`."""
    graph, _ = _build_depends_on_graph()
    reaper = frozenset({"null_resource.reap_csi_volumes"})
    for holder in ("aws_eks_node_group.platform", "null_resource.wait_for_lb_cleanup"):
        assert _reaches(graph, holder, reaper), f"{holder} must depend on null_resource.reap_csi_volumes"


def test_snapshot_policy_destroyed_before_reaper() -> None:
    """The DLM policy MUST depend on the snapshot reaper, so on destroy the policy goes first;
    otherwise DLM can take a snapshot after the reaper listed them, which then survives `jd down`."""
    graph, _ = _build_depends_on_graph()
    assert _reaches(
        graph,
        "aws_dlm_lifecycle_policy.workspace_volumes",
        frozenset({"null_resource.reap_workspace_volume_snapshots"}),
    ), "aws_dlm_lifecycle_policy.workspace_volumes must depend on null_resource.reap_workspace_volume_snapshots"


def test_snapshot_reaper_filters_on_the_policy_tag() -> None:
    """The reaper may only read `self`, so it repeats the SnapshotPolicy tag the DLM policy adds as a
    literal; a drift would make `jd down` leave every snapshot behind."""
    content = (TEMPLATE_PATH / "engine" / "workspace_snapshots.tf").read_text()
    added = re.search(r'^\s*SnapshotPolicy\s*=\s*"([^"]+)"', content, re.MULTILINE)
    assert added, "local.workspace_snapshot_tags must set SnapshotPolicy"
    assert f'"Name=tag:SnapshotPolicy,Values={added[1]}"' in content, (
        f"the snapshot reaper must filter on SnapshotPolicy={added[1]}"
    )


def test_router_chart_waits_for_storage_class_sync() -> None:
    """The router chart MUST depend on the ebs-sc sync, so a StorageClass with stale parameters is
    deleted before the chart upgrade; otherwise the upgrade fails on its immutable parameters."""
    graph, _ = _build_depends_on_graph()
    assert _reaches(graph, "helm_release.workspace_router", frozenset({"null_resource.sync_ebs_storage_class"})), (
        "helm_release.workspace_router must depend on null_resource.sync_ebs_storage_class"
    )


def _extract_braced_attribute(body: str, name: str) -> str:
    """Return the `{...}` content of `name = {...}` in body, or "" if absent."""
    m = re.search(rf"\b{name}\s*=\s*\{{", body)
    if not m:
        return ""
    depth = 1
    idx = m.end()
    while idx < len(body) and depth > 0:
        if body[idx] == "{":
            depth += 1
        elif body[idx] == "}":
            depth -= 1
        idx += 1
    return body[m.end() : idx - 1]


def test_destroy_provisioners_do_not_store_scripts_in_triggers() -> None:
    """A null_resource with a destroy provisioner MUST NOT keep its rendered script in
    triggers: editing the script would replace the resource, and the replacement runs
    the destroy provisioner against the live cluster during `jd up`."""
    offenders = []
    for tf_file in sorted((TEMPLATE_PATH / "engine").rglob("*.tf")):
        for rtype, rname, body in _iter_resource_blocks(tf_file.read_text()):
            if rtype != "null_resource" or not re.search(r"when\s*=\s*destroy", body):
                continue
            if "templatefile(" in _extract_braced_attribute(body, "triggers"):
                offenders.append(f"{rtype}.{rname}")
    assert not offenders, (
        f"{offenders} render a script in triggers; render it in the destroy provisioner's "
        "command from self.triggers instead."
    )


class TestWorkspaceEntrypointCopies(unittest.TestCase):
    """Both workspace images start through the same identity entrypoint."""

    def test_jupyterlab_and_vscode_copies_match(self) -> None:
        apps = TEMPLATE_PATH / "applications"
        self.assertEqual(
            (apps / "jupyterlab" / "workspace-entrypoint.sh").read_text(),
            (apps / "vscode" / "workspace-entrypoint.sh").read_text(),
        )
