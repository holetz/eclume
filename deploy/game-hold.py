#!/usr/bin/env python3
# ruff: noqa: S603, S607, T201  # host script, installed by deploy.sh; its output is the journal
"""Lends the GPU to a game: while one runs on this host, eclume's transcription waits.

Runs on the production host as the user service `eclume-game-hold` (deploy/deploy.sh installs it). It looks
at two signals every 2 s: the games registered in GameMode, on the user bus, and a process Steam launched
(`SteamLaunch AppId=`). An open Steam or Sunshine is neither. While one of them is on, and for 5 minutes
after, it keeps the key `eclume:gpu:hold` in eclume's Redis, which expires by itself 90 s after the last
renewal: a watcher that died never leaves the transcription paused. It writes as the Redis user
`eclume-hold`, from inside the `redis` container, where the password already is.

    game-hold.py status     # what it sees, and until when it holds; exit 1 when it does no good
    game-hold.py hold       # holds for a game neither signal sees, until `release` or a reboot
    game-hold.py release    # lets go now, without the 5 minutes; the games open now no longer count
    game-hold.py watch      # the service
    game-hold.py check      # for the deploy: waits until the service proves that it works

Contract: docs/standards/api/jobs-transcricao.md, "The game hold". Standard library only.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any, TextIO

if TYPE_CHECKING:
    from collections.abc import Set as AbstractSet

KEY = "eclume:gpu:hold"
LEASE_S = 90
RENEW_S = 20
# How often an idle watcher asks Redis: with no lease to renew, nothing else tells one that refuses it. The
# poll that asks does nothing else there, so the slowest one stays as in `STALE_S`.
ASK_S = 60
POLL_S = float(os.environ.get("ECLUME_GAME_HOLD_POLL_SECONDS", "2"))
COOLDOWN = timedelta(seconds=float(os.environ.get("ECLUME_GAME_HOLD_COOLDOWN_SECONDS", "300")))
PROC = Path(os.environ.get("ECLUME_GAME_HOLD_PROC", "/proc"))
# Of this boot: a manual hold nobody remembers ends with it.
FOLDER = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "eclume-game-hold"
ANSWER_S = 10.0
# How long the last answer of a GameMode that went silent still counts.
SILENCE_S = 60.0
# A watcher this long without a poll hangs: the slowest one, with every command timing out, takes under 50 s.
STALE_S = 60.0
# How long one process must work before `check` believes it, longer than systemd takes to start a dead one
# again (`RestartSec`), and how long it has to get there.
SETTLED_S = float(os.environ.get("ECLUME_GAME_HOLD_SETTLED_SECONDS", "8"))
CHECK_S = float(os.environ.get("ECLUME_GAME_HOLD_CHECK_SECONDS", "45"))

GAMEMODE = "com.feralinteractive.GameMode"
GAMEMODE_GAMES = [
    *("busctl", "--user", "--auto-start=no", "--json=short", "--timeout=2", "call"),
    *(GAMEMODE, "/com/feralinteractive/GameMode", GAMEMODE, "ListGames"),
]
FIND_REDIS = [
    *("docker", "ps", "-q", "--filter", "label=com.docker.compose.project=eclume"),
    *("--filter", "label=com.docker.compose.service=redis"),
]
# `-e`: an error of Redis becomes an exit code.
REDIS_CLI = (
    'export REDISCLI_AUTH="$ECLUME_REDIS_HOLD_PASSWORD"; '
    'exec valkey-cli -e --raw --no-auth-warning --user eclume-hold "$@"'
)

Lease = dict[str, Any]


class LeaseError(Exception):
    """Redis did not take or give the lease."""


# --- the signals -----------------------------------------------------------------------------------


def gamemode_games(proc: Path) -> set[str] | None:
    """`gamemode:<systemd scope>` of each game registered in GameMode; `None` when it does not answer.

    A game registers several processes, and new ones while it runs, so neither their number nor their ids
    tell a second game from the first. The scope the desktop started each one in does.
    """
    try:
        reply = subprocess.run(GAMEMODE_GAMES, capture_output=True, timeout=5, check=True)
        pids = [int(pid) for pid, _path in json.loads(reply.stdout)["data"][0]]
    except (OSError, subprocess.SubprocessError, ValueError, LookupError, TypeError):
        return None
    found = set()
    for pid in pids:
        with contextlib.suppress(OSError):  # it ended meanwhile
            found.add("gamemode:" + (proc / str(pid) / "cgroup").read_text().strip().rpartition("/")[2])
    return found


class GameMode:
    """Its games, and the last ones it told for a while after it stops answering: silence is not "no game"."""

    def __init__(self, state: dict[str, Any]) -> None:
        """Go on from the last poll of an earlier process."""
        self._last = {signal for signal in state.get("signals", []) if signal.startswith("gamemode:")}
        self._told_at: float = state.get("polled", 0.0)

    def games(self, at: float) -> set[str]:
        """The games now, `at` on the monotonic clock."""
        found = gamemode_games(PROC)
        if found is not None:
            self._last, self._told_at = found, at
        elif at - self._told_at > SILENCE_S:
            self._last = set()
        return self._last


def steam_games(proc: Path) -> set[str]:
    """`steam:<AppId>` of each game Steam launched: its wrapper stays alive for as long as the game."""
    found = set()
    for process in proc.iterdir():
        if not process.name.isdigit():
            continue
        try:
            args = (process / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue  # it ended meanwhile
        for command, app in pairwise(args):
            if command == b"SteamLaunch" and app.startswith(b"AppId="):
                found.add(f"steam:{app.removeprefix(b'AppId=').decode(errors='replace')}")
    return found


# --- the lease ---------------------------------------------------------------------------------------


class Redis:
    """The lease in eclume's Redis, through its container: no port is published, and no secret leaves it."""

    def _run(self, *command: str) -> str:
        try:
            found = subprocess.run(FIND_REDIS, capture_output=True, text=True, timeout=ANSWER_S, check=True)
            container = found.stdout.split()[0]
            reply = subprocess.run(
                ["docker", "exec", container, "sh", "-c", REDIS_CLI, "--", *command],
                capture_output=True,
                text=True,
                timeout=ANSWER_S,
                check=True,
            )
        except IndexError:
            msg = "the redis container is not running"
            raise LeaseError(msg) from None
        except subprocess.CalledProcessError as exc:
            msg = (exc.stderr or exc.stdout).strip().splitlines()
            raise LeaseError(msg[-1] if msg else f"exit {exc.returncode}") from None
        except (OSError, subprocess.SubprocessError) as exc:
            raise LeaseError(str(exc)) from None
        return reply.stdout.strip()

    def read(self) -> Lease | None:
        """The lease an earlier process left, if any; one that says nothing is an empty one."""
        raw = self._run("GET", KEY)
        if not raw:
            return None
        with contextlib.suppress(ValueError):
            lease = json.loads(raw)
            if isinstance(lease, dict):
                return lease
        return {}

    def write(self, lease: Lease) -> None:
        """Write or renew it."""
        reply = self._run("SET", KEY, json.dumps(lease), "EX", str(LEASE_S))
        if reply != "OK":
            raise LeaseError(reply)

    def delete(self) -> None:
        """Let go."""
        self._run("DEL", KEY)


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _moment(value: object) -> datetime | None:
    try:
        found = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return found if found and found.tzinfo else None


