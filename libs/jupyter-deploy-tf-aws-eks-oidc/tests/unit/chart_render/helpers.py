"""Shared helpers for the local chart render tests.

Each test_*.py here renders one chart with `helm template` against fixture values in
../chart_render_data/ that mirror what the terraform layer injects, and compares the
output to committed goldens. The karpenter goldens are compared byte for byte: Karpenter
hashes a NodePool's spec.template, so any byte change to a rendered pool drift-replaces
its nodes and restarts the workspaces on them.
Regenerate goldens deliberately with:
JD_UPDATE_GOLDENS=1 uv run pytest libs/jupyter-deploy-tf-aws-eks-oidc/tests/unit/chart_render
"""

import os
import shutil
import subprocess
import unittest
from pathlib import Path
from typing import Any

import yaml

from jupyter_deploy_tf_aws_eks_oidc.template import TEMPLATE_PATH

DATA_DIR = Path(__file__).parent.parent / "chart_render_data"
_HELM = shutil.which("helm")

# The identity templates the operator resolves per workspace.
USER_UID = "{{ .User.Uid }}"
USER_GID = "{{ .User.Gid }}"
NS_GID = "{{ .Namespace.Gid }}"

# CI must never skip these silently (the byte-identity guarantee would vanish
# without a red build); laptops without helm may.
SKIP_WITHOUT_HELM = unittest.skipIf(_HELM is None and not os.environ.get("CI"), "helm not installed")


def helm_template(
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


def workspace_template_docs(rendered: str) -> list[dict[str, Any]]:
    docs = [doc for doc in yaml.safe_load_all(rendered) if doc]
    return [doc for doc in docs if doc.get("kind") == "WorkspaceTemplate"]


def doc_chunks(rendered: str) -> dict[tuple[str, str], str]:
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


def without_document_padding(rendered: str) -> str:
    """Drop the blank line Helm 4 emits before each `---`, so the goldens read the same under Helm 3 and 4."""
    return rendered.replace("\n\n---\n", "\n---\n")


class GoldenComparisonTestCase(unittest.TestCase):
    def compare_to_golden(self, rendered: str, golden_name: str) -> None:
        golden_path = DATA_DIR / golden_name
        if os.environ.get("JD_UPDATE_GOLDENS"):
            golden_path.write_text(without_document_padding(rendered))
            return
        self.assertEqual(
            without_document_padding(golden_path.read_text()),
            without_document_padding(rendered),
            f"{golden_name} drifted from the chart render. If the change is deliberate and its "
            "node-replacement impact is understood, regenerate with JD_UPDATE_GOLDENS=1.",
        )


def docs_of_kind(rendered: str, kind: str) -> list[dict[str, Any]]:
    return [doc for doc in yaml.safe_load_all(rendered) if doc and doc.get("kind") == kind]
