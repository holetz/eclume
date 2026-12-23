# ruff: noqa: INP001, S101, S603, S607, D102, D103, D107, PLR2004  # loose tests of the deploy scripts; deploy/ is not a Python package
"""The host's game watcher: its decisions on a clock of the test, and the real process with fake commands.

`busctl` and `docker` are scripts on PATH, and the process list is a folder: no bus, no game and no Redis.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

SCRIPT = Path(__file__).with_name("game-hold.py")
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the watcher runs on the Linux host")

_spec = importlib.util.spec_from_file_location("game_hold", SCRIPT)
assert _spec is not None
assert _spec.loader is not None
game_hold = importlib.util.module_from_spec(_spec)
sys.modules["game_hold"] = game_hold
_spec.loader.exec_module(game_hold)

START = datetime(2026, 12, 23, 20, 10, tzinfo=UTC)
STEAM = frozenset({"steam:570"})
GAMEMODE = frozenset({"gamemode:app-prism-7.scope"})
NOTHING: frozenset[str] = frozenset()


class Lease:
    """The Redis of the watcher: what it holds, and whether it answers."""

    def __init__(self) -> None:
        self.value: dict[str, Any] | None = None
        self.down = False
        self.reads = 0
        self.writes = 0

    def _up(self) -> None:
        if self.down:
            msg = "no redis"
            raise game_hold.LeaseError(msg)

    def read(self) -> dict[str, Any] | None:
        self._up()
        self.reads += 1
        return self.value

    def write(self, lease: dict[str, Any]) -> None:
        self._up()
        self.writes += 1
        self.value = dict(lease)

    def delete(self) -> None:
        self._up()
        self.value = None


class Host:
    """The watcher, a poll at a time."""

    def __init__(self, folder: Path, lease: Lease | None = None) -> None:
        self.folder = folder
        self.lease = lease or Lease()
        self.now = START
        self.watcher = game_hold.Watcher(self.lease, folder)

    def after(self, seconds: float, signals: frozenset[str]) -> dict[str, Any] | None:
        """The lease in Redis `seconds` later, with `signals` on the host the whole time."""
        for _ in range(int(seconds / 2)):
            self.now += timedelta(seconds=2)
            self.watcher.poll(self.now, signals)
        return self.lease.value


@pytest.fixture
def host(tmp_path: Path) -> Host:
    return Host(tmp_path)


def _at(seconds: float) -> str:
    return (START + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.mark.parametrize("signals", [STEAM, GAMEMODE, STEAM | GAMEMODE])
def test_a_game_holds_at_once_and_until_five_minutes_after_it(host: Host, signals: frozenset[str]) -> None:
    assert host.after(60, NOTHING) is None
    assert host.lease.writes == 0
    held = {"since": _at(62), "until": None, "source": "game"}
    assert host.after(2, signals) == held
    assert host.after(3600, signals) == held
    closing = held | {"until": _at(62 + 3602 + 300)}
    assert host.after(2, NOTHING) == closing
    assert host.after(296, NOTHING) == closing
    assert host.after(4, NOTHING) is None
    assert host.after(600, NOTHING) is None


def test_a_game_that_opens_again_within_the_five_minutes_starts_them_over(host: Host) -> None:
    host.after(2, STEAM)
    assert host.after(200, NOTHING)["until"] is not None
    # The same hold: it never let go in between.
    assert host.after(2, GAMEMODE) == {"since": _at(2), "until": None, "source": "game"}
    assert host.after(298, NOTHING)["until"] == _at(206 + 300)
    assert host.after(4, NOTHING) is None


def test_the_lease_is_renewed_well_before_it_expires(host: Host) -> None:
    host.after(2, STEAM)
    before = host.lease.writes
    host.after(600, STEAM)
    renewals = host.lease.writes - before
    assert 600 / renewals <= game_hold.LEASE_S / 3
    assert renewals <= 600 / 10


def test_a_clock_set_back_leaves_no_more_than_the_five_minutes(host: Host) -> None:
    host.after(2, STEAM)
    host.after(100, NOTHING)
    host.now -= timedelta(hours=3)
    closing = host.after(2, NOTHING)
    assert closing is not None
    assert datetime.fromisoformat(closing["until"]) - host.now == timedelta(minutes=5)
    assert host.after(296, NOTHING) == closing
    assert host.after(6, NOTHING) is None


def test_a_watcher_that_restarts_goes_on_from_the_lease(host: Host, tmp_path: Path) -> None:
    host.after(100, STEAM)
    closing = host.after(100, NOTHING)
    again = Host(tmp_path, host.lease)
    again.now = host.now
    assert again.after(2, NOTHING) == closing
    assert again.after(196, NOTHING) == closing
    assert again.after(6, NOTHING) is None


def test_a_restart_in_the_middle_of_a_game_keeps_when_it_began(host: Host, tmp_path: Path) -> None:
    held = host.after(100, STEAM)
    again = Host(tmp_path, host.lease)
    again.now = host.now
    assert again.after(2, STEAM) == held


@pytest.mark.parametrize("found", [{}, {"since": 1, "until": "soon"}, {"since": "2026-12-23T20:00:00Z"}])
def test_a_lease_the_watcher_cannot_read_ends_five_minutes_later(tmp_path: Path, found: dict[str, Any]) -> None:
    lease = Lease()
    lease.value = found
    host = Host(tmp_path, lease)
    assert host.after(2, NOTHING)["until"] == _at(302)
    assert host.after(302, NOTHING) is None


def test_a_redis_that_is_restarting_is_tried_again(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    host.lease.down = True
    host.after(20, STEAM)
    host.lease.down = False
    assert host.after(2, STEAM) == {"since": _at(2), "until": None, "source": "game"}
    host.lease.down = True
    host.after(400, NOTHING)
    host.lease.down = False
    assert host.after(2, NOTHING) is None
    # Each outage is one line in the journal, not one every 2 s.
    assert capsys.readouterr().out.count("no redis") == 2


def test_an_idle_watcher_asks_redis_once_a_minute(host: Host) -> None:
    """Each time is a `docker ps` and a `docker exec` on a machine that may be in use for something else."""
    host.after(2, NOTHING)
    # The look for a lease of an earlier process is one, and that poll makes no other.
    assert host.lease.reads == 1
    host.after(600, NOTHING)
    assert host.lease.reads == 1 + 600 / game_hold.ASK_S
    assert host.lease.writes == 0
    # During a game, the renewals tell it already.
    before = host.lease.reads
    host.after(600, STEAM)
    assert host.lease.reads == before


def test_a_redis_that_refuses_an_idle_watcher_is_trouble_before_any_game(
    host: Host, capsys: pytest.CaptureFixture[str]
) -> None:
    host.after(20, NOTHING)
    assert game_hold.read_state(host.folder)["trouble"] is None
    host.lease.down = True
    host.after(game_hold.ASK_S, NOTHING)
    assert game_hold.read_state(host.folder)["trouble"] == "no redis"
    # It stays so for as long as Redis refuses, and one line in the journal is enough.
    for _ in range(100):
        host.after(2, NOTHING)
        assert game_hold.read_state(host.folder)["trouble"] == "no redis"
    assert capsys.readouterr().out.count("no redis") == 1
    host.lease.down = False
    host.after(2, NOTHING)
    assert game_hold.read_state(host.folder)["trouble"] is None


def test_a_manual_hold_stays_until_it_is_released(host: Host) -> None:
    (host.folder / "manual").touch()
    assert host.after(7200, NOTHING) == {"since": _at(2), "until": None, "source": "manual"}
    # A game during it is a game; at its end, the manual hold goes on.
    assert host.after(2, STEAM)["source"] == "game"
    assert host.after(600, NOTHING) == {"since": _at(2), "until": None, "source": "manual"}
    (host.folder / "manual").unlink()
    (host.folder / "release").touch()
    assert host.after(2, NOTHING) is None
    assert not (host.folder / "release").exists()


def test_a_release_skips_the_five_minutes(host: Host) -> None:
    host.after(2, STEAM)
    assert host.after(20, NOTHING) is not None
    (host.folder / "release").touch()
    assert host.after(2, NOTHING) is None


def test_a_release_during_a_game_ignores_it_until_it_closes(host: Host) -> None:
    host.after(2, STEAM)
    (host.folder / "release").touch()
    assert host.after(600, STEAM) is None
    # Another game holds, and so does the same one opened again.
    assert host.after(2, STEAM | GAMEMODE)["until"] is None
    host.after(400, STEAM)
    assert host.lease.value is None
    host.after(2, NOTHING)
    assert host.after(2, STEAM)["until"] is None


def test_what_a_release_ignores_outlives_a_restart_of_the_watcher(host: Host, tmp_path: Path) -> None:
    """A deploy restarts it, and a stuck signal would hold again without anybody noticing."""
    host.after(2, STEAM)
    (host.folder / "release").touch()
    host.after(2, STEAM)
    again = Host(tmp_path, host.lease)
    assert again.after(60, STEAM) is None


def test_a_release_reaches_a_lease_the_new_watcher_had_not_read(host: Host, tmp_path: Path) -> None:
    host.after(2, STEAM)
    host.lease.down = True
    again = Host(tmp_path, host.lease)
    again.now = host.now
    (host.folder / "release").touch()
    again.after(4, NOTHING)
    host.lease.down = False
    assert again.after(2, NOTHING) is None


def test_a_release_asked_with_redis_down_is_not_forgotten(host: Host) -> None:
    host.after(2, STEAM)
    host.lease.down = True
    (host.folder / "release").touch()
    host.after(10, STEAM)
    host.lease.down = False
    assert host.after(2, STEAM) is None


def _proc(root: Path, pid: int, *args: str) -> Path:
    folder = root / str(pid)
    folder.mkdir(parents=True)
    (folder / "cmdline").write_bytes(b"".join(arg.encode() + b"\0" for arg in args))
    return folder


def test_only_a_game_launched_by_steam_counts(tmp_path: Path) -> None:
    _proc(tmp_path, 1, "/usr/lib/systemd/systemd", "--user")
    _proc(tmp_path, 20, "/home/x/.steam/ubuntu12_32/steam", "-srt-logger-opened")
    _proc(tmp_path, 21, "/usr/bin/sunshine")
    _proc(tmp_path, 22, "vim", "notes about SteamLaunch AppId=570.txt")
    _proc(tmp_path, 23, "grep", "SteamLaunch")
    _proc(tmp_path, 24)  # a kernel thread has no command line
    (tmp_path / "self").symlink_to(tmp_path / "1")
    (tmp_path / "uptime").write_text("1 1")
    assert game_hold.steam_games(tmp_path) == set()
    _proc(tmp_path, 30, "/home/x/.steam/ubuntu12_32/reaper", "SteamLaunch", "AppId=570", "--", "/games/dota.sh")
    _proc(tmp_path, 31, "/home/x/.steam/ubuntu12_32/reaper", "SteamLaunch", "AppId=3405691582", "--", "wine")
    assert game_hold.steam_games(tmp_path) == {"steam:570", "steam:3405691582"}


def test_a_process_that_ends_while_the_list_is_read_is_no_error(tmp_path: Path) -> None:
    (tmp_path / "40").mkdir()
    assert game_hold.steam_games(tmp_path) == set()


def test_the_processes_of_one_gamemode_game_are_one_signal_and_another_game_is_another(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One game registers several processes, all in the systemd scope the desktop started it in."""
    for pid, scope in ((50, "app-prism-7.scope"), (51, "app-prism-7.scope"), (60, "app-heroic-9.scope")):
        _in_scope(tmp_path, pid, scope)
    reply = _clients(50, 51, 60, 61)  # 61 ended before GameMode noticed
    monkeypatch.setattr(
        game_hold.subprocess, "run", lambda *_args, **_kwargs: subprocess.CompletedProcess([], 0, reply.encode())
    )
    assert game_hold.gamemode_games(tmp_path) == {"gamemode:app-prism-7.scope", "gamemode:app-heroic-9.scope"}


