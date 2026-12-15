"""Render pins for the github-rbac chart."""

import unittest
from typing import ClassVar

from .helpers import SKIP_WITHOUT_HELM, docs_of_kind, helm_template


@SKIP_WITHOUT_HELM
class TestGithubRbacNamespaceGrantsRender(unittest.TestCase):
    """Each namespace binds only its own groups; login-level grants cover every allowlisted group."""

    rendered: ClassVar[str]

    @classmethod
    def setUpClass(cls) -> None:
        cls.rendered = helm_template(
            "charts/github-rbac", "github-rbac", "values_github_rbac_multi_ns.yaml", namespace="jupyter-k8s-shared"
        )

    def _subjects(self, kind: str, name: str, namespace: str | None = None) -> list[str]:
        doc = next(
            d
            for d in docs_of_kind(self.rendered, kind)
            if d["metadata"]["name"] == name and d["metadata"].get("namespace") == namespace
        )
        return [s["name"] for s in doc["subjects"] or []]

    def test_role_per_grant_namespace(self) -> None:
        namespaces = [d["metadata"]["namespace"] for d in docs_of_kind(self.rendered, "Role")]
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
