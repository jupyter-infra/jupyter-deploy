"""The plan-time probe of the OpenAI models the account can call, and how the images receive it.

The probe script and the picker are copies of the EC2 templates' ones, whose tests exercise them
and check the copies stay identical; these tests pin the eks wiring.
"""

import unittest
from typing import Any

from jupyter_deploy.engine.terraform.tf_varfiles import parse_dot_tfvars_to_dict

from jupyter_deploy_tf_aws_eks_oidc.template import TEMPLATE_PATH

ENGINE_PATH = TEMPLATE_PATH / "engine"


def _blocks(path_name: str, kind: str) -> dict[tuple[str, str], Any]:
    hcl = parse_dot_tfvars_to_dict((ENGINE_PATH / path_name).read_text())
    return {(t, n): body for block in hcl[kind] for t, named in block.items() for n, body in named.items()}


class TestCodexModelProbe(unittest.TestCase):
    def test_probe_runs_only_when_a_workspace_can_reach_codex_on_bedrock(self) -> None:
        hcl = parse_dot_tfvars_to_dict((ENGINE_PATH / "workspace_bedrock.tf").read_text())
        locals_ = {k: v for block in hcl["locals"] for k, v in block.items()}
        probed = locals_["workspace_codex_model_probed"]
        for gate in (
            "length(local.workspace_bedrock_namespaces) > 0",
            "var.workspace_bedrock_codex_model_probe_enabled",
            "local.workspace_bedrock_codex_allowed",
        ):
            self.assertIn(gate, probed)

        probe = _blocks("workspace_bedrock.tf", "data")[("external", "workspace_codex_model_probe")]
        self.assertEqual(probe["count"], "${local.workspace_codex_model_probed ? 1 : 0}")
        self.assertIn("${path.module}/local-probe-codex-model.sh", probe["program"])

    def test_result_is_kept_until_its_inputs_change(self) -> None:
        kept = _blocks("workspace_bedrock.tf", "resource")[("terraform_data", "workspace_codex_available_models")]
        self.assertEqual(kept["count"], "${local.workspace_codex_model_probed ? 1 : 0}")
        self.assertEqual(kept["input"], '${data.external.workspace_codex_model_probe[0].result["available"]}')
        self.assertEqual(kept["lifecycle"][0]["ignore_changes"], ["input"])
        for trigger in (
            "${var.workspace_bedrock_model_patterns}",
            "${var.workspace_app_codex_version}",
            '${data.external.workspace_codex_model_probe[0].result["profiles"]}',
            # A first probe where no model answered does not stick once one does.
            '${data.external.workspace_codex_model_probe[0].result["available"] == ""}',
        ):
            self.assertIn(trigger, kept["triggers_replace"])

    def test_images_build_with_the_kept_input(self) -> None:
        # The output of a terraform_data is unknown until apply; its ignored input is the kept value at plan.
        text = (ENGINE_PATH / "applications.tf").read_text()
        self.assertIn(
            'CODEX_AVAILABLE_MODELS = try(terraform_data.workspace_codex_available_models[0].input, "")', text
        )
        for app in ("jupyterlab", "vscode"):
            with self.subTest(app=app):
                dockerfile = (TEMPLATE_PATH / "applications" / app / "Dockerfile").read_text()
                self.assertIn("ARG CODEX_AVAILABLE_MODELS\n", dockerfile)
                self.assertIn(
                    '"$CODEX_PROFILE_PREFIX" "$CODEX_MODEL_PATTERNS" "$CODEX_AVAILABLE_MODELS" '
                    "/etc/codex/config.toml workspace_",
                    dockerfile,
                )

    def test_destroy_skips_the_probe(self) -> None:
        # `jd down` applies the destroy preset.
        destroy = parse_dot_tfvars_to_dict((ENGINE_PATH / "presets" / "destroy.tfvars").read_text())
        self.assertIs(destroy["workspace_bedrock_codex_model_probe_enabled"], False)
