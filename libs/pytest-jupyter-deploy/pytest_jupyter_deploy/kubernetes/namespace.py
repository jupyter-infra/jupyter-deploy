"""Namespace lifecycle helpers for E2E tests."""

import json
import subprocess
from collections.abc import Generator
from contextlib import contextmanager

from pytest_jupyter_deploy.polling import poll

# Seconds to wait for the service account controller to create a new namespace's "default"
# service account; the API server refuses pods in the namespace until it exists.
DEFAULT_SERVICE_ACCOUNT_TIMEOUT_S = 60


def create_namespace(name: str, labels: dict[str, str] | None = None) -> None:
    """Create a namespace, optionally applying labels."""
    subprocess.run(["kubectl", "create", "namespace", name], check=True, capture_output=True, text=True)
    for key, value in (labels or {}).items():
        subprocess.run(
            ["kubectl", "label", "namespace", name, f"{key}={value}", "--overwrite"],
            check=True,
            capture_output=True,
            text=True,
        )


def delete_namespace(name: str) -> None:
    """Delete a namespace (best-effort, non-blocking)."""
    subprocess.run(
        ["kubectl", "delete", "namespace", name, "--ignore-not-found", "--wait=false"],
        capture_output=True,
        text=True,
    )


def get_namespace_labels(name: str) -> dict[str, str]:
    """Return the namespace's labels as a dict."""
    result = subprocess.run(
        ["kubectl", "get", "namespace", name, "-o", "jsonpath={.metadata.labels}"],
        check=True,
        capture_output=True,
        text=True,
    )
    raw = result.stdout.strip()
    if not raw:
        return {}
    labels: dict[str, str] = json.loads(raw)
    return labels


@contextmanager
def temporary_namespace(name: str, labels: dict[str, str] | None = None) -> Generator[str, None, None]:
    """Create a namespace for the duration of the block, deleting it on exit.

    Yields the namespace name once it can run pods: its "default" service account
    exists. Deletion is best-effort and runs even if the body raises.
    """
    create_namespace(name, labels=labels)
    try:
        poll(
            lambda: _service_account_exists("default", name),
            timeout_s=DEFAULT_SERVICE_ACCOUNT_TIMEOUT_S,
            interval_s=1,
            msg=f'namespace {name} has no "default" service account',
        )
        yield name
    finally:
        delete_namespace(name)


def _service_account_exists(name: str, namespace: str) -> bool:
    result = subprocess.run(
        ["kubectl", "get", "serviceaccount", name, "-n", namespace, "-o", "name"],
        capture_output=True,
        text=True,
    )
    return result.returncode == 0