def test_a_gamemode_that_stops_answering_keeps_its_last_games_for_a_bounded_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers: list[set[str] | None] = [None]
    monkeypatch.setattr(game_hold, "gamemode_games", lambda _proc: answers[0])
    games = game_hold.GameMode({}).games
    # It never answered: there is nothing to keep.
    assert games(10) == set()
    answers[0] = set(GAMEMODE)
    assert games(12) == GAMEMODE
    answers[0] = None
    assert games(12 + game_hold.SILENCE_S) == GAMEMODE
    assert games(14 + game_hold.SILENCE_S) == set()
    answers[0] = set(GAMEMODE)
    assert games(200) == GAMEMODE
    # "None registered" is an answer, and counts at once.
    answers[0] = set()
    assert games(202) == set()


def test_a_new_watcher_keeps_what_the_last_one_knew_of_a_silent_gamemode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(game_hold, "gamemode_games", lambda _proc: None)
    state = {"signals": ["steam:570", *GAMEMODE], "polled": 100.0}
    assert game_hold.GameMode(state).games(110) == GAMEMODE
    assert game_hold.GameMode(state).games(102 + game_hold.SILENCE_S) == set()


FAKE_BUSCTL = """#!/usr/bin/env bash
echo "$*" >> "$FAKES/busctl.calls"
cat "$FAKES/clients" 2>/dev/null || { echo "Call failed: The name is not activatable" >&2; exit 1; }
"""
# The `redis` container: `docker exec cid sh -c <script> sh <command…>`, with the lease in a file.
FAKE_DOCKER = """#!/usr/bin/env bash
if [[ "$1" == ps ]]; then echo "$*" >> "$FAKES/ps.calls"; echo cid; exit 0; fi
[[ "$1 $2" == "exec cid" && "$*" == *eclume-hold* && ! -e "$FAKES/redis-down" ]] || { echo "Error: down" >&2; exit 1; }
while [[ "$1" != -- ]]; do shift; done; shift
echo "$1" >> "$FAKES/redis.calls"
case "$1" in
  SET) [[ "$2 $4 $5" == "eclume:gpu:hold EX 90" ]] || exit 1; printf '%s' "$3" > "$FAKES/lease"; echo OK ;;
  GET) cat "$FAKES/lease" 2>/dev/null; echo ;;
  DEL) rm -f "$FAKES/lease"; echo 1 ;;
esac
"""


