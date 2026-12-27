"""`with_test_services.py` run for real, with `docker` replaced on the PATH: no container, no service.

The lock file is the test's own: the machine's may be held by a session that is using the services.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import pty
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

SCRIPT = Path(__file__).resolve().parents[1] / "tools/with_test_services.py"
# The script with another lock. On a terminal it is a session leader, which takes the terminal by opening it.
LAUNCHER = f"""
import importlib.util, os, pathlib, sys
spec = importlib.util.spec_from_file_location("with_test_services", {str(SCRIPT)!r})
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)
tool.LOCK = pathlib.Path(os.environ["STATE"], "lock")
tool.REPEAT = 1
if os.path.exists(os.environ["STATE"] + "/another-user"):
    os.geteuid = lambda: os.getuid() + 1
if os.isatty(0):
    os.close(os.open(os.ttyname(0), os.O_RDWR))
sys.exit(tool.main(sys.argv[1:]))
"""
# Logs each call; `containers` is what the project has. `<verb>-code` and `<verb>-seconds` change an answer.
DOCKER = r"""#!/bin/bash
verb="$1"
[[ "$1" != compose ]] || { verb="$6"; echo "$*" >> "$STATE/compose"; }
echo "$verb" >> "$STATE/calls"
[[ "$verb" != up ]] || echo "  eclume-test-postgres-1 (Up)" > "$STATE/containers"
sleep "$(cat "$STATE/$verb-seconds" 2>/dev/null || echo 0)"
[[ "$verb" != ps ]] || cat "$STATE/containers" 2>/dev/null
code="$(cat "$STATE/$verb-code" 2>/dev/null || echo 0)"
[[ "$verb" != down || "$code" != 0 ]] || rm -f "$STATE/containers"
echo "$verb ends" >> "$STATE/calls"
[[ "$code" == 0 ]] || echo "stub: $verb failed" >&2
exit "$code"
"""
WHOLE_RUN = ["ps", "ps ends", "up", "up ends", "command", "down", "down ends"]
WAIT = 20


def _until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + WAIT
    while not condition():
        assert time.monotonic() < deadline, "it did not happen in time"
        time.sleep(0.02)


@dataclass
class Host:
    """A machine whose `docker` is the stub, and the runs started on it."""

    state: Path
    runs: list[subprocess.Popen[str]] = field(default_factory=list)

    def start(self, *command: str, stdin: int = subprocess.DEVNULL) -> subprocess.Popen[str]:
        """The script with this command, in a session of its own."""
        env = {**os.environ, "STATE": str(self.state), "PATH": f"{self.state / 'bin'}:{os.environ['PATH']}"}
        run = subprocess.Popen(  # noqa: S603
            [sys.executable, "-c", LAUNCHER, *command],
            env=env,
            stdin=stdin,
            stdout=subprocess.PIPE,
            stderr=(self.state / f"stderr-{len(self.runs)}").open("w"),
            text=True,
            start_new_session=True,
        )
        self.runs.append(run)
        return run

    def bash(self, script: str, **options: int) -> subprocess.Popen[str]:
        """`start` with a shell script that logs `command` among the calls to docker."""
        return self.start("bash", "-c", f'echo command >> "$STATE/calls"; {script}', **options)

    def stderr(self, run: subprocess.Popen[str]) -> str:
        """What the run has said so far."""
        return (self.state / f"stderr-{self.runs.index(run)}").read_text(encoding="utf-8")

    def set(self, name: str, value: object) -> None:
        """Writes a file the stub or the command reads."""
        (self.state / name).write_text(f"{value}\n", encoding="utf-8")

    def lines(self, name: str) -> list[str]:
        """What the stub or the command wrote in a file."""
        path = self.state / name
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def until(self, name: str, line: str) -> None:
        """Waits for a line in a file."""
        _until(lambda: line in self.lines(name))


@pytest.fixture
def host(tmp_path: Path):
    docker = tmp_path / "bin/docker"
    docker.parent.mkdir()
    docker.write_text(DOCKER, encoding="utf-8")
    docker.chmod(0o755)
    machine = Host(tmp_path)
    yield machine
    for run in machine.runs:
        with contextlib.suppress(ProcessLookupError):  # what it left running too
            os.killpg(run.pid, signal.SIGKILL)
        run.communicate()


def test_the_command_runs_between_up_and_down_and_gives_the_exit_code(host: Host) -> None:
    run = host.bash('cat "$STATE/containers"; exit 7')
    assert run.communicate(timeout=WAIT)[0] == "  eclume-test-postgres-1 (Up)\n"
    assert run.returncode == 7
    assert host.lines("calls") == WHOLE_RUN
    compose = f"compose -p eclume-test -f {SCRIPT.parents[2]}/deploy/docker-compose.test.yml"
    assert host.lines("compose") == [f"{compose} up -d --wait", f"{compose} down -v"]


def test_services_of_someone_else_are_refused_and_left_alone(host: Host) -> None:
    host.set("containers", "  eclume-test-redis-1 (Exited)")
    run = host.bash("true")
    assert run.wait(WAIT) == 125
    assert host.lines("calls") == ["ps", "ps ends"]
    assert "eclume-test-redis-1 (Exited)" in host.stderr(run)
    assert "Whoever started it takes it down." in host.stderr(run)


def test_a_docker_that_does_not_answer_is_a_refusal(host: Host) -> None:
    host.set("ps-code", 1)
    run = host.bash("true")
    assert run.wait(WAIT) == 125
    assert host.lines("calls") == ["ps", "ps ends"]
    assert "docker does not answer: stub: ps failed" in host.stderr(run)


def test_a_failed_up_is_taken_down_and_the_command_does_not_run(host: Host) -> None:
    host.set("up-code", 1)
    run = host.bash("true")
    assert run.wait(WAIT) == 125
    assert host.lines("calls") == [call for call in WHOLE_RUN if call != "command"]
    assert "the services did not come up (exit 1)" in host.stderr(run)


def test_a_failed_down_is_said_and_keeps_the_code_of_the_command(host: Host) -> None:
    host.set("down-code", 1)
    run = host.bash("exit 7")
    assert run.wait(WAIT) == 7
    assert "NOT taken down (exit 1); run: docker compose -p eclume-test" in host.stderr(run)


def test_a_command_that_does_not_exist_starts_nothing(host: Host) -> None:
    run = host.start("no-such-command-of-eclume")
    assert run.wait(WAIT) == 127
    assert host.lines("calls") == []


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
def test_a_signal_reaches_the_command_and_the_services_go_down(host: Host, number: signal.Signals) -> None:
    run = host.start(
        sys.executable,
        "-c",
        "import os, signal, time\n"
        f"signal.signal({int(number)}, signal.SIG_DFL)\n"
        "print('ready', file=open(os.environ['STATE'] + '/ready', 'w'), flush=True)\n"
        "time.sleep(60)",
    )
    host.until("ready", "ready")
    run.send_signal(number)
    assert run.wait(WAIT) == 128 + number
    assert host.lines("calls")[-2:] == ["down", "down ends"]


def test_a_signal_during_up_takes_down_without_running_the_command(host: Host) -> None:
    host.set("up-seconds", 1)
    run = host.bash("true")
    host.until("calls", "up")
    run.send_signal(signal.SIGTERM)
    assert run.wait(WAIT) == 128 + signal.SIGTERM
    assert "command" not in host.lines("calls")
    assert host.lines("calls")[-2:] == ["down", "down ends"]


def test_ctrl_c_reaches_the_command_once_and_does_not_cut_the_down(host: Host) -> None:
    """Typed in a terminal, which sends it to the script and to the command."""
    host.set("down-seconds", 1)
    keyboard, terminal = pty.openpty()
    try:
        run = host.start(
            sys.executable,
            "-c",
            "import os, signal, sys, time\n"
            "state = os.environ['STATE']\n"
            "def interrupted(*_):\n"
            "    print('interrupted', file=open(state + '/interrupts', 'a'), flush=True)\n"
            "signal.signal(signal.SIGINT, interrupted)\n"
            "print('ready', file=open(state + '/ready', 'w'), flush=True)\n"
            "while not os.path.exists(state + '/interrupts'): time.sleep(0.02)\n"
            "time.sleep(0.5)\n"
            "sys.exit(9)",
            stdin=terminal,
        )
        host.until("ready", "ready")
        os.write(keyboard, b"\x03")
        host.until("calls", "down")
        os.write(keyboard, b"\x03")
        assert run.wait(WAIT) == 9
    finally:
        os.close(keyboard)
        os.close(terminal)
    assert host.lines("interrupts") == ["interrupted"]
    assert host.lines("calls")[-2:] == ["down", "down ends"]


def test_the_second_session_waits_and_is_told_who_has_the_services(host: Host) -> None:
    first = host.bash('until [[ -e "$STATE/go" ]]; do sleep 0.05; done')
    host.until("calls", "command")
    second = host.bash("exit 3")
    _until(lambda: "waiting for the eclume-test services" in host.stderr(second))
    assert f"in use by PID {first.pid}, since " in host.stderr(second)
    assert f"{SCRIPT.parents[2]}: bash -c " in host.stderr(second)
    host.set("go", "")
    assert first.wait(WAIT) == 0
    assert second.wait(WAIT) == 3
    assert host.lines("calls") == WHOLE_RUN * 2


def test_a_killed_run_frees_the_lock_and_the_next_one_names_it(host: Host) -> None:
    """Its services are still up, and so may be its command: they are not the next run's to remove."""
    killed = host.bash("sleep 60")
    host.until("calls", "command")
    killed.kill()
    run = host.bash("true")
    assert run.wait(WAIT) == 125
    assert f"ended without taking its services down: PID {killed.pid}, " in host.stderr(run)
    assert "down" not in host.lines("calls")


