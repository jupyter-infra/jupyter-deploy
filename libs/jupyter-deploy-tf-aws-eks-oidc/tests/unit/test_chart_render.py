"""Render pins for the local helm charts.

Renders each chart with `helm template` against fixture values in
chart_render_data/ that mirror what the terraform layer injects, and compares
the output to committed goldens. The karpenter goldens are compared byte for
byte: Karpenter hashes a NodePool's spec.template, so any byte change to a
rendered pool drift-replaces its nodes and restarts the workspaces on them.
Regenerate goldens deliberately with:
JD_UPDATE_GOLDENS=1 uv run pytest tests/unit/test_chart_render.py
"""

import os
import shutil
import subprocess
import unittest
from pathlib import Path
from typing import Any, ClassVar

import yaml

from jupyter_deploy_tf_aws_eks_oidc.template import TEMPLATE_PATH

DATA_DIR = Path(__file__).parent / "chart_render_data"
_HELM = shutil.which("helm")

# The identity templates the operator resolves per workspace.
USER_UID = "{{ .User.Uid }}"
USER_GID = "{{ .User.Gid }}"
NS_GID = "{{ .Namespace.Gid }}"

# CI must never skip these silently (the byte-identity guarantee would vanish
# without a red build); laptops without helm may.
_SKIP_WITHOUT_HELM = unittest.skipIf(_HELM is None and not os.environ.get("CI"), "helm not installed")


def _helm_template(
    chart_dir: str,
    release_name: str,
    values_file: str | None,
    namespace: str = "default",
    set_values: list[str] | None = None,
) -> str:
    cmd = ["helm", "template", release_name, str(TEMPLATE_PATH / chart_dir), "--namespace", namespace]
    if values_file is not None:
        cmd.extend(["-f", str(DATA_DIR / values_file)])
    for value in set_values or []:
        cmd.extend(["--set", value])
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise AssertionError(f"helm template failed for {chart_dir}: {result.stderr}")
    return result.stdout


def _workspace_template_docs(rendered: str) -> list[dict[str, Any]]:
    docs = [doc for doc in yaml.safe_load_all(rendered) if doc]
    return [doc for doc in docs if doc.get("kind") == "WorkspaceTemplate"]


def _doc_chunks(rendered: str) -> dict[tuple[str, str], str]:
    """Split a multi-doc render into raw chunks keyed by (kind, name).

    Raw text (not parsed YAML) so per-document comparisons stay byte-level:
    parsing would erase exactly the class of drift the goldens exist to catch.
    """
    chunks: dict[tuple[str, str], str] = {}
    for chunk in rendered.split("\n---\n"):
        doc = yaml.safe_load(chunk)
        if not doc:
            continue
        # Boundary newlines belong to the multi-doc container, not the document:
        # the last doc of a file keeps its trailing newline, an inner one loses
        # it to the separator split.
        chunks[(doc["kind"], doc["metadata"]["name"])] = chunk.strip("\n")
    return chunks


def _without_document_padding(rendered: str) -> str:
    """Drop the blank line Helm 4 emits before each `---`, so the goldens read the same under Helm 3 and 4."""
    return rendered.replace("\n\n---\n", "\n---\n")


class GoldenComparisonTestCase(unittest.TestCase):
    def compare_to_golden(self, rendered: str, golden_name: str) -> None:
        golden_path = DATA_DIR / golden_name
        if os.environ.get("JD_UPDATE_GOLDENS"):
            golden_path.write_text(_without_document_padding(rendered))
            return
        self.assertEqual(
            _without_document_padding(golden_path.read_text()),
            _without_document_padding(rendered),
            f"{golden_name} drifted from the chart render. If the change is deliberate and its "
            "node-replacement impact is understood, regenerate with JD_UPDATE_GOLDENS=1.",
        )


@_SKIP_WITHOUT_HELM
class TestKarpenterNodepoolsCpuRender(GoldenComparisonTestCase):
    """Default (flag-off) karpenter-nodepools render is byte-stable."""

    rendered: ClassVar[str]

    @classmethod
    def setUpClass(cls) -> None:
        cls.rendered = _helm_template("charts/karpenter-nodepools", "karpenter-nodepools", "values_karpenter_cpu.yaml")

    def test_render_matches_golden(self) -> None:
        self.compare_to_golden(self.rendered, "golden_karpenter_nodepools_cpu.yaml")


