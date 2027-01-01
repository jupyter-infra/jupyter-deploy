"""Which GitHub Actions tokens the CI roles trust.

Terraform renders the trust policy of the `iam_role` module, and the tests check it against the
claims of OIDC tokens: the ones a role must admit and the ones it must refuse.
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any, ClassVar

from jupyter_infra_tf_aws_iam_ci.template import TEMPLATE_PATH

ENGINE = TEMPLATE_PATH / "engine"
ROLE_MODULE = ENGINE / "modules" / "iam_role"
PROVIDER = "token.actions.githubusercontent.com"

ORG = "octo-org"
ORG_ID = "123456"

# The reusable workflow that consumer repositories call, as their jobs present it.
REVIEW_WORKFLOW_FILE = f"{ORG}/octo-ci/.github/workflows/review-job.yml"
REVIEW_WORKFLOW = f"{REVIEW_WORKFLOW_FILE}@refs/heads/main"

_VARIABLE_BLOCK = re.compile(r'^variable "(?P<name>[^"]+)" \{\n(?P<body>.*?)^\}', re.MULTILINE | re.DOTALL)

_TERRAFORM = shutil.which("terraform")

# CI must never skip these silently; laptops without terraform may.
_SKIP_WITHOUT_TERRAFORM = unittest.skipIf(_TERRAFORM is None and not os.environ.get("CI"), "terraform not installed")


def _terraform(cwd: str, command: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["terraform", command, "-no-color", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "TF_IN_AUTOMATION": "1"},
    )


def _token(
    repo: str = "octo-repo",
    *,
    org: str = ORG,
    org_id: str = ORG_ID,
    ids_in_subject: bool = False,
    environment: str = "review",
    audience: str = "sts.amazonaws.com",
    workflow: str | None = None,
) -> dict[str, str]:
    """The claims of a token issued to a job that runs in an environment.

    GitHub puts the owner and repository ids into the subject of repositories created, renamed
    or transferred after 2026-07-15; older repositories keep the name-only subject.
    """
    subject_repo = f"{org}@{org_id}/{repo}@456789" if ids_in_subject else f"{org}/{repo}"
    return {
        "aud": audience,
        "sub": f"repo:{subject_repo}:environment:{environment}",
        "repository": f"{org}/{repo}",
        "repository_owner_id": org_id,
        "environment": environment,
        "ref": "refs/heads/main",
        # A job in a reusable workflow presents that workflow's file, any other job its own.
        "job_workflow_ref": workflow or f"{org}/{repo}/.github/workflows/ci.yml@refs/heads/main",
    }


def _like(pattern: str, value: str) -> bool:
    """The IAM StringLike match: `*` stands for any run of characters, `?` for exactly one."""
    regex = "".join(".*" if char == "*" else "." if char == "?" else re.escape(char) for char in pattern)
    return re.fullmatch(regex, value, flags=re.DOTALL) is not None


def _trusts(policy: dict[str, Any], token: dict[str, str]) -> bool:
    """Whether the policy admits the token: every condition key must match one of its values."""
    (statement,) = policy["Statement"]
    for operator, conditions in statement["Condition"].items():
        for key, expected in conditions.items():
            claim = token.get(key.removeprefix(f"{PROVIDER}:"))
            if claim is None:
                return False
            values = expected if isinstance(expected, list) else [expected]
            if operator == "StringEquals":
                matched = claim in values
            elif operator == "StringLike":
                matched = any(_like(value, claim) for value in values)
            else:
                raise AssertionError(f"unexpected condition operator: {operator}")
            if not matched:
                return False
    return True


@_SKIP_WITHOUT_TERRAFORM
class RoleTrustTestCase(unittest.TestCase):
    """Renders the trust policy from the module's own files, with no provider and no credentials."""

    root: ClassVar[tempfile.TemporaryDirectory[str]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.root = tempfile.TemporaryDirectory()
        root = Path(cls.root.name)
        for name in ("variables.tf", "trust.tf"):
            shutil.copy(ROLE_MODULE / name, root / name)
        (root / "outputs.tf").write_text('output "policy" {\n  value = local.assume_role_policy\n}\n')
        init = _terraform(cls.root.name, "init", "-backend=false", "-input=false")
        assert init.returncode == 0, init.stderr

    @classmethod
    def tearDownClass(cls) -> None:
        cls.root.cleanup()

    def _plan(self, **variables: str) -> subprocess.CompletedProcess[str]:
        values = {
            "role_name": "ci-role",
            "oidc_provider_arn": f"arn:aws:iam::111122223333:oidc-provider/{PROVIDER}",
            "oidc_provider_url": PROVIDER,
            "github_org": ORG,
            "oidc_trust_subject": "environment:review",
            "tags": "{}",
            **variables,
        }
        return _terraform(
            self.root.name,
            "plan",
            "-refresh=false",
            "-input=false",
            "-out=tfplan",
            *[f"-var={name}={value}" for name, value in values.items()],
        )

    def _policy(self, **variables: str) -> dict[str, Any]:
        plan = self._plan(**variables)
        self.assertEqual(plan.returncode, 0, plan.stderr)
        show = _terraform(self.root.name, "show", "-json", "tfplan")
        self.assertEqual(show.returncode, 0, show.stderr)
        policy: dict[str, Any] = json.loads(json.loads(show.stdout)["planned_values"]["outputs"]["policy"]["value"])
        return policy


class TestTrustByName(RoleTrustTestCase):
    """Without the organization id, as every deployment was configured before the variable existed."""

    policy: ClassVar[dict[str, Any]]

    def setUp(self) -> None:
        self.policy = self._policy(github_repos='["octo-repo", "octo-tools"]')

    def test_policy_is_the_one_deployed_before_the_variable_existed(self) -> None:
        # An existing deployment that does not set the id must plan without a change to its roles.
        (statement,) = self.policy["Statement"]
        self.assertEqual(
            statement["Condition"],
            {
                "StringEquals": {f"{PROVIDER}:aud": "sts.amazonaws.com"},
                "StringLike": {
                    f"{PROVIDER}:sub": [
                        "repo:octo-org/octo-repo:environment:review",
                        "repo:octo-org/octo-tools:environment:review",
                    ]
                },
            },
        )

    def test_listed_repositories_are_trusted(self) -> None:
        self.assertTrue(_trusts(self.policy, _token("octo-repo")))
        self.assertTrue(_trusts(self.policy, _token("octo-tools")))

    def test_other_repository_is_refused(self) -> None:
        self.assertFalse(_trusts(self.policy, _token("octo-other")))

    def test_repository_whose_name_extends_a_listed_one_is_refused(self) -> None:
        self.assertFalse(_trusts(self.policy, _token("octo-repo-fork")))
        self.assertFalse(_trusts(self.policy, _token("my-octo-repo")))

    def test_other_environment_is_refused(self) -> None:
        self.assertFalse(_trusts(self.policy, _token(environment="release")))

    def test_other_organization_is_refused(self) -> None:
        self.assertFalse(_trusts(self.policy, _token(org="octo-rival", org_id="777")))

    def test_other_audience_is_refused(self) -> None:
        self.assertFalse(_trusts(self.policy, _token(audience="api://AzureADTokenExchange")))

    def test_subject_with_ids_is_refused(self) -> None:
        # Trusting it takes github_org_id: no wildcard stands in for the owner id.
        self.assertFalse(_trusts(self.policy, _token(ids_in_subject=True)))

    def test_single_repository_input_is_trusted(self) -> None:
        policy = self._policy(github_repo="octo-repo")
        self.assertTrue(_trusts(policy, _token("octo-repo")))
        self.assertFalse(_trusts(policy, _token("octo-tools")))


class TestTrustWithOrganizationId(RoleTrustTestCase):
    policy: ClassVar[dict[str, Any]]

    def setUp(self) -> None:
        self.policy = self._policy(github_repos='["octo-repo"]', github_org_id=ORG_ID)

    def test_older_repository_is_trusted(self) -> None:
        self.assertTrue(_trusts(self.policy, _token()))

    def test_repository_with_ids_in_its_subject_is_trusted(self) -> None:
        self.assertTrue(_trusts(self.policy, _token(ids_in_subject=True)))

    def test_organization_name_held_by_another_owner_is_refused(self) -> None:
        self.assertFalse(_trusts(self.policy, _token(org_id="777")))
        self.assertFalse(_trusts(self.policy, _token(org_id="777", ids_in_subject=True)))

    def test_other_repository_is_refused(self) -> None:
        self.assertFalse(_trusts(self.policy, _token("octo-other")))
        self.assertFalse(_trusts(self.policy, _token("octo-other", ids_in_subject=True)))

    def test_repository_whose_name_extends_a_listed_one_is_refused(self) -> None:
        self.assertFalse(_trusts(self.policy, _token("octo-repo-fork", ids_in_subject=True)))
        self.assertFalse(_trusts(self.policy, _token("my-octo-repo", ids_in_subject=True)))

    def test_other_environment_is_refused(self) -> None:
        self.assertFalse(_trusts(self.policy, _token(environment="release", ids_in_subject=True)))


class TestTrustWithWorkflowPin(RoleTrustTestCase):
    policy: ClassVar[dict[str, Any]]

    def setUp(self) -> None:
        self.policy = self._policy(
            github_repos='["octo-repo"]',
            github_org_id=ORG_ID,
            oidc_job_workflow_refs=json.dumps([REVIEW_WORKFLOW]),
        )

    def test_listed_repository_running_the_pinned_workflow_is_trusted(self) -> None:
        self.assertTrue(_trusts(self.policy, _token(workflow=REVIEW_WORKFLOW)))
        self.assertTrue(_trusts(self.policy, _token(workflow=REVIEW_WORKFLOW, ids_in_subject=True)))

    def test_listed_repository_running_its_own_workflow_is_refused(self) -> None:
        # What any branch of a listed repository can do: declare the environment in a workflow of its own.
        self.assertFalse(_trusts(self.policy, _token()))

    def test_pinned_workflow_at_another_ref_is_refused(self) -> None:
        branch = f"{REVIEW_WORKFLOW_FILE}@refs/heads/feature"
        self.assertFalse(_trusts(self.policy, _token(workflow=branch)))

    def test_each_listed_ref_is_trusted_and_no_other(self) -> None:
        staging = f"{REVIEW_WORKFLOW_FILE}@refs/heads/dev"
        policy = self._policy(
            github_repos='["octo-repo"]',
            github_org_id=ORG_ID,
            oidc_job_workflow_refs=json.dumps([REVIEW_WORKFLOW, staging]),
        )
        self.assertTrue(_trusts(policy, _token(workflow=REVIEW_WORKFLOW)))
        self.assertTrue(_trusts(policy, _token(workflow=staging)))
        self.assertFalse(_trusts(policy, _token(workflow=f"{REVIEW_WORKFLOW_FILE}@refs/heads/feature")))

    def test_other_repository_running_the_pinned_workflow_is_refused(self) -> None:
        self.assertFalse(_trusts(self.policy, _token("octo-other", workflow=REVIEW_WORKFLOW)))

    def test_other_organization_running_the_pinned_workflow_is_refused(self) -> None:
        # Any repository on GitHub can call a public reusable workflow.
        outsider = _token(org="octo-rival", org_id="777", workflow=REVIEW_WORKFLOW)
        self.assertFalse(_trusts(self.policy, outsider))


class TestRepositoryNames(RoleTrustTestCase):
    def test_wildcard_in_a_repository_name_does_not_plan(self) -> None:
        pinned = {"github_org_id": ORG_ID, "oidc_job_workflow_refs": json.dumps([REVIEW_WORKFLOW])}
        for variables in (
            {"github_repos": '["*"]'},
            {"github_repos": '["octo-repo", "octo-*"]'},
            {"github_repos": '["octo-rep?"]'},
            {"github_repo": "*"},
            # The organization id and a pinned workflow do not make a wildcard acceptable.
            {"github_repos": '["*"]', **pinned},
        ):
            with self.subTest(variables):
                plan = self._plan(**variables)
                self.assertNotEqual(plan.returncode, 0)
                self.assertIn("must not contain * or ?", re.sub(r"\s+", " ", plan.stderr.replace("│", "")))


class TestWorkflowRefs(RoleTrustTestCase):
    def test_wildcard_in_a_workflow_ref_does_not_plan(self) -> None:
        # AWS reads `*` as a wildcard, so `@refs/heads/*` would admit the file from every branch.
        for refs in (
            [f"{REVIEW_WORKFLOW_FILE}@refs/heads/*"],
            [f"{ORG}/octo-ci/.github/workflows/*@refs/heads/main"],
            [REVIEW_WORKFLOW, f"{REVIEW_WORKFLOW_FILE}@refs/heads/de?"],
        ):
            with self.subTest(refs):
                plan = self._plan(github_repos='["octo-repo"]', oidc_job_workflow_refs=json.dumps(refs))
                self.assertNotEqual(plan.returncode, 0)
                self.assertIn("workflow ref must not contain * or ?", re.sub(r"\s+", " ", plan.stderr.replace("│", "")))


class TestRunRoleArguments(unittest.TestCase):
    def test_run_role_gets_the_trusted_workflow_list(self) -> None:
        # Without this argument the role trusts the environment alone, and no review run fails.
        review_tf = (ENGINE / "review.tf").read_text()
        run_role = re.search(r'^module "role_review_run" \{.*?^\}', review_tf, flags=re.MULTILINE | re.DOTALL)
        assert run_role is not None, "module role_review_run not found"
        self.assertRegex(run_role.group(0), r"oidc_job_workflow_refs\s*=\s*var\.review_trust_workflow_refs\n")


@_SKIP_WITHOUT_TERRAFORM
class TestOrganizationIdValidation(unittest.TestCase):
    """The github_org_id validation rule, evaluated by terraform on the variable block alone."""

    root: ClassVar[tempfile.TemporaryDirectory[str]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.root = tempfile.TemporaryDirectory()
        variables_tf = (ENGINE / "variables.tf").read_text()
        block = next(m for m in _VARIABLE_BLOCK.finditer(variables_tf) if m["name"] == "github_org_id")
        (Path(cls.root.name) / "variables.tf").write_text(block.group(0) + "\n")
        init = _terraform(cls.root.name, "init", "-backend=false", "-input=false")
        assert init.returncode == 0, init.stderr

    @classmethod
    def tearDownClass(cls) -> None:
        cls.root.cleanup()

    def _plan(self, org_id: str) -> subprocess.CompletedProcess[str]:
        return _terraform(self.root.name, "plan", "-refresh=false", "-input=false", f"-var=github_org_id={org_id}")

    def test_numeric_id_and_empty_value_are_accepted(self) -> None:
        self.assertEqual(self._plan(ORG_ID).returncode, 0)
        self.assertEqual(self._plan("").returncode, 0)

    def test_organization_name_is_refused(self) -> None:
        result = self._plan(ORG)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("numeric id of the organization", re.sub(r"\s+", " ", result.stderr.replace("│", "")))
