"""A game holds the GPU: what the wait says, the refused dictation, and who must not take it for a fault.

The lease is the one the host's watcher writes (`deploy/game-hold.py`).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
import redis as redis_sync
from arq import create_pool
from arq.connections import RedisSettings
from arq.constants import in_progress_key_prefix, job_key_prefix
from sqlalchemy import text

from eclume_server import cli, dictation
from eclume_server.db.session import make_engine
from eclume_server.queue import (
    GPU_HEALTH_KEY,
    GPU_HOLD_KEY,
    GPU_QUEUE,
    GPU_RETURNING_KEY,
    progress_key,
    transcribe_job_id,
)
from eclume_server.queue_status import PACE_KEY
from eclume_server.stalled import reap
from eclume_server_testing.api import audio_bytes, upload_file
from eclume_server_testing.harness import run

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services

    type Install = Callable[..., Worker]

SINCE = "2026-12-23T20:10:00Z"
UNTIL = "2026-12-23T22:35:00Z"
PLAYING = {"since": SINCE, "until": None, "source": "game"}


@pytest.fixture
def keys(services: Services) -> Iterator[redis_sync.Redis]:
    """The session's Redis, with an empty GPU queue and none of the keys of this file, before and after."""
    client = redis_sync.Redis.from_url(services.settings.redis_url)

    def clean() -> None:
        for job_id in client.zrange(GPU_QUEUE, 0, -1):
            client.delete(in_progress_key_prefix + job_id.decode(), job_key_prefix + job_id.decode())
        client.delete(GPU_QUEUE, PACE_KEY, *client.scan_iter("eclume:gpu:*"))

    clean()
    yield client
    clean()
    client.close()


def play(keys: redis_sync.Redis, lease: Any = PLAYING) -> None:  # noqa: ANN401 — any content is a hold
    keys.set(GPU_HOLD_KEY, lease if isinstance(lease, str) else json.dumps(lease), ex=90)


def _queue(api: Api, recording: dict[str, Any]) -> dict[str, Any]:
    return api.get(f"/api/v1/recordings/{recording['id']}").json()["job"]["queue"]


def test_the_wait_says_that_a_game_holds_the_processor(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], keys: redis_sync.Redis
):
    api = as_user(make_user())
    first, second = (upload_file(api, audio_bytes(2000, seed=seed), duration_ms=60_000) for seed in ("a", "b"))
    keys.hset(GPU_HEALTH_KEY, mapping={"updated_at": SINCE, "busy": "0"})
    keys.set(PACE_KEY, json.dumps([0.5, 120_000]))
    assert _queue(api, first)["estimated_start_at"] is not None
    assert "hold" not in _queue(api, first)["processor"]

    play(keys)
    waiting = _queue(api, first)
    assert (waiting["reason"], waiting["ahead"]) == ("processor_queue", 0)
    # Nobody knows when a game ends.
    assert waiting["estimated_start_at"] is None
    assert waiting["processor"] == {
        "online": True,
        "offline_since": None,
        "hold": {"since": SINCE, "resumes_at": None, "source": "game"},
    }
    # The one that waits for the account's turn waits for the game too.
    behind = _queue(api, second)
    assert (behind["reason"], behind["processor"]["hold"]["since"]) == ("account_turn", SINCE)

    play(keys, PLAYING | {"until": UNTIL})
    assert _queue(api, first)["processor"]["hold"]["resumes_at"] == UNTIL

    keys.delete(GPU_HOLD_KEY)
    assert "hold" not in _queue(api, first)["processor"]
    assert _queue(api, first)["estimated_start_at"] is not None


@pytest.mark.parametrize("lease", ["1", "not json", "[]", '{"since": 5, "until": "soon", "source": "x"}'])
def test_a_lease_nobody_can_read_still_holds(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], keys: redis_sync.Redis, lease: str
):
    api = as_user(make_user())
    recording = upload_file(api, audio_bytes(2000))
    play(keys, lease)
    assert _queue(api, recording)["processor"]["hold"] == {"since": None, "resumes_at": None, "source": "manual"}


def test_the_health_screen_shows_the_hold_and_no_fault(admin: Api, keys: redis_sync.Redis):
    keys.hset(GPU_HEALTH_KEY, mapping={"updated_at": SINCE, "busy": "0", "hold": "1", "engine": "whisperx-local"})
    assert "hold" not in admin.get("/api/v1/admin/health").json()
    play(keys, PLAYING | {"source": "manual"})
    health = admin.get("/api/v1/admin/health").json()
    assert health["hold"] == {"since": SINCE, "resumes_at": None, "source": "manual"}
    [worker] = [service for service in health["services"] if service["name"] == "gpu_worker"]
    assert worker["status"] == "healthy"


@dataclass
class Worker:
    """What the GPU worker answers over pub/sub; `open_game` is what happens while the clip is with it."""

    outcome: dict[str, Any] | Exception
    open_game: Callable[[], None] = lambda: None
    clips: int = 0
    warm_ups: int = 0

    async def call(self, *_args: object, **_kwargs: object) -> dict[str, Any]:
        """Take a clip."""
        self.clips += 1
        self.open_game()
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome

    async def notify(self, *_args: object) -> bool:
        """Take a warm-up."""
        self.warm_ups += 1
        return True


@pytest.fixture
def worker(monkeypatch: pytest.MonkeyPatch) -> Install:
    def install(outcome: dict[str, Any] | Exception, open_game: Callable[[], None] = lambda: None) -> Worker:
        found = Worker(outcome, open_game)
        monkeypatch.setattr(dictation.rpc, "call", found.call)
        monkeypatch.setattr(dictation.rpc, "notify", found.notify)
        return found

    return install


