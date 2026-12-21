import json
from typing import Any

from jupyter_deploy.engine.engine_outputs import EngineOutputsHandler
from jupyter_deploy.engine.enum import EngineType
from jupyter_deploy.engine.outdefs import StrTemplateOutputDefinition
from jupyter_deploy.engine.supervised_execution import DisplayManager
from jupyter_deploy.engine.terraform import tf_outputs, tf_variables
from jupyter_deploy.enum import StatusCategory
from jupyter_deploy.exceptions import CommandNotImplementedError, ConfigurationError
from jupyter_deploy.handlers.base_project_handler import BaseProjectHandler
from jupyter_deploy.handlers.payloads import HealthLayer, HealthLayerResult, ResolvedStorage
from jupyter_deploy.handlers.resource.resource_utils import (
    collect_results,
    resolve_node,
    resolve_str_or_empty,
)
from jupyter_deploy.manifest import STORAGE_STATUS_COMMAND, JupyterDeployStorageV1
from jupyter_deploy.provider import manifest_command_runner as cmd_runner
from jupyter_deploy.provider.resolved_clidefs import ResolvedCliParameter, StrResolvedCliParameter

# Provider-neutral storage states, as the runners report them, by health category. Any other state
# (`error`, `failed`, `misconfigured`, `missing`, ...) is degraded, and so is a storage with no state.
_HEALTHY_STORAGE_STATES = frozenset({"available", "attached", "detached"})
_IN_PROGRESS_STORAGE_STATES = frozenset({"creating", "updating", "pending", "optimizing", "deleting"})


def storage_status_category(state: str) -> StatusCategory:
    """Health category of a storage state."""
    if state in _HEALTHY_STORAGE_STATES:
        return StatusCategory.HEALTHY
    if state in _IN_PROGRESS_STORAGE_STATES:
        return StatusCategory.IN_PROGRESS
    return StatusCategory.DEGRADED


class StorageHandler(BaseProjectHandler):
    """Handler class for the storage resources holding the deployment's volumes."""

    _output_handler: EngineOutputsHandler

    def __init__(self, display_manager: DisplayManager) -> None:
        super().__init__(display_manager=display_manager)

        if self.engine == EngineType.TERRAFORM:
            self._output_handler = tf_outputs.TerraformOutputsHandler(
                project_path=self.project_path, project_manifest=self.project_manifest
            )
            self._variable_handler = tf_variables.TerraformVariablesHandler(
                project_path=self.project_path,
                project_manifest=self.project_manifest,
                display_manager=self.display_manager,
            )
        else:
            raise NotImplementedError(f"OutputsHandler implementation not found for engine: {self.engine}")

    def _declaration(self) -> JupyterDeployStorageV1:
        if not self.project_manifest.storage:
            raise CommandNotImplementedError("storage")
        return self.project_manifest.storage

    def _resolve_inventory_value(self, value_name: str) -> str:
        """Resolve the output-backed values: entry holding the storage inventory.

        Raises:
            ConfigurationError: If the output has no value, which means the project has not been applied.
        """
        value_def = self.project_manifest.get_declared_value(value_name)
        output_def = self._output_handler.get_full_project_outputs().get(value_def.source_key)
        if isinstance(output_def, StrTemplateOutputDefinition) and output_def.value:
            return output_def.value
        raise ConfigurationError(
            f"Storage information is not available: output '{value_def.source_key}' has no value yet.",
            hint="Deploy the project with 'jd up' first.",
        )

    def _inventory(self) -> list[ResolvedStorage]:
        """Every storage resource this deployment holds volumes on, resolved from the manifest. No cloud call."""
        declared = self._declaration()
        try:
            entries = json.loads(self._resolve_inventory_value(declared.inventory_value))
        except json.JSONDecodeError:
            return []
        if not isinstance(entries, list):
            return []

        storages = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            volumes = resolve_node(entry, declared.volumes_path) if declared.volumes_path else []
            storages.append(
                ResolvedStorage(
                    name=resolve_str_or_empty(entry, declared.name_path),
                    detail=resolve_str_or_empty(entry, declared.detail_path),
                    storage_id=resolve_str_or_empty(entry, declared.storage_id_path),
                    storage_class=resolve_str_or_empty(entry, declared.type_path),
                    volumes=[str(v) for v in volumes] if isinstance(volumes, list) else [],
                )
            )
        return storages

    def _run(self, cmd_name: str, **cli_params: str) -> dict[str, Any]:
        paramdefs: dict[str, ResolvedCliParameter[Any]] = {
            key: StrResolvedCliParameter(parameter_name=key, value=value) for key, value in cli_params.items()
        }
        command = self.project_manifest.get_command(cmd_name)
        runner = cmd_runner.ManifestCommandRunner(
            display_manager=self.display_manager,
            output_handler=self._output_handler,
            variable_handler=self._variable_handler,
        )
        runner.run_command_sequence(command, cli_paramdefs=paramdefs)
        return collect_results(runner, command)

    def get_all_status(self) -> list[tuple[ResolvedStorage, str]]:
        """Return every storage with its live state, with one state call per kind of storage.

        A storage the provider no longer reports is `unknown`.
        """
        storages = self._inventory()
        by_class: dict[str, list[str]] = {}
        for storage in storages:
            by_class.setdefault(storage.storage_class, []).append(storage.storage_id)

        # One call per kind of storage, which the command branches on; its entries carry the id asked for.
        states: dict[str, str] = {}
        for storage_class, storage_ids in by_class.items():
            results = self._run(STORAGE_STATUS_COMMAND, storage_type=storage_class, storage_ids=",".join(storage_ids))
            entries = results.get("states", [])
            for entry in entries if isinstance(entries, list) else []:
                if isinstance(entry, dict) and entry.get("volume_id"):
                    states[str(entry["volume_id"])] = str(entry.get("state") or "")
        return [(s, states.get(s.storage_id) or "unknown") for s in storages]

    def health(self) -> list[HealthLayerResult]:
        """Return the storage layer of `jd health`: one row per storage resource, listing the volumes it holds."""
        statuses = self.get_all_status()
        if not statuses:
            return [
                HealthLayerResult(
                    layer=HealthLayer.STORAGE,
                    name="",
                    status_category=StatusCategory.HEALTHY,
                    status_text="",
                    detail="no storage",
                    skipped=True,
                )
            ]
        return [
            HealthLayerResult(
                layer=HealthLayer.STORAGE,
                name=storage.name or storage.storage_id,
                status_category=storage_status_category(state),
                status_text=state,
                detail=storage.detail,
                sub_component=", ".join(storage.volumes),
            )
            for storage, state in statuses
        ]
