"""Splitting a recording after the fact: the request (limits, scopes, idempotency) and the CPU worker's cut."""

from __future__ import annotations

import asyncio
import contextlib
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import redis
from arq import create_pool
from arq.connections import RedisSettings
from sqlalchemy import text

from eclume_server import splits
from eclume_server.audio_cut import AudioCutError
from eclume_server.db.session import make_engine
from eclume_server.splits import run_split
from eclume_server.storage import Storage, audio_key
from eclume_server_testing.api import PASSWORD, audio_bytes, upload_file
from eclume_server_testing.fakes import fake_cut, run_cpu
from eclume_server_testing.harness import run

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from arq import ArqRedis

    from eclume_server.config import Settings
    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services

DURATION_MS = 120_000
AT_MS = 50_000


def _sql(services: Services, sql: str, **params: Any) -> list[Any]:  # noqa: ANN401
    async def go(conn):  # noqa: ANN001, ANN202
        result = await conn.execute(text(sql), params)
        return result.all() if result.returns_rows else []

    return run(services.sql(go))


def _settled(services: Services, api: Api, *, seed: str = "", duration_ms: int | None = DURATION_MS) -> dict[str, Any]:
    """An uploaded recording made `transcribed`, its job finished, with a known duration."""
    recording = upload_file(api, audio_bytes(300, seed))
    _sql(
        services,
        "UPDATE transcription_jobs SET state = 'succeeded', finished_at = now() WHERE recording_id = :id",
        id=recording["id"],
    )
    _sql(
        services,
        "UPDATE recordings SET status = 'transcribed', duration_ms = :d WHERE id = :id",
        id=recording["id"],
        d=duration_ms,
    )
    return recording


def _split(api: Api, recording_id: str, at_ms: int = AT_MS, **body: Any):  # noqa: ANN202, ANN401
    return api.post(f"/api/v1/recordings/{recording_id}/split", json={"at_ms": at_ms, **body})