SAID = {"ok": True, "text": "oi", "language": "pt", "duration_ms": 900}


def _dictate(api: Api) -> tuple[int, str | None]:
    answer = api.post(
        "/api/v1/dictation/transcriptions", content=b"OggS" + b"\x01" * 500, headers={"content-type": "audio/wav"}
    )
    return answer.status_code, answer.json().get("code")


def test_a_dictation_during_a_game_is_refused_without_asking_the_worker(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], keys: redis_sync.Redis, worker: Install
):
    api, gpu = as_user(make_user()), worker(SAID)
    keys.hset(GPU_HEALTH_KEY, mapping={"updated_at": SINCE, "busy": "0", "engine": "whisperx-local"})
    play(keys)
    assert _dictate(api) == (503, "host_in_use")
    assert api.post("/api/v1/dictation/warm-up").json() == {"model": "on_hold"}
    assert (gpu.clips, gpu.warm_ups) == (0, 0)

    # The game over, the refused warm-up was not counted as one that no dictation followed.
    keys.delete(GPU_HOLD_KEY)
    assert api.post("/api/v1/dictation/warm-up").json() == {"model": "loading"}
    assert _dictate(api) == (200, None)
    assert (gpu.clips, gpu.warm_ups) == (1, 1)


@pytest.mark.parametrize(
    "outcome",
    [
        dictation.rpc.NoListenerError("gone"),
        dictation.rpc.ReplyTimeoutError("died with the clip"),
        {"ok": False, "error_code": "host_in_use"},
        {"ok": False, "error_code": "out_of_memory"},
    ],
    ids=lambda outcome: outcome["error_code"] if isinstance(outcome, dict) else type(outcome).__name__,
)
def test_a_game_that_opens_during_a_dictation_is_what_it_failed_for(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    keys: redis_sync.Redis,
    worker: Install,
    outcome: dict[str, Any] | Exception,
):
    worker(outcome, lambda: play(keys))
    assert _dictate(as_user(make_user())) == (503, "host_in_use")


def test_the_refusal_of_the_worker_counts_when_the_lease_already_ended(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], keys: redis_sync.Redis, worker: Install
):
    worker({"ok": False, "error_code": "host_in_use"})
    assert not keys.exists(GPU_HOLD_KEY)
    assert _dictate(as_user(make_user())) == (503, "host_in_use")


def test_a_clip_that_does_not_open_says_so_during_a_game_too(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], keys: redis_sync.Redis, worker: Install
):
    worker({"ok": False, "error_code": "audio_decode_failed"}, lambda: play(keys))
    assert _dictate(as_user(make_user())) == (415, "unsupported_media_type")


def _reap(services: Services, now: datetime) -> list[str]:
    async def go() -> list[str]:
        engine = make_engine(services.settings.database_url)
        pool = await create_pool(RedisSettings.from_dsn(services.settings.redis_url))
        try:
            return await reap(engine, pool, services.settings, now=now)
        finally:
            await pool.aclose()
            await engine.dispose()

    return run(go())


def test_a_job_on_its_way_back_to_the_queue_is_not_a_lost_one(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services, keys: redis_sync.Redis
):
    """The worker ended its process to free the card: no heartbeat, and a job nobody seems to run."""
    recording = upload_file(as_user(make_user()), audio_bytes(2000))
    job_id = transcribe_job_id(recording["id"], 1)
    keys.set(in_progress_key_prefix + job_id, 1, ex=3600)
    start = datetime.now(UTC)
    progress = {"stage": "asr", "pct": "40", "updated_at": start.isoformat()}
    keys.hset(progress_key(recording["id"]), mapping=progress)
    keys.sadd(GPU_RETURNING_KEY, job_id)

    def verdicts(first: timedelta) -> list[str]:
        lines = _reap(services, start + first) + _reap(services, start + first + timedelta(minutes=13))
        return [line for line in lines if line.startswith(recording["id"])]

    assert verdicts(timedelta(minutes=10)) == []
    # Without the mark, the same signals are a dead worker's.
    keys.srem(GPU_RETURNING_KEY, job_id)
    assert verdicts(timedelta(minutes=10)) == [f"{recording['id']}: worker_lost"]


@pytest.fixture
def stale(monkeypatch: pytest.MonkeyPatch, services: Services, capsys: pytest.CaptureFixture[str]) -> Callable[[], int]:
    """The jobs `saude --json` counts as waiting for over 2 h: the watchdog's `fila` line."""
    monkeypatch.setattr(cli, "get_settings", lambda: services.settings)

    def count() -> int:
        assert cli.main(["saude", "--json"]) == 0
        return json.loads(capsys.readouterr().out)["summary"]["queued_over_2h"]

    return count


def test_the_time_a_game_took_is_not_a_queue_that_stopped(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    keys: redis_sync.Redis,
    stale: Callable[[], int],
):
    recording = upload_file(as_user(make_user()), audio_bytes(2000))
    dispatched = text(
        "UPDATE transcription_jobs SET dispatched_at = now() - interval '3 hours' WHERE recording_id = :r"
    )
    run(services.sql(lambda conn: conn.execute(dispatched, {"r": recording["id"]})))

    counted = stale()
    assert counted >= 1
    play(keys)
    assert stale() == 0
    _reap(services, datetime.now(UTC) - timedelta(minutes=90))
    keys.delete(GPU_HOLD_KEY)
    # The queue has had an hour and a half to run since the last time the hold was seen.
    assert stale() == 0
    play(keys)
    _reap(services, datetime.now(UTC) - timedelta(minutes=150))
    keys.delete(GPU_HOLD_KEY)
    assert stale() == counted
