#!/usr/local/bin/python3 -I
"""Start a Kiro Crew card: the SSH server, and beside it the Kiro Crew gateway.

Usage, as the child of tini: kirocrew-start.py <SSH server command>

The desktop app reaches the gateway on the pod's loopback interface through an SSH port forward.
Kiro Crew lives on the home volume, not in the image: a start that finds none there installs the
release the image pins (kirocrew-install), and any other start runs what the volume holds, since
Kiro Crew updates itself and the desktop app updates the copy it connects to.

The SSH server starts first, so the workspace is reachable while Kiro Crew installs and when the
install fails. Then one gateway is kept running. `kirocrew restart`, which the desktop app runs
after an update, ends the running gateway and starts another one that is no child of this script:
the script leaves another gateway to run, and starts one again once none answers.

A stop of the container ends the gateway and the SSH server and waits for them. The SSH server
ending by itself ends the container with the server's exit status.
"""

import contextlib
import json
import os
import resource
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

LAUNCHER = Path.home() / ".local" / "bin" / "kirocrew"
INSTALL_COMMAND = ["kirocrew-install"]
GATEWAY_COMMAND = [str(LAUNCHER), "gateway"]
STOP_COMMAND = [str(LAUNCHER), "stop"]
REMOTE_CONTROL_STATUS_COMMAND = [str(LAUNCHER), "remote-control", "status", "--json"]
REMOTE_CONTROL_OFF_COMMAND = [str(LAUNCHER), "remote-control", "off"]
DEFAULT_PORT = 5476

# Seconds before a gateway that failed is started again: doubles up to the cap, and starts over
# after a run of STEADY_RUN.
DELAY_START = 1.0
DELAY_CAP = 60.0
STEADY_RUN = 60.0
# After a gateway is gone without a failure, the time another one gets to answer: the one that
# `kirocrew restart` starts holds Kiro Crew's lock at once and answers on the port seconds later.
HANDOVER_WAIT = 30.0
# How often the port is checked again while another gateway answers on it.
PORT_RECHECK = 5.0
# An install takes about a minute; its downloads have no timeout of their own.
INSTALL_TIMEOUT = 900.0
# How long a program gets to end after it is asked to; the SSH server drains as long.
STOP_WAIT = 20.0
POLL = 0.2


def log(message: str) -> None:
    # No square brackets: `jd server logs` prints through a console that reads them as markup.
    print(f"kirocrew-start: {message}", flush=True)


def gateway_port() -> int:
    """KIROCREW_PORT, which every `kirocrew` command reads before its settings, else the default."""
    with contextlib.suppress(KeyError, ValueError):
        port = int(os.environ["KIROCREW_PORT"])
        if 0 < port < 65536:
            return port
    return DEFAULT_PORT


def port_answers(port: int) -> bool:
    with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", port), timeout=1):
        return True
    return False


def signal_group(child: subprocess.Popen[bytes], signum: int) -> None:
    """Signal a child that has not been waited for, and the rest of the process group it leads."""
    # macOS refuses the group of a leader that has ended, where Linux signals nothing.
    with contextlib.suppress(PermissionError):
        os.killpg(child.pid, signum)


def end(child: subprocess.Popen[bytes]) -> None:
    """End a program and its process group: SIGTERM, then SIGKILL if it outlasts STOP_WAIT."""
    signal_group(child, signal.SIGTERM)
    try:
        child.wait(STOP_WAIT)
    except subprocess.TimeoutExpired:
        signal_group(child, signal.SIGKILL)
        child.wait()


def run_launcher(command: list[str], capture_output: bool = False) -> subprocess.CompletedProcess[str] | None:
    """Run a `kirocrew` command to its end; None if it cannot run or outlasts STOP_WAIT."""
    try:
        return subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=capture_output,
            text=True,
            check=False,
            timeout=STOP_WAIT,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def remote_control_kept_off(new_install: bool) -> bool:
    """Store Remote Control as off where nobody chose its setting; False if that could not be stored.

    Left to its default, Kiro Crew hosts a gateway on the Kiro relay once its user signs in with a
    company account, and that account then reaches the gateway past the deployment's own sign-in.
    """
    status = run_launcher(REMOTE_CONTROL_STATUS_COMMAND, capture_output=True)
    try:
        on_by_default = json.loads(status.stdout)["by_default"] if status else None
    except (ValueError, KeyError, TypeError):
        on_by_default = None
    if on_by_default is None:
        if not new_install:
            log("could not read whether Remote Control is on by default, leaving its setting as stored")
            return True
        # Nobody chose a setting yet on a volume this run installed Kiro Crew onto.
        on_by_default = True
    if not on_by_default:
        return True
    stored = run_launcher(REMOTE_CONTROL_OFF_COMMAND)
    return stored is not None and stored.returncode == 0


