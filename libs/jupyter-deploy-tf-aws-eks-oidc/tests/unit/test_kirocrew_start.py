"""The start script of a Kiro Crew card, run against stand-ins for the SSH server, the installer and the gateway."""

import contextlib
import json
import os
import re
import resource
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable, Generator
from pathlib import Path

from jupyter_deploy_tf_aws_eks_oidc.template import TEMPLATE_PATH

SCRIPT = TEMPLATE_PATH / "applications" / "vscode" / "kirocrew-start.py"

# Runs the script with its waits shortened, so a restart takes milliseconds instead of seconds, and with
# a default port of the test's own: a developer's machine may run a real gateway on Kiro Crew's.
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
# STEADY_RUN stays long, so a stand-in that is slow to start on a loaded machine never counts as a steady run.
WAITS = {
    "POLL": 0.01,
    "DELAY_START": 0.05,
    "DELAY_CAP": 0.4,
    "STEADY_RUN": 60.0,
    "HANDOVER_WAIT": 1.0,
    "PORT_RECHECK": 0.05,
    "INSTALL_TIMEOUT": 30.0,
    "STOP_WAIT": 5.0,
}

# Every stand-in appends what happens to it to one file, and ends when the test removes that file.
STAND_IN_HEAD = """#!/bin/bash
record() { echo "$NAME $*" >> "$FAKE_DIR/events"; }
alive() { [ -e "$FAKE_DIR/events" ]; }
hang() { while alive; do sleep 0.02; done; }
# Seconds since the file was last touched, read from one clock whoever touched it.
seconds_since() {
    "$FAKE_PYTHON" -c 'import os, sys, time; print(f"{time.time() - os.stat(sys.argv[1]).st_mtime:.3f}")' "$1"
}
# One step per run, read from the named plan file; empty once the plan is used up.
next_step() {
    local plan="$FAKE_DIR/$1-plan"
    [ -s "$plan" ] || return 0
    head -n 1 "$plan"
    tail -n +2 "$plan" > "$plan.rest" && mv "$plan.rest" "$plan"
}
# What the program inherited from the script: the first PATH entry, the port, the core dump limit and,
# when the test asks, how it treats SIGINT (a program hands an ignored signal down to all it starts).
report_inherited() {
    record "path ${PATH%%:*}"
    record "port $KIROCREW_PORT"
    record "core $(ulimit -c)"
    [ -z "${FAKE_REPORT_SIGINT:-}" ] || record "sigint $("$FAKE_PYTHON" -c '
import signal
print("ignored" if signal.getsignal(signal.SIGINT) == signal.SIG_IGN else "default")')"
}
"""

# Stands in for the SSH server: runs until a stop, which it reports with status 3, or ends with the status
# in the server-exit file.
FAKE_SERVER = (
    STAND_IN_HEAD
    + """NAME=server
trap 'record stopped; exit 3' TERM
record "started $*"
record "pid $$"
report_inherited
while alive; do
    [ ! -f "$FAKE_DIR/server-exit" ] || exit "$(cat "$FAKE_DIR/server-exit")"
    sleep 0.02
done
"""
)

# Stands in for kirocrew-install. Steps: fail; nothing (ends with status 0, installs nothing); hang (until
# asked to end); stubborn (does not end when asked, nor does the program it started); "exit <status>"
# (installs, then ends with that status). Without a step it installs.
FAKE_INSTALLER = (
    STAND_IN_HEAD
    + """NAME=installer
trap 'record stopped; exit 143' TERM
step=$(next_step installer)
record "started $step"
case "$step" in
    fail) exit 1 ;;
    nothing) exit 0 ;;
    hang)
        record "pid $$"
        hang
        exit 0 ;;
    stubborn)
        trap '' TERM
        sleep 60 &
        record "child $!"
        record "pid $$"
        hang
        exit 0 ;;
esac
mkdir -p "$HOME/.local/bin"
cp "$FAKE_DIR/launcher" "$HOME/.local/bin/kirocrew"
case "$step" in exit*) exit "${step#exit }" ;; esac
"""
)