# --- the watcher -------------------------------------------------------------------------------------


class Watcher:
    """Turns the signals and the requests of whoever runs the host into the lease, a poll at a time."""

    def __init__(self, redis: Redis, folder: Path) -> None:
        """Go on from what an earlier process of this boot was told to ignore."""
        self.redis = redis
        self.folder = folder
        self.lease: Lease | None = None
        # Open when a `release` came: they do not count until they close.
        self.ignored: set[str] = set(read_state(folder).get("ignored", []))
        self._found = False
        self._written: Lease | None = None
        self._written_at = datetime.min.replace(tzinfo=UTC)
        # The last time an idle Redis answered; after a refusal, every poll asks until it does.
        self._answered_at = self._written_at
        self._trouble: str | None = None
        self._said = ""

    def poll(self, now: datetime, seen: AbstractSet[str]) -> None:
        """Decide from what is on now, and bring Redis to it."""
        if self._take_release():
            self.ignored = set(seen)
            self.lease = None
            if not self._found:
                # Whatever an earlier process left goes too.
                self._found, self._written = True, {}
        self.ignored &= seen
        games = seen - self.ignored
        manual = (self.folder / "manual").exists()
        self._decide(now, games, manual=manual)
        try:
            if self._recover(now):
                self._decide(now, games, manual=manual)
            self._store(now)
        except LeaseError as exc:
            if self._trouble is None:
                print(f"the hold could not reach Redis, trying again: {exc}", flush=True)
            self._trouble = str(exc)
        else:
            self._trouble = None
        self._say(games, manual=manual)
        self._keep_state(seen, manual=manual)

    def _take_release(self) -> bool:
        try:
            (self.folder / "release").unlink()
        except FileNotFoundError:
            return False
        (self.folder / "manual").unlink(missing_ok=True)
        return True

    def _recover(self, now: datetime) -> bool:
        """Go on, once, from the lease an earlier process left; whether there was one."""
        if self._found:
            return False
        left = self.redis.read()
        self._found, self._answered_at = True, now
        if left is None:
            return False
        self.lease = self._written = left
        return True

    def _decide(self, now: datetime, games: AbstractSet[str], *, manual: bool) -> None:
        since = (self.lease or {}).get("since")
        since = since if _moment(since) else _iso(now)
        if games or manual:
            self.lease = {"since": since, "until": None, "source": "game" if games else "manual"}
        elif self.lease is not None:
            # Never more than the wait: a clock set back would lengthen it.
            until = min(_moment(self.lease.get("until")) or now + COOLDOWN, now + COOLDOWN)
            source = "manual" if self.lease.get("source") == "manual" else "game"
            self.lease = {"since": since, "until": _iso(until), "source": source} if now < until else None

    def _store(self, now: datetime) -> None:
        if self.lease is None:
            if self._written is not None:
                self.redis.delete()
                self._answered_at = now
            elif abs(now - self._answered_at) >= timedelta(seconds=ASK_S):
                self.redis.read()
                self._answered_at = now
        elif self.lease != self._written or abs(now - self._written_at) >= timedelta(seconds=RENEW_S):
            self.redis.write(self.lease)
            self._written_at = now
        self._written = self.lease

    def _say(self, games: AbstractSet[str], *, manual: bool) -> None:
        """One line in the journal for each change."""
        if self.lease is None:
            text = "the GPU is eclume's"
        elif self.lease["until"]:
            text = f"no game any more: the transcription resumes at {self.lease['until']}"
        else:
            text = f"the GPU is lent: {', '.join(sorted(games) or ['manual hold'] * manual)}"
        if text != self._said:
            print(text, flush=True)
            self._said = text

    def _keep_state(self, seen: AbstractSet[str], *, manual: bool) -> None:
        """What `status` prints, and what the next process ignores."""
        state = {
            "pid": os.getpid(),
            "polled": time.monotonic(),
            "signals": sorted(seen),
            "ignored": sorted(self.ignored),
            "manual": manual,
            "lease": self.lease,
            "trouble": self._trouble,
        }
        draft = self.folder / "state.json.new"
        draft.write_text(json.dumps(state))
        draft.replace(self.folder / "state.json")


