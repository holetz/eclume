# ruff: noqa: INP001
"""Runs a command with the `eclume-test` services to itself: one session of the machine at a time.

`python3 server/tools/with_test_services.py <command> [argument ...]` takes a lock, brings up
`deploy/docker-compose.test.yml`, runs the command and takes the services down, also after a failed `up`,
Ctrl+C, SIGTERM or SIGHUP. Services it did not start belong to someone else: it refuses and leaves them alone.

The lock is the same file for every worktree, readable and writable by its owner only. It ends with the process,
so nobody ever removes it; a session that finds it taken waits, and says who holds it now and once a minute.

Exits with the command's code (128 + N when signal N ended it), 125 when the command never ran because of the
lock, Docker or the services, and 127 when there is no such command.
"""

from __future__ import annotations

import fcntl
import glob
import os
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from types import FrameType

ROOT = Path(__file__).resolve().parents[2]
LOCK = Path("/tmp/eclume-test.lock")  # noqa: S108  # the same for every worktree, HOME and TMPDIR
PROJECT = "eclume-test"
COMPOSE = ("docker", "compose", "-p", PROJECT, "-f", str(ROOT / "deploy/docker-compose.test.yml"))
CONTAINERS = (
    *("docker", "ps", "-a", "--filter", f"label=com.docker.compose.project={PROJECT}"),
    *("--format", '  {{.Names}} ({{.Status}}), from {{.Label "com.docker.compose.project.working_dir"}}'),
)
QUIET = 2.0  # seconds of silence for a holder that did not write who it is: a run writes it in less
REPEAT = 60.0
OWNER_ONLY = 0o600
NEVER_RAN = 125
NO_SUCH_COMMAND = 127


class RefusedError(Exception):
    """The command does not run, and nothing was started."""


def say(message: str) -> None:
    """Prints to stderr: stdout belongs to the command."""
    sys.stderr.write(f"with_test_services: {message}\n")


def holder(lock: int) -> str:
    """What the last run wrote in the lock file; empty once it took its services down."""
    return os.pread(lock, 4096, 0).decode(errors="replace").strip()


def holding(lock: int) -> dict[int, str]:
    """Processes that hold the lock now, by PID: only the ones this user may inspect, and none without /proc."""
    file = os.fstat(lock)
    found = {}
    for name in glob.iglob("/proc/[0-9]*/fd/*"):  # noqa: PTH207  # Path.glob stops at a process that ends meanwhile
        descriptor = Path(name)
        process = descriptor.parents[1]
        try:
            if not os.path.samestat(descriptor.stat(), file):
                continue
            # The kernel writes `lock:` for the open file that has it, also in a process that inherited it.
            if "\nlock:" in (process / "fdinfo" / descriptor.name).read_text(encoding="utf-8"):
                program = (process / "comm").read_text(encoding="utf-8", errors="replace").strip()
                found[int(process.name)] = f"PID {process.name} ({program}, in {(process / 'cwd').readlink()})"
        except OSError:  # it ended, or belongs to another user
            continue
    return found


def waiting_for(lock: int) -> str:
    """Who has the services, as far as the lock file and the system tell."""
    written, holders = holder(lock), holding(lock)
    message = f"waiting for the {PROJECT} services, "
    if written and (not holders or any(written.startswith(f"PID {pid},") for pid in holders)):
        message += f"in use by {written}"
    else:
        message += f"locked by a process that did not write who it is in {LOCK}"
        if written:
            message += f"\nThe run named there is gone: {written}"
    if holders:
        return f"{message}\nHeld now by {', '.join(holders.values())}"
    return f"{message}\nTo see who holds it: sudo lsof {LOCK}"


def open_lock() -> int:
    """Descriptor of the lock file, which has to be this user's own; nobody else may open it from here on."""
    try:
        lock = os.open(LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, OWNER_ONLY)
    except OSError as error:
        raise RefusedError(f"cannot open the lock {LOCK}: {why_not(error)}") from error
    file = os.fstat(lock)
    if file.st_uid != os.geteuid():
        raise RefusedError(f"cannot use the lock {LOCK}: {belongs_to(file.st_uid)}")
    if stat.S_IMODE(file.st_mode) != OWNER_ONLY:  # an older copy of this script made it; who holds it keeps it
        os.fchmod(lock, OWNER_ONLY)
    return lock


def why_not(error: OSError) -> str:
    """Reason the lock file did not open, by what is in its place."""
    try:
        file = os.lstat(LOCK)
    except OSError:
        return str(error.strerror)
    if stat.S_ISLNK(file.st_mode):
        return "it is a symbolic link, which this script never makes"
    if file.st_uid != os.geteuid():
        return belongs_to(file.st_uid)
    return str(error.strerror)


def belongs_to(uid: int) -> str:
    """Refusal of a file of another user, whose run may be using it."""
    return f"it belongs to another user (uid {uid}); only they can remove it, when no run is using it"


