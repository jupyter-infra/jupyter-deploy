"""Render pins for the karpenter-nodepools chart (goldens compared byte for byte)."""

from typing import Any, ClassVar

import yaml

from .helpers import (
    DATA_DIR,
    SKIP_WITHOUT_HELM,
    GoldenComparisonTestCase,
    doc_chunks,
    helm_template,
)


@SKIP_WITHOUT_HELM
class TestKarpenterNodepoolsCpuRender(GoldenComparisonTestCase):
    """Default (flag-off) karpenter-nodepools render is byte-stable."""

    rendered: ClassVar[str]

    @classmethod
    def setUpClass(cls) -> None:
        cls.rendered = helm_template("charts/karpenter-nodepools", "karpenter-nodepools", "values_karpenter_cpu.yaml")

    def test_render_matches_golden(self) -> None:
        self.compare_to_golden(self.rendered, "golden_karpenter_nodepools_cpu.yaml")


@SKIP_WITHOUT_HELM
class TestKarpenterNodepoolsGpuRender(GoldenComparisonTestCase):
    """The synthesized GPU entry adds a fenced pool without touching existing pools."""

    rendered: ClassVar[str]
    chunks: ClassVar[dict[tuple[str, str], str]]
    golden_chunks: ClassVar[dict[tuple[str, str], str]]
    gpu_pool: ClassVar[dict[str, Any]]
    cpu_pool: ClassVar[dict[str, Any]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.rendered = helm_template(
            "charts/karpenter-nodepools", "karpenter-nodepools", "values_karpenter_cpu_gpu.yaml"
        )
        cls.chunks = doc_chunks(cls.rendered)
        cls.golden_chunks = doc_chunks((DATA_DIR / "golden_karpenter_nodepools_cpu.yaml").read_text())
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


@SKIP_WITHOUT_HELM
class TestKarpenterNodepoolsAccelUnboundedRender(GoldenComparisonTestCase):
    """An accelerator entry without maxGpus renders no instance-cpu allowlist and
    no nvidia.com/gpu limit: per-node size is deliberately unbounded (#352 review).
    """

    rendered: ClassVar[str]
    pool: ClassVar[dict[str, Any]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.rendered = helm_template(
            "charts/karpenter-nodepools", "karpenter-nodepools", "values_karpenter_accel_unbounded.yaml"
        )
        cls.pool = yaml.safe_load(doc_chunks(cls.rendered)[("NodePool", "workspace-gpu-p")])

    def test_render_matches_golden(self) -> None:
        self.compare_to_golden(self.rendered, "golden_karpenter_nodepools_accel_unbounded.yaml")

    def test_no_instance_cpu_and_no_gpu_limit(self) -> None:
        keys = {req["key"] for req in self.pool["spec"]["template"]["spec"]["requirements"]}
        self.assertNotIn("karpenter.k8s.aws/instance-cpu", keys)
        self.assertNotIn("nvidia.com/gpu", self.pool["spec"]["limits"])