def read_state(folder: Path) -> dict[str, Any]:
    """The last poll of the watcher, or nothing."""
    try:
        return json.loads((folder / "state.json").read_text())
    except (OSError, ValueError):
        return {}


# --- the commands --------------------------------------------------------------------------------------


def lock(folder: Path) -> TextIO | None:
    """The watcher's lock, which the kernel drops with the process; `None` while a watcher runs."""
    folder.mkdir(mode=0o700, exist_ok=True)
    held = (folder / "lock").open("w")
    try:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        held.close()
        return None
    return held


def watch() -> int:
    """The service: poll until stopped. A stop leaves the lease to the next process, or to its expiry."""
    held = lock(FOLDER)
    if held is None:
        print("another watcher is running", file=sys.stderr)
        return 1
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    gamemode = GameMode(read_state(FOLDER))
    watcher = Watcher(Redis(), FOLDER)
    while True:
        watcher.poll(datetime.now(UTC), steam_games(PROC) | gamemode.games(time.monotonic()))
        time.sleep(POLL_S)


NOT_RUNNING = "the watcher is not running: systemctl --user status eclume-game-hold"


def trouble() -> str | None:
    """Why the watcher does no good now, or `None`."""
    try:
        held = lock(FOLDER)
    except OSError:
        return NOT_RUNNING  # neither a session nor lingering: there is no runtime folder
    if held is not None:
        held.close()
        return NOT_RUNNING
    state = read_state(FOLDER)
    if "polled" not in state:
        return "the watcher runs and has not looked yet"
    age = time.monotonic() - state["polled"]
    if age > STALE_S:
        return f"the watcher runs and has not looked for {age:.0f} s"
    return f"Redis does not answer: {state['trouble']}" if state["trouble"] else None


