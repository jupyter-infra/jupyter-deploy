"""Render pins for the fsx-scaffold chart."""

import unittest
from typing import Any, ClassVar

import yaml

from .helpers import SKIP_WITHOUT_HELM, helm_template


def _fsx_scaffold(values_file: str, release: str, set_values: list[str] | None = None) -> dict[str, dict[str, Any]]:
    rendered = helm_template("charts/fsx-scaffold", release, values_file, "jupyter-deploy-shared", set_values)
    return {doc["kind"]: doc for doc in yaml.safe_load_all(rendered) if doc}


@SKIP_WITHOUT_HELM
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
            "chmod 1777 /fsx/users.home",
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


@SKIP_WITHOUT_HELM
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


@SKIP_WITHOUT_HELM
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