class Process:
    """`game-hold.py watch` for real, polling fast."""

    def __init__(self, tmp_path: Path) -> None:
        self.fakes = tmp_path / "fakes"
        self.proc = tmp_path / "proc"
        self.proc.mkdir()
        self.fakes.mkdir()
        binaries = tmp_path / "bin"
        binaries.mkdir()
        for name, body in (("busctl", FAKE_BUSCTL), ("docker", FAKE_DOCKER)):
            (binaries / name).write_text(body)
            (binaries / name).chmod(0o755)
        self.env = os.environ | {
            "PATH": f"{binaries}:{os.environ['PATH']}",
            "FAKES": str(self.fakes),
            "XDG_RUNTIME_DIR": str(tmp_path / "run"),
            "ECLUME_GAME_HOLD_PROC": str(self.proc),
            "ECLUME_GAME_HOLD_POLL_SECONDS": "0.05",
            "ECLUME_GAME_HOLD_COOLDOWN_SECONDS": "1",
            "ECLUME_GAME_HOLD_SETTLED_SECONDS": "1",
            "ECLUME_GAME_HOLD_CHECK_SECONDS": "4",
        }
        (tmp_path / "run").mkdir()
        self.folder = tmp_path / "run/eclume-game-hold"
        self.running: subprocess.Popen[str] | None = None

    def start(self) -> None:
        self.running = subprocess.Popen(
            [sys.executable, str(SCRIPT), "watch"], env=self.env, stdout=subprocess.PIPE, text=True
        )

    def stop(self, how: int = signal.SIGTERM) -> str:
        assert self.running is not None
        self.running.send_signal(how)
        return self.running.communicate(timeout=10)[0]

    def run(self, command: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), command],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    def clients(self, reply: str | None) -> None:
        """What GameMode answers on the bus; `None` when it is not there."""
        if reply is None:
            (self.fakes / "clients").unlink(missing_ok=True)
        else:
            (self.fakes / "clients").write_text(reply)

    def lease(self) -> dict[str, Any] | None:
        with contextlib.suppress(FileNotFoundError, ValueError):
            return json.loads((self.fakes / "lease").read_text())
        return None