# Stands in for the kirocrew launcher.
# `remote-control status --json` answers from the remote-control file, and as a fresh install without one.
# `remote-control off` stores the answer of a setting that is off. `stop` only records the call.
# Each of the three follows the steps of its plan: fail, hang.
# The gateway follows its own: "exit <status>", "stay <seconds> <status>" (a run of that length), group
# (signals its own process group), stubborn (does not end when asked). Without a step it runs until it is
# asked to end, which takes it a moment. A gateway touches the gateway-ended file before it ends, and one
# that starts later records how long after that it did.
FAKE_LAUNCHER = (
    STAND_IN_HEAD
    + """NAME=kirocrew
follow() { case "$(next_step "$1")" in fail) exit 1 ;; hang) hang ;; esac; }
case "$1 $2" in
    "remote-control status")
        follow status
        cat "$FAKE_DIR/remote-control" 2>/dev/null || echo '{"requested": true, "locked": false, "by_default": true}'
        exit 0 ;;
    "remote-control off")
        record "started remote-control off"
        follow remote-control
        echo '{"requested": false, "locked": false, "by_default": false}' > "$FAKE_DIR/remote-control"
        exit 0 ;;
    "stop ")
        record "started stop"
        follow stop
        exit 0 ;;
esac
step=$(next_step kirocrew)
ended() { touch "$FAKE_DIR/gateway-ended"; }
trap 'sleep 0.2; record stopped; ended; exit 0' TERM
record "started $*"
record "pid $$"
[ ! -e "$FAKE_DIR/gateway-ended" ] || record "after $(seconds_since "$FAKE_DIR/gateway-ended")"
report_inherited
case "$step" in
    exit*) ended; exit "${step#exit }" ;;
    stay*) set -- $step; sleep "$2"; ended; exit "$3" ;;
    group) kill -TERM 0 ;;
    stubborn) trap '' TERM; record "ignores a stop" ;;
esac
hang
"""
)

SERVER_STARTED = "server started --port 2222"
SERVER_STOPPED = "server stopped"
GATEWAY_STARTED = "kirocrew started gateway"
GATEWAY_STOPPED = "kirocrew stopped"
INSTALLER_STARTED = "installer started "
INSTALLER_STOPPED = "installer stopped"
REMOTE_CONTROL_OFF = "kirocrew started remote-control off"
STOP_ASKED = "kirocrew started stop"
ANOTHER_GATEWAY_ANSWERS = "another gateway answers"