@_SKIP_WITHOUT_HELM
class TestKarpenterNodepoolsGpuRender(GoldenComparisonTestCase):
    """The synthesized GPU entry adds a fenced pool without touching existing pools."""

    rendered: ClassVar[str]
    chunks: ClassVar[dict[tuple[str, str], str]]
    golden_chunks: ClassVar[dict[tuple[str, str], str]]
    gpu_pool: ClassVar[dict[str, Any]]
    cpu_pool: ClassVar[dict[str, Any]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.rendered = _helm_template(
            "charts/karpenter-nodepools", "karpenter-nodepools", "values_karpenter_cpu_gpu.yaml"
        )
        cls.chunks = _doc_chunks(cls.rendered)
        cls.golden_chunks = _doc_chunks((DATA_DIR / "golden_karpenter_nodepools_cpu.yaml").read_text())
        cls.gpu_pool = yaml.safe_load(cls.chunks[("NodePool", "workspace-gpu")])
        cls.cpu_pool = yaml.safe_load(cls.chunks[("NodePool", "workspace-cpu")])

    def test_render_matches_golden(self) -> None:
        self.compare_to_golden(self.rendered, "golden_karpenter_nodepools_cpu_gpu.yaml")

    def test_existing_docs_byte_identical(self) -> None:
        for key in [
            ("NodePool", "routing"),
            ("NodePool", "workspace-cpu"),
            ("EC2NodeClass", "routing"),
            ("EC2NodeClass", "workspace-cpu"),
        ]:
            self.assertEqual(
                self.golden_chunks[key],
                self.chunks[key],
                f"{key} rendered differently with the GPU entry present — Karpenter would "
                "drift-replace its nodes and restart the workspaces on them.",
            )

    def test_gpu_nodepool_role_label_and_taint(self) -> None:
        template = self.gpu_pool["spec"]["template"]
        self.assertEqual(template["metadata"]["labels"]["jupyter-deploy/role"], "workspaces-gpu")
        self.assertEqual(
            template["spec"]["taints"],
            [{"key": "jupyter-deploy/role", "value": "workspaces-gpu", "effect": "NoSchedule"}],
        )

    def test_gpu_nodepool_gpu_present_label(self) -> None:
        labels = self.gpu_pool["spec"]["template"]["metadata"]["labels"]
        self.assertEqual(labels.get("nvidia.com/gpu.present"), "true")

    def test_gpu_nodepool_gpu_limit(self) -> None:
        self.assertEqual(self.gpu_pool["spec"]["limits"].get("nvidia.com/gpu"), "4")
        self.assertNotIn("nvidia.com/gpu", self.cpu_pool["spec"]["limits"])

    def test_gpu_nodepool_no_instance_cpu_allowlist(self) -> None:
        """Accelerator families ship sizes above the CPU allowlist (p4d.24xlarge
        = 96 vCPUs); a GPU pool carrying it could never provision those families.
        """
        gpu_keys = {req["key"] for req in self.gpu_pool["spec"]["template"]["spec"]["requirements"]}
        self.assertNotIn("karpenter.k8s.aws/instance-cpu", gpu_keys)
        cpu_keys = {req["key"] for req in self.cpu_pool["spec"]["template"]["spec"]["requirements"]}
        self.assertIn("karpenter.k8s.aws/instance-cpu", cpu_keys)

    def test_gpu_nodepool_instance_families(self) -> None:
        requirements = {req["key"]: req for req in self.gpu_pool["spec"]["template"]["spec"]["requirements"]}
        self.assertEqual(
            requirements["karpenter.k8s.aws/instance-family"]["values"], ["g4dn", "g5", "g6", "g6e", "g7", "g7e"]
        )

    def test_gpu_ec2nodeclass_root_volume(self) -> None:
        nodeclass = yaml.safe_load(self.chunks[("EC2NodeClass", "workspace-gpu")])
        self.assertEqual(nodeclass["spec"]["blockDeviceMappings"][0]["ebs"]["volumeSize"], "100Gi")


@_SKIP_WITHOUT_HELM
class TestKarpenterNodepoolsAccelUnboundedRender(GoldenComparisonTestCase):
    """An accelerator entry without maxGpus renders no instance-cpu allowlist and
    no nvidia.com/gpu limit: per-node size is deliberately unbounded (#352 review).
    """

    rendered: ClassVar[str]
    pool: ClassVar[dict[str, Any]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.rendered = _helm_template(
            "charts/karpenter-nodepools", "karpenter-nodepools", "values_karpenter_accel_unbounded.yaml"
        )
        cls.pool = yaml.safe_load(_doc_chunks(cls.rendered)[("NodePool", "workspace-gpu-p")])

    def test_render_matches_golden(self) -> None:
        self.compare_to_golden(self.rendered, "golden_karpenter_nodepools_accel_unbounded.yaml")

    def test_no_instance_cpu_and_no_gpu_limit(self) -> None:
        keys = {req["key"] for req in self.pool["spec"]["template"]["spec"]["requirements"]}
        self.assertNotIn("karpenter.k8s.aws/instance-cpu", keys)
        self.assertNotIn("nvidia.com/gpu", self.pool["spec"]["limits"])


@_SKIP_WITHOUT_HELM
class TestWorkspaceDefaultsDefaultRender(GoldenComparisonTestCase):
    """Default workspace-defaults render carries exactly the jupyterlab template."""

    rendered: ClassVar[str]
    templates: ClassVar[list[dict[str, Any]]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.rendered = _helm_template(
            "charts/workspace-defaults", "workspace-defaults", "values_workspace_defaults_default.yaml"
        )
        cls.templates = _workspace_template_docs(cls.rendered)

    def test_single_template_rendered(self) -> None:
        names = [doc["metadata"]["name"] for doc in self.templates]
        self.assertEqual(names, ["jupyterlab"])

    def test_jupyterlab_doc_matches_golden(self) -> None:
        self.compare_to_golden(self.rendered, "golden_workspace_defaults_default.yaml")

    def test_jupyterlab_spec_matches_golden_semantically(self) -> None:
        golden = _workspace_template_docs((DATA_DIR / "golden_workspace_defaults_default.yaml").read_text())
        self.assertEqual(len(golden), 1)
        self.assertEqual(golden[0], self.templates[0])

    def test_entry_without_access_strategy_falls_back_to_the_chart_default(self) -> None:
        rendered = _helm_template(
            "charts/workspace-defaults",
            "workspace-defaults",
            "values_workspace_defaults_default.yaml",
            set_values=["workspaceTemplates[0].accessStrategy=null"],
        )
        self.assertEqual(_workspace_template_docs(rendered)[0], self.templates[0])

    def test_entry_without_env_requirements_renders_none(self) -> None:
        self.assertNotIn("envRequirements", self.templates[0]["spec"])

    def test_entry_env_requirements_render_on_the_template(self) -> None:
        rendered = _helm_template(
            "charts/workspace-defaults",
            "workspace-defaults",
            "values_workspace_defaults_default.yaml",
            set_values=[
                "workspaceTemplates[0].envRequirements[0].name=JUPYTER_RTC_ENABLED",
                "workspaceTemplates[0].envRequirements[0].required=true",
                "workspaceTemplates[0].envRequirements[0].regex=^false$",
            ],
        )
        self.assertEqual(
            _workspace_template_docs(rendered)[0]["spec"]["envRequirements"],
            [{"name": "JUPYTER_RTC_ENABLED", "required": True, "regex": "^false$"}],
        )


@_SKIP_WITHOUT_HELM
class TestWorkspaceDefaultsFixtureEntries(unittest.TestCase):
    """Each fixture renders the entries it lists, and its jupyterlab entry renders the default golden's document.

    The chart renders entries independently, so a drift here is a hand-edited fixture, not a chart change.
    """

    FIXTURES: ClassVar[dict[str, list[str]]] = {
        "values_workspace_defaults_two_templates.yaml": ["jupyterlab", "jupyterlab-gpu"],
        "values_workspace_defaults_custom_pool.yaml": ["jupyterlab", "jupyterlab-gpu-p"],
        "values_workspace_defaults_remote_access.yaml": ["jupyterlab", "vscode"],
        "values_workspace_defaults_shared.yaml": ["jupyterlab", "jupyterlab-shared"],
    }

    def test_each_fixture_renders_its_entries_with_jupyterlab_unchanged(self) -> None:
        golden = _workspace_template_docs((DATA_DIR / "golden_workspace_defaults_default.yaml").read_text())[0]
        for values_file, names in self.FIXTURES.items():
            with self.subTest(values_file=values_file):
                rendered = _helm_template("charts/workspace-defaults", "workspace-defaults", values_file)
                templates = _workspace_template_docs(rendered)
                self.assertEqual([doc["metadata"]["name"] for doc in templates], names)
                self.assertEqual(next(doc for doc in templates if doc["metadata"]["name"] == "jupyterlab"), golden)


@_SKIP_WITHOUT_HELM
class TestWorkspaceDefaultsTemplatePolicies(unittest.TestCase):
    """Every card pins its sharing types and security contexts, whatever the fixture."""

    FIXTURES: ClassVar[list[str]] = [
        "values_workspace_defaults_default.yaml",
        "values_workspace_defaults_two_templates.yaml",
        "values_workspace_defaults_custom_pool.yaml",
        "values_workspace_defaults_multi_ns.yaml",
        "values_workspace_defaults_remote_access.yaml",
        "values_workspace_defaults_shared.yaml",
        "values_workspace_defaults_shared_storage.yaml",
    ]

    def test_every_template_pins_its_sharing_types(self) -> None:
        for values_file in self.FIXTURES:
            for doc in _workspace_template_docs(
                _helm_template("charts/workspace-defaults", "workspace-defaults", values_file)
            ):
                with self.subTest(values_file=values_file, template=doc["metadata"]["name"]):
                    self.assertIs(doc["spec"]["allowCustomAccessType"], False)
                    self.assertIs(doc["spec"]["allowCustomOwnershipType"], False)

    def test_every_template_locks_both_security_contexts(self) -> None:
        for values_file in self.FIXTURES:
            for doc in _workspace_template_docs(
                _helm_template("charts/workspace-defaults", "workspace-defaults", values_file)
            ):
                with self.subTest(values_file=values_file, template=doc["metadata"]["name"]):
                    self.assertEqual(doc["spec"]["podSecurityContextOverrides"], {"allow": False})
                    self.assertEqual(doc["spec"]["containerSecurityContextOverrides"], {"allow": False})

    def test_every_template_runs_its_container_as_an_unprivileged_user(self) -> None:
        for values_file in self.FIXTURES:
            for doc in _workspace_template_docs(
                _helm_template("charts/workspace-defaults", "workspace-defaults", values_file)
            ):
                with self.subTest(values_file=values_file, template=doc["metadata"]["name"]):
                    context = doc["spec"]["defaultContainerSecurityContext"]
                    self.assertIs(context["runAsNonRoot"], True)
                    self.assertNotEqual(context["runAsUser"], 0)
                    self.assertIs(context["allowPrivilegeEscalation"], False)
                    self.assertEqual(context["capabilities"], {"drop": ["ALL"]})

    def test_every_template_hardens_the_pod_for_identity_templates(self) -> None:
        # The operator rejects a template with identity templates unless the pod sets both.
        for values_file in self.FIXTURES:
            for doc in _workspace_template_docs(
                _helm_template("charts/workspace-defaults", "workspace-defaults", values_file)
            ):
                with self.subTest(values_file=values_file, template=doc["metadata"]["name"]):
                    context = doc["spec"]["defaultPodSecurityContext"]
                    self.assertIs(context["runAsNonRoot"], True)
                    self.assertEqual(context["supplementalGroupsPolicy"], "Strict")

    def test_every_template_runs_private_cards_as_the_owner_and_shared_ones_as_the_namespace(self) -> None:
        for values_file in self.FIXTURES:
            for doc in _workspace_template_docs(
                _helm_template("charts/workspace-defaults", "workspace-defaults", values_file)
            ):
                with self.subTest(values_file=values_file, template=doc["metadata"]["name"]):
                    spec = doc["spec"]
                    container, pod = spec["defaultContainerSecurityContext"], spec["defaultPodSecurityContext"]
                    if spec["defaultAccessType"] == "Public":
                        self.assertEqual((container["runAsUser"], container["runAsGroup"]), (NS_GID, NS_GID))
                        self.assertEqual(pod["fsGroup"], NS_GID)
                        self.assertNotIn("supplementalGroups", pod)
                    else:
                        self.assertEqual((container["runAsUser"], container["runAsGroup"]), (USER_UID, USER_GID))
                        self.assertEqual(pod["fsGroup"], USER_GID)
                        self.assertEqual(pod["supplementalGroups"], [NS_GID])

    def test_every_template_refuses_extra_volumes_and_init_containers(self) -> None:
        for values_file in self.FIXTURES:
            for doc in _workspace_template_docs(
                _helm_template("charts/workspace-defaults", "workspace-defaults", values_file)
            ):
                with self.subTest(values_file=values_file, template=doc["metadata"]["name"]):
                    self.assertIs(doc["spec"]["allowSecondaryStorages"], False)
                    self.assertIs(doc["spec"]["allowCustomInitContainers"], False)


@_SKIP_WITHOUT_HELM
class TestWorkspaceDefaultsSharedCardRender(unittest.TestCase):
    """The built-in jupyterlab-shared card is the jupyterlab card pinned Public."""

    templates: ClassVar[dict[str, dict[str, Any]]]

    @classmethod
    def setUpClass(cls) -> None:
        rendered = _helm_template(
            "charts/workspace-defaults", "workspace-defaults", "values_workspace_defaults_shared.yaml"
        )
        cls.templates = {doc["metadata"]["name"]: doc for doc in _workspace_template_docs(rendered)}

    def test_shared_card_pins_public(self) -> None:
        spec = self.templates["jupyterlab-shared"]["spec"]
        self.assertEqual((spec["defaultAccessType"], spec["defaultOwnershipType"]), ("Public", "Public"))

    def test_jupyterlab_card_pins_owner_only(self) -> None:
        spec = self.templates["jupyterlab"]["spec"]
        self.assertEqual((spec["defaultAccessType"], spec["defaultOwnershipType"]), ("OwnerOnly", "OwnerOnly"))

    def test_shared_card_is_not_the_default(self) -> None:
        labels = self.templates["jupyterlab-shared"]["metadata"]["labels"]
        self.assertEqual(labels["workspace.jupyter.org/default-template"], "false")

    def test_shared_card_differs_from_jupyterlab_in_sharing_and_copy_only(self) -> None:
        shared, private = self.templates["jupyterlab-shared"]["spec"], self.templates["jupyterlab"]["spec"]
        differing = {key for key in shared.keys() | private.keys() if shared.get(key) != private.get(key)}
        self.assertEqual(
            differing,
            {
                "displayName",
                "description",
                "defaultAccessType",
                "defaultOwnershipType",
                "defaultPodSecurityContext",
                "defaultContainerSecurityContext",
            },
        )


@_SKIP_WITHOUT_HELM
class TestWorkspaceDefaultsAdmissionPolicyRender(unittest.TestCase):
    """The admission policy keeps workspaces on their card in the workspace namespaces, and lets admins move them."""

    docs: ClassVar[dict[str, dict[str, Any]]]

    @classmethod
    def setUpClass(cls) -> None:
        rendered = _helm_template(
            "charts/workspace-defaults", "workspace-defaults", "values_workspace_defaults_default.yaml"
        )
        cls.docs = {d["kind"]: d for d in yaml.safe_load_all(rendered) if d}

    def test_binding_denies_in_the_workspace_namespaces(self) -> None:
        binding = self.docs["ValidatingAdmissionPolicyBinding"]["spec"]
        self.assertEqual(binding["policyName"], self.docs["ValidatingAdmissionPolicy"]["metadata"]["name"])
        self.assertEqual(binding["validationActions"], ["Deny"])
        self.assertEqual(
            binding["matchResources"]["namespaceSelector"]["matchLabels"],
            {"workspace.jupyter.org/workspaces-enabled": "true"},
        )

    def test_policy_fails_closed_on_workspace_updates(self) -> None:
        spec = self.docs["ValidatingAdmissionPolicy"]["spec"]
        self.assertEqual(spec["failurePolicy"], "Fail")
        rule = spec["matchConstraints"]["resourceRules"][0]
        self.assertEqual((rule["resources"], rule["operations"]), (["workspaces"], ["UPDATE"]))

    def test_policy_holds_the_template_ref(self) -> None:
        [validation] = self.docs["ValidatingAdmissionPolicy"]["spec"]["validations"]
        self.assertIn("object.spec.templateRef.name == oldObject.spec.templateRef.name", validation["expression"])
        self.assertIn("variables.newTemplateNamespace == variables.oldTemplateNamespace", validation["expression"])

    def test_admin_group_is_exempt_from_the_card_move_rule(self) -> None:
        expressions = [v["expression"] for v in self.docs["ValidatingAdmissionPolicy"]["spec"]["validations"]]
        self.assertTrue(any('"cluster-workspace-admin" in request.userInfo.groups' in e for e in expressions))


@_SKIP_WITHOUT_HELM
class TestWorkspaceDefaultsSharedStorageRender(unittest.TestCase):
    """With two EFS volumes, each namespace gets a static claim per volume its cards mount, locked."""

    rendered: ClassVar[list[dict[str, Any]]]
    templates: ClassVar[dict[str, dict[str, Any]]]

    @classmethod
    def setUpClass(cls) -> None:
        rendered = _helm_template(
            "charts/workspace-defaults", "workspace-defaults", "values_workspace_defaults_shared_storage.yaml"
        )
        cls.rendered = [doc for doc in yaml.safe_load_all(rendered) if doc]
        cls.templates = {doc["metadata"]["name"]: doc for doc in _workspace_template_docs(rendered)}

    def _of_kind(self, kind: str) -> dict[str, dict[str, Any]]:
        return {
            f"{d['metadata'].get('namespace', '')}/{d['metadata']['name']}": d
            for d in self.rendered
            if d["kind"] == kind
        }

    def test_each_namespace_gets_a_claim_per_volume(self) -> None:
        self.assertEqual(
            set(self._of_kind("PersistentVolumeClaim")),
            {
                "default/efs-home",
                "default/efs-team",
                "team-a/efs-home",
                "team-a/efs-team",
                "team-a/s3files-results",
                "team-a/fsx-scratch",
            },
        )

    def test_each_volume_is_reserved_for_its_claim(self) -> None:
        for name, pv in self._of_kind("PersistentVolume").items():
            with self.subTest(pv=name):
                ref = pv["spec"]["claimRef"]
                claim = self._of_kind("PersistentVolumeClaim")[f"{ref['namespace']}/{ref['name']}"]
                self.assertEqual(claim["spec"]["volumeName"], pv["metadata"]["name"])
                self.assertEqual(claim["spec"]["storageClassName"], "")
                self.assertEqual(pv["spec"]["storageClassName"], "")

    def test_volume_names_join_claim_and_namespace_with_a_dot(self) -> None:
        # A dash would let "efs-home" in "team-ml" and "efs-home-team" in "ml" collide.
        self.assertEqual(
            {pv["metadata"]["name"] for pv in self._of_kind("PersistentVolume").values()},
            {
                "efs-home.default",
                "efs-team.default",
                "efs-home.team-a",
                "efs-team.team-a",
                "s3files-results.team-a",
                "fsx-scratch.team-a",
            },
        )

    def test_volumes_keep_the_files(self) -> None:
        for name, pv in self._of_kind("PersistentVolume").items():
            with self.subTest(pv=name):
                self.assertEqual(pv["spec"]["persistentVolumeReclaimPolicy"], "Retain")

    def test_efs_volumes_mount_with_iam(self) -> None:
        for name, pv in self._of_kind("PersistentVolume").items():
            if name.startswith("/efs-"):
                with self.subTest(pv=name):
                    self.assertEqual(pv["spec"]["mountOptions"], ["iam"])

    def test_s3files_volume_mounts_through_the_efs_driver_without_options(self) -> None:
        pv = self._of_kind("PersistentVolume")["/s3files-results.team-a"]
        self.assertEqual(
            pv["spec"]["csi"],
            {"driver": "efs.csi.aws.com", "volumeHandle": "s3files:fs-0abcdef0123456789::fsap-0000000000000000s"},
        )
        self.assertNotIn("mountOptions", pv["spec"])

    def test_fsx_volume_mounts_the_namespace_directory(self) -> None:
        pv = self._of_kind("PersistentVolume")["/fsx-scratch.team-a"]
        self.assertEqual(pv["spec"]["csi"]["driver"], "fsx.csi.aws.com")
        self.assertEqual(pv["spec"]["csi"]["volumeAttributes"]["mountname"], "abcdefgh/namespaces.scratch/1500000000")
        self.assertEqual(pv["spec"]["mountOptions"], ["flock"])

    def test_volumes_carry_the_sharing_mode_the_guard_reads(self) -> None:
        labels = {
            f"{pv['spec']['claimRef']['namespace']}/{pv['spec']['claimRef']['name']}": pv["metadata"]["labels"]
            for pv in self._of_kind("PersistentVolume").values()
        }
        for key, sharing in (("default/efs-home", "user"), ("team-a/efs-team", "namespace")):
            with self.subTest(claim=key):
                self.assertEqual(labels[key]["workspace.jupyter.org/shared-storage-sharing"], sharing)
                self.assertEqual(labels[key]["workspace.jupyter.org/shared-storage"], key.split("/")[1])

    def test_namespaces_share_the_user_volume_access_point_but_not_their_own(self) -> None:
        handles = {
            f"{pv['spec']['claimRef']['namespace']}/{pv['spec']['claimRef']['name']}": pv["spec"]["csi"]["volumeHandle"]
            for pv in self._of_kind("PersistentVolume").values()
        }
        fs = "fs-0123456789abcdef0"
        self.assertEqual(handles["default/efs-home"], f"{fs}::fsap-0000000000000000u")
        self.assertEqual(handles["team-a/efs-home"], f"{fs}::fsap-0000000000000000u")
        self.assertEqual(handles["default/efs-team"], f"{fs}::fsap-0000000000000000d")
        self.assertEqual(handles["team-a/efs-team"], f"{fs}::fsap-0000000000000000a")

    def test_private_card_mounts_both_directories_locked(self) -> None:
        spec = self.templates["jupyterlab"]["spec"]
        self.assertEqual([v["persistentVolumeClaimName"] for v in spec["defaultVolumes"]], ["efs-home", "efs-team"])
        self.assertEqual(spec["volumeOverrides"], {"allow": False})

    def test_shared_card_mounts_the_namespace_directory_only(self) -> None:
        spec = self.templates["jupyterlab-shared"]["spec"]
        self.assertEqual([v["persistentVolumeClaimName"] for v in spec["defaultVolumes"]], ["efs-team"])
        self.assertEqual(spec["volumeOverrides"], {"allow": False})

    def test_no_claim_without_shared_storage(self) -> None:
        rendered = _helm_template(
            "charts/workspace-defaults", "workspace-defaults", "values_workspace_defaults_shared.yaml"
        )
        kinds = {doc["kind"] for doc in yaml.safe_load_all(rendered) if doc}
        self.assertFalse(kinds & {"PersistentVolume", "PersistentVolumeClaim"})
        for doc in _workspace_template_docs(rendered):
            self.assertNotIn("defaultVolumes", doc["spec"])


@_SKIP_WITHOUT_HELM
class TestWorkspaceDefaultsTwoTemplateRender(unittest.TestCase):
    """The jupyterlab-gpu entry renders a fenced fixed-shape template beside jupyterlab."""

    templates: ClassVar[list[dict[str, Any]]]
    gpu: ClassVar[dict[str, Any]]

    @classmethod
    def setUpClass(cls) -> None:
        rendered = _helm_template(
            "charts/workspace-defaults", "workspace-defaults", "values_workspace_defaults_two_templates.yaml"
        )
        cls.templates = _workspace_template_docs(rendered)
        cls.gpu = next(doc for doc in cls.templates if doc["metadata"]["name"] == "jupyterlab-gpu")

    def test_gpu_template_bounds_pinned(self) -> None:
        bounds = self.gpu["spec"]["resourceBounds"]["resources"]
        self.assertEqual(bounds["cpu"], {"min": "3", "max": "3"})
        self.assertEqual(bounds["memory"], {"min": "12Gi", "max": "12Gi"})
        self.assertEqual(bounds["nvidia.com/gpu"], {"min": "1", "max": "1"})

    def test_gpu_template_default_resources_match_bounds(self) -> None:
        pinned = {"cpu": "3", "memory": "12Gi", "nvidia.com/gpu": "1"}
        resources = self.gpu["spec"]["defaultResources"]
        self.assertEqual(resources["requests"], pinned)
        self.assertEqual(resources["limits"], pinned)

    def test_gpu_template_placement(self) -> None:
        spec = self.gpu["spec"]
        self.assertEqual(spec["defaultNodeSelector"], {"jupyter-deploy/role": "workspaces-gpu"})
        self.assertEqual(
            spec["defaultTolerations"],
            [{"key": "jupyter-deploy/role", "operator": "Equal", "value": "workspaces-gpu", "effect": "NoSchedule"}],
        )

    def test_gpu_template_idle_timeout(self) -> None:
        self.assertEqual(self.gpu["spec"]["defaultIdleShutdown"]["idleTimeoutInMinutes"], 60)
        overrides = self.gpu["spec"]["idleShutdownOverrides"]
        self.assertEqual(overrides["minIdleTimeoutInMinutes"], 15)
        self.assertEqual(overrides["maxIdleTimeoutInMinutes"], 480)

    def test_gpu_template_not_default(self) -> None:
        self.assertEqual(self.gpu["metadata"]["labels"]["workspace.jupyter.org/default-template"], "false")


@_SKIP_WITHOUT_HELM
class TestWorkspaceDefaultsCustomPoolRender(unittest.TestCase):
    """A hand-written GPU pool entry renders its own template fenced to its role."""

    templates: ClassVar[list[dict[str, Any]]]
    custom: ClassVar[dict[str, Any]]

    @classmethod
    def setUpClass(cls) -> None:
        rendered = _helm_template(
            "charts/workspace-defaults", "workspace-defaults", "values_workspace_defaults_custom_pool.yaml"
        )
        cls.templates = _workspace_template_docs(rendered)
        cls.custom = next(doc for doc in cls.templates if doc["metadata"]["name"] == "jupyterlab-gpu-p")

    def test_placement_follows_entry_role(self) -> None:
        spec = self.custom["spec"]
        self.assertEqual(spec["defaultNodeSelector"], {"jupyter-deploy/role": "workspaces-gpu-p"})
        self.assertEqual(
            spec["defaultTolerations"],
            [
                {
                    "key": "jupyter-deploy/role",
                    "operator": "Equal",
                    "value": "workspaces-gpu-p",
                    "effect": "NoSchedule",
                }
            ],
        )

    def test_bounds_pinned_from_entry(self) -> None:
        bounds = self.custom["spec"]["resourceBounds"]["resources"]
        self.assertEqual(bounds["cpu"], {"min": "7500m", "max": "7500m"})
        self.assertEqual(bounds["memory"], {"min": "55Gi", "max": "55Gi"})
        self.assertEqual(bounds["nvidia.com/gpu"], {"min": "1", "max": "1"})

    def test_idle_timeout_from_entry(self) -> None:
        self.assertEqual(self.custom["spec"]["defaultIdleShutdown"]["idleTimeoutInMinutes"], 20)


def _docs_of_kind(rendered: str, kind: str) -> list[dict[str, Any]]:
    return [doc for doc in yaml.safe_load_all(rendered) if doc and doc.get("kind") == kind]


@_SKIP_WITHOUT_HELM
class TestGithubRbacNamespaceGrantsRender(unittest.TestCase):
    """Each namespace binds only its own groups; login-level grants cover every allowlisted group."""

    rendered: ClassVar[str]

    @classmethod
    def setUpClass(cls) -> None:
        cls.rendered = _helm_template(
            "charts/github-rbac", "github-rbac", "values_github_rbac_multi_ns.yaml", namespace="jupyter-k8s-shared"
        )

    def _subjects(self, kind: str, name: str, namespace: str | None = None) -> list[str]:
        doc = next(
            d
            for d in _docs_of_kind(self.rendered, kind)
            if d["metadata"]["name"] == name and d["metadata"].get("namespace") == namespace
        )
        return [s["name"] for s in doc["subjects"] or []]

    def test_role_per_grant_namespace(self) -> None:
        namespaces = [d["metadata"]["namespace"] for d in _docs_of_kind(self.rendered, "Role")]
        self.assertEqual(sorted(namespaces), ["jupyter-k8s-shared", "team-a", "team-b"])

    def test_namespace_binds_only_its_groups(self) -> None:
        self.assertEqual(self._subjects("RoleBinding", "github-workspace-binding", "team-a"), ["github:org-a:ml"])
        self.assertEqual(
            self._subjects("RoleBinding", "github-workspace-binding", "team-b"),
            ["github:org-a:ml", "github:org-b:research"],
        )

    def test_whoami_binds_every_allowed_group(self) -> None:
        self.assertEqual(
            self._subjects("ClusterRoleBinding", "github-auth-whoami"),
            ["github:org-a:ml", "github:org-b:research", "github:org-b:ops"],
        )

    def test_shared_discovery_binds_every_allowed_group(self) -> None:
        self.assertEqual(
            self._subjects("RoleBinding", "github-shared-discovery-reader-binding", "jupyter-k8s-shared"),
            ["github:org-a:ml", "github:org-b:research", "github:org-b:ops"],
        )


@_SKIP_WITHOUT_HELM
class TestWorkspaceDefaultsMultiNamespaceRender(unittest.TestCase):
    """Templates land in the namespace of their entry; every workspace namespace gets a NetworkPolicy."""

    rendered: ClassVar[str]

    @classmethod
    def setUpClass(cls) -> None:
        cls.rendered = _helm_template(
            "charts/workspace-defaults", "workspace-defaults", "values_workspace_defaults_multi_ns.yaml"
        )

    def test_templates_placed_per_namespace(self) -> None:
        placed = sorted(
            f"{d['metadata']['namespace']}/{d['metadata']['name']}" for d in _workspace_template_docs(self.rendered)
        )
        self.assertEqual(placed, ["team-a/jupyterlab", "team-a/jupyterlab-small", "team-b/jupyterlab"])

    def test_access_strategy_stays_shared(self) -> None:
        for doc in _workspace_template_docs(self.rendered):
            self.assertEqual(
                doc["spec"]["defaultAccessStrategy"],
                {"name": "oauth-access-strategy", "namespace": "jupyter-k8s-shared"},
            )

    def test_network_policy_per_namespace(self) -> None:
        namespaces = [d["metadata"]["namespace"] for d in _docs_of_kind(self.rendered, "NetworkPolicy")]
        self.assertEqual(namespaces, ["team-a", "team-b"])


@_SKIP_WITHOUT_HELM
class TestWorkspaceDefaultsRemoteAccessRender(unittest.TestCase):
    """With remote access on, the vscode card renders beside jupyterlab and the router may reach the sidecar port."""

    rendered: ClassVar[str]
    templates: ClassVar[list[dict[str, Any]]]
    vscode: ClassVar[dict[str, Any]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.rendered = _helm_template(
            "charts/workspace-defaults", "workspace-defaults", "values_workspace_defaults_remote_access.yaml"
        )
        cls.templates = _workspace_template_docs(cls.rendered)
        cls.vscode = next(doc for doc in cls.templates if doc["metadata"]["name"] == "vscode")

    def test_vscode_template_references_the_websocket_strategy(self) -> None:
        self.assertEqual(
            self.vscode["spec"]["defaultAccessStrategy"],
            {"name": "websocket-access-strategy", "namespace": "jupyter-k8s-shared"},
        )

    def test_vscode_readiness_probe_connects_to_the_loopback_ssh_port_from_inside(self) -> None:
        """The SSH server binds loopback, which a TCP probe from the node cannot reach."""
        self.assertEqual(
            self.vscode["spec"]["defaultReadinessProbe"],
            {
                "exec": {"command": ["bash", "-c", "exec 3<>/dev/tcp/127.0.0.1/2222"]},
                "initialDelaySeconds": 2,
                "periodSeconds": 3,
                "failureThreshold": 30,
            },
        )

    def test_vscode_template_carries_no_idle_policy(self) -> None:
        self.assertNotIn("defaultIdleShutdown", self.vscode["spec"])
        self.assertNotIn("idleShutdownOverrides", self.vscode["spec"])

    def test_network_policy_admits_the_sidecar_port_from_the_traefik_pods_only(self) -> None:
        policies = _docs_of_kind(self.rendered, "NetworkPolicy")
        self.assertEqual([p["metadata"]["namespace"] for p in policies], ["default"])
        self.assertEqual(
            policies[0]["spec"]["ingress"],
            [
                {
                    "from": [
                        {
                            "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "jupyter-k8s-router"}},
                            "podSelector": {"matchLabels": {"app": "traefik", "component": "router"}},
                        }
                    ],
                    "ports": [{"port": 8888, "protocol": "TCP"}, {"port": 8080, "protocol": "TCP"}],
                },
                {
                    "from": [
                        {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "jupyter-k8s-system"}}}
                    ],
                    "ports": [{"port": 8888, "protocol": "TCP"}],
                },
            ],
        )


@_SKIP_WITHOUT_HELM
class TestWorkspaceDefaultsNetworkPolicyGuards(unittest.TestCase):
    """A rule without ports admits every port and an empty podSelector every pod, so the chart refuses both."""

    def _render_refused_with(self, set_value: str, message: str) -> None:
        with self.assertRaises(AssertionError) as refused:
            _helm_template(
                "charts/workspace-defaults",
                "workspace-defaults",
                "values_workspace_defaults_default.yaml",
                set_values=[set_value],
            )
        self.assertIn(message, str(refused.exception))

    def test_empty_router_ports_refused(self) -> None:
        self._render_refused_with(
            "networkPolicy.routerPorts=null", "networkPolicy.routerPorts must list at least one port"
        )

    def test_empty_operator_ports_refused(self) -> None:
        self._render_refused_with(
            "networkPolicy.operatorPorts=null", "networkPolicy.operatorPorts must list at least one port"
        )

    def test_legacy_single_port_key_refused(self) -> None:
        self._render_refused_with("networkPolicy.port=8888", "networkPolicy.port was replaced")

    def test_empty_router_pod_labels_refused(self) -> None:
        self._render_refused_with(
            "networkPolicy.routerPodLabels=null", "networkPolicy.routerPodLabels must name the router pods"
        )

    def test_non_map_router_pod_labels_refused(self) -> None:
        self._render_refused_with(
            "networkPolicy.routerPodLabels=traefik", "networkPolicy.routerPodLabels must name the router pods"
        )


def _fsx_scaffold(values_file: str, release: str, set_values: list[str] | None = None) -> dict[str, dict[str, Any]]:
    rendered = _helm_template("charts/fsx-scaffold", release, values_file, "jupyter-deploy-shared", set_values)
    return {doc["kind"]: doc for doc in yaml.safe_load_all(rendered) if doc}


@_SKIP_WITHOUT_HELM
class TestFsxScaffoldRootRender(unittest.TestCase):
    """Mode root: one container, as root on the one exempted node, proving the exemption before any change."""

    docs: ClassVar[dict[str, dict[str, Any]]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.docs = _fsx_scaffold("values_fsx_scaffold_root.yaml", "jd-fsx-scaffold-root")

    def test_job_runs_only_on_the_exempted_node(self) -> None:
        spec = self.docs["Job"]["spec"]["template"]["spec"]
        self.assertEqual(spec["nodeName"], "ip-10-0-1-23.us-west-2.compute.internal")
        self.assertNotIn("nodeSelector", spec)
        self.assertEqual(self.docs["Job"]["spec"]["backoffLimit"], 0)
        self.assertFalse(spec["automountServiceAccountToken"])

    def test_root_keeps_only_the_capabilities_it_needs(self) -> None:
        (container,) = self.docs["Job"]["spec"]["template"]["spec"]["containers"]
        context = container["securityContext"]
        self.assertEqual(context["runAsUser"], 0)
        self.assertFalse(context["allowPrivilegeEscalation"])
        self.assertEqual(context["capabilities"], {"drop": ["ALL"], "add": ["CHOWN", "FOWNER", "DAC_OVERRIDE"]})

    def test_script_proves_the_exemption_before_creating_the_roots(self) -> None:
        (container,) = self.docs["Job"]["spec"]["template"]["spec"]["containers"]
        script = container["command"][-1]
        self.assertLess(script.index("root is still squashed"), script.index("mkdir"))
        for line in (
            "chmod 1733 /fsx/users.home",
            "chown 1343225856:0 /fsx/namespaces.team",
            "chmod 0755 /fsx/namespaces.team",
        ):
            with self.subTest(line=line):
                self.assertIn(line, script)

    def test_claim_binds_the_file_system_root(self) -> None:
        pv, pvc = self.docs["PersistentVolume"], self.docs["PersistentVolumeClaim"]
        self.assertEqual(pv["spec"]["csi"]["volumeAttributes"]["mountname"], "abcdefgh")
        self.assertEqual(pv["spec"]["csi"]["volumeHandle"], "fs-0fedcba9876543210::jd-fsx-scaffold-root")
        self.assertEqual(pv["spec"]["claimRef"], {"namespace": "jupyter-deploy-shared", "name": "jd-fsx-scaffold-root"})
        self.assertEqual(pvc["spec"]["volumeName"], "jd-fsx-scaffold-root")

    def test_without_a_node_is_refused(self) -> None:
        with self.assertRaises(AssertionError) as refused:
            _fsx_scaffold("values_fsx_scaffold_root.yaml", "jd-fsx-scaffold-root", ["nodeName="])
        self.assertIn("nodeName is required in mode root", str(refused.exception))


@_SKIP_WITHOUT_HELM
class TestFsxScaffoldTeamsRender(unittest.TestCase):
    """Mode teams: one unprivileged container per namespace, as the jd uid with the namespace gid."""

    docs: ClassVar[dict[str, dict[str, Any]]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.docs = _fsx_scaffold("values_fsx_scaffold_teams.yaml", "jd-fsx-scaffold-teams")

    def test_job_runs_on_the_platform_nodes(self) -> None:
        spec = self.docs["Job"]["spec"]["template"]["spec"]
        self.assertEqual(spec["nodeSelector"], {"jupyter-deploy/node-group": "platform"})
        self.assertNotIn("nodeName", spec)

    def test_each_namespace_runs_as_the_jd_uid_and_its_gid(self) -> None:
        containers = self.docs["Job"]["spec"]["template"]["spec"]["initContainers"]
        self.assertEqual([c["name"] for c in containers], ["ns-1500000000", "ns-1600000000"])
        for container, gid in zip(containers, (1500000000, 1600000000), strict=True):
            with self.subTest(container=container["name"]):
                context = container["securityContext"]
                self.assertEqual((context["runAsUser"], context["runAsGroup"]), (1343225856, gid))
                self.assertTrue(context["runAsNonRoot"])
                self.assertEqual(context["capabilities"], {"drop": ["ALL"]})
                self.assertIn(f'!= "1343225856:{gid}"', container["command"][-1])
                self.assertIn(f"d=/fsx/namespaces.team/{gid}", container["command"][-1])

    def test_no_container_runs_as_root(self) -> None:
        spec = self.docs["Job"]["spec"]["template"]["spec"]
        for container in [*spec["initContainers"], *spec["containers"]]:
            with self.subTest(container=container["name"]):
                self.assertNotEqual(container["securityContext"]["runAsUser"], 0)


@_SKIP_WITHOUT_HELM
class TestFsxScaffoldGuards(unittest.TestCase):
    """The chart refuses an unknown mode and a root jd uid."""

    def test_unknown_mode_is_refused(self) -> None:
        with self.assertRaises(AssertionError) as refused:
            _fsx_scaffold("values_fsx_scaffold_teams.yaml", "jd-fsx-scaffold-teams", ["mode=other"])
        self.assertIn("mode must be root or teams", str(refused.exception))

    def test_root_jd_uid_is_refused(self) -> None:
        with self.assertRaises(AssertionError) as refused:
            _fsx_scaffold("values_fsx_scaffold_teams.yaml", "jd-fsx-scaffold-teams", ["jdUid=0"])
        self.assertIn("jdUid must not be 0", str(refused.exception))
