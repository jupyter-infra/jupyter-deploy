import json
import re
import unittest
from pathlib import Path
from typing import Any

import yaml
from jupyter_deploy import manifest_validation
from jupyter_deploy.handlers import base_project_handler
from jupyter_deploy.handlers.resource.resource_utils import evaluate_status_rules
from jupyter_deploy.manifest import JupyterDeployManifestV1, JupyterDeployStatusRuleV1

from jupyter_deploy_tf_aws_eks_oidc.template import TEMPLATE_PATH


class TestManifest(unittest.TestCase):
    MANIFEST_PATH: Path = TEMPLATE_PATH / "manifest.yaml"
    MANIFEST: dict[str, Any] | None = None
    VARIABLES_CONFIG: dict[str, Any] | None = None
    EXPECTED_REQUIREMENTS = ["terraform", "awscli", "kubectl", "helm"]
    # Values that core handlers resolve by name via get_declared_output_def; removing any
    # of these from the manifest would break the CLI (unlike command args, which source
    # their output directly and do not need a values entry).
    EXPECTED_VALUES = [
        "deployment_id",
        "open_url",
        "aws_region",
        "kubeconfig_path",
        "cluster_name",
        "cluster_endpoint",
        "cluster_ca_certificate",
        "server_default_scope",
    ]
    # the start steps the template spells out; any other Progressing reason prints the bare word
    START_STEP_PHRASES = {
        "WaitingForNode": "provisioning node",
        "PullingImage": "pulling image",
        "StartingContainer": "starting container",
    }
    # the failure reasons the template names; any other Degraded reason prints the bare word
    FAILURE_REASONS = {
        "ImagePullBackOff",
        "ErrImageNeverPull",
        "ImageInspectError",
        "InvalidImageName",
        "CreateContainerConfigError",
        "PreCreateHookError",
        "CreateContainerError",
        "PreStartHookError",
        "PostStartHookError",
        "RunContainerError",
        "CrashLoopBackOff",
        "ContainerStartFailed",
        "FailedCreate",
        "ComputeStalled",
        "ComputeError",
        "ServiceError",
        "AccessProbeThresholdExceeded",
    }
    WORKSPACE_FIXTURE = Path(__file__).parent / "status_data" / "workspace_waiting_for_node.json"

    @classmethod
    def setUpClass(cls) -> None:
        with open(cls.MANIFEST_PATH) as manifest_file:
            cls.MANIFEST = yaml.safe_load(manifest_file)

        variables_config_path = TEMPLATE_PATH / "variables.yaml"
        with open(variables_config_path) as variables_config_file:
            cls.VARIABLES_CONFIG = yaml.safe_load(variables_config_file)

    @classmethod
    def _workspace(cls, desired: str, *conditions: tuple[str, str, str]) -> str:
        """The fixture Workspace with desiredStatus and the given (type, status, reason) conditions set on it."""
        workspace = json.loads(cls.WORKSPACE_FIXTURE.read_text())
        workspace["spec"]["desiredStatus"] = desired
        by_type = {condition["type"]: condition for condition in workspace["status"]["conditions"]}
        for cond_type, status, reason in conditions:
            by_type[cond_type].update(status=status, reason=reason)
        return json.dumps(workspace)

    @classmethod
    def _starting(cls, reason: str) -> str:
        return cls._workspace(
            "Running", ("Available", "False", reason), ("Progressing", "True", reason), ("Degraded", "False", "NoError")
        )

    @classmethod
    def _failed(cls, reason: str) -> str:
        return cls._workspace(
            "Running", ("Available", "False", reason), ("Progressing", "False", reason), ("Degraded", "True", reason)
        )

    def _server_status_rules(self) -> list[JupyterDeployStatusRuleV1]:
        return JupyterDeployManifestV1.model_validate(self.MANIFEST).server_status_rules or []

    def test_manifest_parses_as_yaml(self) -> None:
        self.assertIsNotNone(self.MANIFEST)

    def test_manifest_parses_as_a_dict(self) -> None:
        if self.MANIFEST is None:
            self.fail("MANIFEST is None")
        self.assertIsInstance(self.MANIFEST, dict)

    def test_manifest_parsable_by_jd(self) -> None:
        manifest = base_project_handler.retrieve_project_manifest(self.MANIFEST_PATH)
        self.assertIsNotNone(manifest)

    def test_all_expected_requirements_declared(self) -> None:
        if self.MANIFEST is None:
            self.fail("MANIFEST is None")

        requirements = self.MANIFEST.get("requirements", [])
        requirement_names = [req.get("name") for req in requirements]

        for expected_req in self.EXPECTED_REQUIREMENTS:
            self.assertIn(expected_req, requirement_names, f"Expected requirement {expected_req} missing from manifest")

    def test_all_expected_values_declared(self) -> None:
        if self.MANIFEST is None:
            self.fail("MANIFEST is None")

        values = self.MANIFEST.get("values", [])
        value_names = [val.get("name") for val in values]

        for expected_val in self.EXPECTED_VALUES:
            self.assertIn(expected_val, value_names, f"Expected value {expected_val} missing from manifest")

    def test_output_sourced_values_have_matching_terraform_outputs(self) -> None:
        if self.MANIFEST is None:
            self.fail("MANIFEST is None")

        outputs_tf = (TEMPLATE_PATH / "engine" / "outputs.tf").read_text()
        tf_output_names = set(re.findall(r'^output "(\w+)"', outputs_tf, re.MULTILINE))

        for value in self.MANIFEST.get("values", []):
            if value.get("source") != "output":
                continue
            source_key = value["source-key"]
            self.assertIn(
                source_key,
                tf_output_names,
                f"Manifest value '{value['name']}' references output '{source_key}' not found in outputs.tf",
            )

    def test_command_output_references_have_matching_terraform_outputs(self) -> None:
        """Every `source: output` reference inside a command must resolve to a terraform output.

        Broader than test_output_sourced_values_have_matching_terraform_outputs (which only
        checks top-level `values`): commands read outputs directly — a command arg, or a flag
        condition operand like pool.status's `platform_mng_names` — with no `values` entry.
        """
        if self.MANIFEST is None:
            self.fail("MANIFEST is None")

        outputs_tf = (TEMPLATE_PATH / "engine" / "outputs.tf").read_text()
        tf_output_names = set(re.findall(r'^output "(\w+)"', outputs_tf, re.MULTILINE))

        def _iter_output_refs(node: Any) -> list[str]:
            """Collect the source-key of every {source: output, ...} mapping, recursively."""
            refs: list[str] = []
            if isinstance(node, dict):
                if node.get("source") == "output" and "source-key" in node:
                    refs.append(node["source-key"])
                for value in node.values():
                    refs.extend(_iter_output_refs(value))
            elif isinstance(node, list):
                for item in node:
                    refs.extend(_iter_output_refs(item))
            return refs

        for command in self.MANIFEST.get("commands", []):
            for source_key in _iter_output_refs(command):
                self.assertIn(
                    source_key,
                    tf_output_names,
                    f"Command '{command['cmd']}' references output '{source_key}' not found in outputs.tf",
                )

    def test_project_store_type_is_defined(self) -> None:
        if self.MANIFEST is None:
            self.fail("MANIFEST is None")

        project_store = self.MANIFEST.get("project-store")
        self.assertIsNotNone(project_store, "Manifest must define 'project-store'")
        self.assertIn("store-type", project_store, "project-store must define 'store-type'")
        self.assertIn(
            project_store["store-type"],
            ["s3-only", "s3-ddb"],
            f"Unexpected store-type: {project_store['store-type']}",
        )

    def test_secrets_names_map_to_required_sensitive_variables(self) -> None:
        if self.MANIFEST is None or self.VARIABLES_CONFIG is None:
            self.fail("MANIFEST or VARIABLES_CONFIG is None")

        required_sensitive = set(self.VARIABLES_CONFIG.get("required_sensitive", {}).keys())

        for secret in self.MANIFEST.get("secrets", []):
            self.assertIn(
                secret["name"],
                required_sensitive,
                f"Manifest secret '{secret['name']}' not found in variables.yaml required_sensitive",
            )

    def test_images_section_declared(self) -> None:
        if self.MANIFEST is None:
            self.fail("MANIFEST is None")

        images = self.MANIFEST.get("images")
        self.assertIsNotNone(images, "Manifest must define 'images' section")
        self.assertIn("jupyterlab", images, "Expected 'jupyterlab' image declared in manifest")

    def test_image_definitions_have_required_fields(self) -> None:
        if self.MANIFEST is None:
            self.fail("MANIFEST is None")

        for name, image_def in self.MANIFEST.get("images", {}).items():
            self.assertIn("repository-output", image_def, f"Image '{name}' missing 'repository-output'")
            self.assertIn("tag-output", image_def, f"Image '{name}' missing 'tag-output'")

    def test_image_flags_are_bool_variables_of_the_template(self) -> None:
        if self.MANIFEST is None:
            self.fail("MANIFEST is None")

        variables_tf = (TEMPLATE_PATH / "engine" / "variables.tf").read_text()
        for name, image_def in self.MANIFEST.get("images", {}).items():
            # An image that no single variable builds names its flags in a hint instead.
            flags = [image_def["enabled-by"]] if "enabled-by" in image_def else []
            flags += re.findall(r"\benable_\w+", image_def.get("enabled-hint", ""))
            for flag in flags:
                block = re.search(rf'variable "{re.escape(flag)}" \{{.*?\n\}}', variables_tf, re.S)
                self.assertIsNotNone(block, f"image '{name}' names '{flag}', which variables.tf does not declare")
                assert block is not None
                self.assertRegex(block.group(0), r"type\s*=\s*bool", f"'{flag}' must be a bool variable")

    def test_remote_access_images_name_every_flag_that_builds_them(self) -> None:
        if self.MANIFEST is None:
            self.fail("MANIFEST is None")

        for name in ("vscode", "ws-proxy"):
            image_def = self.MANIFEST["images"][name]
            self.assertNotIn("enabled-by", image_def, "two flags build the image, and enabled-by names one")
            self.assertEqual(
                set(re.findall(r"\benable_\w+", image_def["enabled-hint"])),
                {"enable_default_vscode_app", "enable_default_kirocrew_app"},
            )

    def test_image_outputs_have_matching_terraform_outputs(self) -> None:
        if self.MANIFEST is None:
            self.fail("MANIFEST is None")

        outputs_tf = (TEMPLATE_PATH / "engine" / "outputs.tf").read_text()
        tf_output_names = set(re.findall(r'^output "(\w+)"', outputs_tf, re.MULTILINE))

        for name, image_def in self.MANIFEST.get("images", {}).items():
            repo_output = image_def["repository-output"]
            tag_output = image_def["tag-output"]
            self.assertIn(
                repo_output,
                tf_output_names,
                f"Image '{name}' repository-output '{repo_output}' not found in outputs.tf",
            )
            self.assertIn(
                tag_output,
                tf_output_names,
                f"Image '{name}' tag-output '{tag_output}' not found in outputs.tf",
            )

    def test_image_commands_declared(self) -> None:
        if self.MANIFEST is None:
            self.fail("MANIFEST is None")

        commands = self.MANIFEST.get("commands", [])
        command_names = [cmd["cmd"] for cmd in commands]

        expected_image_commands = ["image.status", "image.show", "image.tags", "image.vulnerabilities"]
        for expected_cmd in expected_image_commands:
            self.assertIn(
                expected_cmd,
                command_names,
                f"Expected command '{expected_cmd}' not found in manifest commands",
            )

    def test_image_commands_have_results(self) -> None:
        if self.MANIFEST is None:
            self.fail("MANIFEST is None")

        commands = self.MANIFEST.get("commands", [])
        image_commands = [cmd for cmd in commands if cmd["cmd"].startswith("image.")]

        for cmd in image_commands:
            self.assertIn("results", cmd, f"Command '{cmd['cmd']}' must define results")
            self.assertTrue(len(cmd["results"]) > 0, f"Command '{cmd['cmd']}' must have at least one result")

    def test_custom_resource_definition_components_declared(self) -> None:
        if self.MANIFEST is None:
            self.fail("MANIFEST is None")

        components = self.MANIFEST.get("components", {})
        crd_components = [c for c in components.values() if c["type"] == "CustomResourceDefinition"]

        # The Workspace, WorkspaceTemplate and WorkspaceAccessStrategy CRDs are surfaced.
        self.assertGreaterEqual(
            len(crd_components),
            3,
            f"Expected at least 3 CustomResourceDefinition components, got {len(crd_components)}",
        )

    def test_workspace_custom_resource_components_declared(self) -> None:
        if self.MANIFEST is None:
            self.fail("MANIFEST is None")

        components = self.MANIFEST.get("components", {})
        cr_kinds = {c.get("type-display") for c in components.values() if c["type"] == "CustomResourceWithoutStatus"}

        # At least one access strategy and one template must be surfaced as components.
        self.assertIn(
            "WorkspaceAccessStrategy",
            cr_kinds,
            f"Expected a CustomResourceWithoutStatus of kind WorkspaceAccessStrategy, got kinds: {cr_kinds}",
        )
        self.assertIn(
            "WorkspaceTemplate",
            cr_kinds,
            f"Expected a CustomResourceWithoutStatus of kind WorkspaceTemplate, got kinds: {cr_kinds}",
        )

    def test_helm_release_components_declared_with_reconcile(self) -> None:
        if self.MANIFEST is None:
            self.fail("MANIFEST is None")

        components = self.MANIFEST.get("components", {})
        helm_components = {name: c for name, c in components.items() if c["type"] == "HelmRelease"}

        # Every helm_release in the template is surfaced as a component, except
        # deliberately optional ones (see test_no_gpu_components_declared), so
        # adding a release means adding a component entry (and bumping this).
        self.assertEqual(
            len(helm_components),
            10,
            f"Expected 10 HelmRelease components, got {len(helm_components)}: {list(helm_components)}",
        )
        for name, comp in helm_components.items():
            self.assertIn("reconcile", comp["verbs"], f"HelmRelease component '{name}' must declare a reconcile verb")
            self.assertIn("resource-name", comp, f"HelmRelease component '{name}' must declare its release name")

    def test_helm_requirement_declared(self) -> None:
        if self.MANIFEST is None:
            self.fail("MANIFEST is None")

        requirement_names = {req["name"] for req in self.MANIFEST.get("requirements", [])}
        self.assertIn("helm", requirement_names, "Template must require the helm CLI for reconcile")

    def test_helmrelease_status_emits_sub_component(self) -> None:
        if self.MANIFEST is None:
            self.fail("MANIFEST is None")

        cmd = next(
            (c for c in self.MANIFEST.get("commands", []) if c["cmd"] == "component.helmrelease.status"),
            None,
        )
        self.assertIsNotNone(cmd, "component.helmrelease.status command must exist")
        result_names = {r["result-name"] for r in cmd.get("results", [])}
        # The health dashboard renders this as "Sub-component: <namespace>, <N> resources".
        self.assertIn("component.helmrelease.status.sub_component", result_names)

    def test_component_verbs_have_matching_commands(self) -> None:
        if self.MANIFEST is None:
            self.fail("MANIFEST is None")

        command_names = {cmd["cmd"] for cmd in self.MANIFEST.get("commands", [])}

        for name, comp in self.MANIFEST.get("components", {}).items():
            comp_type = comp["type"].lower()
            for verb in comp["verbs"]:
                expected_cmd = f"component.{comp_type}.{verb}"
                self.assertIn(
                    expected_cmd,
                    command_names,
                    f"Component '{name}' verb '{verb}' requires command '{expected_cmd}' in manifest",
                )

    def test_component_scopes_resolve_to_terraform_outputs(self) -> None:
        # A component's `scope` is resolved at runtime via get_full_project_outputs, so every
        # scope MUST name a terraform output — otherwise `jd health`/`component status` errors.
        if self.MANIFEST is None:
            self.fail("MANIFEST is None")

        outputs_tf = (TEMPLATE_PATH / "engine" / "outputs.tf").read_text()
        tf_output_names = set(re.findall(r'^output "(\w+)"', outputs_tf, re.MULTILINE))

        for name, comp in self.MANIFEST.get("components", {}).items():
            scope = comp.get("scope")
            if scope is None:
                continue
            self.assertIn(
                scope,
                tf_output_names,
                f"Component '{name}' scope '{scope}' not found as an output in outputs.tf",
            )

    def test_cluster_autoscaling_commands_declared(self) -> None:
        """pool.list and pool.status must be in manifest."""
        if self.MANIFEST is None:
            self.fail("MANIFEST is None")

        command_names = {cmd["cmd"] for cmd in self.MANIFEST.get("commands", [])}
        for expected in ("pool.list", "pool.status"):
            self.assertIn(expected, command_names, f"Expected command '{expected}' in manifest")

    def test_cluster_autoscaling_commands_have_results(self) -> None:
        """Each cluster autoscaling command must declare at least one result."""
        if self.MANIFEST is None:
            self.fail("MANIFEST is None")

        expected_results = {
            "pool.list": {"pool.list"},
            "pool.status": {"pool.status.name", "pool.status.resource"},
        }
        commands_by_name = {cmd["cmd"]: cmd for cmd in self.MANIFEST.get("commands", [])}
        for cmd_name, required_results in expected_results.items():
            self.assertIn(cmd_name, commands_by_name, f"Command '{cmd_name}' not found")
            result_names = {r["result-name"] for r in commands_by_name[cmd_name].get("results", [])}
            for result in required_results:
                self.assertIn(result, result_names, f"Command '{cmd_name}' missing result '{result}'")

    def test_pool_commands_pass_grammar_validation(self) -> None:
        """pool.* flags/conditions/when composition must be well-formed (CI/test-time gate)."""
        manifest = JupyterDeployManifestV1.model_validate(self.MANIFEST)
        manifest_validation.validate_manifest(manifest)  # no raise

    def test_pool_status_rules_cover_all_mng_states(self) -> None:
        """MNG bare-string .status rules cover all seven boto3 states, mapped to Ready/Creating/Degraded."""
        if self.MANIFEST is None:
            self.fail("MANIFEST is None")

        rules = self.MANIFEST.get("pool-status-rules", [])
        mng_states = {match["equals"] for rule in rules for match in rule["all"] if match["path"] == ".status"}
        self.assertEqual(
            mng_states,
            {"ACTIVE", "CREATING", "UPDATING", "DEGRADED", "DELETING", "CREATE_FAILED", "DELETE_FAILED"},
        )

    def test_each_start_step_prints_its_phrase(self) -> None:
        """A typo in a manifest path or a renamed operator reason fails here instead of printing a bare
        `Starting` in production."""
        rules = self._server_status_rules()
        for reason, phrase in self.START_STEP_PHRASES.items():
            with self.subTest(reason=reason):
                starting = self._starting(reason)
                self.assertEqual(evaluate_status_rules(starting, rules), f"Starting ({phrase})")

    def test_each_failure_reason_prints_in_parentheses(self) -> None:
        rules = self._server_status_rules()
        for reason in self.FAILURE_REASONS:
            with self.subTest(reason=reason):
                failed = self._failed(reason)
                self.assertEqual(evaluate_status_rules(failed, rules), f"Degraded ({reason})")

    def test_reasons_without_a_rule_print_the_bare_word(self) -> None:
        rules = self._server_status_rules()
        starting = self._starting("SomethingNew")
        self.assertEqual(evaluate_status_rules(starting, rules), "Starting")
        failed = self._failed("SomethingNew")
        self.assertEqual(evaluate_status_rules(failed, rules), "Degraded")

    def test_stopping_and_running_print_the_bare_word(self) -> None:
        rules = self._server_status_rules()
        stopping = self._workspace(
            "Stopped",
            ("Available", "False", "ResourcesNotStopped"),
            ("Progressing", "True", "ResourcesNotStopped"),
            ("Stopped", "False", "ResourcesNotStopped"),
        )
        self.assertEqual(evaluate_status_rules(stopping, rules), "Stopping")
        running = self._workspace(
            "Running",
            ("Available", "True", "ResourcesReady"),
            ("Progressing", "False", "ResourcesReady"),
            ("Degraded", "False", "NoError"),
        )
        self.assertEqual(evaluate_status_rules(running, rules), "Running")

    def test_detailed_rules_name_exactly_the_pinned_reasons(self) -> None:
        """A rule added or removed without updating this list fails here."""
        if self.MANIFEST is None:
            self.fail("MANIFEST is None")
        rules = self.MANIFEST["server-status-rules"]

        def reasons_matched_on(path: str) -> set[str]:
            return {match["equals"] for rule in rules for match in rule["all"] if match["path"] == path}

        self.assertEqual(
            reasons_matched_on(".status.conditions[type=Progressing].reason"), set(self.START_STEP_PHRASES)
        )
        self.assertEqual(reasons_matched_on(".status.conditions[type=Degraded].reason"), self.FAILURE_REASONS)

    def test_host_list_command_supports_query_param(self) -> None:
        """host.list command must wire a 'query' source-key for the --query filter."""
        if self.MANIFEST is None:
            self.fail("MANIFEST is None")

        cmd = next((c for c in self.MANIFEST.get("commands", []) if c["cmd"] == "host.list"), None)
        self.assertIsNotNone(cmd, "host.list command must exist in manifest")
        source_keys = {arg.get("source-key") for step in cmd.get("sequence", []) for arg in step.get("arguments", [])}
        self.assertIn("query", source_keys, "host.list sequence must wire 'query' as a source-key")

    def test_daemonset_components_declared(self) -> None:
        # #298: DaemonSet components (aws-node, kube-proxy, efs-csi-node, fluent-bit) surface
        # add-on / log-shipping health in `jd health`.
        if self.MANIFEST is None:
            self.fail("MANIFEST is None")

        components = self.MANIFEST.get("components", {})
        daemonset_names = {name for name, comp in components.items() if comp["type"] == "DaemonSet"}
        self.assertIn("aws-node", daemonset_names)
        self.assertIn("kube-proxy", daemonset_names)
        # The EFS CSI driver is installed with or without EFS volumes, so both its parts are.
        self.assertIn("efs-csi-node", daemonset_names)
        self.assertEqual(components["efs-csi-controller"]["type"], "Deployment")

    def test_no_gpu_components_declared(self) -> None:
        # Manifest components have no conditional mechanism and jd health reads a
        # missing resource as degraded, so the GPU pieces (present only when a
        # pool entry sets accelerator) must stay out until optional components exist.
        if self.MANIFEST is None:
            self.fail("MANIFEST is None")

        components = self.MANIFEST.get("components", {})
        self.assertNotIn("nvidia-device-plugin", components)
        self.assertNotIn("nvidia-device-plugin-chart", components)
        self.assertNotIn("jupyterlab-gpu-template", components)