class TestKirocrewStart(unittest.TestCase):
    """What a Kiro Crew card runs: the SSH server at once, Kiro Crew installed once, one gateway kept running."""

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
        self.port = self.free_port()
        self.process: subprocess.Popen[bytes] | None = None

    def tearDown(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.kill()
            self.process.wait()
        # Removes the events file, which ends every stand-in still running.
        self.tmp.cleanup()

    @staticmethod
    def free_port() -> int:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port: int = probe.getsockname()[1]
            return port

    def start(
        self,
        *,
        waits: dict[str, float] | None = None,
        command: list[str] | None = None,
        env: dict[str, str] | None = None,
        preexec_fn: Callable[[], None] | None = None,
    ) -> None:
        constants = {**WAITS, "DEFAULT_PORT": self.port, **(waits or {})}
        with self.output_file.open("a") as output:
            # -B: loading the script must not leave bytecode in the image's build directory.
            self.process = subprocess.Popen(
                [sys.executable, "-I", "-B", "-c", RUN_SCRIPT, str(SCRIPT), json.dumps(constants)]
                + (["fake-server", "--port", "2222"] if command is None else command),
                env={
                    "HOME": str(self.home),
                    "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
                    "FAKE_DIR": str(self.fake),
                    "FAKE_PYTHON": sys.executable,
                    **(env or {}),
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

    @contextlib.contextmanager
    def another_gateway(self) -> Generator[None, None, None]:
        """A gateway the script did not start answers on the port, as the one of `kirocrew restart` does."""
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", self.port))
            listener.listen()

            def answer() -> None:
                with contextlib.suppress(OSError):
                    while True:
                        listener.accept()[0].close()

            threading.Thread(target=answer, daemon=True).start()
            yield

    def events(self) -> list[str]:
        return self.events_file.read_text().splitlines()

    def count(self, event: str) -> int:
        return sum(1 for line in self.events() if line.startswith(event))

    def pid_of(self, stand_in: str, what: str = "pid") -> int:
        return int(next(e for e in reversed(self.events()) if e.startswith(f"{stand_in} {what} ")).split()[-1])

    def output(self) -> str:
        return self.output_file.read_text()

    def announced_waits(self, before: str) -> list[float]:
        """The waits the script announced before `starting it again` (a gateway) or `trying again` (the rest)."""
        return [float(wait) for wait in re.findall(rf"{before} in ([0-9.]+)s", self.output())]

    def wait_for(self, condition: Callable[[], bool], what: str, timeout: float = 10.0) -> None:
        deadline = time.monotonic() + timeout
        while not condition():
            if time.monotonic() > deadline:
                self.fail(f"{what} did not happen; events: {self.events()}; output: {self.output()}")
            time.sleep(0.01)

    def wait_for_event(self, event: str, times: int = 1) -> None:
        self.wait_for(lambda: self.count(event) >= times, f"{times} x {event!r}")

    def seconds_before_the_next_gateway(self) -> float:
        """How long after the gateway-ended file was last touched the next gateway started.

        Measured by that gateway, so a slow machine lengthens it and never shortens it.
        """
        self.wait_for_event("kirocrew after ")
        return float(next(e for e in reversed(self.events()) if e.startswith("kirocrew after ")).split()[-1])

    def wait_for_output(self, text: str) -> None:
        self.wait_for(lambda: text in self.output(), f"the script saying {text!r}")

    def send(self, signum: int) -> None:
        assert self.process is not None
        self.process.send_signal(signum)

    def exit_status(self, timeout: float = 10.0) -> int:
        assert self.process is not None
        try:
            return self.process.wait(timeout)
        except subprocess.TimeoutExpired:
            self.fail(f"the script did not end; events: {self.events()}; output: {self.output()}")

    def assert_running(self) -> None:
        assert self.process is not None
        self.assertIsNone(self.process.poll(), self.output())

    def assert_gone(self, pid: int) -> None:
        def gone() -> bool:
            try:
                os.kill(pid, 0)
            except OSError:
                return True
            return False

        self.wait_for(gone, f"the end of process {pid}")

    def inherited_by_both(self, what: str, run: int = 1) -> str:
        """What the SSH server and the gateway of a run of the script both report having inherited."""
        reports = []
        for stand_in in ("server", "kirocrew"):
            self.wait_for_event(f"{stand_in} {what} ", times=run)
            reports.append([event for event in self.events() if event.startswith(f"{stand_in} {what} ")][run - 1])
        server, gateway = (report.split(" ", 2)[2] for report in reports)
        self.assertEqual(server, gateway)
        return gateway

    # ── Install ──────────────────────────────────────────────────────────────────────────────────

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

    def test_a_launcher_that_goes_away_later_is_not_installed_again(self) -> None:
        """A rerun of Kiro Crew's installer leaves the launcher dangling while it rebuilds the install."""
        self.install_launcher()
        self.start()
        self.wait_for_event("kirocrew pid")
        self.launcher.unlink()
        os.kill(self.pid_of("kirocrew"), signal.SIGKILL)

        self.wait_for(
            lambda: "could not run" in self.output() or self.count(INSTALLER_STARTED) > 0,
            "the next attempt to start the gateway",
        )
        self.assertEqual(self.count(INSTALLER_STARTED), 0)

    def test_an_install_that_leaves_no_launcher_is_tried_again_while_the_ssh_server_runs(self) -> None:
        self.plan("installer", "fail", "nothing")
        self.start()
        self.wait_for_event(GATEWAY_STARTED)

        self.assertEqual(self.count(INSTALLER_STARTED), 3)
        self.assertEqual(self.announced_waits("trying again"), [0.05, 0.1])
        self.assertEqual(self.count(SERVER_STOPPED), 0)
        self.assert_running()

    def test_an_installer_that_reports_a_failure_after_installing_is_not_run_again(self) -> None:
        """Kiro Crew's installer keeps the install and ends with status 3 on a host that cannot run its engine."""
        self.plan("installer", "exit 3")
        self.start()
        self.wait_for_event(GATEWAY_STARTED)

        self.assertEqual(self.count(INSTALLER_STARTED), 1)

    def test_an_install_that_hangs_is_asked_to_end_and_tried_again(self) -> None:
        """Kiro Crew's installer puts a half-built install back when it is asked to end, not when it is killed."""
        self.plan("installer", "hang")
        self.start(waits={"INSTALL_TIMEOUT": 3.0})

        self.wait_for_event(GATEWAY_STARTED)
        self.assertEqual(self.count(INSTALLER_STOPPED), 1)
        self.assertEqual(self.count(INSTALLER_STARTED), 2)

    def test_an_installer_that_does_not_end_when_asked_is_killed_with_what_it_started(self) -> None:
        self.plan("installer", "stubborn")
        self.start(waits={"INSTALL_TIMEOUT": 3.0, "STOP_WAIT": 0.3})

        self.wait_for_event(GATEWAY_STARTED)
        self.assert_gone(self.pid_of("installer"))
        self.assert_gone(self.pid_of("installer", "child"))

    # ── Remote Control ───────────────────────────────────────────────────────────────────────────

    def test_remote_control_is_stored_as_off_before_the_first_gateway_starts(self) -> None:
        """Left on by default, it lets a company account reach the gateway past the deployment's own sign-in."""
        self.start()
        self.wait_for_event(GATEWAY_STARTED)

        self.assertEqual(self.count(REMOTE_CONTROL_OFF), 1)
        self.assertLess(self.events().index(REMOTE_CONTROL_OFF), self.events().index(GATEWAY_STARTED))

    def test_remote_control_is_left_as_its_user_chose(self) -> None:
        self.install_launcher()
        (self.fake / "remote-control").write_text('{"requested": true, "locked": false, "by_default": false}')
        self.start()
        self.wait_for_event(GATEWAY_STARTED)

        self.assertEqual(self.count(REMOTE_CONTROL_OFF), 0)

    def test_no_gateway_starts_until_remote_control_is_stored_as_off(self) -> None:
        self.install_launcher()
        self.plan("remote-control", "fail", "hang")
        self.start(waits={"STOP_WAIT": 2.0})
        self.wait_for_event(GATEWAY_STARTED)

        events = self.events()
        asked = [position for position, event in enumerate(events) if event == REMOTE_CONTROL_OFF]
        self.assertEqual(len(asked), 3)
        self.assertGreater(events.index(GATEWAY_STARTED), asked[-1])
        self.assertEqual(self.announced_waits("trying again"), [0.05, 0.1])

    def test_a_setting_that_cannot_be_read_is_stored_as_off_after_a_new_install(self) -> None:
        """Nobody chose a setting yet, so the gateway starts once it is off, however many tries that takes."""
        (self.fake / "remote-control").write_text("no JSON")
        self.plan("remote-control", "fail")
        self.start()
        self.wait_for_event(GATEWAY_STARTED)

        events = self.events()
        asked = [position for position, event in enumerate(events) if event == REMOTE_CONTROL_OFF]
        self.assertEqual(len(asked), 2)
        self.assertGreater(events.index(GATEWAY_STARTED), asked[-1])

    def test_a_setting_that_cannot_be_read_is_left_as_stored_on_a_volume_that_holds_kiro_crew(self) -> None:
        """A later release of Kiro Crew may answer in another shape; what an earlier start stored stays."""
        self.install_launcher()
        for number, answer in enumerate(("no JSON", '{"requested": true}', "[]", "hang"), start=1):
            with self.subTest(answer=answer):
                (self.fake / "remote-control").write_text(answer)
                if answer == "hang":
                    self.plan("status", "hang")
                self.start(waits={"STOP_WAIT": 0.5})
                self.wait_for_event(GATEWAY_STARTED, times=number)

                self.assertEqual(self.count(REMOTE_CONTROL_OFF), 0)
                self.send(signal.SIGTERM)
                self.assertEqual(self.exit_status(), 0)

    # ── One gateway, kept running ────────────────────────────────────────────────────────────────

    def test_a_gateway_that_fails_is_started_again(self) -> None:
        self.install_launcher()
        self.plan("kirocrew", "exit 1", "exit 3")
        self.start()

        self.wait_for_event(GATEWAY_STARTED, times=3)
        self.assertEqual(self.count(SERVER_STOPPED), 0)

    def test_the_wait_before_a_gateway_is_started_again_doubles_up_to_a_cap(self) -> None:
        self.install_launcher()
        self.plan("kirocrew", *["exit 1"] * 5)
        self.start(waits={"DELAY_CAP": 0.2})
        self.wait_for_event(GATEWAY_STARTED, times=6)

        self.assertEqual(self.announced_waits("starting it again"), [0.05, 0.1, 0.2, 0.2, 0.2])

    def test_the_wait_starts_over_after_a_gateway_ran_steadily(self) -> None:
        """Whether the steady run ended with a failure or as asked."""
        self.install_launcher()
        self.plan("kirocrew", "exit 1", "exit 1", "stay 2.8 1", "exit 1", "stay 2.8 0", "exit 1")
        self.start(waits={"STEADY_RUN": 2.5, "HANDOVER_WAIT": 0.1})
        self.wait_for_event(GATEWAY_STARTED, times=7)

        self.assertEqual(self.announced_waits("starting it again"), [0.05, 0.1, 0.05, 0.1, 0.05])

    def test_a_gateway_is_started_again_only_after_the_announced_wait(self) -> None:
        self.install_launcher()
        self.plan("kirocrew", "exit 1")
        self.start(waits={"DELAY_START": 1.0, "DELAY_CAP": 1.0})

        self.assertGreaterEqual(self.seconds_before_the_next_gateway(), 1.0)
        self.assertEqual(self.announced_waits("starting it again"), [1.0])

    def test_after_the_gateway_ended_as_asked_another_one_gets_the_time_to_answer(self) -> None:
        """`kirocrew restart` ends the gateway with status 0, then starts one that answers seconds later."""
        self.install_launcher()
        self.plan("kirocrew", "exit 0")
        self.start()

        self.assertGreaterEqual(self.seconds_before_the_next_gateway(), WAITS["HANDOVER_WAIT"])
        self.assertIn("the gateway ended as asked", self.output())

    def test_another_gateway_is_left_to_run_and_replaced_once_it_is_gone(self) -> None:
        self.install_launcher()
        self.start()
        self.wait_for_event("kirocrew pid")
        with self.another_gateway():
            os.kill(self.pid_of("kirocrew"), signal.SIGTERM)
            self.wait_for_output(ANOTHER_GATEWAY_ANSWERS)
            time.sleep(0.5)
            self.assertEqual(self.count(GATEWAY_STARTED), 1)
            # Touched before that gateway goes, so the measured wait is never shorter than the real one.
            (self.fake / "gateway-ended").touch()

        # It may have been restarted the same way: its successor gets the same time to answer.
        self.assertGreaterEqual(self.seconds_before_the_next_gateway(), WAITS["HANDOVER_WAIT"])
        self.assertIn("that gateway no longer answers", self.output())
        self.assertEqual(self.count(GATEWAY_STARTED), 2)

    def test_a_gateway_may_run_for_longer_than_an_install_gets(self) -> None:
        self.install_launcher()
        self.start(waits={"INSTALL_TIMEOUT": 0.1})
        self.wait_for_event(GATEWAY_STARTED)

        time.sleep(0.7)
        self.assertEqual(self.count(GATEWAY_STOPPED), 0)
        self.assertEqual(self.count(GATEWAY_STARTED), 1)

    def test_a_signal_the_gateway_sends_its_process_group_does_not_reach_the_ssh_server(self) -> None:
        self.install_launcher()
        self.plan("kirocrew", "group")
        self.start(waits={"HANDOVER_WAIT": 0.1})

        self.wait_for_event(GATEWAY_STARTED, times=2)
        self.assertEqual(self.count(GATEWAY_STOPPED), 1)
        self.assertEqual(self.count(SERVER_STOPPED), 0)
        self.assert_running()

    def test_a_launcher_that_cannot_run_leaves_the_ssh_server_running(self) -> None:
        self.launcher.parent.mkdir(parents=True)
        self.launcher.write_text("#!/nonexistent/interpreter\n")
        self.launcher.chmod(0o755)
        self.start()
        self.wait_for_event(SERVER_STARTED)

        self.wait_for(lambda: self.output().count("could not run") >= 3, "three attempts to start the gateway")
        self.assertEqual(self.announced_waits("trying again")[:3], [0.05, 0.1, 0.2])
        self.assert_running()
        self.assertEqual(self.count(SERVER_STOPPED), 0)

    # ── Stop ─────────────────────────────────────────────────────────────────────────────────────

    def test_a_stop_ends_both_programs_and_waits_for_the_gateway(self) -> None:
        """The stop is no failure of the script, whatever status the SSH server ends with."""
        self.install_launcher()
        self.start()
        self.wait_for_event(GATEWAY_STARTED)
        self.send(signal.SIGTERM)

        self.assertEqual(self.exit_status(), 0)
        self.assertEqual(self.count(GATEWAY_STOPPED), 1)
        self.assertEqual(self.count(SERVER_STOPPED), 1)

    def test_an_interrupt_stops_it_the_same_way(self) -> None:
        self.install_launcher()
        self.start()
        self.wait_for_event(GATEWAY_STARTED)
        self.send(signal.SIGINT)

        self.assertEqual(self.exit_status(), 0)
        self.assertEqual(self.count(GATEWAY_STOPPED), 1)
        self.assertEqual(self.count(SERVER_STOPPED), 1)

    def test_a_stop_ends_a_gateway_that_does_not_end_when_asked(self) -> None:
        self.install_launcher()
        self.plan("kirocrew", "stubborn")
        self.start(waits={"STOP_WAIT": 0.3})
        self.wait_for_event("kirocrew ignores a stop")
        self.send(signal.SIGTERM)

        self.assertEqual(self.exit_status(), 0)
        self.assert_gone(self.pid_of("kirocrew"))

    def test_a_stop_during_the_install_asks_the_installer_to_end(self) -> None:
        self.plan("installer", "hang")
        self.start()
        self.wait_for_event(SERVER_STARTED)
        self.wait_for_event("installer pid")
        self.send(signal.SIGTERM)

        self.assertEqual(self.exit_status(), 0)
        self.assertEqual(self.count(INSTALLER_STOPPED), 1)
        self.assertEqual(self.count(SERVER_STOPPED), 1)
        self.assertEqual(self.count(GATEWAY_STARTED), 0)
        self.assert_gone(self.pid_of("installer"))

    def test_a_stop_asks_another_gateway_to_end_and_leaves_once_it_no_longer_answers(self) -> None:
        """`kirocrew stop` returns once it has asked; the gateway answers until it has ended its sessions."""
        self.install_launcher()
        with self.another_gateway():
            self.start(waits={"STOP_WAIT": 30.0})
            self.wait_for_output(ANOTHER_GATEWAY_ANSWERS)
            self.send(signal.SIGTERM)
            self.wait_for_event(STOP_ASKED)
            time.sleep(0.5)
            self.assert_running()

        self.assertEqual(self.exit_status(), 0)
        self.assertEqual(self.count(GATEWAY_STARTED), 0)
        self.assertEqual(self.count(SERVER_STOPPED), 1)

    def test_a_stop_gives_up_on_another_gateway_that_keeps_answering(self) -> None:
        self.install_launcher()
        with self.another_gateway():
            self.start(waits={"STOP_WAIT": 0.5})
            self.wait_for_output(ANOTHER_GATEWAY_ANSWERS)
            self.send(signal.SIGTERM)

            self.assertEqual(self.exit_status(), 0)

    def test_a_stop_gives_up_on_a_stop_command_that_hangs(self) -> None:
        self.install_launcher()
        self.plan("stop", "hang")
        with self.another_gateway():
            self.start(waits={"STOP_WAIT": 2.0})
            self.wait_for_output(ANOTHER_GATEWAY_ANSWERS)
            self.send(signal.SIGTERM)

            self.assertEqual(self.exit_status(), 0)
            self.assertEqual(self.count(STOP_ASKED), 1)

    def test_ssh_server_ending_ends_the_script_with_its_status(self) -> None:
        self.install_launcher()
        self.start()
        self.wait_for_event(GATEWAY_STARTED)
        (self.fake / "server-exit").write_text("7")

        self.assertEqual(self.exit_status(), 7)
        self.assertEqual(self.count(GATEWAY_STOPPED), 1)

    def test_ssh_server_ended_by_a_signal_ends_the_script_with_the_status_a_shell_gives_it(self) -> None:
        self.install_launcher()
        self.start()
        self.wait_for_event(GATEWAY_STARTED)
        os.kill(self.pid_of("server"), signal.SIGKILL)

        self.assertEqual(self.exit_status(), 128 + signal.SIGKILL)

    # ── What the programs inherit ────────────────────────────────────────────────────────────────

    def test_both_programs_start_with_sigint_at_its_default(self) -> None:
        """An ignored SIGINT is inherited: Ctrl-C would do nothing in the terminals the SSH server opens."""
        self.install_launcher()
        self.start(env={"FAKE_REPORT_SIGINT": "1"})

        self.assertEqual(self.inherited_by_both("sigint"), "default")

    def test_both_programs_find_the_launcher_on_their_path(self) -> None:
        self.install_launcher()
        self.start()

        self.assertEqual(self.inherited_by_both("path"), str(self.launcher.parent))

    def test_both_programs_start_without_core_dumps(self) -> None:
        """`kirocrew restart` starts its gateway from a session of the SSH server, with that session's limits."""
        hard = resource.getrlimit(resource.RLIMIT_CORE)[1]
        if hard == 0:
            self.skipTest("this account cannot raise its core dump limit")
        self.install_launcher()
        self.start(preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_CORE, (hard, hard)))

        self.assertEqual(self.inherited_by_both("core"), "0")

    def test_both_programs_get_the_port_that_is_set_or_else_the_default_one(self) -> None:
        """Every `kirocrew` command reads KIROCREW_PORT before its settings."""
        self.install_launcher()
        other = self.free_port()
        settings = ((None, self.port), ("ssh", self.port), ("0", self.port), ("65536", self.port), (str(other), other))
        for run, (setting, port) in enumerate(settings, start=1):
            with self.subTest(KIROCREW_PORT=setting):
                self.start(env=None if setting is None else {"KIROCREW_PORT": setting})

                self.assertEqual(self.inherited_by_both("port", run), str(port))
                self.send(signal.SIGTERM)
                self.assertEqual(self.exit_status(), 0)

    def test_without_a_command_it_explains_its_usage(self) -> None:
        self.start(command=[])

        self.assertEqual(self.exit_status(), 2)
        self.assertIn("usage: kirocrew-start.py", self.output())
        self.assertEqual(self.events(), [])
