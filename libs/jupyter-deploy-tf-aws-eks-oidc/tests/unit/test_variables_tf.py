import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar

from jupyter_deploy_tf_aws_eks_oidc.template import TEMPLATE_PATH

VARIABLES_TF = TEMPLATE_PATH / "engine" / "variables.tf"
CHART_FLOOR_MODULE = TEMPLATE_PATH / "engine" / "modules" / "chart_floor"

_VARIABLE_BLOCK = re.compile(r'^variable "(?P<name>[^"]+)" \{\n(?P<body>.*?)^\}', re.MULTILINE | re.DOTALL)
_HEREDOC_FIRST_LINE = re.compile(r"description\s*=\s*<<-EOT\n\s*(?P<line>[^\n]*)\n")
_TYPE = re.compile(r"^\s*type\s*=\s*(?P<type>\S+)", re.MULTILINE)
_KEY_LINE = re.compile(r"^\s{6}(?P<key>[a-z_]+)\s+- ", re.MULTILINE)


def _list_of_map_variables() -> dict[str, str]:
    content = VARIABLES_TF.read_text()
    return {
        m["name"]: m["body"]
        for m in _VARIABLE_BLOCK.finditer(content)
        if (t := _TYPE.search(m["body"])) and t["type"].startswith("list(map(")
    }


class TestListOfMapVariableDescriptions(unittest.TestCase):
    """A list(map(...)) variable names its keys on the first description line, where they read at a glance."""

    def test_list_of_map_variables_found(self) -> None:
        self.assertIn("workspace_namespaces", _list_of_map_variables())

    def test_first_line_lists_keys(self) -> None:
        for name, body in _list_of_map_variables().items():
            with self.subTest(variable=name):
                first = _HEREDOC_FIRST_LINE.search(body)
                self.assertIsNotNone(first, f"{name} must use a <<-EOT description")
                assert first is not None
                self.assertIn("Keys: ", first["line"], f"{name}: first description line must list its keys")

    def test_keys_line_matches_documented_keys(self) -> None:
        for name, body in _list_of_map_variables().items():
            with self.subTest(variable=name):
                first = _HEREDOC_FIRST_LINE.search(body)
                assert first is not None
                listed = [k.strip() for k in first["line"].split("Keys: ", 1)[1].rstrip(".").split(",")]
                documented = [m["key"] for m in _KEY_LINE.finditer(body)]
                self.assertEqual(sorted(listed), sorted(documented))


# `jd config --help` shows only the first description line, cut at this many characters
# (str_utils.get_trimmed_header).
_CLI_HELP_MAX_LENGTH = 120


class TestVariableDescriptionHeaders(unittest.TestCase):
    """The first description line is the variable's `jd config --help` text, so it must read on its own."""

    def setUp(self) -> None:
        self.variables = {m["name"]: m["body"] for m in _VARIABLE_BLOCK.finditer(VARIABLES_TF.read_text())}

    def test_variables_found(self) -> None:
        self.assertIn("workspace_bedrock_enabled", self.variables)

    def test_first_line_is_a_complete_sentence(self) -> None:
        for name, body in self.variables.items():
            with self.subTest(variable=name):
                first = _HEREDOC_FIRST_LINE.search(body)
                self.assertIsNotNone(first, f"{name} must use a <<-EOT description")
                assert first is not None
                line = first["line"].strip()
                self.assertTrue(line.endswith("."), f"{name}: first description line must end a sentence: {line!r}")
                self.assertLessEqual(
                    len(line), _CLI_HELP_MAX_LENGTH, f"{name}: first description line exceeds the CLI help length"
                )


_TERRAFORM = shutil.which("terraform")

# CI must never skip these silently; laptops without terraform may.
_SKIP_WITHOUT_TERRAFORM = unittest.skipIf(_TERRAFORM is None and not os.environ.get("CI"), "terraform not installed")


def _variable_block(name: str) -> str:
    match = next(m for m in _VARIABLE_BLOCK.finditer(VARIABLES_TF.read_text()) if m["name"] == name)
    return match.group(0) + "\n"


def _terraform(cwd: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["terraform", *args, "-no-color"],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "TF_IN_AUTOMATION": "1"},
    )