def take_lock() -> int:
    """Descriptor of the lock file, locked; says who holds it while it waits."""
    lock = open_lock()
    told, next_time = "", time.monotonic() + QUIET
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            current = holder(lock)
            if (current and current != told) or time.monotonic() >= next_time:
                say(waiting_for(lock))
                told, next_time = current, time.monotonic() + REPEAT
            time.sleep(0.5)
        else:
            return lock


def refuse_services_of_others(lock: int) -> None:
    """Refuses when the project has any container: under the lock, none is ours."""
    try:
        listed = subprocess.run(CONTAINERS, capture_output=True, text=True, check=False)  # noqa: S603
    except OSError as error:
        raise RefusedError(f"cannot run docker: {error.strerror}") from error
    if listed.returncode:
        raise RefusedError(f"docker does not answer: {listed.stderr.strip()}")
    if not listed.stdout.strip():
        return
    message = f"{PROJECT} is already up and this run did not start it:\n{listed.stdout.rstrip()}\n"
    if last := holder(lock):
        message += (
            f"The last run of this script ended without taking its services down: {last}\n"
            f"If these are its, take them down: {shlex.join((*COMPOSE, 'down', '-v'))}"
        )
    else:
        message += "Whoever started it takes it down."
    raise RefusedError(message)


def in_foreground() -> bool:
    """Whether a Ctrl+C in the terminal reaches this process, and so the command too."""
    try:
        terminal = os.open("/dev/tty", os.O_RDONLY | os.O_NOCTTY)
    except OSError:
        return False
    try:
        return os.tcgetpgrp(terminal) == os.getpgrp()
    except OSError:
        return False
    finally:
        os.close(terminal)


class Runner:
    """Runs one process at a time and passes it the signals that ask this one to stop."""

    def __init__(self) -> None:
        """Nothing running and no signal received."""
        self.child: subprocess.Popen[bytes] | None = None
        self.stopped_by = 0

    def stop(self, number: int, _frame: FrameType | None) -> None:
        """Signal handler: whoever is waiting for the child then goes on to take the services down."""
        self.stopped_by = number
        if self.child and not (number == signal.SIGINT and in_foreground()):
            self.child.send_signal(number)

    def run(self, command: tuple[str, ...], keep: tuple[int, ...] = ()) -> int:
        """Exit code of the command, which does not start after a signal. `keep`: descriptors it inherits."""
        if self.stopped_by:
            return 128 + self.stopped_by
        self.child = subprocess.Popen(command, pass_fds=keep)  # noqa: S603
        if self.stopped_by:  # it arrived while the process was starting
            self.child.send_signal(self.stopped_by)
        code = self.child.wait()
        self.child = None
        return code if code >= 0 else 128 - code


def take_down(lock: int) -> None:
    """Removes the services, in a session of its own so that another Ctrl+C does not cut it short."""
    down = (*COMPOSE, "down", "-v")
    code = subprocess.run(down, check=False, start_new_session=True, pass_fds=(lock,)).returncode  # noqa: S603
    if code:
        say(f"the services were NOT taken down (exit {code}); run: {shlex.join(down)}")
    else:
        os.ftruncate(lock, 0)


def with_services(command: tuple[str, ...]) -> int:
    """Exit code of the command, run between the `up` and the `down`."""
    lock = take_lock()
    refuse_services_of_others(lock)
    runner = Runner()
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        if signal.getsignal(number) != signal.SIG_IGN:  # nohup, or a background job of a shell
            signal.signal(number, runner.stop)
    since = datetime.now().astimezone().isoformat(timespec="seconds")
    os.ftruncate(lock, 0)
    os.pwrite(lock, f"PID {os.getpid()}, since {since}, {ROOT}: {shlex.join(command)}\n".encode(), 0)
    try:
        # Compose inherits the lock: if this process is killed, the next session waits for it to end.
        code = runner.run((*COMPOSE, "up", "-d", "--wait"), keep=(lock,))
        if code and not runner.stopped_by:
            say(f"the services did not come up (exit {code}); the command did not run")
            return NEVER_RAN
        return runner.run(command)
    except OSError as error:
        say(f"cannot run {error.filename}: {error.strerror}")
        return NEVER_RAN
    finally:
        take_down(lock)


def main(arguments: list[str]) -> int:
    """Entry point."""
    if not arguments or arguments[0] in {"-h", "--help"}:
        (sys.stdout if arguments else sys.stderr).write(__doc__ or "")
        return 0 if arguments else NEVER_RAN
    if shutil.which(arguments[0]) is None:
        say(f"no such command: {arguments[0]}")
        return NO_SUCH_COMMAND
    if signal.getsignal(signal.SIGINT) == signal.default_int_handler:
        signal.signal(signal.SIGINT, signal.SIG_DFL)  # Ctrl+C while it waits: no traceback
    try:
        return with_services(tuple(arguments))
    except RefusedError as refusal:
        say(str(refusal))
        return NEVER_RAN


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
