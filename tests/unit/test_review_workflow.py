"""The roborev review workflows: the entry file every repository carries and the reusable job it calls.

The shell scripts of the workflow steps run here as the runner would run them, against stand-ins for
`gh`, `git` and `docker` that record how they were called.
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, ClassVar

import yaml
from jupyter_infra_tf_aws_iam_ci.template import TEMPLATE_PATH

REPO_ROOT = Path(__file__).parent.parent.parent
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
ENTRY = WORKFLOWS / "roborev-review.yml"
REUSABLE = WORKFLOWS / "roborev-review-job.yml"

REPO = "octo-org/octo-repo"
TOKEN = "stand-in-for-the-github-token"
HEAD_SHA = "1" * 40
BASE_SHA = "2" * 40
MERGE_BASE = "3" * 40
ROLE_ARN = "arn:aws:iam::123456789012:role/jupyter-infra-review-run-0a1b2c3d"
IMAGE = "123456789012.dkr.ecr.us-east-1.amazonaws.com/jupyter-infra-review-0a1b2c3d/review:latest"
MODEL = "us.anthropic.claude-opus-4-8"

# Stands in for gh, git and docker: records its arguments, then answers from the FAKE_* variables.
_STAND_IN = f"""#!{sys.executable}
import json, os, sys
name, args = os.path.basename(sys.argv[0]), sys.argv[1:]
call = {{"name": name, "args": args}}
if name == "gh" and args[:2] == ["pr", "comment"]:
    call["body"] = open(args[args.index("--body-file") + 1]).read()
with open(os.environ["FAKE_CALLS"], "a") as log:
    log.write(json.dumps(call) + "\\n")
if name == "gh" and "--jq" in args:
    print(os.environ["FAKE_HEAD"] if args[-1] == ".head.sha" else os.environ["FAKE_BASE"])
elif name == "git" and args[0] == "merge-base":
    print(os.environ["FAKE_MERGE_BASE"])
elif name == "docker":
    sys.stdout.write(os.environ.get("FAKE_REVIEW", ""))
    sys.exit(int(os.environ.get("FAKE_DOCKER_EXIT", "0")))
"""


def _load(path: Path) -> dict[Any, Any]:
    workflow: dict[Any, Any] = yaml.safe_load(path.read_text())
    return workflow


def _triggers(workflow: dict[Any, Any]) -> dict[str, Any]:
    # YAML 1.1 reads the bare key `on` as the boolean true.
    triggers: dict[str, Any] = workflow[True]
    return triggers


def _script(job: str, step_name: str) -> str:
    steps = _load(REUSABLE)["jobs"][job]["steps"]
    script: str = next(step["run"] for step in steps if step.get("name") == step_name)
    return script


class StepResult:
    def __init__(self, completed: subprocess.CompletedProcess[str], temp: Path) -> None:
        self.returncode = completed.returncode
        self.stdout = completed.stdout
        self.outputs = dict(line.split("=", 1) for line in (temp / "output").read_text().splitlines())
        self.summary = (temp / "summary").read_text()
        calls = (temp / "calls").read_text().splitlines()
        self.calls: list[dict[str, Any]] = [json.loads(line) for line in calls]

    def calls_to(self, name: str, *leading_args: str) -> list[dict[str, Any]]:
        return [c for c in self.calls if c["name"] == name and c["args"][: len(leading_args)] == list(leading_args)]


class StepTestCase(unittest.TestCase):
    """Runs one step's script the way the runner does, with stand-ins first on PATH."""

    def run_step(self, job: str, step_name: str, **env: str) -> StepResult:
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            bin_dir = temp / "bin"
            bin_dir.mkdir()
            for name in ("gh", "git", "docker"):
                (bin_dir / name).write_text(_STAND_IN)
                (bin_dir / name).chmod(0o755)
            for name in ("output", "summary", "calls"):
                (temp / name).touch()
            script = temp / "step.sh"
            script.write_text(_script(job, step_name))
            completed = subprocess.run(
                ["bash", "--noprofile", "--norc", "-eo", "pipefail", str(script)],
                capture_output=True,
                text=True,
                check=False,
                env={
                    "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                    "RUNNER_TEMP": str(temp),
                    "GITHUB_OUTPUT": str(temp / "output"),
                    "GITHUB_STEP_SUMMARY": str(temp / "summary"),
                    "FAKE_CALLS": str(temp / "calls"),
                    "FAKE_HEAD": HEAD_SHA,
                    "FAKE_BASE": BASE_SHA,
                    "FAKE_MERGE_BASE": MERGE_BASE,
                    **env,
                },
            )
            return StepResult(completed, temp)