def _diagnostic_text(result: subprocess.CompletedProcess[str]) -> str:
    """Terraform wraps and boxes its diagnostics; one line of plain text matches a message whole."""
    return re.sub(r"\s+", " ", result.stderr.replace("│", ""))


@_SKIP_WITHOUT_TERRAFORM
class TestWorkspaceTemplatesValidation(unittest.TestCase):
    """The workspace_templates validation rules, evaluated by terraform.

    The block's conditions reference only the variable itself, so a root module made of that
    one block plans with no provider and no credentials.
    """

    root: ClassVar[tempfile.TemporaryDirectory[str]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.root = tempfile.TemporaryDirectory()
        (Path(cls.root.name) / "variables.tf").write_text(_variable_block("workspace_templates"))
        init = _terraform(cls.root.name, "init", "-backend=false", "-input=false")
        assert init.returncode == 0, init.stderr

    @classmethod
    def tearDownClass(cls) -> None:
        cls.root.cleanup()

    def _plan(self, templates: str) -> subprocess.CompletedProcess[str]:
        return _terraform(
            self.root.name, "plan", "-refresh=false", "-input=false", f"-var=workspace_templates={templates}"
        )

    def test_vscode_config_without_idle_minutes_is_accepted(self) -> None:
        result = self._plan(
            '[{name = "jupyterlab"}, {name = "vscode-p", app = "vscode", gpus = "1", cpu = "8", memory = "32Gi"}]'
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_jupyterlab_config_accepts_idle_minutes(self) -> None:
        result = self._plan('[{name = "jupyterlab"}, {name = "jupyterlab-p", idle_minutes = "30"}]')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_vscode_config_refuses_idle_minutes(self) -> None:
        result = self._plan('[{name = "jupyterlab"}, {name = "vscode-p", app = "vscode", idle_minutes = "30"}]')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            'workspace_templates configs with app = "vscode" cannot set idle_minutes: '
            "VS Code workspaces have no idle shutdown yet.",
            _diagnostic_text(result),
        )

    def test_unknown_app_is_refused(self) -> None:
        result = self._plan('[{name = "jupyterlab"}, {name = "rstudio", app = "rstudio"}]')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            'Each workspace_templates app, when set, must be "jupyterlab" or "vscode".', _diagnostic_text(result)
        )

    def test_empty_list_is_refused(self) -> None:
        result = self._plan("[]")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("workspace_templates must list at least one card", _diagnostic_text(result))

    def test_default_card_must_be_named_jupyterlab(self) -> None:
        result = self._plan('[{name = "lab"}, {name = "jupyterlab-shared", access = "shared"}]')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('must be named "jupyterlab"', _diagnostic_text(result))

    def test_former_built_in_names_are_ordinary_cards(self) -> None:
        result = self._plan(
            '[{name = "jupyterlab"}, {name = "jupyterlab-shared", access = "shared"}, '
            '{name = "vscode", app = "vscode"}]'
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_unknown_key_is_refused(self) -> None:
        result = self._plan('[{name = "jupyterlab", volume = "efs-team"}]')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Each workspace_templates entry may only set the keys", _diagnostic_text(result))

    def test_volume_references_are_accepted(self) -> None:
        result = self._plan('[{name = "jupyterlab", volumes = "efs-team, efs-home:.claude,efs-data:data_1"}]')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_malformed_volume_references_are_refused(self) -> None:
        for volumes in ("team", "s3-team", "efs-Team", "efs-team:", "efs-team:../etc", "efs-team:a/b", "efs-team:.."):
            with self.subTest(volumes=volumes):
                result = self._plan(f'[{{name = "jupyterlab", volumes = "{volumes}"}}]')
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(
                    "Each workspace_templates volumes reference must read efs-<volume name>", _diagnostic_text(result)
                )

    def test_both_access_values_are_accepted(self) -> None:
        for access in ("private", "shared"):
            with self.subTest(access=access):
                result = self._plan(f'[{{name = "jupyterlab"}}, {{name = "lab-team", access = "{access}"}}]')
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_unknown_access_is_refused(self) -> None:
        result = self._plan('[{name = "jupyterlab"}, {name = "lab-team", access = "public"}]')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            'Each workspace_templates access, when set, must be "private" or "shared".', _diagnostic_text(result)
        )

    def test_private_vscode_config_is_accepted(self) -> None:
        result = self._plan('[{name = "jupyterlab"}, {name = "vscode-team", app = "vscode", access = "private"}]')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_shared_vscode_config_is_refused(self) -> None:
        result = self._plan('[{name = "jupyterlab"}, {name = "vscode-team", app = "vscode", access = "shared"}]')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            'workspace_templates configs with app = "vscode" cannot set access = "shared": '
            "VS Code workspaces are private only.",
            _diagnostic_text(result),
        )


