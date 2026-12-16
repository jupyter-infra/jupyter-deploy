"""Render pins for the workspace-isolation chart."""

import unittest
from typing import Any, ClassVar

from .helpers import SKIP_WITHOUT_HELM, docs_of_kind, helm_template

CHART = "charts/workspace-isolation"


@SKIP_WITHOUT_HELM
class TestWorkspaceIsolationRender(unittest.TestCase):
    """Every workspace namespace keeps its workspace pods off the shared file servers' ports."""

    policies: ClassVar[list[dict[str, Any]]]
    admission: ClassVar[list[dict[str, Any]]]
    bindings: ClassVar[list[dict[str, Any]]]

    @classmethod
    def setUpClass(cls) -> None:
        rendered = helm_template(
            CHART,
            "workspace-isolation",
            None,
            set_values=["workspaceNamespaces[0]=team-a", "workspaceNamespaces[1]=team-b"],
        )
        cls.policies = docs_of_kind(rendered, "NetworkPolicy")
        cls.admission = docs_of_kind(rendered, "ValidatingAdmissionPolicy")
        cls.bindings = docs_of_kind(rendered, "ValidatingAdmissionPolicyBinding")

    def test_one_policy_per_namespace(self) -> None:
        self.assertEqual(
            [(p["metadata"]["namespace"], p["metadata"]["name"]) for p in self.policies],
            [("team-a", "workspace-egress"), ("team-b", "workspace-egress")],
        )

    def test_policy_selects_the_workspace_pods_for_egress(self) -> None:
        for policy in self.policies:
            self.assertEqual(policy["spec"]["policyTypes"], ["Egress"])
            self.assertEqual(
                policy["spec"]["podSelector"], {"matchLabels": {"workspace.jupyter.org/component": "workspace"}}
            )

    def test_policy_admits_every_port_but_the_file_servers(self) -> None:
        tcp: set[int] = set()
        udp: set[int] = set()
        for rule in self.policies[0]["spec"]["egress"]:
            self.assertNotIn("to", rule)  # any destination
            for p in rule["ports"]:
                ports = set(range(p["port"], p.get("endPort", p["port"]) + 1))
                if p["protocol"] == "TCP":
                    tcp |= ports
                else:
                    udp |= ports
        self.assertEqual(set(range(1, 65536)) - tcp, {988, 1018, 1019, 1020, 1021, 1022, 1023, 2049})
        self.assertEqual(udp, set(range(1, 65536)))

    def test_empty_ports_refused(self) -> None:
        # An Egress policy with no rule denies every connection.
        with self.assertRaises(AssertionError) as refused:
            helm_template(CHART, "workspace-isolation", None, set_values=["egressTcpPorts=null"])
        self.assertIn("egressTcpPorts must list at least one port range", str(refused.exception))

    def test_admission_refuses_workspace_pods_without_the_port_sysctl(self) -> None:
        (policy,) = self.admission
        spec = policy["spec"]
        self.assertEqual(spec["failurePolicy"], "Fail")
        (rule,) = spec["matchConstraints"]["resourceRules"]
        self.assertEqual((rule["resources"], rule["operations"]), (["pods"], ["CREATE"]))
        self.assertEqual(
            spec["matchConstraints"]["objectSelector"],
            {"matchLabels": {"workspace.jupyter.org/component": "workspace"}},
        )
        (validation,) = spec["validations"]
        self.assertIn("'net.ipv4.ip_unprivileged_port_start' && s.value == '1024'", validation["expression"])

    def test_admission_binds_in_every_namespace(self) -> None:
        (binding,) = self.bindings
        self.assertEqual(binding["spec"]["policyName"], self.admission[0]["metadata"]["name"])
        self.assertEqual(binding["spec"]["validationActions"], ["Deny"])
        self.assertNotIn("matchResources", binding["spec"])

    def test_admission_can_warn_instead_of_deny(self) -> None:
        rendered = helm_template(
            CHART,
            "workspace-isolation",
            None,
            set_values=["podPortsValidationActions[0]=Warn", "podPortsValidationActions[1]=Audit"],
        )
        (binding,) = docs_of_kind(rendered, "ValidatingAdmissionPolicyBinding")
        self.assertEqual(binding["spec"]["validationActions"], ["Warn", "Audit"])
