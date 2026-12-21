"""Debugging artifacts for a failed E2E browser test: the page, and the server's service logs.

The service logs live on the host, so a host that is replaced or torn down after the run takes
them along; capturing them at failure time is the only way to keep them.
"""

import re
from pathlib import Path

import pytest
from playwright.sync_api import Page

from pytest_jupyter_deploy.cli import JDCliError, JDCliTimeoutError
from pytest_jupyter_deploy.deployment import EndToEndDeployment

TEST_RESULTS_DIR = Path("test-results")

# Each service costs one SSM round trip; a cascade of failures must not turn into an hour of them.
MAX_LOG_CAPTURES_PER_SESSION = 5
SERVER_LOG_LINES = 500
SERVER_LOG_TIMEOUT_SECONDS = 120


class ServerLogCaptureBudget:
    """Counts the log captures of a test session against MAX_LOG_CAPTURES_PER_SESSION."""

    def __init__(self, limit: int = MAX_LOG_CAPTURES_PER_SESSION) -> None:
        self.limit = limit
        self.used = 0

    def try_consume(self) -> bool:
        """Take one capture from the budget; False once the budget is spent."""
        if self.used >= self.limit:
            return False
        self.used += 1
        return True


_session_budget = ServerLogCaptureBudget()


def failure_artifacts_dir(item: pytest.Item, page: Page) -> Path:
    """Return the test's artifacts directory, named like pytest-playwright's screenshot directory."""
    browser_name = page.context.browser.browser_type.name if page.context.browser else "unknown"
    test_name = item.nodeid.replace("/", "-").replace(".py::", "-py-").replace("_", "-")
    test_name = re.sub(r"\[.*?\]", "", test_name)
    test_dir = TEST_RESULTS_DIR / f"{test_name}-{browser_name}"
    test_dir.mkdir(parents=True, exist_ok=True)
    return test_dir


def save_page_artifacts(page: Page, test_dir: Path) -> None:
    """Save the page's HTML, URL and title, and console messages to the test's directory."""
    (test_dir / "test-failed.html").write_text(page.content(), encoding="utf-8")
    (test_dir / "test-failed-metadata.txt").write_text(f"URL: {page.url}\nTitle: {page.title()}\n", encoding="utf-8")

    console_messages = page.console_messages()
    console_text = (
        "\n".join(f"[{msg.type}] {msg.text}" for msg in console_messages)
        if console_messages
        else "No console messages captured.\n"
    )
    (test_dir / "test-failed-console.txt").write_text(console_text, encoding="utf-8")


def capture_server_logs(
    deployment: EndToEndDeployment, test_dir: Path, budget: ServerLogCaptureBudget | None = None
) -> list[Path]:
    """Save the last SERVER_LOG_LINES lines of each service the template declares.

    Writes one `server-<service>.log` per service. A service whose logs cannot be read (e.g. an
    optional sidecar that is not running) gets the error text instead, so one bad service does not
    hide the others.

    Returns:
        The files written, empty when the session's capture budget is spent.
    """
    budget = budget if budget is not None else _session_budget
    if not budget.try_consume():
        return []

    written: list[Path] = []
    for service in deployment.get_manifest().get_services():
        log_path = test_dir / f"server-{service}.log"
        try:
            result = deployment.cli.run_command(
                ["jupyter-deploy", "server", "logs", "--service", service, "--", "-n", str(SERVER_LOG_LINES)],
                timeout_seconds=SERVER_LOG_TIMEOUT_SECONDS,
            )
            content = result.stdout + (f"\n--- stderr ---\n{result.stderr}" if result.stderr else "")
        except (JDCliError, JDCliTimeoutError) as e:
            content = f"Could not read the logs of service '{service}': {e}\n"
        log_path.write_text(content, encoding="utf-8")
        written.append(log_path)
    return written


def save_failure_artifacts(item: pytest.Item, page: Page) -> None:
    """Save the page artifacts and the server's service logs of a failed browser test.

    Never raises: artifact collection must not mask the test's own failure.
    """
    try:
        test_dir = failure_artifacts_dir(item, page)
        save_page_artifacts(page, test_dir)
        print(f"\n📄 Saved page artifacts to: {test_dir}/")
    except Exception as e:
        print(f"\n⚠️  Could not save page artifacts: {e}")
        return

    # Fixture values live on pytest.Function, not on the pytest.Item a hook receives.
    deployment = getattr(item, "funcargs", {}).get("e2e_deployment")
    if not isinstance(deployment, EndToEndDeployment):
        return
    try:
        log_paths = capture_server_logs(deployment, test_dir)
    except Exception as e:
        print(f"⚠️  Could not capture server logs: {e}")
        return
    if log_paths:
        print(f"📄 Saved server logs: {', '.join(p.name for p in log_paths)}")
    else:
        print(f"ℹ️  Skipped server logs: the session already captured {MAX_LOG_CAPTURES_PER_SESSION} sets")
