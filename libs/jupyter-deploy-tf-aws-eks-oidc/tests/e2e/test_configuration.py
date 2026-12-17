"""E2E tests for EKS OIDC template project configuration validation."""

import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from pytest_jupyter_deploy.cli import JDCliError
from pytest_jupyter_deploy.deployment import EndToEndDeployment
from pytest_jupyter_deploy.plugin import skip_if_testvars_not_set
from pytest_jupyter_deploy.undeployed_project import undeployed_project

from .external_bucket import external_bucket


@skip_if_testvars_not_set(
    [
        "JD_E2E_VAR_DOMAIN",
        "JD_E2E_VAR_OAUTH_APP_CLIENT_ID",
        "JD_E2E_VAR_OAUTH_ALLOWED_TEAMS",
        "JD_E2E_VAR_SUBDOMAIN",
        "JD_E2E_VAR_OAUTH_APP_CLIENT_SECRET",
    ]
)
def test_project_is_configurable(e2e_deployment: EndToEndDeployment) -> None:
    """Test that an EKS project can be successfully configured (terraform init + plan)."""
    with undeployed_project(e2e_deployment.suite_config) as (project_path, cli):
        e2e_deployment.configure_project(cli=cli)

        engine_dir = project_path / "engine"
        assert engine_dir.exists(), f"Engine directory should exist after config: {engine_dir}"


@skip_if_testvars_not_set(
    [
        "JD_E2E_VAR_DOMAIN",
        "JD_E2E_VAR_OAUTH_APP_CLIENT_ID",
        "JD_E2E_VAR_OAUTH_ALLOWED_TEAMS",
        "JD_E2E_VAR_SUBDOMAIN",
        "JD_E2E_VAR_OAUTH_APP_CLIENT_SECRET",
    ]
)
def test_gitignore_generated_after_init(e2e_deployment: EndToEndDeployment) -> None:
    """Test that .gitignore is generated after jd init with correct patterns."""
    with undeployed_project(e2e_deployment.suite_config) as (project_path, cli):
        gitignore_path = project_path / ".gitignore"
        assert gitignore_path.exists(), f".gitignore should exist after init: {gitignore_path}"

        gitignore_content = gitignore_path.read_text()

        assert ".jd-history/" in gitignore_content
        assert "jdout-" in gitignore_content
        assert "jdinputs." in gitignore_content
        assert ".terraform/" in gitignore_content
        assert re.search(r"\*\.tfstate", gitignore_content)
        assert ".terraform.lock.hcl" in gitignore_content


@skip_if_testvars_not_set(
    [
        "JD_E2E_VAR_DOMAIN",
        "JD_E2E_VAR_OAUTH_APP_CLIENT_ID",
        "JD_E2E_VAR_OAUTH_ALLOWED_TEAMS",
        "JD_E2E_VAR_SUBDOMAIN",
        "JD_E2E_VAR_OAUTH_APP_CLIENT_SECRET",
    ]
)
def test_agent_md_generated_after_init(e2e_deployment: EndToEndDeployment) -> None:
    """Test that AGENT.md is generated after jd init with all snippets substituted."""
    with undeployed_project(e2e_deployment.suite_config) as (project_path, cli):
        agent_path = project_path / "AGENT.md"
        assert agent_path.exists(), f"AGENT.md should exist after init: {agent_path}"

        agent_template_path = project_path / "AGENT.md.template"
        assert not agent_template_path.exists(), "AGENT.md.template should be removed after init"

        agent_content = agent_path.read_text()

        assert "# Jupyter-deploy: Terraform AWS EKS OIDC template" in agent_content
        assert "{{ " not in agent_content, "Should not contain template placeholders"
        assert " }}" not in agent_content, "Should not contain template placeholders"


@skip_if_testvars_not_set(
    [
        "JD_E2E_VAR_DOMAIN",
        "JD_E2E_VAR_OAUTH_APP_CLIENT_ID",
        "JD_E2E_VAR_OAUTH_ALLOWED_TEAMS",
        "JD_E2E_VAR_SUBDOMAIN",
        "JD_E2E_VAR_OAUTH_APP_CLIENT_SECRET",
    ]
)
def test_troubleshoot_md_generated_after_init(e2e_deployment: EndToEndDeployment) -> None:
    """Test that TROUBLESHOOT.md is generated after jd init with all snippets substituted."""
    with undeployed_project(e2e_deployment.suite_config) as (project_path, cli):
        troubleshoot_path = project_path / "TROUBLESHOOT.md"
        assert troubleshoot_path.exists(), f"TROUBLESHOOT.md should exist after init: {troubleshoot_path}"

        troubleshoot_template_path = project_path / "TROUBLESHOOT.md.template"
        assert not troubleshoot_template_path.exists(), "TROUBLESHOOT.md.template should be removed after init"

        troubleshoot_content = troubleshoot_path.read_text()

        assert "# Troubleshooting Guide" in troubleshoot_content, "Should have main heading"
        assert "request-service-quota-increase" in troubleshoot_content, "Should document quota increase"
        assert "{{ " not in troubleshoot_content, "Should not contain template placeholders"
        assert " }}" not in troubleshoot_content, "Should not contain template placeholders"


