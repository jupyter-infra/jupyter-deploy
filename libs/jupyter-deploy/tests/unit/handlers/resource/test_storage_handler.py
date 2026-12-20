import json
import unittest
from unittest.mock import Mock, patch

from jupyter_deploy.engine.outdefs import StrTemplateOutputDefinition
from jupyter_deploy.enum import StatusCategory
from jupyter_deploy.exceptions import ConfigurationError
from jupyter_deploy.handlers.payloads import HealthLayer, ResolvedStorage
from jupyter_deploy.handlers.resource.storage_handler import StorageHandler, storage_status_category
from jupyter_deploy.manifest import JupyterDeployStorageV1

_DECLARED = JupyterDeployStorageV1.model_validate(
    {
        "inventory-value": "storage_inventory",
        "name-path": ".name",
        "detail-path": ".detail",
        "storage-id-path": ".storage_id",
        "type-path": ".type",
        "volumes-path": ".volumes",
    }
)

_FSX = ResolvedStorage("AWS FSx", "Lustre file system", "fs-1", "fsx", ["fsx-home", "fsx-team"])
_MODELS = ResolvedStorage("S3 Bucket", "read-only", "bkt-a", "s3", ["s3own-models"])
_RAW = ResolvedStorage("S3 Bucket", "read-only (external)", "bkt-b", "s3", ["s3ext-raw"])


def _build_handler(inventory: list[dict] | None = None) -> StorageHandler:
    """Build a StorageHandler with its project/engine wiring stubbed out."""
    with patch.object(StorageHandler, "__init__", lambda self, display_manager: None):
        handler = StorageHandler(display_manager=Mock())
    handler.display_manager = Mock()
    handler.project_manifest = Mock()
    handler.project_manifest.storage = _DECLARED
    handler.project_manifest.get_declared_value.return_value = Mock(source_key="workspace_storage_inventory")
    handler._output_handler = Mock()
    value = json.dumps(inventory) if inventory is not None else ""
    handler._output_handler.get_full_project_outputs.return_value = {
        "workspace_storage_inventory": StrTemplateOutputDefinition(
            output_name="workspace_storage_inventory", value=value
        )
    }
    return handler


class TestStorageStatusCategory(unittest.TestCase):
    def test_usable_states_are_healthy(self) -> None:
        for state in ("available", "attached", "detached"):
            self.assertEqual(storage_status_category(state), StatusCategory.HEALTHY, state)

    def test_transitional_states_are_in_progress(self) -> None:
        for state in ("creating", "updating", "pending", "optimizing", "deleting"):
            self.assertEqual(storage_status_category(state), StatusCategory.IN_PROGRESS, state)

    def test_any_other_state_is_degraded(self) -> None:
        for state in ("failed", "misconfigured", "missing", "error", "unknown", ""):
            self.assertEqual(storage_status_category(state), StatusCategory.DEGRADED, state)


class TestInventory(unittest.TestCase):
    def test_reads_each_storage_from_the_template_output(self) -> None:
        handler = _build_handler(
            [
                {
                    "name": "AWS FSx",
                    "detail": "Lustre file system",
                    "storage_id": "fs-1",
                    "type": "fsx",
                    "volumes": ["fsx-home", "fsx-team"],
                },
                {"name": "S3 Bucket", "storage_id": "bkt-a", "type": "s3"},
            ]
        )

        self.assertEqual(
            handler._inventory(),
            [_FSX, ResolvedStorage("S3 Bucket", "", "bkt-a", "s3", [])],
        )

    def test_an_unapplied_project_raises(self) -> None:
        handler = _build_handler()

        with self.assertRaises(ConfigurationError):
            handler._inventory()


class TestGetAllStatus(unittest.TestCase):
    def test_asks_once_per_kind_of_storage(self) -> None:
        handler = _build_handler()

        def run(_cmd: str, storage_type: str, storage_ids: str) -> dict:
            states = {"fs-1": "available", "bkt-a": "available", "bkt-b": "missing"}
            return {"states": [{"volume_id": i, "state": states[i]} for i in storage_ids.split(",")]}

        run_mock: Mock = Mock(side_effect=run)
        with (
            patch.object(handler, "_inventory", Mock(return_value=[_FSX, _MODELS, _RAW])),
            patch.object(handler, "_run", run_mock),
        ):
            statuses = handler.get_all_status()

        self.assertEqual(statuses, [(_FSX, "available"), (_MODELS, "available"), (_RAW, "missing")])
        self.assertEqual(
            [c.kwargs for c in run_mock.call_args_list],
            [{"storage_type": "fsx", "storage_ids": "fs-1"}, {"storage_type": "s3", "storage_ids": "bkt-a,bkt-b"}],
        )
        self.assertEqual({c.args[0] for c in run_mock.call_args_list}, {"storage.status"})

    def test_a_storage_the_provider_does_not_report_is_unknown(self) -> None:
        handler = _build_handler()
        with (
            patch.object(handler, "_inventory", Mock(return_value=[_FSX])),
            patch.object(handler, "_run", Mock(return_value={"states": []})),
        ):
            self.assertEqual(handler.get_all_status(), [(_FSX, "unknown")])


class TestHealth(unittest.TestCase):
    def test_one_row_per_storage_listing_its_volumes(self) -> None:
        handler = _build_handler()
        statuses = [(_FSX, "available"), (_MODELS, "available"), (_RAW, "missing")]
        with patch.object(handler, "get_all_status", Mock(return_value=statuses)):
            results = handler.health()

        self.assertEqual(
            [(r.name, r.detail, r.sub_component, r.status_text) for r in results],
            [
                ("AWS FSx", "Lustre file system", "fsx-home, fsx-team", "available"),
                ("S3 Bucket", "read-only", "s3own-models", "available"),
                ("S3 Bucket", "read-only (external)", "s3ext-raw", "missing"),
            ],
        )
        self.assertEqual(
            [r.status_category for r in results],
            [StatusCategory.HEALTHY, StatusCategory.HEALTHY, StatusCategory.DEGRADED],
        )
        self.assertTrue(all(r.layer == HealthLayer.STORAGE for r in results))

    def test_a_storage_without_a_name_is_shown_by_its_id(self) -> None:
        handler = _build_handler()
        statuses = [(ResolvedStorage("", "", "fs-1", "efs", []), "available")]
        with patch.object(handler, "get_all_status", Mock(return_value=statuses)):
            results = handler.health()

        self.assertEqual([(r.name, r.sub_component) for r in results], [("fs-1", "")])

    def test_no_storage_is_one_skipped_row(self) -> None:
        handler = _build_handler()
        with patch.object(handler, "get_all_status", Mock(return_value=[])):
            results = handler.health()

        self.assertEqual(len(results), 1)
        self.assertTrue(results[0].skipped)
        self.assertEqual(results[0].detail, "no storage")

    def test_errors_raise(self) -> None:
        handler = _build_handler()
        with (
            patch.object(handler, "get_all_status", Mock(side_effect=ConfigurationError("output has no value yet"))),
            self.assertRaises(ConfigurationError),
        ):
            handler.health()