def test_a_compose_that_outlives_a_killed_run_keeps_the_lock(host: Host) -> None:
    """Without it, the next session could look before the containers exist and join them."""
    host.set("up-seconds", 1)
    killed = host.bash("true")
    host.until("calls", "up")
    killed.kill()
    run = host.bash("true")
    assert run.wait(WAIT) == 125
    assert host.lines("calls") == ["ps", "ps ends", "up", "up ends", "ps", "ps ends"]


def test_what_the_command_leaves_running_does_not_hold_the_lock(host: Host) -> None:
    first = host.bash("sleep 60 > /dev/null 2>&1 &")
    assert first.wait(WAIT) == 0
    assert host.bash("true").wait(WAIT) == 0


@pytest.fixture
def stranger(host: Host):
    """A process that is not a run of the script and locks the file, opened only for reading."""
    lock = host.state / "lock"
    lock.touch()
    with lock.open() as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        process = subprocess.Popen(["sleep", "60"], stdin=file, cwd=host.state)  # noqa: S607
    yield process
    process.kill()
    process.wait()


def test_a_holder_that_is_not_a_run_is_named_and_the_wait_is_said_again(
    host: Host, stranger: subprocess.Popen[bytes]
) -> None:
    run = host.bash("exit 3")
    _until(lambda: host.stderr(run).count("locked by a process that did not write who it is") >= 2)
    assert f"Held now by PID {stranger.pid} (sleep, in {host.state})\n" in host.stderr(run)
    assert f"PID {run.pid} " not in host.stderr(run)
    assert "The run named there is gone" not in host.stderr(run)
    assert host.lines("calls") == []
    stranger.kill()
    assert run.wait(WAIT) == 3