class TestWorkflowShape(unittest.TestCase):
    entry: ClassVar[dict[Any, Any]]
    reusable: ClassVar[dict[Any, Any]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.entry = _load(ENTRY)
        cls.reusable = _load(REUSABLE)

    def test_reusable_workflow_can_only_be_called(self) -> None:
        self.assertEqual(list(_triggers(self.reusable)), ["workflow_call"])

    def test_reusable_workflow_declares_no_concurrency_group(self) -> None:
        # GitHub fails a run before its first job when the calling workflow and the called one
        # share a group, so the group belongs to the caller alone.
        self.assertNotIn("concurrency", self.reusable)
        for name, job in self.reusable["jobs"].items():
            self.assertNotIn("concurrency", job, name)

    def test_entry_calls_the_reusable_workflow_with_all_its_inputs(self) -> None:
        call = self.entry["jobs"]["review"]
        self.assertEqual(call["uses"], f"./.github/workflows/{REUSABLE.name}")
        self.assertEqual(set(call["with"]), set(_triggers(self.reusable)["workflow_call"]["inputs"]))

    def test_entry_grants_every_permission_the_reusable_jobs_request(self) -> None:
        # A caller that grants less ends as a startup failure with no job.
        granted = self.entry["permissions"]
        for name, job in self.reusable["jobs"].items():
            for scope, level in job["permissions"].items():
                with self.subTest(job=name, scope=scope):
                    self.assertIn(granted.get(scope), {level, "write"})

    def test_review_job_runs_in_the_environment_the_run_role_trusts(self) -> None:
        # The trust policy of the run role names the environment in the subject it admits.
        review_tf = (TEMPLATE_PATH / "engine" / "review.tf").read_text()
        subjects = re.findall(
            r'module "role_review_run" \{.*?oidc_trust_subject\s*=\s*"([^"]+)"', review_tf, flags=re.DOTALL
        )
        self.assertEqual(subjects, [f"environment:{self.reusable['jobs']['review']['environment']}"])

    def test_actions_are_pinned_to_a_commit(self) -> None:
        # The workflow holds a role session and a write token in every calling repository.
        for name, job in self.reusable["jobs"].items():
            for step in job["steps"]:
                if "uses" in step:
                    with self.subTest(job=name, action=step["uses"]):
                        self.assertRegex(step["uses"], r"@[0-9a-f]{40}$")

    def test_step_scripts_take_their_values_from_the_environment(self) -> None:
        # An expression inside a script is pasted into it before the shell parses it.
        for name, job in self.reusable["jobs"].items():
            for step in job["steps"]:
                with self.subTest(job=name, step=step.get("name")):
                    self.assertNotIn("${{", step.get("run", ""))


class TestResolveConfiguration(StepTestCase):
    def resolve(self, **variables: str) -> StepResult:
        env = {"VAR_ROLE_ARN": "", "VAR_IMAGE": "", "VAR_MODEL": "", "VAR_REGION": "", **variables}
        return self.run_step("config", "Resolve configuration", **env)

    def test_complete_configuration_is_passed_on(self) -> None:
        result = self.resolve(VAR_ROLE_ARN=ROLE_ARN, VAR_IMAGE=IMAGE, VAR_MODEL=MODEL, VAR_REGION="us-east-1")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(
            result.outputs,
            {"configured": "true", "role_arn": ROLE_ARN, "image": IMAGE, "model": MODEL, "region": "us-east-1"},
        )

    def test_region_defaults_to_us_west_2(self) -> None:
        result = self.resolve(VAR_ROLE_ARN=ROLE_ARN, VAR_IMAGE=IMAGE, VAR_MODEL=MODEL)
        self.assertEqual(result.outputs["region"], "us-west-2")

    def test_image_pinned_by_digest_is_accepted(self) -> None:
        image = f"{IMAGE.removesuffix(':latest')}@sha256:{'a' * 64}"
        result = self.resolve(VAR_ROLE_ARN=ROLE_ARN, VAR_IMAGE=image, VAR_MODEL=MODEL)
        self.assertEqual(result.outputs["image"], image)

    def test_missing_values_are_named_and_the_review_is_not_configured(self) -> None:
        result = self.resolve(VAR_ROLE_ARN=ROLE_ARN)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(result.outputs["configured"], "false")
        for text in (result.stdout, result.summary):
            self.assertIn("REVIEW_IMAGE REVIEW_BEDROCK_MODEL", text)
            self.assertNotIn("REVIEW_RUN_ROLE_ARN", text)
        self.assertIn("::warning::", result.stdout)

    def test_malformed_values_fail_the_job(self) -> None:
        valid = {"VAR_ROLE_ARN": ROLE_ARN, "VAR_IMAGE": IMAGE, "VAR_MODEL": MODEL}
        malformed = {
            "image outside private ECR": {"VAR_IMAGE": "docker.io/someone/review:latest"},
            "second line in the image": {"VAR_IMAGE": f"{IMAGE}\nrole_arn=arn:aws:iam::999999999999:role/other"},
            "role that is not an ARN": {"VAR_ROLE_ARN": "review-run-role"},
            "shell text in the model": {"VAR_MODEL": "claude$(id)"},
            "shell text in the region": {"VAR_REGION": "us-east-1; id"},
        }
        for case, override in malformed.items():
            with self.subTest(case):
                result = self.resolve(**{**valid, **override})
                self.assertEqual(result.returncode, 1)
                self.assertIn("::error::", result.stdout)
                self.assertNotIn("configured", result.outputs)


class TestResolvePullRequest(StepTestCase):
    def resolve(self, **env: str) -> StepResult:
        defaults = {"GH_TOKEN": TOKEN, "REPO": REPO, "PR_FROM_EVENT": "", "HEAD_FROM_EVENT": "", "PR_FROM_INPUT": ""}
        return self.run_step("review", "Resolve PR and head SHA", **{**defaults, **env})

    def test_dispatch_reviews_the_current_head_of_the_named_pull_request(self) -> None:
        result = self.resolve(EVENT_NAME="workflow_dispatch", PR_FROM_INPUT="7")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(result.outputs, {"pr": "7", "head": HEAD_SHA, "base": BASE_SHA})
        self.assertTrue(result.calls_to("gh", "api", f"repos/{REPO}/pulls/7"))

    def test_dispatch_refuses_a_number_that_is_not_numeric(self) -> None:
        # The number ends up on the command line of the review container.
        for number in ("", "seven", "7 ", "7;id", "7?x=;id"):
            with self.subTest(number=number):
                result = self.resolve(EVENT_NAME="workflow_dispatch", PR_FROM_INPUT=number)
                self.assertEqual(result.returncode, 1)
                self.assertIn("PR number must be numeric", result.stdout)
                self.assertEqual(result.calls, [])

    def test_pull_request_event_reviews_its_own_revision(self) -> None:
        result = self.resolve(EVENT_NAME="pull_request_target", PR_FROM_EVENT="7", HEAD_FROM_EVENT=HEAD_SHA)
        self.assertEqual(result.outputs, {"pr": "7", "head": HEAD_SHA, "base": BASE_SHA})

    def test_revision_that_is_no_longer_the_head_is_skipped(self) -> None:
        result = self.resolve(EVENT_NAME="pull_request_target", PR_FROM_EVENT="7", HEAD_FROM_EVENT="4" * 40)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(result.outputs, {"skip": "true"})


class TestRunReview(StepTestCase):
    REVIEW = "## roborev: Combined Review (`1111111`)\n\n## Summary\n\nNo issues found.\n"

    def review(self, **env: str) -> StepResult:
        defaults = {
            "GH_TOKEN": TOKEN,
            "REPO": REPO,
            "REVIEW_IMAGE": IMAGE,
            "PR": "7",
            "HEAD_SHA": HEAD_SHA,
            "BASE_SHA": BASE_SHA,
            "MODEL": MODEL,
            "FAKE_REVIEW": self.REVIEW,
        }
        return self.run_step("review", "Run review and post comment", **{**defaults, **env})

    def test_review_printed_by_the_container_is_posted_on_the_pull_request(self) -> None:
        result = self.review()
        self.assertEqual(result.returncode, 0, result.stdout)
        (comment,) = result.calls_to("gh", "pr", "comment")
        self.assertEqual(comment["args"][2:5], ["7", "--repo", REPO])
        self.assertEqual(comment["body"], self.REVIEW)

    def test_container_reviews_the_range_from_the_merge_base_to_the_head(self) -> None:
        (run,) = self.review().calls_to("docker", "run")
        command = run["args"][-1]
        self.assertIn(f"roborev ci review --ref {MERGE_BASE}..{HEAD_SHA}", command)
        for flag in ("--pr 7", f"--gh-repo {REPO}", "--min-severity medium", "--reasoning standard"):
            self.assertIn(flag, command)
        self.assertIn(IMAGE, run["args"])

    def test_container_is_not_given_the_github_token(self) -> None:
        (run,) = self.review().calls_to("docker", "run")
        for arg in run["args"]:
            self.assertNotIn("GH_TOKEN", arg)
            self.assertNotIn("GITHUB_TOKEN", arg)
            self.assertNotIn(TOKEN, arg)

    def test_container_gets_the_aws_credentials_as_a_read_only_mount(self) -> None:
        (run,) = self.review().calls_to("docker", "run")
        mounts = [run["args"][i + 1] for i, arg in enumerate(run["args"]) if arg == "-v"]
        (credentials,) = [mount for mount in mounts if "/aws:" in mount]
        self.assertTrue(credentials.endswith(":/home/node/.aws:ro"), credentials)
        self.assertFalse([arg for arg in run["args"] if arg.startswith("AWS_") and "KEY" in arg])

    def test_failed_review_fails_the_step_and_posts_nothing(self) -> None:
        result = self.review(FAKE_REVIEW="all review jobs failed\n", FAKE_DOCKER_EXIT="3")
        self.assertEqual(result.returncode, 3)
        self.assertIn("roborev failed (exit 3)", result.stdout)
        self.assertIn("all review jobs failed", result.stdout)
        self.assertEqual(result.calls_to("gh", "pr", "comment"), [])

    def test_empty_review_fails_the_step_and_posts_nothing(self) -> None:
        result = self.review(FAKE_REVIEW="")
        self.assertEqual(result.returncode, 1)
        self.assertIn("review produced no output", result.stdout)
        self.assertEqual(result.calls_to("gh", "pr", "comment"), [])


class TestReportStatus(StepTestCase):
    def report(self, outcome: str) -> list[str]:
        result = self.run_step("review", "Report status", GH_TOKEN=TOKEN, REPO=REPO, HEAD_SHA=HEAD_SHA, OUTCOME=outcome)
        self.assertEqual(result.returncode, 0, result.stdout)
        (status,) = result.calls_to("gh", "api")
        self.assertIn(f"repos/{REPO}/statuses/{HEAD_SHA}", status["args"])
        args: list[str] = status["args"]
        return args

    def test_successful_review_sets_the_status_to_success(self) -> None:
        self.assertIn("state=success", self.report("success"))

    def test_any_other_outcome_sets_the_status_to_error(self) -> None:
        for outcome in ("failure", "cancelled", "skipped", ""):
            with self.subTest(outcome=outcome):
                self.assertIn("state=error", self.report(outcome))