@pytest.fixture
def process(tmp_path: Path) -> Iterator[Process]:
    found = Process(tmp_path)
    yield found
    if found.running is not None and found.running.poll() is None:
        found.running.kill()
        found.running.communicate()


def _until(condition: Callable[[], Any], what: str) -> None:
    deadline = time.monotonic() + 15
    while not condition():
        assert time.monotonic() < deadline, f"never happened: {what}"
        time.sleep(0.02)


def _clients(*pids: int) -> str:
    """What `busctl` prints for `ListGames`, `a(io)`."""
    games = [[pid, f"/com/feralinteractive/GameMode/Games/{pid}"] for pid in pids]
    return json.dumps({"type": "a(io)", "data": [games]})


def _in_scope(root: Path, pid: int, scope: str) -> None:
    unit = f"/user.slice/user-1000.slice/user@1000.service/app.slice/{scope}"
    (_proc(root, pid, "game") / "cgroup").write_text(f"0::{unit}\n")


def test_the_process_sees_gamemode_and_lets_go_after_the_wait(process: Process) -> None:
    _in_scope(process.proc, 50, "app-prism-7.scope")
    process.clients(_clients())
    process.start()
    _until((process.fakes / "busctl.calls").exists, "the first poll")
    time.sleep(0.3)
    # Idle, it looks for a lease left by an earlier process and leaves Redis alone.
    assert (process.fakes / "redis.calls").read_text().split() == ["GET"]
    process.clients(_clients(50))
    _until(process.lease, "the hold")
    lease = process.lease()
    assert lease is not None
    assert (lease["until"], lease["source"]) == (None, "game")
    process.clients(_clients())
    _until(lambda: (process.lease() or {}).get("until"), "the wait")
    _until(lambda: process.lease() is None, "the release")
    call = (process.fakes / "busctl.calls").read_text().splitlines()[0]
    # Never starts GameMode, and never waits for it for long.
    assert "--auto-start=no" in call
    assert "--timeout=2" in call
    assert call.endswith("com.feralinteractive.GameMode ListGames")