@_SKIP_WITHOUT_TERRAFORM
class TestWorkspaceVolumesEfsValidation(unittest.TestCase):
    """The workspace_volumes_efs validation rules, evaluated by terraform."""

    root: ClassVar[tempfile.TemporaryDirectory[str]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.root = tempfile.TemporaryDirectory()
        (Path(cls.root.name) / "variables.tf").write_text(_variable_block("workspace_volumes_efs"))
        init = _terraform(cls.root.name, "init", "-backend=false", "-input=false")
        assert init.returncode == 0, init.stderr

    @classmethod
    def tearDownClass(cls) -> None:
        cls.root.cleanup()

    def _plan(self, volumes: str) -> subprocess.CompletedProcess[str]:
        return _terraform(
            self.root.name, "plan", "-refresh=false", "-input=false", f"-var=workspace_volumes_efs={volumes}"
        )

    def test_one_volume_per_sharing_mode_is_accepted(self) -> None:
        for volumes in ("[]", '[{name = "team"}, {name = "home", sharing = "user", default_mount_point = ".claude"}]'):
            with self.subTest(volumes=volumes):
                result = self._plan(volumes)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_two_volumes_of_one_sharing_mode_are_refused(self) -> None:
        for volumes in (
            '[{name = "a"}, {name = "b", sharing = "namespace"}]',
            '[{name = "a", sharing = "user"}, {name = "b", sharing = "user"}]',
        ):
            with self.subTest(volumes=volumes):
                result = self._plan(volumes)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(
                    "workspace_volumes_efs holds at most one volume per sharing mode", _diagnostic_text(result)
                )

    def test_unknown_sharing_mode_is_refused(self) -> None:
        result = self._plan('[{name = "org", sharing = "multiple"}]')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            'Each workspace_volumes_efs sharing, when set, must be "namespace" or "user".', _diagnostic_text(result)
        )

    def test_invalid_names_are_refused(self) -> None:
        for name in ("", "Team", "-team", "team_a", "a" * 33):
            with self.subTest(name=name):
                result = self._plan(f'[{{name = "{name}"}}]')
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Each workspace_volumes_efs entry must set name", _diagnostic_text(result))

    def test_invalid_mount_points_are_refused(self) -> None:
        for mount_point in ("a/b", "..", "", "~x"):
            with self.subTest(mount_point=mount_point):
                result = self._plan(f'[{{name = "team", default_mount_point = "{mount_point}"}}]')
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(
                    "Each workspace_volumes_efs default_mount_point must be a directory name", _diagnostic_text(result)
                )

    def test_duplicate_names_are_refused(self) -> None:
        result = self._plan('[{name = "team"}, {name = "team", sharing = "user"}]')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("workspace_volumes_efs names must be unique.", _diagnostic_text(result))


