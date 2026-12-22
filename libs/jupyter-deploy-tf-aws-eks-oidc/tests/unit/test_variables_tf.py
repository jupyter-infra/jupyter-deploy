import itertools
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any, ClassVar

from jupyter_deploy.engine.terraform.tf_varfiles import parse_dot_tfvars_to_dict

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

    def test_vscode_and_kirocrew_configs_without_idle_minutes_are_accepted(self) -> None:
        for app in ("vscode", "kirocrew"):
            with self.subTest(app=app):
                result = self._plan(
                    f'[{{name = "jupyterlab"}}, {{name = "p", app = "{app}", gpus = "1", cpu = "8", memory = "32Gi"}}]'
                )
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_jupyterlab_config_accepts_idle_minutes(self) -> None:
        result = self._plan('[{name = "jupyterlab"}, {name = "jupyterlab-p", idle_minutes = "30"}]')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_vscode_and_kirocrew_configs_refuse_idle_minutes(self) -> None:
        for app in ("vscode", "kirocrew"):
            with self.subTest(app=app):
                result = self._plan(f'[{{name = "jupyterlab"}}, {{name = "p", app = "{app}", idle_minutes = "30"}}]')
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(
                    'workspace_templates configs with app = "vscode" or "kirocrew" cannot set idle_minutes: '
                    "VS Code and Kiro Crew workspaces have no idle shutdown yet.",
                    _diagnostic_text(result),
                )

    def test_unknown_app_is_refused(self) -> None:
        result = self._plan('[{name = "jupyterlab"}, {name = "rstudio", app = "rstudio"}]')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            'Each workspace_templates app, when set, must be "jupyterlab", "vscode" or "kirocrew".',
            _diagnostic_text(result),
        )

    def test_alias_key_is_accepted(self) -> None:
        # The alias rules themselves run at plan (test_workspace_builtin_validations.py).
        result = self._plan('[{name = "jupyterlab", alias = "jupyterlab"}]')
        self.assertEqual(result.returncode, 0, result.stderr)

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

    def test_volume_references_of_every_type_are_accepted(self) -> None:
        result = self._plan(
            '[{name = "jupyterlab", volumes = "efs-team,s3files-results,fsx-scratch:data,s3own-models,s3ext-data:ds"}]'
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_malformed_volume_references_are_refused(self) -> None:
        for volumes in (
            "team",
            "s3-team",
            "s3int-team",
            "efs-Team",
            "efs-team:",
            "efs-team:../etc",
            "efs-team:a/b",
            "efs-team:..",
        ):
            with self.subTest(volumes=volumes):
                result = self._plan(f'[{{name = "jupyterlab", volumes = "{volumes}"}}]')
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(
                    "Each workspace_templates volumes reference must read <type>-<volume name>",
                    _diagnostic_text(result),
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

    def test_private_vscode_and_kirocrew_configs_are_accepted(self) -> None:
        for app in ("vscode", "kirocrew"):
            with self.subTest(app=app):
                result = self._plan(f'[{{name = "jupyterlab"}}, {{name = "team", app = "{app}", access = "private"}}]')
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_shared_vscode_and_kirocrew_configs_are_refused(self) -> None:
        for app in ("vscode", "kirocrew"):
            with self.subTest(app=app):
                result = self._plan(f'[{{name = "jupyterlab"}}, {{name = "team", app = "{app}", access = "shared"}}]')
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(
                    'workspace_templates configs with app = "vscode" or "kirocrew" cannot set access = "shared": '
                    "VS Code and Kiro Crew workspaces are private only.",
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


class _FileSystemVolumesValidation(unittest.TestCase):
    """The rules every POSIX file system list shares, evaluated by terraform."""

    # Collected through its subclasses only.
    __test__ = False

    variable: ClassVar[str]
    root: ClassVar[tempfile.TemporaryDirectory[str]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.root = tempfile.TemporaryDirectory()
        (Path(cls.root.name) / "variables.tf").write_text(_variable_block(cls.variable))
        init = _terraform(cls.root.name, "init", "-backend=false", "-input=false")
        assert init.returncode == 0, init.stderr

    @classmethod
    def tearDownClass(cls) -> None:
        cls.root.cleanup()

    def _plan(self, volumes: str) -> subprocess.CompletedProcess[str]:
        return _terraform(self.root.name, "plan", "-refresh=false", "-input=false", f"-var={self.variable}={volumes}")

    def test_one_volume_per_sharing_mode_is_accepted(self) -> None:
        result = self._plan('[{name = "team"}, {name = "home", sharing = "user"}]')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_two_volumes_of_one_sharing_mode_are_refused(self) -> None:
        result = self._plan('[{name = "a"}, {name = "b"}]')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"{self.variable} holds at most one volume per sharing mode", _diagnostic_text(result))

    def test_bucket_keys_are_refused(self) -> None:
        result = self._plan('[{name = "team", bucket_name = "acme"}]')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"Each {self.variable} entry may only set the keys", _diagnostic_text(result))


@_SKIP_WITHOUT_TERRAFORM
class TestWorkspaceVolumesS3filesValidation(_FileSystemVolumesValidation):
    """The workspace_volumes_s3files validation rules."""

    __test__ = True
    variable = "workspace_volumes_s3files"


@_SKIP_WITHOUT_TERRAFORM
class TestWorkspaceVolumesFsxValidation(_FileSystemVolumesValidation):
    """The workspace_volumes_fsx validation rules."""

    __test__ = True
    variable = "workspace_volumes_fsx"


class _S3MountsValidation(unittest.TestCase):
    """The rules both S3 mount lists share, evaluated by terraform."""

    # Collected through its subclasses only.
    __test__ = False

    variable: ClassVar[str]
    # Keys placing an entry in one given bucket.
    bucket: ClassVar[str]
    root: ClassVar[tempfile.TemporaryDirectory[str]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.root = tempfile.TemporaryDirectory()
        (Path(cls.root.name) / "variables.tf").write_text(_variable_block(cls.variable))
        init = _terraform(cls.root.name, "init", "-backend=false", "-input=false")
        assert init.returncode == 0, init.stderr

    @classmethod
    def tearDownClass(cls) -> None:
        cls.root.cleanup()

    def _plan(self, volumes: str) -> subprocess.CompletedProcess[str]:
        return _terraform(self.root.name, "plan", "-refresh=false", "-input=false", f"-var={self.variable}={volumes}")

    def _refused(self, volumes: str, message: str) -> None:
        result = self._plan(volumes)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(message, _diagnostic_text(result))

    def test_entries_of_one_bucket_under_different_prefixes_are_accepted(self) -> None:
        """Overlapping prefixes too: only the pair (bucket, keys_prefix) must be unique."""
        result = self._plan(
            f'[{{name = "a", {self.bucket}, keys_prefix = "a/"}}, {{name = "ab", {self.bucket}, keys_prefix = "a/b/"}}]'
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_entries_of_one_bucket_under_one_prefix_are_refused(self) -> None:
        self._refused(
            f'[{{name = "a", {self.bucket}, keys_prefix = "x/"}}, {{name = "b", {self.bucket}, keys_prefix = "x/"}}]',
            "must mount different keys_prefix",
        )

    def test_malformed_keys_prefixes_are_refused(self) -> None:
        for prefix in ("data", "/data/", "data*/", "da?ta/"):
            with self.subTest(prefix=prefix):
                self._refused(
                    f'[{{name = "a", {self.bucket}, keys_prefix = "{prefix}"}}]',
                    f"Each {self.variable} keys_prefix must be a key prefix ending with /",
                )

    def test_sharing_is_refused(self) -> None:
        self._refused(f'[{{name = "a", {self.bucket}, sharing = "user"}}]', f"Each {self.variable} entry may only set")

    def test_at_most_four_entries_are_accepted(self) -> None:
        entries = ", ".join(f'{{name = "v{i}", {self.bucket}, keys_prefix = "p{i}/"}}' for i in range(5))
        self._refused(f"[{entries}]", f"{self.variable} holds at most 4 entries")


@_SKIP_WITHOUT_TERRAFORM
class TestWorkspaceVolumesS3OwnedValidation(_S3MountsValidation):
    """The workspace_volumes_s3_owned validation rules."""

    __test__ = True
    variable = "workspace_volumes_s3_owned"
    bucket = 'bucket_prefix = "acme-ml-"'

    def test_entries_without_a_bucket_share_the_default_one(self) -> None:
        self._refused('[{name = "a"}, {name = "b"}]', "must mount different keys_prefix")

    def test_bucket_name_and_prefix_together_are_refused(self) -> None:
        self._refused(
            '[{name = "a", bucket_name = "acme-ml", bucket_prefix = "acme-"}]', "may set bucket_name or bucket_prefix"
        )

    def test_invalid_bucket_names_and_prefixes_are_refused(self) -> None:
        for keys, message in (
            ('bucket_name = "Acme"', "bucket_name must be a valid S3 bucket name"),
            ('bucket_name = "acme.ml"', "bucket_name must be a valid S3 bucket name"),
            (f'bucket_prefix = "{"a" * 38}"', "bucket_prefix must start a valid S3 bucket name"),
        ):
            with self.subTest(keys=keys):
                self._refused(f'[{{name = "a", {keys}}}]', message)


@_SKIP_WITHOUT_TERRAFORM
class TestWorkspaceVolumesS3ExternalValidation(_S3MountsValidation):
    """The workspace_volumes_s3_external validation rules."""

    __test__ = True
    variable = "workspace_volumes_s3_external"
    bucket = 'bucket_name = "acme.datasets"'

    def test_bucket_name_is_required(self) -> None:
        self._refused('[{name = "a"}]', "entry must set bucket_name")

    def test_kms_key_arn_must_name_a_key(self) -> None:
        key = "arn:aws:kms:us-west-2:111122223333:key/1234abcd-12ab-34cd-56ef-1234567890ab"
        result = self._plan(f'[{{name = "a", {self.bucket}, kms_key_arn = "{key}"}}]')
        self.assertEqual(result.returncode, 0, result.stderr)
        self._refused(
            f'[{{name = "a", {self.bucket}, kms_key_arn = "arn:aws:kms:us-west-2:111122223333:alias/acme"}}]',
            "kms_key_arn must be a KMS key ARN",
        )

    def test_aws_account_owner_must_be_an_account_id(self) -> None:
        result = self._plan(f'[{{name = "a", {self.bucket}, aws_account_owner = "111122223333"}}]')
        self.assertEqual(result.returncode, 0, result.stderr)
        for owner in ("11112222333", "arn:aws:iam::111122223333:root", "acme"):
            with self.subTest(owner=owner):
                self._refused(
                    f'[{{name = "a", {self.bucket}, aws_account_owner = "{owner}"}}]',
                    "aws_account_owner must be a 12-digit AWS account ID",
                )


@_SKIP_WITHOUT_TERRAFORM
class TestWorkspaceStorageFsxSettingsValidation(unittest.TestCase):
    """The FSx size and throughput validation rules."""

    root: ClassVar[tempfile.TemporaryDirectory[str]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.root = tempfile.TemporaryDirectory()
        (Path(cls.root.name) / "variables.tf").write_text(
            _variable_block("workspace_storage_fsx_size_gib")
            + "\n"
            + _variable_block("workspace_storage_fsx_throughput_mibps_per_tib")
        )
        init = _terraform(cls.root.name, "init", "-backend=false", "-input=false")
        assert init.returncode == 0, init.stderr

    @classmethod
    def tearDownClass(cls) -> None:
        cls.root.cleanup()

    def _plan(self, size: int, throughput: int) -> subprocess.CompletedProcess[str]:
        return _terraform(
            self.root.name,
            "plan",
            "-refresh=false",
            "-input=false",
            f"-var=workspace_storage_fsx_size_gib={size}",
            f"-var=workspace_storage_fsx_throughput_mibps_per_tib={throughput}",
        )

    def test_valid_sizes_are_accepted(self) -> None:
        for size in (1200, 2400, 4800):
            with self.subTest(size=size):
                self.assertEqual(self._plan(size, 125).returncode, 0)

    def test_invalid_sizes_are_refused(self) -> None:
        for size in (0, 1000, 3600):
            with self.subTest(size=size):
                result = self._plan(size, 125)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("must be 1200 or a multiple of 2400", _diagnostic_text(result))

    def test_invalid_throughput_is_refused(self) -> None:
        result = self._plan(1200, 200)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must be one of 125, 250, 500 and 1000", _diagnostic_text(result))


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


# ── Built-in card aliases ─────────────────────────────────────────────────────
# engine/workspace_builtin_validations.tf reads only workspace_templates, workspace_nodepools
# and the four flags, so a root module made of it and those variable blocks plans with no
# provider.
VALIDATIONS_TF = TEMPLATE_PATH / "engine" / "workspace_builtin_validations.tf"
FLAGS = (
    "enable_shared_workspaces",
    "enable_default_vscode_app",
    "enable_default_kirocrew_app",
    "enable_default_gpu_pool",
)


def _preset(variable: str) -> list[dict[str, str]]:
    tfvars = parse_dot_tfvars_to_dict((TEMPLATE_PATH / "engine" / "presets" / "defaults-all.tfvars").read_text())
    entries: list[dict[str, str]] = tfvars[variable]
    return entries


def _preset_cards() -> list[dict[str, str]]:
    return _preset("workspace_templates")


def _preset_pools() -> list[dict[str, str]]:
    return _preset("workspace_nodepools")


def _without(cards: list[dict[str, str]], alias: str) -> list[dict[str, str]]:
    return [c for c in cards if c.get("alias") != alias]


def _replace(cards: list[dict[str, str]], alias: str, **changes: str) -> list[dict[str, str]]:
    return [{**c, **changes} if c.get("alias") == alias else c for c in cards]


@_SKIP_WITHOUT_TERRAFORM
class TestWorkspaceBuiltinValidations(unittest.TestCase):
    root: ClassVar[tempfile.TemporaryDirectory[str]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.root = tempfile.TemporaryDirectory()
        root = Path(cls.root.name)
        (root / "variables.tf").write_text(
            "".join(_variable_block(n) for n in ("workspace_templates", "workspace_nodepools", *FLAGS))
        )
        shutil.copy(VALIDATIONS_TF, root / VALIDATIONS_TF.name)
        init = _terraform(cls.root.name, "init", "-backend=false", "-input=false")
        assert init.returncode == 0, init.stderr

    @classmethod
    def tearDownClass(cls) -> None:
        cls.root.cleanup()

    def _plan(
        self,
        cards: list[dict[str, str]],
        shared: bool = False,
        vscode: bool = False,
        kirocrew: bool = False,
        gpu: bool = False,
        pools: list[dict[str, str]] | None = None,
    ) -> tuple[int, str]:
        values: dict[str, Any] = {
            "workspace_templates": cards,
            "workspace_nodepools": _preset_pools() if pools is None else pools,
            "enable_shared_workspaces": shared,
            "enable_default_vscode_app": vscode,
            "enable_default_kirocrew_app": kirocrew,
            "enable_default_gpu_pool": gpu,
        }
        with tempfile.NamedTemporaryFile("w", suffix=".tfvars.json", dir=self.root.name, delete=False) as f:
            json.dump(values, f)
        try:
            result = _terraform(self.root.name, "plan", "-refresh=false", "-input=false", f"-var-file={f.name}")
        finally:
            Path(f.name).unlink()
        return result.returncode, _diagnostic_text(result)

    def _assert_refused(self, outcome: tuple[int, str], message: str) -> None:
        code, text = outcome
        self.assertNotEqual(code, 0, f"plan was accepted, expected: {message}")
        self.assertIn(message, text)

    def test_preset_cards_pass_every_flag_combination(self) -> None:
        cards = _preset_cards()
        for shared, vscode, kirocrew, gpu in itertools.product((False, True), repeat=4):
            with self.subTest(shared=shared, vscode=vscode, kirocrew=kirocrew, gpu=gpu):
                code, text = self._plan(cards, shared=shared, vscode=vscode, kirocrew=kirocrew, gpu=gpu)
                self.assertEqual(code, 0, text)

    def test_custom_cards_without_alias_are_accepted(self) -> None:
        cards = [*_preset_cards(), {"name": "lab-big", "cpu": "8", "memory": "32Gi"}]
        self.assertEqual(self._plan(cards)[0], 0)

    def test_unknown_alias_is_refused(self) -> None:
        cards = [*_preset_cards(), {"name": "lab-big", "alias": "jupyterlab-big"}]
        self._assert_refused(self._plan(cards), "unknown: jupyterlab-big")

    def test_duplicate_alias_is_refused(self) -> None:
        cards = [*_preset_cards(), {"name": "team", "alias": "jupyterlab-shared", "access": "shared"}]
        self._assert_refused(self._plan(cards), "one card only: jupyterlab-shared (jupyterlab-shared, team)")

    def test_alias_on_a_card_of_another_kind_is_refused(self) -> None:
        cases = {
            "shared alias on a private card": (
                _replace(_preset_cards(), "jupyterlab-shared", access="private"),
                'jupyterlab-shared has alias jupyterlab-shared, which needs app = "jupyterlab", access = "shared"',
            ),
            "gpu alias without gpus": (
                [
                    {k: v for k, v in c.items() if c.get("alias") != "jupyterlab-gpu" or k != "gpus"}
                    for c in _preset_cards()
                ],
                "jupyterlab-gpu has alias jupyterlab-gpu, which needs",
            ),
            "vscode alias on a jupyterlab card": (
                _replace(_preset_cards(), "vscode", app="jupyterlab"),
                'vscode has alias vscode, which needs app = "vscode"',
            ),
            "kirocrew alias on a vscode card": (
                _replace(_preset_cards(), "kirocrew", app="vscode"),
                'kirocrew has alias kirocrew, which needs app = "kirocrew"',
            ),
            "default alias with gpus": (
                _replace(_preset_cards(), "jupyterlab", gpus="1", cpu="3", memory="12Gi"),
                "jupyterlab has alias jupyterlab, which needs",
            ),
        }
        for case, (cards, message) in cases.items():
            with self.subTest(case=case):
                self._assert_refused(self._plan(cards), message)

    def test_default_alias_is_always_required(self) -> None:
        self._assert_refused(
            self._plan(_without(_preset_cards(), "jupyterlab")),
            "need workspace_templates cards with the aliases jupyterlab ",
        )

    def test_default_card_must_be_named_jupyterlab(self) -> None:
        cards = _replace(_preset_cards(), "jupyterlab", name="lab")
        self._assert_refused(self._plan(cards), 'must be named "jupyterlab"')

    def test_each_flag_combination_requires_its_aliases(self) -> None:
        # (flags, the alias removed, refused?)
        cases = [
            ({"shared": True}, "jupyterlab-shared", True),
            ({"vscode": True}, "vscode", True),
            ({"kirocrew": True}, "kirocrew", True),
            ({"gpu": True}, "jupyterlab-gpu", True),
            ({"gpu": True, "shared": True}, "jupyterlab-gpu-shared", True),
            ({"gpu": True, "vscode": True}, "vscode-gpu", True),
            # An alias whose flags are off is dormant: removing it is fine.
            ({"shared": True}, "jupyterlab-gpu-shared", False),
            ({"gpu": True}, "jupyterlab-gpu-shared", False),
            ({"gpu": True}, "vscode-gpu", False),
            ({"vscode": True}, "vscode-gpu", False),
            ({"vscode": True}, "kirocrew", False),
            # The Kiro Crew flag adds one card, to the cpu pool: it needs no GPU alias.
            ({"gpu": True, "kirocrew": True}, "vscode-gpu", False),
            ({}, "jupyterlab-gpu", False),
        ]
        for flags, alias, refused in cases:
            with self.subTest(flags=flags, removed=alias):
                outcome = self._plan(_without(_preset_cards(), alias), **flags)
                if refused:
                    self._assert_refused(outcome, f"need workspace_templates cards with the aliases {alias} ")
                else:
                    self.assertEqual(outcome[0], 0, outcome[1])

    def test_missing_aliases_are_listed_together(self) -> None:
        cards = [c for c in _preset_cards() if c.get("alias") in ("jupyterlab", "jupyterlab-shared")]
        code, text = self._plan(cards, shared=True, vscode=True, kirocrew=True, gpu=True)
        self.assertNotEqual(code, 0)
        listed = re.search(r"the aliases (.*?) \(the jupyterlab alias always", text)
        assert listed is not None, text
        self.assertEqual(listed.group(1), "vscode, kirocrew, jupyterlab-gpu, jupyterlab-gpu-shared, vscode-gpu")

    def test_cards_named_freely_behind_their_alias(self) -> None:
        cards = [{**c, "name": f"team-{c['name']}"} if c.get("alias") != "jupyterlab" else c for c in _preset_cards()]
        code, text = self._plan(cards, shared=True, vscode=True, kirocrew=True, gpu=True)
        self.assertEqual(code, 0, text)

    def test_custom_pools_without_alias_are_accepted(self) -> None:
        pools = [*_preset_pools(), {**_preset_pools()[0], "name": "workspace-big"}]
        pools[-1].pop("alias")
        self.assertEqual(self._plan(_preset_cards(), pools=pools)[0], 0)

    def test_unknown_pool_alias_is_refused(self) -> None:
        pools = [{**p, "alias": "tpu"} if p.get("alias") == "gpu" else p for p in _preset_pools()]
        self._assert_refused(self._plan(_preset_cards(), pools=pools), "unknown: tpu")

    def test_duplicate_pool_alias_is_refused(self) -> None:
        pools = [*_preset_pools(), {**_preset_pools()[0], "name": "workspace-big"}]
        self._assert_refused(
            self._plan(_preset_cards(), pools=pools), "one entry only: cpu (workspace-cpu, workspace-big)"
        )

    def test_pool_alias_on_a_pool_of_another_kind_is_refused(self) -> None:
        cases = {
            "cpu alias on an accelerator pool": (
                _replace(_preset_pools(), "cpu", accelerator="nvidia", role="workspaces-big-gpu"),
                "workspace-cpu has alias cpu, which needs no accelerator",
            ),
            "gpu alias without accelerator": (
                [{k: v for k, v in p.items() if k not in ("accelerator", "max_gpus", "role")} for p in _preset_pools()],
                'workspace-gpu has alias gpu, which needs accelerator = "nvidia"',
            ),
        }
        for case, (pools, message) in cases.items():
            with self.subTest(case=case):
                self._assert_refused(self._plan(_preset_cards(), pools=pools), message)

    def test_cpu_pool_is_always_required(self) -> None:
        for shared, vscode, gpu in itertools.product((False, True), repeat=3):
            with self.subTest(shared=shared, vscode=vscode, gpu=gpu):
                pools = _without(_preset_pools(), "cpu")
                outcome = self._plan(_preset_cards(), shared=shared, vscode=vscode, gpu=gpu, pools=pools)
                self._assert_refused(outcome, "workspace_nodepools needs entries with the aliases cpu")

    def test_gpu_pool_is_required_by_the_gpu_flag_only(self) -> None:
        pools = _without(_preset_pools(), "gpu")
        self._assert_refused(
            self._plan(_preset_cards(), gpu=True, pools=pools), "workspace_nodepools needs entries with the aliases gpu"
        )
        code, text = self._plan(_preset_cards(), pools=pools)
        self.assertEqual(code, 0, text)

    def test_pools_named_freely_behind_their_alias(self) -> None:
        pools = [{**p, "name": f"team-{p['name']}"} for p in _preset_pools()]
        code, text = self._plan(_preset_cards(), shared=True, vscode=True, kirocrew=True, gpu=True, pools=pools)
        self.assertEqual(code, 0, text)
