#!/usr/local/bin/python3 -I
"""Start a Kiro Crew card: the SSH server, and beside it the Kiro Crew gateway.

Usage, as the child of tini: kirocrew-start.py <SSH server command>

The desktop app reaches the gateway on the pod's loopback interface through an SSH port forward.
Kiro Crew lives on the home volume, not in the image: the first start installs the release the
image pins (kirocrew-install), and later starts run what the volume holds, since the desktop app
updates the copy it connects to.

The SSH server starts first, so the workspace is reachable while Kiro Crew installs and when the
install fails. Then one gateway is kept running. `kirocrew restart`, which the desktop app runs
after an update, ends the running gateway and starts one of its own: this script leaves that one
alone, and starts a gateway again once none answers.

A stop of the container ends the gateway and the SSH server and waits for them. The SSH server
ending by itself ends the container with the server's exit status.
"""

import contextlib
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
DEFAULT_PORT = 5476

# Seconds before a gateway that failed is started again: doubles up to the cap, and starts over
# after a run of STEADY_RUN.
DELAY_START = 1.0
DELAY_CAP = 60.0
STEADY_RUN = 60.0
# After a gateway ended as asked, the time `kirocrew restart` gets to bring its own up: that one
# holds Kiro Crew's lock from its first second, and answers on the port only seconds later.
HANDOVER_WAIT = 30.0
# How often a port that a gateway of `kirocrew restart` answers on is checked again.
PORT_RECHECK = 5.0
# An install takes about a minute; its downloads have no timeout of their own.
INSTALL_TIMEOUT = 900.0
# How long a gateway of `kirocrew restart` gets to end at a stop; the SSH server drains as long.
STOP_WAIT = 20.0
POLL = 0.2


def log(message: str) -> None:
    print(f"[kirocrew-start] {message}", flush=True)


def gateway_port() -> int:
    """The port the gateway listens on: KIROCREW_PORT as the gateway reads it, else its default."""
    try:
        return int(os.environ["KIROCREW_PORT"])
    except (KeyError, ValueError):
        return DEFAULT_PORT


def port_answers(port: int) -> bool:
    with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", port), timeout=1):
        return True
    return False


def signal_group(child: subprocess.Popen[bytes], signum: int) -> None:
    """Signal a child and what it started; each child leads a process group of its own."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(child.pid, signum)


class Gateway:
    """Keeps Kiro Crew installed on the home volume and one gateway running."""

    def __init__(self) -> None:
        self.port = gateway_port()
        self.child: subprocess.Popen[bytes] | None = None
        self.installing = False
        self.started = 0.0
        self.delay = DELAY_START
        self.next_attempt = 0.0
        # Whether a gateway this script did not start answered at the last look.
        self.taken_over = False

    def installed(self) -> bool:
        return os.access(LAUNCHER, os.X_OK)

    def spawn(self, command: list[str]) -> None:
        # A session of its own: a signal the program sends to its process group reaches neither
        # the SSH server nor this script, and one signal here ends the program with its children.
        try:
            self.child = subprocess.Popen(command, stdin=subprocess.DEVNULL, start_new_session=True)
        except OSError as error:
            log(f"could not run {command[0]} ({error}), trying again in {self.delay:.0f}s")
            self.retry_later()
            return
        self.started = time.monotonic()

    def retry_later(self) -> None:
        self.next_attempt = time.monotonic() + self.delay
        self.delay = min(self.delay * 2, DELAY_CAP)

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
            if self.installing and ran > INSTALL_TIMEOUT:
                log(f"the installer did not finish in {INSTALL_TIMEOUT:.0f}s, ending it")
                signal_group(child, signal.SIGKILL)
            return
        self.child = None
        if self.installing:
            if self.installed():
                log("Kiro Crew is installed")
                self.delay = DELAY_START
            else:
                log(f"the installer ended with status {status}, trying again in {self.delay:.0f}s")
                self.retry_later()
        elif status == 0:
            log(f"the gateway ended as asked, starting one in {HANDOVER_WAIT:.0f}s unless another answers by then")
            self.next_attempt = time.monotonic() + HANDOVER_WAIT
        else:
            if ran >= STEADY_RUN:
                self.delay = DELAY_START
            log(f"the gateway ended with status {status}, starting it again in {self.delay:.0f}s")
            self.retry_later()

    def start_next(self) -> None:
        self.installing = not self.installed()
        if self.installing:
            log("installing Kiro Crew onto the home volume")
            self.spawn(INSTALL_COMMAND)
        elif port_answers(self.port):
            if not self.taken_over:
                log(f"another gateway answers on port {self.port}, leaving it to run")
            self.taken_over = True
            self.next_attempt = time.monotonic() + PORT_RECHECK
        elif self.taken_over:
            # It may have ended the way the one before it did, with its own successor on the way.
            log(f"that gateway no longer answers, starting one in {HANDOVER_WAIT:.0f}s unless another answers by then")
            self.taken_over = False
            self.next_attempt = time.monotonic() + HANDOVER_WAIT
        else:
            log("starting the gateway")
            self.spawn(GATEWAY_COMMAND)

    def stop(self) -> None:
        """End the installer, or the gateway, which gets the time to end its sessions."""
        if self.child is not None:
            if self.installing:
                signal_group(self.child, signal.SIGKILL)
            else:
                self.child.terminate()
            self.child.wait()
            self.child = None
        elif self.installed() and port_answers(self.port):
            # The gateway of `kirocrew restart` is no child of this script: ask it to end, which
            # `kirocrew stop` does without waiting for it.
            with contextlib.suppress(OSError):
                subprocess.run(STOP_COMMAND, stdin=subprocess.DEVNULL, check=False)
            deadline = time.monotonic() + STOP_WAIT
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

    # Where the installer links the launcher: the gateway and the terminals find `kirocrew` there.
    os.environ["PATH"] = f"{LAUNCHER.parent}{os.pathsep}{os.environ.get('PATH', '')}"
    # No core dumps unless a terminal asks for them, as in Kiro Crew's own service unit: the nodes
    # pipe dumps to a collector, and the dump of a gateway holding gigabytes keeps it from ending
    # for minutes. Set before the SSH server starts: `kirocrew restart` runs in its sessions.
    resource.setrlimit(resource.RLIMIT_CORE, (0, resource.getrlimit(resource.RLIMIT_CORE)[1]))
    server = subprocess.Popen(server_command, stdin=subprocess.DEVNULL)
    gateway = Gateway()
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