@_SKIP_WITHOUT_TERRAFORM
class TestWorkspaceNamespacesGidValidation(unittest.TestCase):
    """A namespace gid override must lie in a range the operator leaves to the deployer."""

    root: ClassVar[tempfile.TemporaryDirectory[str]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.root = tempfile.TemporaryDirectory()
        (Path(cls.root.name) / "variables.tf").write_text(_variable_block("workspace_namespaces"))
        init = _terraform(cls.root.name, "init", "-backend=false", "-input=false")
        assert init.returncode == 0, init.stderr

    @classmethod
    def tearDownClass(cls) -> None:
        cls.root.cleanup()

    def _plan(self, gid: str) -> subprocess.CompletedProcess[str]:
        namespaces = f'[{{name = "team-a", teams = "org:a", gid = "{gid}"}}]'
        return _terraform(
            self.root.name, "plan", "-refresh=false", "-input=false", f"-var=workspace_namespaces={namespaces}"
        )

    def test_deployer_range_gids_are_accepted(self) -> None:
        for gid in ("1000", "1048575", "1343225856", "2147483647"):
            with self.subTest(gid=gid):
                result = self._plan(gid)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_reserved_and_operator_range_gids_are_refused(self) -> None:
        # Below 1000 and nobody are reserved; between the deployer ranges lie user uids.
        for gid in ("999", "65534", "1048576", "1343225855", "2147483648", "abc"):
            with self.subTest(gid=gid):
                result = self._plan(gid)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("workspace_namespaces gid must be an integer in", _diagnostic_text(result))


@_SKIP_WITHOUT_TERRAFORM
class TestRemoteAccessChartFloors(unittest.TestCase):
    """The chart-version floors remote access needs, compared by terraform on the release core.

    The root module instantiates the chart_floor module with a version and a floor and outputs
    the result, so a plan needs no provider.
    """

    root: ClassVar[tempfile.TemporaryDirectory[str]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.root = tempfile.TemporaryDirectory()
        (Path(cls.root.name) / "main.tf").write_text(
            'variable "chart_version" {\n  type = string\n}\n'
            'variable "floor" {\n  type = list(number)\n}\n'
            f'module "floor" {{\n  source        = "{CHART_FLOOR_MODULE}"\n'
            "  chart_version = var.chart_version\n  floor         = var.floor\n}\n"
            'output "at_floor" {\n  value = module.floor.at_floor\n}\n'
        )
        init = _terraform(cls.root.name, "init", "-backend=false", "-input=false")
        assert init.returncode == 0, init.stderr

    @classmethod
    def tearDownClass(cls) -> None:
        cls.root.cleanup()

    def _at_floor(self, chart_version: str, floor: list[int]) -> bool:
        plan = _terraform(
            self.root.name,
            "plan",
            "-refresh=false",
            "-input=false",
            "-out=plan.out",
            f"-var=chart_version={chart_version}",
            f"-var=floor={json.dumps(floor)}",
        )
        self.assertEqual(plan.returncode, 0, plan.stderr)
        shown = _terraform(self.root.name, "show", "-json", "plan.out")
        self.assertEqual(shown.returncode, 0, shown.stderr)
        at_floor: bool = json.loads(shown.stdout)["planned_values"]["outputs"]["at_floor"]["value"]
        return at_floor

    def test_router_floor_is_the_first_chart_with_the_websocket_strategy(self) -> None:
        for pin, expected in (("0.2.0", False), ("0.2.1", True), ("0.3.2", True)):
            with self.subTest(pin=pin):
                self.assertIs(self._at_floor(pin, [0, 2, 1]), expected)

    def test_operator_floor_is_the_first_chart_with_the_websocket_connection_type(self) -> None:
        for pin, expected in (("0.2.9", False), ("0.3.0", True), ("0.4.1", True)):
            with self.subTest(pin=pin):
                self.assertIs(self._at_floor(pin, [0, 3, 0]), expected)

    def test_release_core_compares_numerically_and_keeps_a_prerelease_suffix_out(self) -> None:
        # Compared as strings, "0.10.0" sorts below "0.2.1".
        self.assertIs(self._at_floor("0.10.0", [0, 2, 1]), True)
        self.assertIs(self._at_floor("1.0.0-rc1", [0, 3, 0]), True)

    def test_a_pin_that_is_not_a_version_counts_as_below_the_floor(self) -> None:
        self.assertIs(self._at_floor("latest", [0, 2, 1]), False)

    def test_the_preset_pins_both_charts_at_or_above_their_floors(self) -> None:
        remote_access_tf = (TEMPLATE_PATH / "engine" / "workspace_remote_access.tf").read_text()
        preset = (TEMPLATE_PATH / "engine" / "presets" / "defaults-all.tfvars").read_text()
        for chart, variable in (
            ("router", "workspace_router_chart_version"),
            ("operator", "workspace_operator_chart_version"),
        ):
            with self.subTest(chart=chart):
                floor = re.search(
                    rf'module "{chart}_chart_floor" \{{.*?floor\s*=\s*\[([0-9, ]+)\]', remote_access_tf, re.S
                )
                pinned = re.search(rf'^{variable}\s*=\s*"([^"]+)"', preset, re.M)
                assert floor is not None and pinned is not None
                self.assertIs(self._at_floor(pinned.group(1), [int(n) for n in floor.group(1).split(",")]), True)