def test_a_release_ignores_the_game_open_then_and_no_other(process: Process) -> None:
    """Even with GameMode silent for a moment, and with the ignored game registering one more process."""
    _in_scope(process.proc, 50, "app-prism-7.scope")
    process.clients(_clients(50))
    process.start()
    _until(process.lease, "the hold")
    assert process.run("release").returncode == 0
    _until(lambda: process.lease() is None, "the release")
    _in_scope(process.proc, 51, "app-prism-7.scope")
    for reply in (None, _clients(50, 51), None, _clients(51)):
        process.clients(reply)
        time.sleep(0.3)
        assert process.lease() is None
    _in_scope(process.proc, 60, "app-heroic-9.scope")
    process.clients(_clients(51, 60))
    _until(process.lease, "the hold for the second game")


@pytest.mark.parametrize("reply", [None, "", "not json", '{"data": []}', '{"data": [[["many", "/x"]]]}'])
def test_a_gamemode_that_does_not_answer_leaves_steam_to_be_seen(process: Process, reply: str | None) -> None:
    process.clients(reply)
    process.start()
    _until((process.fakes / "busctl.calls").exists, "the first poll")
    time.sleep(0.2)
    assert process.lease() is None
    _proc(process.proc, 99, "reaper", "SteamLaunch", "AppId=570", "--", "game")
    _until(process.lease, "the hold")


def test_without_busctl_the_watcher_still_runs(process: Process, tmp_path: Path) -> None:
    (tmp_path / "bin/busctl").write_text("#!/nonexistent\n")
    _proc(process.proc, 99, "reaper", "SteamLaunch", "AppId=570", "--", "game")
    process.start()
    _until(process.lease, "the hold")


def test_a_stop_leaves_the_lease_to_the_next_process(process: Process) -> None:
    _in_scope(process.proc, 50, "app-prism-7.scope")
    process.clients(_clients(50))
    process.start()
    _until(process.lease, "the hold")
    before = process.lease()
    output = process.stop()
    assert process.running is not None
    assert process.running.returncode == 0
    assert "gamemode" in output
    assert process.lease() == before
    process.start()
    time.sleep(0.5)
    assert process.lease() == before


