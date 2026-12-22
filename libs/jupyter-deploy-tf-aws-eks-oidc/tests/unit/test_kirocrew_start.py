"""The start script of a Kiro Crew card, run against stand-ins for the SSH server, the installer and the gateway."""

import json
import os
import resource
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Callable
from pathlib import Path

from jupyter_deploy_tf_aws_eks_oidc.template import TEMPLATE_PATH

SCRIPT = TEMPLATE_PATH / "applications" / "vscode" / "kirocrew-start.py"

# Runs the script with its waits shortened, so a restart takes milliseconds instead of seconds.
RUN_SCRIPT = """
import importlib.util, json, sys
spec = importlib.util.spec_from_file_location("kirocrew_start", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
for name, value in json.loads(sys.argv[2]).items():
    assert hasattr(module, name), name
    setattr(module, name, value)
sys.exit(module.main(sys.argv[3:]))
"""
WAITS = {
    "POLL": 0.01,
    "DELAY_START": 0.05,
    "DELAY_CAP": 0.4,
    "STEADY_RUN": 0.3,
    "HANDOVER_WAIT": 0.5,
    "PORT_RECHECK": 0.05,
    "STOP_WAIT": 0.5,
    "INSTALL_TIMEOUT": 30.0,
}

# Every stand-in appends what happens to it to one file, and ends when the test removes that file.
STAND_IN_HEAD = """#!/bin/bash
record() { echo "$NAME $*" >> "$FAKE_DIR/events"; }
alive() { [ -e "$FAKE_DIR/events" ]; }
# One step per run, read from the plan file of the stand-in; empty once the plan is used up.
next_step() {
    local plan="$FAKE_DIR/$NAME-plan"
    [ -s "$plan" ] || return 0
    head -n 1 "$plan"
    tail -n +2 "$plan" > "$plan.rest" && mv "$plan.rest" "$plan"
}
# A program that starts with SIGINT ignored hands that down to everything it starts.
report_sigint() {
    "$FAKE_PYTHON" -c 'import signal, sys; sys.exit(signal.getsignal(signal.SIGINT) == signal.SIG_IGN)' \
        || record "ignores sigint"
}
"""

# Stands in for the SSH server: runs until a stop, or ends with the status in the server-exit file.
FAKE_SERVER = (
    STAND_IN_HEAD
    + """NAME=server
trap 'record stopped; exit 0' TERM
record "started $*"
record "path ${PATH%%:*}"
record "core $(ulimit -c)"
report_sigint
while alive; do
    [ ! -f "$FAKE_DIR/server-exit" ] || exit "$(cat "$FAKE_DIR/server-exit")"
    sleep 0.02
done
"""
)

# Stands in for kirocrew-install. Steps: fail, hang; without a step it puts the launcher in place.
FAKE_INSTALLER = (
    STAND_IN_HEAD
    + """NAME=installer
step=$(next_step)
record "started $step"
case "$step" in
    fail) exit 1 ;;
    hang) record "pid $$"; while alive; do sleep 0.02; done ;;
esac
mkdir -p "$HOME/.local/bin"
cp "$FAKE_DIR/launcher" "$HOME/.local/bin/kirocrew"
"""
)

# Stands in for the kirocrew launcher. `kirocrew stop` only records the call. The gateway follows
# its steps: "exit <status>", "stay <seconds>" (a run of that length, then a failure), "group" (signals
# its own process group); without a step it runs until a stop, which takes it a moment.
FAKE_LAUNCHER = (
    STAND_IN_HEAD
    + """NAME=kirocrew
if [ "$1" = stop ]; then record "started stop"; exit 0; fi
step=$(next_step)
trap 'sleep 0.2; record stopped; exit 0' TERM
record "started $*"
record "path ${PATH%%:*}"
record "core $(ulimit -c)"
report_sigint
case "$step" in
    exit*) exit "${step#exit }" ;;
    stay*) sleep "${step#stay }"; record ended; exit 1 ;;
    group) kill -TERM 0 ;;
esac
while alive; do sleep 0.02; done
"""
)

SERVER_STARTED = "server started --port 2222"
GATEWAY_STARTED = "kirocrew started gateway"
GATEWAY_STOPPED = "kirocrew stopped"
INSTALLER_STARTED = "installer started "


