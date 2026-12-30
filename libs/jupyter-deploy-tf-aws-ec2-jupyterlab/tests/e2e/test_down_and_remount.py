"""`jd down` on a deployment with `persist` storage: the persisted storage and its backups survive (#538).

TERMINAL: the test destroys the deployment it runs against, so it is opt-in. The conftest skips every
`down` test unless the marker expression selects it (`-m down`), and it still needs
`--with-mutating-cases`. Run it on its own, last:

    just test-e2e-jupyterlab <project-dir> test_down_and_remount mutate=true,marker=down

What it pins, in the order a user meets it:

  1. `jd down -y` releases the `persist` EBS volume and EFS file system from the state, then destroys
     everything else -- including the non-persisted EBS volume and EFS file system next to them.
  2. The backup of the persisted volume is released with it; the backups of the destroyed volumes are
     reaped.
  3. The released storage mounts again by `id` into a NEW deployment, data intact.

Everything the test leaves outside terraform state -- the released volume, file system and backup --
is deleted in a `finally`, whether or not the assertions passed.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from pytest_jupyter_deploy.aws.storage import ReleasedStorage, released_storage
from pytest_jupyter_deploy.deployment import EndToEndDeployment
from pytest_jupyter_deploy.files import upload_file_on_server
from pytest_jupyter_deploy.volumes import get_volume_details

from .constants import HOME_VOLUME, ORDER_DOWN

_APPLY_TIMEOUT_SECONDS = 3600
_BACKUP_TIMEOUT_SECONDS = 1800

_PERSIST_EBS_MOUNT_POINT = "persist-ebs"
_DISPOSABLE_EBS_MOUNT_POINT = "disposable-ebs"
_PERSIST_EFS_MOUNT_POINT = "persist-efs"
_DISPOSABLE_EFS_MOUNT_POINT = "disposable-efs"
_PERSIST_EBS_VOLUME = f"{HOME_VOLUME}/{_PERSIST_EBS_MOUNT_POINT}"
_DISPOSABLE_EBS_VOLUME = f"{HOME_VOLUME}/{_DISPOSABLE_EBS_MOUNT_POINT}"
_PERSIST_EFS_VOLUME = f"{HOME_VOLUME}/{_PERSIST_EFS_MOUNT_POINT}"
_DISPOSABLE_EFS_VOLUME = f"{HOME_VOLUME}/{_DISPOSABLE_EFS_MOUNT_POINT}"

_MARKER_SOURCE = Path(__file__).parent / "files" / "volume_marker.txt"
_MARKER_CONTENT = "volume-marker-written-before-the-zone-swap"
_EBS_MARKER = f"{_PERSIST_EBS_MOUNT_POINT}/e2e_down_ebs.txt"
_EFS_MARKER = f"{_PERSIST_EFS_MOUNT_POINT}/e2e_down_efs.txt"


@pytest.fixture(scope="module")
def leftovers(e2e_deployment: EndToEndDeployment) -> Iterator[ReleasedStorage]:
    """Tear the deployment down if the test did not get that far, then delete what it released."""
    with released_storage(e2e_deployment) as tracker:
        yield tracker


@pytest.mark.order(ORDER_DOWN)
@pytest.mark.mutating
@pytest.mark.down
def test_down_releases_persisted_storage_and_it_remounts_by_id(
    e2e_deployment: EndToEndDeployment,
    leftovers: ReleasedStorage,
) -> None:
    """`jd down -y` keeps the `persist` storage and its backup, destroys the rest, and the storage mounts again."""
    # --- provision a persisted and a disposable EBS volume, and the same pair of EFS file systems --
    # Restores left by the zone swap name mounts this list drops, which the plan refuses. Only `home` is
    # kept: clearing its key would replace the home volume, for nothing.
    restores = e2e_deployment.read_override_value("ebs_snapshot_ids") or {}
    e2e_deployment.ensure_deployed_with_overrides(
        {
            "ebs_snapshot_ids": {k: v for k, v in restores.items() if k == HOME_VOLUME},
            # The mounts are keyed by LIST INDEX, not by name: after the mutating pass, index 0 of each list
            # is the volume it left (`ebs1`, 50 GiB, and `efs1`, see EBS_MOUNT / EFS_MOUNT in constants.py),
            # and these entries take them over in place -- only their tags and mount points change. So the
            # persisted EBS entry must not ask for less than 50 GiB: EBS cannot shrink, and the apply would
            # fail. Taking them over is fine here: the backups below are taken after it, under the new names.
            "additional_ebs_mounts": [
                {"name": "persist-ebs", "mount_point": _PERSIST_EBS_MOUNT_POINT, "size_gb": "50", "persist": "true"},
                {"name": "disposable-ebs", "mount_point": _DISPOSABLE_EBS_MOUNT_POINT, "size_gb": "10"},
            ],
            "additional_efs_mounts": [
                {"name": "persist-efs", "mount_point": _PERSIST_EFS_MOUNT_POINT, "persist": "true"},
                {"name": "disposable-efs", "mount_point": _DISPOSABLE_EFS_MOUNT_POINT},
            ],
        },
        timeout_seconds=_APPLY_TIMEOUT_SECONDS,
    )
    e2e_deployment.ensure_server_running(wait_after_restart=True)
    for path in (_EBS_MARKER, _EFS_MARKER):
        upload_file_on_server(e2e_deployment, _MARKER_SOURCE, path)

    # --- back up every block volume, on a stopped host ---------------------------------------------
    e2e_deployment.cli.run_command(["jupyter-deploy", "host", "stop"])
    e2e_deployment.cli.run_command(
        ["jupyter-deploy", "volume", "backup", "--all"],
        timeout_seconds=_BACKUP_TIMEOUT_SECONDS,
    )
    details = {
        name: get_volume_details(e2e_deployment, name)
        for name in (
            HOME_VOLUME,
            _PERSIST_EBS_VOLUME,
            _DISPOSABLE_EBS_VOLUME,
            _PERSIST_EFS_VOLUME,
            _DISPOSABLE_EFS_VOLUME,
        )
    }
    for name in (HOME_VOLUME, _PERSIST_EBS_VOLUME, _DISPOSABLE_EBS_VOLUME):
        assert details[name]["backup_id"].startswith("snap-"), f"{name} has no backup: {details[name]}"
    persist_ebs_id = details[_PERSIST_EBS_VOLUME]["volume_id"]
    persist_efs_id = details[_PERSIST_EFS_VOLUME]["volume_id"]
    zone = details[_PERSIST_EBS_VOLUME]["zone"]

    # --- tear down ----------------------------------------------------------------------------------
    # Not `ensure_destroyed()`: its 10-minute timeout would kill `jd down` mid-destroy.
    e2e_deployment.cli.run_command(["jupyter-deploy", "down", "-y"])

    # --- the persisted storage and its backup survived; the rest is gone ---------------------------
    assert leftovers.volume_state(persist_ebs_id) == "available", "The persisted EBS volume did not survive `jd down`"
    # Survival of the file system only. That its DATA survived too is asserted further down: the remount
    # mounts this same file system by id into a new deployment and reads back _EFS_MARKER, written above.
    assert leftovers.file_system_state(persist_efs_id) == "available", (
        "The persisted EFS file system did not survive `jd down`"
    )

    # --- and NOTHING that was not persisted survived: `persist` must not leak to its neighbours -------
    for name in (HOME_VOLUME, _DISPOSABLE_EBS_VOLUME):
        assert leftovers.volume_state(details[name]["volume_id"]) in ("gone", "deleting", "deleted"), (
            f"{name} is not persisted, yet `jd down` left it behind"
        )
    # No backup to check for EFS: `jd volume backup` refuses EFS, so it never had one.
    assert leftovers.file_system_state(details[_DISPOSABLE_EFS_VOLUME]["volume_id"]) in ("gone", "deleting"), (
        f"{_DISPOSABLE_EFS_VOLUME} is not persisted, yet `jd down` left it behind"
    )

    assert leftovers.snapshot_exists(details[_PERSIST_EBS_VOLUME]["backup_id"]), (
        "`jd down` reaped the backup of a persisted volume, which is released with that volume"
    )
    for name in (HOME_VOLUME, _DISPOSABLE_EBS_VOLUME):
        assert not leftovers.snapshot_exists(details[name]["backup_id"]), (
            f"`jd down` left the backup of {name} behind, which it destroyed"
        )

    # --- the released storage mounts again, by id, into a new deployment ---------------------------
    # No restores: the snapshots they name were reaped with the volumes they backed up.
    e2e_deployment.update_override_value("ebs_snapshot_ids", {})
    # Pinned to the volume's zone: an EBS volume cannot attach across zones.
    e2e_deployment.update_override_value("availability_zone", zone)
    e2e_deployment.update_override_value(
        "additional_ebs_mounts", [{"id": persist_ebs_id, "mount_point": _PERSIST_EBS_MOUNT_POINT}]
    )
    e2e_deployment.update_override_value(
        "additional_efs_mounts", [{"id": persist_efs_id, "mount_point": _PERSIST_EFS_MOUNT_POINT}]
    )
    # Marks the project deployed before it applies, so the fixture also tears down a redeploy that fails.
    e2e_deployment.ensure_deployed_with([], timeout_seconds=_APPLY_TIMEOUT_SECONDS)
    leftovers.record_deployment_id(e2e_deployment)
    e2e_deployment.ensure_server_running(wait_after_restart=True)

    for path in (_EBS_MARKER, _EFS_MARKER):
        result = e2e_deployment.cli.run_exec_with_retry(["jupyter-deploy", "server", "exec", "--", "cat", path])
        assert _MARKER_CONTENT in e2e_deployment.cli.strip_ansi(result.stdout), (
            f"{path} is missing after mounting the released storage by id"
        )