class Gateway:
    """Keeps Kiro Crew installed on the home volume and one gateway running."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.child: subprocess.Popen[bytes] | None = None
        self.installing = False
        # Whether this run has found Kiro Crew on the volume, installed it there itself, and
        # settled Remote Control's default.
        self.installed = False
        self.new_install = False
        self.remote_control_settled = False
        # Whether a gateway this script did not start answered at the last look.
        self.another_gateway = False
        self.started = 0.0
        self.delay = DELAY_START
        self.next_attempt = 0.0

    def spawn(self, command: list[str]) -> None:
        # A session of its own: a signal the program sends to its process group reaches neither
        # the SSH server nor this script.
        try:
            self.child = subprocess.Popen(command, stdin=subprocess.DEVNULL, start_new_session=True)
        except OSError as error:
            log(f"could not run {command[0]} ({error.strerror or error}), trying again in {self.delay:g}s")
            self.retry_later()
            return
        self.started = time.monotonic()

    def retry_later(self) -> None:
        self.next_attempt = time.monotonic() + self.delay
        self.delay = min(self.delay * 2, DELAY_CAP)

    def await_successor(self, what: str) -> None:
        log(f"{what}, starting one in {HANDOVER_WAIT:g}s unless another answers by then")
        self.next_attempt = time.monotonic() + HANDOVER_WAIT

    def tick(self) -> None:
        """Take the next step: note a program that ended, or start the installer or the gateway."""
        if self.child is not None:
            self.check_child(self.child)
        elif time.monotonic() >= self.next_attempt:
            self.start_next()

    def check_child(self, child: subprocess.Popen[bytes]) -> None:
        status = child.poll()
        ran = time.monotonic() - self.started
        if status is None:
            if not self.installing or ran <= INSTALL_TIMEOUT:
                return
            log(f"the installer did not finish in {INSTALL_TIMEOUT:g}s, ending it")
            end(child)
            status = child.returncode
        self.child = None
        if self.installing:
            # The launcher decides: the installer also ends with a failure once Kiro Crew is in place.
            if os.access(LAUNCHER, os.X_OK):
                log("Kiro Crew is installed")
                self.new_install = True
            else:
                log(f"the installer ended with status {status}, trying again in {self.delay:g}s")
                self.retry_later()
            return
        if ran >= STEADY_RUN:
            self.delay = DELAY_START
        if status == 0:
            self.await_successor("the gateway ended as asked")
        else:
            log(f"the gateway ended with status {status}, starting it again in {self.delay:g}s")
            self.retry_later()

    def start_next(self) -> None:
        self.installing = not self.installed and not os.access(LAUNCHER, os.X_OK)
        if self.installing:
            log("installing Kiro Crew onto the home volume")
            self.spawn(INSTALL_COMMAND)
            return
        # Never again in this run: a rerun of Kiro Crew's installer leaves the launcher dangling
        # while it rebuilds the install.
        self.installed = True
        if not self.remote_control_settled:
            if not remote_control_kept_off(self.new_install):
                log(f"could not store Remote Control as off, trying again in {self.delay:g}s")
                self.retry_later()
                return
            self.remote_control_settled = True
        if port_answers(self.port):
            if not self.another_gateway:
                log(f"another gateway answers on port {self.port}, leaving it to run")
            self.another_gateway = True
            self.next_attempt = time.monotonic() + PORT_RECHECK
        elif self.another_gateway:
            # It may have ended the way the one before it did, with its own successor on the way.
            self.another_gateway = False
            self.await_successor("that gateway no longer answers")
        else:
            log("starting the gateway")
            self.spawn(GATEWAY_COMMAND)

    def stop(self) -> None:
        """End the installer or the gateway, whoever started it, within STOP_WAIT."""
        if self.child is not None:
            end(self.child)
            self.child = None
        elif port_answers(self.port):
            # Another gateway is no child of this script: `kirocrew stop` asks it to end, and
            # returns before it has.
            deadline = time.monotonic() + STOP_WAIT
            run_launcher(STOP_COMMAND)
            while port_answers(self.port) and time.monotonic() < deadline:
                time.sleep(POLL)


def main(server_command: list[str]) -> int:
    if not server_command:
        print("usage: kirocrew-start.py <SSH server command>", file=sys.stderr)
        return 2

    stopping = False

    def stop(signum: int, frame: object) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    # One port for every gateway of the workspace, the one `kirocrew restart` starts from a
    # terminal included, whatever port its settings name.
    port = gateway_port()
    os.environ["KIROCREW_PORT"] = str(port)
    # Where the installer links the launcher: the gateway and the terminals find `kirocrew` there.
    os.environ["PATH"] = f"{LAUNCHER.parent}{os.pathsep}{os.environ.get('PATH', '')}"
    # No core dumps unless a terminal asks for them, as in Kiro Crew's own service unit: the nodes
    # pipe dumps to a collector, which holds a crashed gateway of several gigabytes for minutes.
    resource.setrlimit(resource.RLIMIT_CORE, (0, resource.getrlimit(resource.RLIMIT_CORE)[1]))
    server = subprocess.Popen(server_command, stdin=subprocess.DEVNULL)
    gateway = Gateway(port)
    while not stopping and server.poll() is None:
        gateway.tick()
        time.sleep(POLL)

    if stopping:
        log("stopping the gateway and the SSH server")
        server.terminate()
    else:
        log(f"the SSH server ended with status {server.returncode}, stopping the gateway")
    gateway.stop()
    status = server.wait()
    if stopping:
        return 0
    # A program ended by a signal reports it the way a shell does.
    return status if status >= 0 else 128 - status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