class TestKirocrewStart(unittest.TestCase):
    """What a Kiro Crew card runs: the SSH server at once, Kiro Crew installed once, its gateway kept running."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.home = root / "home"
        self.fake = root / "fake"
        self.bin = root / "bin"
        for directory in (self.home, self.fake, self.bin):
            directory.mkdir()
        self.events_file = self.fake / "events"
        self.events_file.touch()
        self.output_file = root / "output"
        self.launcher = self.home / ".local" / "bin" / "kirocrew"
        for path, content in (
            (self.bin / "fake-server", FAKE_SERVER),
            (self.bin / "kirocrew-install", FAKE_INSTALLER),
            (self.fake / "launcher", FAKE_LAUNCHER),
        ):
            path.write_text(content)
            path.chmod(0o755)
        # A port of the test's own: a developer's machine may run a real gateway on the default one.
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.process: subprocess.Popen[bytes] | None = None

    def tearDown(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.kill()
            self.process.wait()
        # Removes the events file, which ends every stand-in still running.
        self.tmp.cleanup()

    def start(
        self,
        *,
        waits: dict[str, float] | None = None,
        command: list[str] | None = None,
        preexec_fn: Callable[[], None] | None = None,
    ) -> None:
        with self.output_file.open("w") as output:
            # -B: loading the script must not leave bytecode in the image's build directory.
            self.process = subprocess.Popen(
                [sys.executable, "-I", "-B", "-c", RUN_SCRIPT, str(SCRIPT), json.dumps({**WAITS, **(waits or {})})]
                + (["fake-server", "--port", "2222"] if command is None else command),
                env={
                    "HOME": str(self.home),
                    "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
                    "FAKE_DIR": str(self.fake),
                    "FAKE_PYTHON": sys.executable,
                    "KIROCREW_PORT": str(self.port),
                },
                stdout=output,
                stderr=subprocess.STDOUT,
                preexec_fn=preexec_fn,
                # As under tini: a signal that a program sends to its process group stays among the script's.
                start_new_session=True,
            )

    def install_launcher(self) -> None:
        """The home volume of a workspace that has started before."""
        self.launcher.parent.mkdir(parents=True)
        self.launcher.write_text(FAKE_LAUNCHER)
        self.launcher.chmod(0o755)

    def plan(self, stand_in: str, *steps: str) -> None:
        (self.fake / f"{stand_in}-plan").write_text("".join(f"{step}\n" for step in steps))

    def events(self) -> list[str]:
        return self.events_file.read_text().splitlines()

    def count(self, event: str) -> int:
        return sum(1 for line in self.events() if line.startswith(event))

    def wait_for(self, condition: Callable[[], bool], what: str, timeout: float = 10.0) -> None:
        deadline = time.monotonic() + timeout
        while not condition():
            if time.monotonic() > deadline:
                self.fail(f"{what} did not happen; events: {self.events()}")
            time.sleep(0.01)

    def wait_for_event(self, event: str, times: int = 1) -> None:
        self.wait_for(lambda: self.count(event) >= times, f"{times} x {event!r}")

    def exit_status(self, timeout: float = 10.0) -> int:
        assert self.process is not None
        try:
            return self.process.wait(timeout)
        except subprocess.TimeoutExpired:
            self.fail(f"the script did not end; events: {self.events()}")

    def output_so_far(self) -> str:
        return self.output_file.read_text()

    def test_first_start_installs_kiro_crew_then_starts_the_gateway(self) -> None:
        self.start()
        self.wait_for_event(GATEWAY_STARTED)

        self.assertEqual(self.count(INSTALLER_STARTED), 1)
        self.assertLess(self.events().index(INSTALLER_STARTED), self.events().index(GATEWAY_STARTED))

    def test_ssh_server_runs_while_kiro_crew_installs(self) -> None:
        self.plan("installer", "hang")
        self.start()

        self.wait_for_event(SERVER_STARTED)
        self.wait_for_event(INSTALLER_STARTED + "hang")
        self.assertEqual(self.count(GATEWAY_STARTED), 0)

    def test_a_volume_that_holds_kiro_crew_is_not_installed_again(self) -> None:
        self.install_launcher()
        self.start()
        self.wait_for_event(GATEWAY_STARTED)

        self.assertEqual(self.count(INSTALLER_STARTED), 0)

    def test_a_failed_install_is_tried_again_while_the_ssh_server_runs(self) -> None:
        self.plan("installer", "fail", "fail")
        self.start()
        self.wait_for_event(GATEWAY_STARTED)

        self.assertEqual(self.count(INSTALLER_STARTED), 3)
        self.assertEqual(self.count("server stopped"), 0)
        assert self.process is not None
        self.assertIsNone(self.process.poll())

    def test_an_install_that_hangs_is_ended_and_tried_again(self) -> None:
        self.plan("installer", "hang")
        self.start(waits={"INSTALL_TIMEOUT": 0.2})

        self.wait_for_event(GATEWAY_STARTED)
        self.assertEqual(self.count(INSTALLER_STARTED), 2)

    def test_a_gateway_that_fails_is_started_again(self) -> None:
        self.install_launcher()
        self.plan("kirocrew", "exit 1", "exit 3")
        self.start()

        self.wait_for_event(GATEWAY_STARTED, times=3)
        self.assertEqual(self.count("server stopped"), 0)

    def test_a_gateway_that_keeps_failing_is_started_at_a_slowing_pace_up_to_a_cap(self) -> None:
        self.install_launcher()
        self.plan("kirocrew", *["exit 1"] * 12)
        self.start(waits={"DELAY_CAP": 0.8})
        self.wait_for_event(GATEWAY_STARTED, times=7)
        seventh = time.monotonic()
        self.wait_for_event(GATEWAY_STARTED, times=8)
        waited = time.monotonic() - seventh

        # The waits double from 0.05 seconds and reach the cap at the fifth: a wait that did not grow
        # would still last 0.05 seconds here, and one without a cap 3.2 seconds.
        self.assertGreater(waited, 0.5)
        self.assertLess(waited, 2.0)

    def test_the_pace_starts_over_after_a_gateway_ran_steadily(self) -> None:
        self.install_launcher()
        self.plan("kirocrew", "exit 1", "exit 1", "exit 1", "exit 1", "stay 0.5")
        self.start()
        self.wait_for_event("kirocrew ended")
        ended = time.monotonic()

        self.wait_for_event(GATEWAY_STARTED, times=6)
        # The wait had reached its cap of 0.4 seconds before the steady run.
        self.assertLess(time.monotonic() - ended, 0.3)

    def test_after_the_gateway_ended_as_asked_another_one_gets_the_time_to_answer(self) -> None:
        """`kirocrew restart` ends the gateway with status 0, then starts one that answers seconds later."""
        self.install_launcher()
        self.plan("kirocrew", "exit 0")
        self.start()
        self.wait_for_event(GATEWAY_STARTED)

        time.sleep(0.3)
        self.assertEqual(self.count(GATEWAY_STARTED), 1)
        self.wait_for_event(GATEWAY_STARTED, times=2)

    def test_a_gateway_that_took_over_is_left_to_run_and_replaced_once_it_is_gone(self) -> None:
        self.install_launcher()
        self.plan("kirocrew", "exit 0")
        self.start()
        self.wait_for_event(GATEWAY_STARTED)
        with socket.socket() as other_gateway:
            other_gateway.bind(("127.0.0.1", self.port))
            other_gateway.listen()
            time.sleep(1.0)
            self.assertEqual(self.count(GATEWAY_STARTED), 1)

        # The one that took over may have been restarted the same way: its successor gets the same time.
        time.sleep(0.3)
        self.assertEqual(self.count(GATEWAY_STARTED), 1)
        self.wait_for_event(GATEWAY_STARTED, times=2)

    def test_a_stop_ends_both_programs_and_waits_for_the_gateway(self) -> None:
        self.install_launcher()
        self.start()
        self.wait_for_event(GATEWAY_STARTED)
        assert self.process is not None
        self.process.send_signal(signal.SIGTERM)

        self.assertEqual(self.exit_status(), 0)
        self.assertEqual(self.count(GATEWAY_STOPPED), 1)
        self.assertEqual(self.count("server stopped"), 1)

    def test_a_stop_asks_a_gateway_that_took_over_to_end_and_waits_for_it(self) -> None:
        """`kirocrew stop` returns once it has asked; the gateway answers until it has ended its sessions."""
        self.install_launcher()
        with socket.socket() as other_gateway:
            other_gateway.bind(("127.0.0.1", self.port))
            other_gateway.listen()
            self.start()
            self.wait_for_event(SERVER_STARTED)
            self.wait_for(lambda: "another gateway answers" in self.output_so_far(), "leaving the other gateway")
            assert self.process is not None
            self.process.send_signal(signal.SIGTERM)

            self.wait_for_event("kirocrew started stop")
            time.sleep(0.2)
            self.assertIsNone(self.process.poll())
        self.assertEqual(self.exit_status(), 0)
        self.assertEqual(self.count(GATEWAY_STARTED), 0)
        self.assertEqual(self.count("server stopped"), 1)

    def test_a_stop_during_the_install_ends_the_installer(self) -> None:
        self.plan("installer", "hang")
        self.start()
        self.wait_for_event(SERVER_STARTED)
        self.wait_for_event("installer pid")
        assert self.process is not None
        self.process.send_signal(signal.SIGTERM)

        self.assertEqual(self.exit_status(), 0)
        self.assertEqual(self.count("server stopped"), 1)
        self.assertEqual(self.count(GATEWAY_STARTED), 0)
        installer_pid = int(next(e for e in self.events() if e.startswith("installer pid")).split()[-1])
        with self.assertRaises(ProcessLookupError):
            os.kill(installer_pid, 0)

    def test_ssh_server_ending_ends_the_script_with_its_status(self) -> None:
        self.install_launcher()
        self.start()
        self.wait_for_event(GATEWAY_STARTED)
        (self.fake / "server-exit").write_text("7")

        self.assertEqual(self.exit_status(), 7)
        self.assertEqual(self.count(GATEWAY_STOPPED), 1)

    def test_a_signal_the_gateway_sends_its_process_group_does_not_reach_the_ssh_server(self) -> None:
        self.install_launcher()
        self.plan("kirocrew", "group")
        self.start()

        self.wait_for_event(GATEWAY_STARTED, times=2)
        self.assertEqual(self.count(GATEWAY_STOPPED), 1)
        self.assertEqual(self.count("server stopped"), 0)
        assert self.process is not None
        self.assertIsNone(self.process.poll())

    def test_a_launcher_that_cannot_run_leaves_the_ssh_server_running(self) -> None:
        self.launcher.parent.mkdir(parents=True)
        self.launcher.write_text("#!/nonexistent/interpreter\n")
        self.launcher.chmod(0o755)
        self.start()
        self.wait_for_event(SERVER_STARTED)
        self.wait_for(lambda: "could not run" in self.output_so_far(), "the report of the launcher")

        assert self.process is not None
        self.assertIsNone(self.process.poll())
        self.assertEqual(self.count("server stopped"), 0)

    def test_both_programs_start_with_sigint_at_its_default(self) -> None:
        """An ignored SIGINT is inherited: Ctrl-C would do nothing in the terminals the SSH server opens."""
        self.install_launcher()
        self.start()
        self.wait_for_event("kirocrew core")
        self.wait_for_event("server core")

        self.assertEqual(self.count("server ignores sigint"), 0)
        self.assertEqual(self.count("kirocrew ignores sigint"), 0)

    def test_both_programs_find_the_launcher_on_their_path(self) -> None:
        self.install_launcher()
        self.start()
        self.wait_for_event("kirocrew path")

        self.assertIn(f"server path {self.launcher.parent}", self.events())
        self.assertIn(f"kirocrew path {self.launcher.parent}", self.events())

    def test_both_programs_start_without_core_dumps(self) -> None:
        """`kirocrew restart` starts its gateway from a session of the SSH server, with that session's limits."""
        hard = resource.getrlimit(resource.RLIMIT_CORE)[1]
        if hard == 0:
            self.skipTest("this account cannot raise its core dump limit")
        self.install_launcher()
        self.start(preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_CORE, (hard, hard)))
        self.wait_for_event("kirocrew core")

        self.assertIn("server core 0", self.events())
        self.assertIn("kirocrew core 0", self.events())

    def test_without_a_command_it_explains_its_usage(self) -> None:
        self.start(command=[])

        self.assertEqual(self.exit_status(), 2)
        self.assertIn("usage: kirocrew-start.py", self.output_so_far())
        self.assertEqual(self.events(), [])