@skip_if_testvars_not_set(
    [
        "JD_E2E_VAR_DOMAIN",
        "JD_E2E_VAR_OAUTH_APP_CLIENT_ID",
        "JD_E2E_VAR_OAUTH_ALLOWED_TEAMS",
        "JD_E2E_VAR_SUBDOMAIN",
        "JD_E2E_VAR_OAUTH_APP_CLIENT_SECRET",
    ]
)
def test_store_config_written_after_config(e2e_deployment: EndToEndDeployment) -> None:
    """Test that .jd/store.yaml is created after jd config with correct store type."""
    with undeployed_project(e2e_deployment.suite_config) as (project_path, cli):
        e2e_deployment.configure_project(cli=cli)

        store_config_path = project_path / ".jd" / "store.yaml"
        assert store_config_path.exists(), f".jd/store.yaml should exist after config: {store_config_path}"

        with open(store_config_path) as f:
            store_config = yaml.safe_load(f)

        assert "store-type" in store_config, ".jd/store.yaml should contain store-type"
        assert store_config["store-type"] == "s3-only", (
            f"Expected store-type 's3-only', got '{store_config['store-type']}'"
        )
        assert "store-id" in store_config, ".jd/store.yaml should contain store-id"
        assert store_config["store-id"], "store-id should not be empty"


@pytest.mark.cli
@skip_if_testvars_not_set(
    [
        "JD_E2E_VAR_DOMAIN",
        "JD_E2E_VAR_OAUTH_APP_CLIENT_ID",
        "JD_E2E_VAR_OAUTH_ALLOWED_TEAMS",
        "JD_E2E_VAR_SUBDOMAIN",
        "JD_E2E_VAR_OAUTH_APP_CLIENT_SECRET",
    ]
)
def test_config_error_recovery_invalid_admin_role(e2e_deployment: EndToEndDeployment) -> None:
    """Test error recovery: non-existent admin_role_names fails plan, fix via variables.yaml succeeds.

    Flow:
    1. Configure with a non-existent IAM role in admin_role_names
    2. `jd config` fails (terraform precondition rejects the role)
    3. Remove the admin_role_names override in variables.yaml (reverts to template default)
    4. Run `jd config` again — succeeds
    """
    with undeployed_project(e2e_deployment.suite_config) as (project_path, cli):
        # Prepare valid configuration
        e2e_deployment.suite_config.prepare_configuration("base", target_dir=project_path)

        # Inject a non-existent admin role that will fail the terraform check block
        variables_path = project_path / "variables.yaml"
        with open(variables_path) as f:
            config = yaml.safe_load(f)

        config["overrides"] = config.get("overrides") or {}
        config["overrides"]["admin_role_names"] = ["MustNotExist"]
        with open(variables_path, "w") as f:
            yaml.dump(config, f, sort_keys=False)

        # --- First run: should fail because the role doesn't exist ---
        with pytest.raises(JDCliError):
            cli.run_command(["jupyter-deploy", "config"])

        # --- Fix: remove the bad override so the template default (from preset) applies ---
        with open(variables_path) as f:
            config = yaml.safe_load(f)

        del config["overrides"]["admin_role_names"]
        with open(variables_path, "w") as f:
            yaml.dump(config, f, sort_keys=False)

        # --- Second run: should succeed ---
        result = cli.run_command(["jupyter-deploy", "config"])
        assert "Your project is ready" in result.stdout


@pytest.mark.cli
@skip_if_testvars_not_set(
    [
        "JD_E2E_VAR_DOMAIN",
        "JD_E2E_VAR_OAUTH_APP_CLIENT_ID",
        "JD_E2E_VAR_OAUTH_ALLOWED_TEAMS",
        "JD_E2E_VAR_SUBDOMAIN",
        "JD_E2E_VAR_OAUTH_APP_CLIENT_SECRET",
    ]
)
def test_pool_list_fails_gracefully_when_not_deployed(e2e_deployment: EndToEndDeployment) -> None:
    """`jd pool list` on an initialized-but-undeployed project fails gracefully.

    pool.list reads terraform outputs (cluster_name) and the pool.status is-mng flag reads
    platform_mng_names — none of which exist before `jd up`. The CLI must surface a clean
    JDCliError (a JupyterDeployError rendered by the error handler), not a raw traceback.
    """
    # No `jd up` — outputs don't exist yet. The command must exit non-zero cleanly.
    with (
        undeployed_project(e2e_deployment.suite_config) as (_project_path, cli),
        pytest.raises(JDCliError),
    ):
        cli.run_command(["jupyter-deploy", "pool", "list"])


def _write_overrides(project_path: Path, overrides: dict[str, Any]) -> None:
    variables_path = project_path / "variables.yaml"
    config = yaml.safe_load(variables_path.read_text())
    config["overrides"] = {**(config.get("overrides") or {}), **overrides}
    variables_path.write_text(yaml.dump(config, sort_keys=False))