def test_split_is_queued_and_polled(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    recording = _settled(services, api)
    response = _split(api, recording["id"])
    assert response.status_code == 202, response.text
    split = response.json()
    assert (split["state"], split["recording_id"], split["at_ms"]) == ("queued", recording["id"], AT_MS)
    assert split["discard_after"] is False
    assert split["recording_ids"] == []
    assert split["error"] is None
    assert redis.Redis.from_url(services.settings.redis_url).zscore("eclume:default", f"split:{split['id']}")
    polled = api.get(f"/api/v1/recording-splits/{split['id']}")
    assert polled.status_code == 200
    assert polled.json() == split


def test_same_point_while_open_returns_the_same_split(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    recording = _settled(services, api)
    first = _split(api, recording["id"]).json()
    again = _split(api, recording["id"])
    assert again.status_code == 200
    assert again.json()["id"] == first["id"]
    other = _split(api, recording["id"], AT_MS + 1000)
    assert other.status_code == 409
    assert other.json()["code"] == "split_in_progress"


def test_a_stalled_split_is_failed_by_the_next_request(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    recording = _settled(services, api)
    stalled = _split(api, recording["id"]).json()
    _sql(
        services,
        "UPDATE recording_splits SET created_at = now() - interval '31 minutes' WHERE id = :id",
        id=stalled["id"],
    )
    fresh = _split(api, recording["id"], AT_MS + 1000)
    assert fresh.status_code == 202
    assert fresh.json()["id"] != stalled["id"]
    old = api.get(f"/api/v1/recording-splits/{stalled['id']}").json()
    assert old["state"] == "failed"
    assert old["error"]["code"] == "storage_failed"
    assert old["finished_at"] is not None


def test_a_stalled_split_asked_again_at_the_same_point_is_replaced(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    recording = _settled(services, api)
    stalled = _split(api, recording["id"]).json()
    _sql(
        services,
        "UPDATE recording_splits SET created_at = now() - interval '31 minutes' WHERE id = :id",
        id=stalled["id"],
    )
    queue = redis.Redis.from_url(services.settings.redis_url)
    again = _split(api, recording["id"])
    assert again.status_code == 202, again.text
    fresh = again.json()
    assert fresh["id"] != stalled["id"]
    assert (fresh["state"], fresh["at_ms"]) == ("queued", AT_MS)
    assert queue.zscore("eclume:default", f"split:{fresh['id']}")
    old = api.get(f"/api/v1/recording-splits/{stalled['id']}").json()
    assert (old["state"], old["error"]["code"]) == ("failed", "storage_failed")


def test_a_split_near_the_stale_limit_is_not_cut_twice(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    recording = _settled(services, api)
    running = _split(api, recording["id"]).json()
    _sql(
        services,
        "UPDATE recording_splits SET state = 'running', started_at = now(),"
        " created_at = now() - interval '29 minutes' WHERE id = :id",
        id=running["id"],
    )
    queue = redis.Redis.from_url(services.settings.redis_url)
    queue.zrem("eclume:default", f"split:{running['id']}")
    again = _split(api, recording["id"])
    assert again.status_code == 200
    assert again.json()["id"] == running["id"]
    assert queue.zscore("eclume:default", f"split:{running['id']}") is None


def test_a_running_split_is_not_stale_inside_its_own_timeout(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    """Staleness runs from `started_at`: a split that waited in the queue is not replaced while it works."""
    api = as_user(make_user())
    recording = _settled(services, api)
    running = _split(api, recording["id"]).json()
    _sql(
        services,
        "UPDATE recording_splits SET state = 'running', started_at = now() - interval '2 minutes',"
        " created_at = now() - interval '31 minutes' WHERE id = :id",
        id=running["id"],
    )
    same = _split(api, recording["id"])
    assert (same.status_code, same.json()["id"]) == (200, running["id"])
    other = _split(api, recording["id"], AT_MS + 1000)
    assert (other.status_code, other.json()["code"]) == (409, "split_in_progress")


def test_a_running_split_whose_worker_died_is_replaced(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    recording = _settled(services, api)
    running = _split(api, recording["id"]).json()
    _sql(
        services,
        "UPDATE recording_splits SET state = 'running', started_at = now() - interval '31 minutes',"
        " created_at = now() - interval '40 minutes' WHERE id = :id",
        id=running["id"],
    )
    again = _split(api, recording["id"])
    assert again.status_code == 202
    assert again.json()["id"] != running["id"]
    assert api.get(f"/api/v1/recording-splits/{running['id']}").json()["state"] == "failed"


class _ReplacedMidUploadStorage(Storage):
    """Runs `hook` (in a thread) right after the first part is uploaded, as if time passed during the upload."""

    def __init__(self, settings: Settings, hook: Callable[[], None]) -> None:
        super().__init__(settings)
        self.hook = hook
        self.uploaded: list[str] = []

    async def upload_from(self, path: Path, key: str, content_type: str) -> None:
        await super().upload_from(path, key, content_type)
        self.uploaded.append(key)
        if len(self.uploaded) == 1:
            await asyncio.to_thread(self.hook)


@pytest.mark.parametrize("same_point", [True, False])
def test_a_split_replaced_while_running_does_not_commit(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services, *, same_point: bool
):
    account = make_user()
    api = as_user(account)
    recording = _settled(services, api)
    first = _split(api, recording["id"]).json()
    second: dict[str, Any] = {}

    def replace() -> None:
        _sql(
            services,
            "UPDATE recording_splits SET started_at = now() - interval '31 minutes',"
            " created_at = now() - interval '40 minutes' WHERE id = :id",
            id=first["id"],
        )
        response = _split(api, recording["id"], AT_MS if same_point else AT_MS + 1000)
        assert response.status_code == 202, response.text
        second.update(response.json())

    async def go() -> str:
        engine = make_engine(services.settings.database_url)
        storage = _ReplacedMidUploadStorage(services.settings, replace)
        try:
            return await run_split(engine, storage, AsyncMock(), first["id"], fake_cut)
        finally:
            await engine.dispose()

    assert run(go()) == "replaced"
    old = api.get(f"/api/v1/recording-splits/{first['id']}").json()
    assert (old["state"], old["recording_ids"]) == ("failed", [])
    parts = _sql(services, "SELECT part_ids FROM recording_splits WHERE id = :id", id=first["id"])[0][0]
    assert not any(_exists(services, audio_key(account.user_id, part)) for part in parts)
    assert api.get(f"/api/v1/recordings/{recording['id']}").json()["status"] == "transcribed"
    run_cpu(services.settings)
    done = api.get(f"/api/v1/recording-splits/{second['id']}").json()
    assert (done["state"], done["error"]) == ("done", None)
    assert len(done["recording_ids"]) == 2


def test_busy_recording_is_409(as_user: Callable[[Account], Api], make_user: Callable[..., Account]):
    api = as_user(make_user())
    recording = upload_file(api, audio_bytes(300))
    busy = _split(api, recording["id"])
    assert busy.status_code == 409
    assert busy.json()["code"] == "recording_busy"


def test_deleted_audio_is_409(as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services):
    api = as_user(make_user())
    recording = _settled(services, api)
    _sql(
        services,
        "UPDATE recordings SET audio_key = NULL, listening_audio_key = NULL, audio_deleted_at = now() WHERE id = :id",
        id=recording["id"],
    )
    gone = _split(api, recording["id"])
    assert gone.status_code == 409
    assert gone.json()["code"] == "audio_deleted"


def test_parts_shorter_than_30_s_or_unknown_duration_are_422(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    recording = _settled(services, api)
    for at_ms in (29_999, DURATION_MS - 29_999):
        short = _split(api, recording["id"], at_ms)
        assert short.status_code == 422
        assert short.json()["errors"][0]["field"] == "at_ms"
    assert _split(api, recording["id"], 30_000, discard_after=True).status_code == 202
    unknown = _settled(services, api, seed="unknown", duration_ms=None)
    assert _split(api, unknown["id"]).status_code == 422


def test_split_needs_write_and_delete_scopes(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    session = as_user(make_user())
    recording = _settled(services, session)
    writer = session.pat("recordings:read", "recordings:write")
    denied = _split(writer, recording["id"])
    assert denied.status_code == 403
    assert denied.json()["required_scopes"] == ["recordings:delete"]
    both = session.pat("recordings:write", "recordings:delete")
    split = _split(both, recording["id"])
    assert split.status_code == 202
    assert session.pat("recordings:read").get(f"/api/v1/recording-splits/{split.json()['id']}").status_code == 200


def test_another_accounts_recording_and_split_are_404(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    owner = as_user(make_user())
    stranger = as_user(make_user())
    recording = _settled(services, owner)
    split = _split(owner, recording["id"]).json()
    assert _split(stranger, recording["id"]).status_code == 404
    assert stranger.get(f"/api/v1/recording-splits/{split['id']}").status_code == 404


# --- the cut (CPU worker) ---------------------------------------------------------------------------


def _mark(api: Api, recording_id: str, *at_ms: int) -> None:
    markers = [{"client_id": str(uuid4()), "at_ms": at, "note": f"at {at}"} for at in at_ms]
    assert api.post(f"/api/v1/recordings/{recording_id}/markers", json={"markers": markers}).status_code == 200


def _markers(api: Api, recording_id: str) -> list[int]:
    return [m["at_ms"] for m in api.get(f"/api/v1/recordings/{recording_id}/markers").json()["items"]]


def _exists(services: Services, key: str) -> bool:
    return run(Storage(services.settings).head_object(key))


def test_split_swaps_the_original_for_two_queued_parts(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    account = make_user()
    api = as_user(account)
    recording = _settled(services, api)
    api.patch(f"/api/v1/recordings/{recording['id']}", json={"title": "Weekly", "tags": ["team"]})
    _mark(api, recording["id"], 10_000, 70_000)
    split = _split(api, recording["id"]).json()
    run_cpu(services.settings)

    done = api.get(f"/api/v1/recording-splits/{split['id']}").json()
    assert done["state"] == "done", done
    assert done["finished_at"] is not None
    first_id, second_id = done["recording_ids"]
    assert api.get(f"/api/v1/recordings/{recording['id']}").status_code == 404
    first = api.get(f"/api/v1/recordings/{first_id}").json()
    second = api.get(f"/api/v1/recordings/{second_id}").json()
    assert (first["title"], second["title"]) == ("Weekly (1/2)", "Weekly (2/2)")
    assert (first["duration_ms"], second["duration_ms"]) == (AT_MS, DURATION_MS - AT_MS)
    assert first["tags"] == second["tags"] == ["team"]
    start = datetime.fromisoformat(recording["recorded_at"])
    assert datetime.fromisoformat(first["recorded_at"]) == start
    assert datetime.fromisoformat(second["recorded_at"]) == start + timedelta(milliseconds=AT_MS)
    for part in (first, second):
        assert part["job"]["state"] in {"queued", "running"}
        revisions = _sql(services, "SELECT revision FROM transcription_jobs WHERE recording_id = :id", id=part["id"])
        assert revisions == [(1,)]
        assert part["status"] in {"queued", "processing"}
        assert _exists(services, audio_key(account.user_id, part["id"]))
    assert (_markers(api, first_id), _markers(api, second_id)) == ([10_000], [20_000])
    original_key = audio_key(account.user_id, recording["id"])
    queued = _sql(services, "SELECT count(*) FROM storage_deletions WHERE key = :k", k=original_key)
    assert queued[0][0] == 1


def test_discarding_the_tail_keeps_one_part_with_the_original_title(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    recording = _settled(services, api)
    _mark(api, recording["id"], 10_000, 70_000)
    split = _split(api, recording["id"], discard_after=True).json()
    run_cpu(services.settings)
    done = api.get(f"/api/v1/recording-splits/{split['id']}").json()
    assert done["state"] == "done", done
    (only,) = done["recording_ids"]
    part = api.get(f"/api/v1/recordings/{only}").json()
    assert part["title"] == recording["title"]
    assert part["duration_ms"] == AT_MS
    assert _markers(api, only) == [10_000]


def _broken_cut(source: Path, *_: Any, **__: Any) -> list[Path]:  # noqa: ANN401
    msg = f"ffmpeg failed on {source.name}"
    raise AudioCutError(msg)


def _crashed_cut(*_: Any, **__: Any) -> list[Path]:  # noqa: ANN401
    msg = "what was being stored"
    raise RuntimeError(msg)


def test_a_failed_cut_leaves_the_original_untouched(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    account = make_user()
    api = as_user(account)
    recording = _settled(services, api)
    split = _split(api, recording["id"]).json()
    run_cpu(services.settings, cutter=_broken_cut)
    failed = api.get(f"/api/v1/recording-splits/{split['id']}").json()
    assert failed["state"] == "failed"
    assert failed["error"]["code"] == "audio_cut_failed"
    assert failed["recording_ids"] == []
    assert api.get(f"/api/v1/recordings/{recording['id']}").json()["status"] == "transcribed"
    parts = _sql(services, "SELECT part_ids FROM recording_splits WHERE id = :id", id=split["id"])[0][0]
    assert not any(_exists(services, audio_key(account.user_id, part)) for part in parts)
    again = _split(api, recording["id"])
    assert again.status_code == 202
    # A failure nobody foresaw is told by its class: its text may quote content.
    run_cpu(services.settings, cutter=_crashed_cut)
    crashed = api.get(f"/api/v1/recording-splits/{again.json()['id']}").json()
    assert crashed["error"] == {"code": "storage_failed", "message": "RuntimeError"}


def test_a_transcription_started_meanwhile_fails_the_split(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    recording = _settled(services, api)
    split = _split(api, recording["id"]).json()
    _sql(
        services,
        "INSERT INTO transcription_jobs (owner_id, recording_id, revision, state, options) "
        "SELECT owner_id, id, 2, 'running', '{}' FROM recordings WHERE id = :id",
        id=recording["id"],
    )
    run_cpu(services.settings)
    failed = api.get(f"/api/v1/recording-splits/{split['id']}").json()
    assert (failed["state"], failed["error"]["code"]) == ("failed", "recording_changed")
    assert api.get(f"/api/v1/recordings/{recording['id']}").status_code == 200


def test_a_recording_deleted_meanwhile_fails_the_split(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    recording = _settled(services, api)
    split = _split(api, recording["id"]).json()
    assert api.delete(f"/api/v1/recordings/{recording['id']}").status_code == 204
    run_cpu(services.settings)
    failed = api.get(f"/api/v1/recording-splits/{split['id']}").json()
    assert (failed["state"], failed["error"]["code"]) == ("failed", "recording_gone")


class _StuckStorage(Storage):
    """Uploads the first part, then hangs on the next until the job is cancelled."""

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.uploaded: list[str] = []
        self.stuck = asyncio.Event()

    async def upload_from(self, path: Path, key: str, content_type: str) -> None:
        if self.uploaded:
            self.stuck.set()
            await asyncio.Event().wait()
        await super().upload_from(path, key, content_type)
        self.uploaded.append(key)


def test_a_cancelled_split_is_failed_and_its_parts_deleted(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    """The timeout and a worker shutdown cancel the job in arq: the split does not stay `running`."""
    api = as_user(make_user())
    recording = _settled(services, api)
    split = _split(api, recording["id"]).json()

    async def go() -> list[str]:
        engine = make_engine(services.settings.database_url)
        storage = _StuckStorage(services.settings)
        redis_pool: ArqRedis = None  # type: ignore[assignment]  # only used after a split is done
        try:
            job = asyncio.create_task(run_split(engine, storage, redis_pool, split["id"], fake_cut))
            await storage.stuck.wait()
            job.cancel()
            with pytest.raises(asyncio.CancelledError):
                await job
            return storage.uploaded
        finally:
            await engine.dispose()

    uploaded = run(go())
    assert len(uploaded) == 1
    failed = api.get(f"/api/v1/recording-splits/{split['id']}").json()
    assert (failed["state"], failed["error"]["code"]) == ("failed", "storage_failed")
    assert failed["finished_at"] is not None
    assert not _exists(services, uploaded[0])
    assert api.get(f"/api/v1/recordings/{recording['id']}").json()["status"] == "transcribed"


def test_the_parts_inherit_the_collections_the_agent_added(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    recording = _settled(services, api)
    automatic = "5b0f3c3e-7e0a-4c8e-9a53-0d4f1f3d2c11"
    _sql(
        services,
        "UPDATE recordings SET collections_origin = 'auto', auto_collection_ids = ARRAY[CAST(:c AS uuid)],"
        " collection_ids = ARRAY[CAST(:c AS uuid)]"
        " WHERE id = :id",
        id=recording["id"],
        c=automatic,
    )
    _mark(api, recording["id"], 10_000, 70_000)
    split = _split(api, recording["id"]).json()
    run_cpu(services.settings)

    first_id, second_id = api.get(f"/api/v1/recording-splits/{split['id']}").json()["recording_ids"]
    for part_id in (first_id, second_id):
        copied = _sql(
            services,
            "SELECT collections_origin, auto_collection_ids, collection_ids FROM recordings WHERE id = :id",
            id=part_id,
        )
        # That collection does not exist: the parts do not take it.
        assert [(origin, [str(c) for c in ids], here) for origin, ids, here in copied] == [("auto", [automatic], [])]


def _lose_the_commit_reply(monkeypatch: pytest.MonkeyPatch, *, stay_down: bool) -> None:
    """The transaction that ran `_commit_parts` commits and then raises, as if the connection dropped on the reply."""
    real_tx, real_commit = splits.system_tx, splits._commit_parts  # noqa: SLF001
    state = {"committed": False, "down": False}

    async def commit(*args: Any, **kwargs: Any) -> None:  # noqa: ANN401
        await real_commit(*args, **kwargs)
        state["committed"] = True

    @contextlib.asynccontextmanager
    async def tx(engine: Any):  # noqa: ANN202, ANN401
        if state["down"]:
            msg = "connection lost"
            raise ConnectionResetError(msg)
        async with real_tx(engine) as conn:
            yield conn
        if state["committed"]:
            state["committed"], state["down"] = False, stay_down
            msg = "connection reset after the commit"
            raise ConnectionResetError(msg)

    monkeypatch.setattr(splits, "_commit_parts", commit)
    monkeypatch.setattr(splits, "system_tx", tx)


def _run_split_once(services: Services, split_id: str) -> str:
    async def go() -> str:
        engine = make_engine(services.settings.database_url)
        pool = await create_pool(RedisSettings.from_dsn(services.settings.redis_url))
        try:
            return await run_split(engine, Storage(services.settings), pool, split_id, fake_cut)
        finally:
            await pool.aclose()
            await engine.dispose()

    return run(go())


def test_a_lost_commit_reply_keeps_the_parts_and_the_done_split(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
):
    """The commit landed and only its reply was lost: nothing is deleted, the split stays `done`."""
    account = make_user()
    api = as_user(account)
    recording = _settled(services, api)
    split = _split(api, recording["id"]).json()
    _lose_the_commit_reply(monkeypatch, stay_down=False)
    assert _run_split_once(services, split["id"]) == "done"
    done = api.get(f"/api/v1/recording-splits/{split['id']}").json()
    assert done["state"] == "done", done
    for part in done["recording_ids"]:
        assert api.get(f"/api/v1/recordings/{part}").status_code == 200
        assert _exists(services, audio_key(account.user_id, part))


def test_an_unreadable_state_after_a_lost_commit_reply_deletes_nothing(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
):
    """The database stays unreachable after the reply is lost: the parts stay for the storage reconciliation."""
    account = make_user()
    api = as_user(account)
    recording = _settled(services, api)
    split = _split(api, recording["id"]).json()
    _lose_the_commit_reply(monkeypatch, stay_down=True)
    _run_split_once(services, split["id"])
    parts = _sql(services, "SELECT part_ids FROM recording_splits WHERE id = :id", id=split["id"])[0][0]
    assert all(_exists(services, audio_key(account.user_id, part)) for part in parts)


class _DeletesTheAccount(Storage):
    """After the last part uploads, the account is deleted: the split row goes with it (ON DELETE CASCADE)."""

    def __init__(self, settings: Settings, api: Api) -> None:
        super().__init__(settings)
        self.api = api
        self.uploaded: list[str] = []

    async def upload_from(self, path: Path, key: str, content_type: str) -> None:
        await super().upload_from(path, key, content_type)
        self.uploaded.append(key)
        if len(self.uploaded) == 2:
            deleted = await asyncio.to_thread(self.api.post, "/api/v1/me/delete", json={"password": PASSWORD})
            assert deleted.status_code == 204, deleted.text


def test_an_account_deleted_mid_split_leaves_no_part_in_the_bucket(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    """The split row is gone (not unreadable): nothing can own the parts, so the failure deletes them at once."""
    api = as_user(make_user())
    recording = _settled(services, api)
    split = _split(api, recording["id"]).json()

    async def go() -> list[str]:
        engine = make_engine(services.settings.database_url)
        storage = _DeletesTheAccount(services.settings, api)
        pool = await create_pool(RedisSettings.from_dsn(services.settings.redis_url))
        try:
            assert await run_split(engine, storage, pool, split["id"], fake_cut) == "recording_gone"
            return storage.uploaded
        finally:
            await pool.aclose()
            await engine.dispose()

    uploaded = run(go())
    assert len(uploaded) == 2
    assert not any(_exists(services, key) for key in uploaded)