def _local(moment: str) -> str:
    return datetime.fromisoformat(moment).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def status() -> int:
    """Print what the watcher sees; exit 1, saying why, when it does not run, hangs or does not reach Redis."""
    wrong = trouble()
    if wrong:
        print(wrong, file=sys.stderr)
    if wrong == NOT_RUNNING:
        return 1
    state = read_state(FOLDER)
    lease = state.get("lease")
    if lease is None:
        print("no hold: the transcription runs")
    elif lease["until"]:
        print(f"held since {_local(lease['since'])}; no game any more, resumes at {_local(lease['until'])}")
    else:
        print(f"held since {_local(lease['since'])} ({lease['source']})")
    print(f"signals: {', '.join(state.get('signals', [])) or 'none'}")
    if state.get("ignored"):
        print(f"ignored until they close: {', '.join(state['ignored'])}")
    return 1 if wrong else 0


def check() -> int:
    """Exit 0 once one process of the watcher worked for `SETTLED_S`; 1, saying why, if none does.

    `systemctl restart` answers before the watcher has done anything, and one that dies is started again.
    """
    began = well_since = time.monotonic()
    pid = wrong = None
    while time.monotonic() - began < CHECK_S:
        time.sleep(0.2)
        wrong = trouble()
        state = read_state(FOLDER)
        if wrong or state.get("pid") != pid:
            pid, well_since = state.get("pid"), time.monotonic()
        elif state["polled"] - well_since >= SETTLED_S:
            return 0
    print(wrong or "the watcher does not stay up, looking", file=sys.stderr)
    return 1


def ask(request: str) -> int:
    """Leave the request and wait for the watcher to take it."""
    if trouble() == NOT_RUNNING:
        print(NOT_RUNNING, file=sys.stderr)
        return 1
    manual = FOLDER / "manual"
    if request == "hold":
        manual.touch()
    else:
        manual.unlink(missing_ok=True)
        (FOLDER / "release").touch()
    deadline = time.monotonic() + ANSWER_S
    while time.monotonic() < deadline:
        time.sleep(POLL_S / 2)
        if read_state(FOLDER).get("manual") if request == "hold" else not (FOLDER / "release").exists():
            time.sleep(POLL_S / 2)
            return status()
    print("asked, and the watcher did not take it yet: see `status`", file=sys.stderr)
    return 1


def main(argv: list[str]) -> int:
    """`game-hold.py watch|hold|release|status|check`."""
    match argv:
        case ["watch"]:
            return watch()
        case ["status"]:
            return status()
        case ["check"]:
            return check()
        case ["hold" | "release" as request]:
            return ask(request)
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