@pytest.mark.cli
@skip_if_testvars_not_set(
    [
        "JD_E2E_VAR_DOMAIN",
        "JD_E2E_VAR_OAUTH_APP_CLIENT_ID",
        "JD_E2E_VAR_OAUTH_ALLOWED_TEAMS",
        "JD_E2E_VAR_SUBDOMAIN",
        "JD_E2E_VAR_OAUTH_APP_CLIENT_SECRET",
    ]
)
def test_owned_s3_volumes_of_one_bucket_plan_one_bucket(e2e_deployment: EndToEndDeployment) -> None:
    """Owned S3 volumes in the same bucket share it: the plan creates each bucket once, one policy per volume."""
    with undeployed_project(e2e_deployment.suite_config) as (project_path, cli):
        e2e_deployment.suite_config.prepare_configuration("base", target_dir=project_path)

        _write_overrides(
            project_path,
            {
                "workspace_volumes_s3_owned": [
                    {"name": "models", "keys_prefix": "models/"},
                    {"name": "datasets", "keys_prefix": "datasets/"},
                    {"name": "archive", "bucket_prefix": "e2e-archive-", "keys_prefix": "archive/"},
                ]
            },
        )

        result = cli.run_command(["jupyter-deploy", "config"])
        assert "Your project is ready" in result.stdout

        plan = json.loads(
            subprocess.run(
                ["terraform", "show", "-json", "jdout-tfplan"],
                cwd=project_path / "engine",
                capture_output=True,
                text=True,
                check=True,
            ).stdout
        )
        created = {change["address"] for change in plan["resource_changes"] if "create" in change["change"]["actions"]}

        def planned(resource: str) -> set[str]:
            return {address for address in created if address.startswith(f"{resource}[")}

        buckets = {a for a in planned("module.workspace_s3_owned_bucket") if a.endswith(".aws_s3_bucket.this")}
        assert buckets == {
            'module.workspace_s3_owned_bucket["default"].aws_s3_bucket.this',
            'module.workspace_s3_owned_bucket["prefix:e2e-archive-"].aws_s3_bucket.this',
        }
        assert planned("aws_iam_policy.workspace_s3_mountpoint") == {
            f'aws_iam_policy.workspace_s3_mountpoint["s3own-{name}"]' for name in ("models", "datasets", "archive")
        }


# configurations/base.yaml sets no region: the project plans in the preset's.
PRESET_REGION = "us-west-2"
# An account that does not own the test's bucket.
OTHER_ACCOUNT = "111122223333"


@pytest.mark.cli
@skip_if_testvars_not_set(
    [
        "JD_E2E_VAR_DOMAIN",
        "JD_E2E_VAR_OAUTH_APP_CLIENT_ID",
        "JD_E2E_VAR_OAUTH_ALLOWED_TEAMS",
        "JD_E2E_VAR_SUBDOMAIN",
        "JD_E2E_VAR_OAUTH_APP_CLIENT_SECRET",
    ]
)
def test_external_s3_volume_of_another_owner_is_refused(e2e_deployment: EndToEndDeployment) -> None:
    """An external bucket fails the plan when its owner is not the entry's aws_account_owner."""
    with (
        external_bucket(PRESET_REGION) as bucket,
        undeployed_project(e2e_deployment.suite_config) as (project_path, cli),
    ):
        e2e_deployment.suite_config.prepare_configuration("base", target_dir=project_path)
        entry = {"name": "foreign", "bucket_name": bucket, "aws_account_owner": OTHER_ACCOUNT}
        _write_overrides(project_path, {"workspace_volumes_s3_external": [entry]})

        output = cli.run_command_expecting_failure(["jupyter-deploy", "config"])
        assert f"The bucket {bucket} is not owned by the account {OTHER_ACCOUNT}" in output


@pytest.mark.cli
@skip_if_testvars_not_set(
    [
        "JD_E2E_VAR_DOMAIN",
        "JD_E2E_VAR_OAUTH_APP_CLIENT_ID",
        "JD_E2E_VAR_OAUTH_ALLOWED_TEAMS",
        "JD_E2E_VAR_SUBDOMAIN",
        "JD_E2E_VAR_OAUTH_APP_CLIENT_SECRET",
    ]
)
def test_external_s3_volume_in_another_region_is_refused(e2e_deployment: EndToEndDeployment) -> None:
    """An external bucket outside the cluster's region fails the plan, naming both regions."""
    other_region = "us-east-1"
    with (
        external_bucket(other_region) as bucket,
        undeployed_project(e2e_deployment.suite_config) as (project_path, cli),
    ):
        e2e_deployment.suite_config.prepare_configuration("base", target_dir=project_path)
        _write_overrides(project_path, {"workspace_volumes_s3_external": [{"name": "away", "bucket_name": bucket}]})

        output = cli.run_command_expecting_failure(["jupyter-deploy", "config"])
        assert f"The bucket {bucket} is in {other_region}, not in the cluster's region {PRESET_REGION}" in output