def test_a_run_that_is_gone_is_not_taken_for_the_holder(host: Host, stranger: subprocess.Popen[bytes]) -> None:
    host.set("lock", "PID 0, since yesterday, /checkout: pytest")
    run = host.bash("true")
    _until(lambda: "The run named there is gone: PID 0, since yesterday" in host.stderr(run))
    assert "in use by" not in host.stderr(run)
    assert f"Held now by PID {stranger.pid} " in host.stderr(run)


def test_the_lock_file_becomes_its_owner_s_only_while_another_holds_it(
    host: Host, stranger: subprocess.Popen[bytes]
) -> None:
    lock = host.state / "lock"
    lock.chmod(0o644)
    run = host.bash("true")
    _until(lambda: "waiting for" in host.stderr(run))
    assert lock.stat().st_mode & 0o777 == 0o600
    assert host.lines("calls") == []
    stranger.kill()
    assert run.wait(WAIT) == 0


def test_a_new_lock_file_is_its_owner_s_only(host: Host) -> None:
    assert host.bash("true").wait(WAIT) == 0
    assert (host.state / "lock").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("mode", [0o644, 0o444], ids=["it opens", "it does not open"])
def test_a_lock_file_of_another_user_is_refused_and_left_as_it_is(host: Host, mode: int) -> None:
    lock = host.state / "lock"
    lock.write_text("theirs", encoding="utf-8")
    lock.chmod(mode)
    host.set("another-user", "")
    run = host.bash("true")
    assert run.wait(WAIT) == 125
    assert f"it belongs to another user (uid {os.getuid()})" in host.stderr(run)
    assert (lock.read_text(encoding="utf-8"), lock.stat().st_mode & 0o777) == ("theirs", mode)
    assert host.lines("calls") == []


def test_a_symbolic_link_in_place_of_the_lock_is_refused(host: Host) -> None:
    target = host.state / "target"
    target.write_text("untouched", encoding="utf-8")
    (host.state / "lock").symlink_to(target)
    run = host.bash("true")
    assert run.wait(WAIT) == 125
    assert "it is a symbolic link" in host.stderr(run)
    assert target.read_text(encoding="utf-8") == "untouched"
    assert host.lines("calls") == []