def test_the_commands_of_whoever_runs_the_host(process: Process) -> None:
    refused = process.run("hold")
    assert refused.returncode == 1
    assert "not running" in refused.stderr

    process.clients(_clients())
    process.start()
    _until(lambda: process.run("status").returncode == 0, "the watcher says what it sees")
    assert "no hold" in process.run("status").stdout
    assert process.run("hold").returncode == 0
    _until(process.lease, "the hold")
    assert (process.lease() or {})["source"] == "manual"
    assert "manual" in process.run("status").stdout
    assert process.run("release").returncode == 0
    _until(lambda: process.lease() is None, "the release")
    process.stop(signal.SIGKILL)
    _until(lambda: process.run("status").returncode == 1, "the status of a dead watcher")


def test_the_check_of_the_deploy_waits_for_a_watcher_that_stays_up(process: Process) -> None:
    process.clients(_clients())
    process.start()
    began = time.monotonic()
    result = process.run("check")
    assert (result.returncode, result.stderr) == (0, "")
    assert time.monotonic() - began >= 1


def test_the_check_refuses_a_watcher_that_is_not_there(process: Process) -> None:
    result = process.run("check")
    assert result.returncode == 1
    assert "not running" in result.stderr


def test_the_check_refuses_a_watcher_that_systemd_starts_over_and_over(process: Process, tmp_path: Path) -> None:
    """Each life polls and dies: any single look could find it well."""
    process.clients(_clients())
    loop = tmp_path / "loop.sh"
    loop.write_text(f'while :; do timeout 0.4 "{sys.executable}" "{SCRIPT}" watch; sleep 0.3; done\n')
    service = subprocess.Popen(["bash", str(loop)], env=process.env, start_new_session=True, stdout=subprocess.DEVNULL)
    try:
        _until((process.folder / "state.json").exists, "the first poll")
        assert process.run("check").returncode == 1
    finally:
        os.killpg(service.pid, signal.SIGKILL)
        service.wait()


def test_a_watcher_that_does_not_reach_redis_is_not_well(process: Process) -> None:
    process.clients(_clients())
    (process.fakes / "redis-down").touch()
    process.start()
    _until(lambda: "Redis does not answer" in process.run("status").stderr, "the status names Redis")
    assert process.run("status").returncode == 1
    check = process.run("check")
    assert check.returncode == 1
    assert "Redis does not answer: Error: down" in check.stderr


def test_a_watcher_that_hangs_is_not_well(process: Process) -> None:
    """Alive, with its lock held, and looking at nothing."""
    process.clients(_clients())
    process.start()
    _until(lambda: process.run("status").returncode == 0, "the first poll")
    assert process.running is not None
    process.running.send_signal(signal.SIGSTOP)
    # What it wrote before it hung is not enough for the deploy, although it is recent.
    assert process.run("check").returncode == 1
    state = process.folder / "state.json"
    long_ago = json.loads(state.read_text()) | {"polled": time.monotonic() - game_hold.STALE_S - 1}
    state.write_text(json.dumps(long_ago))
    status = process.run("status")
    assert status.returncode == 1
    assert "has not looked" in status.stderr


def test_without_a_session_nor_lingering_the_commands_say_that_it_does_not_run(process: Process) -> None:
    process.env["XDG_RUNTIME_DIR"] = "/nonexistent"
    status = process.run("status")
    assert status.returncode == 1
    assert "not running" in status.stderr
    assert "Traceback" not in status.stderr


def test_the_check_outlasts_a_restart_of_the_service() -> None:
    """A watcher that dies at its start is back `RestartSec` later: the check must see further than that."""
    unit = SCRIPT.with_name("eclume-game-hold.service").read_text()
    [restart_s] = [
        int(line.removeprefix("RestartSec=")) for line in unit.splitlines() if line.startswith("RestartSec=")
    ]
    assert restart_s + 1 < game_hold.SETTLED_S
    assert 3 * game_hold.SETTLED_S < game_hold.CHECK_S


def test_the_service_restarts_the_watcher_forever() -> None:
    unit = SCRIPT.with_name("eclume-game-hold.service").read_text()
    assert "ExecStart=/usr/bin/env python3 @DATA_DIR@/bin/game-hold.py watch" in unit
    assert "Restart=always" in unit
    # Without it, five quick failures would leave it stopped.
    assert "StartLimitIntervalSec=0" in unit
    assert "WantedBy=default.target" in unit
