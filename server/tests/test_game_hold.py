"""A game holds the GPU: what the wait says, the refused dictation, and who must not take it for a fault.

The lease is the one the host's watcher writes (`deploy/game-hold.py`).
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
import redis as redis_sync
from arq.constants import in_progress_key_prefix, job_key_prefix

from eclume_server.queue import GPU_HEALTH_KEY, GPU_HOLD_KEY, GPU_QUEUE
from eclume_server.queue_status import PACE_KEY
from eclume_server_testing.api import audio_bytes, upload_file

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services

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
