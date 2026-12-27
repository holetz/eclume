"""Worker crons: the `WorkerSettings` registry and the three tasks that had no test.

The registry is a literal table, on purpose: removing a cron or changing the schedule forces a test review.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest
from arq import create_pool
from arq.connections import RedisSettings
from sqlalchemy import text

from eclume_server import storage_deletions
from eclume_server.config import Settings
from eclume_server.db.session import make_engine
from eclume_server.queue import GPU_QUEUE, transcribe_job_id
from eclume_server.storage import Storage
from eclume_server.summary_chat import reap_stalled_chats
from eclume_server.worker import (
    complete_uploads,
    dispatch_transcriptions,
    drain_storage_deletions,
    expire_pairing_codes,
    expire_uploads,
    purge_audio,
    purge_expired,
    reap_stalled_jobs,
    reconcile_storage,
    resume_pipelines,
    worker_settings,
)
from eclume_server_testing.api import audio_bytes, override_quotas, upload_file
from eclume_server_testing.fakes import run_cpu, run_gpu
from eclume_server_testing.harness import run

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from uuid import UUID

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services

# (function, minute, hour, weekday, second): what arq stores in each schedule field.
CRONS = [
    (expire_uploads, {0, 30}, None, None, 0),
    (complete_uploads, {10, 40}, None, None, 0),
    (expire_pairing_codes, 15, None, None, 0),
    (purge_expired, 40, 3, None, 0),
    (purge_audio, 50, 3, None, 0),
    (reap_stalled_jobs, None, None, None, 0),
    (dispatch_transcriptions, None, None, None, 15),
    (resume_pipelines, set(range(2, 60, 5)), None, None, 0),
    (drain_storage_deletions, None, None, None, 30),
    (reconcile_storage, 0, 4, "sun", 0),
]


def test_registry_of_the_crons_with_schedule_unique_and_no_run_at_startup():
    registered = worker_settings(Settings())["cron_jobs"]
    assert [job.coroutine for job in registered] == [c[0] for c in CRONS]
    for job, (func, minute, hour, weekday, second) in zip(registered, CRONS, strict=True):
        assert job.name == f"cron:{func.__name__}"
        assert (job.minute, job.hour, job.weekday, job.second) == (minute, hour, weekday, second), job.name
        assert (job.month, job.day, job.microsecond) == (None, None, 123456), job.name
        assert job.run_at_startup is False, job.name
        assert job.unique is True, job.name


def _cron(services: Services, func: Callable[[dict[str, Any]], Any]) -> Any:  # noqa: ANN401
    """Run the cron function the way arq calls it: with the worker's `ctx` (engine, Redis, bucket)."""

    async def go() -> Any:  # noqa: ANN401
        engine = make_engine(services.settings.database_url)
        pool = await create_pool(RedisSettings.from_dsn(services.settings.redis_url))
        try:
            return await func({"engine": engine, "redis": pool, "storage": Storage(services.settings)})
        finally:
            await pool.aclose()
            await engine.dispose()

    return run(go())


def _sql(services: Services, statement: str, **params: Any) -> Any:  # noqa: ANN401
    async def go(conn: Any) -> Any:  # noqa: ANN401
        result = await conn.execute(text(statement), params)
        return result.all() if result.returns_rows else None

    return run(services.sql(go))


def _pairing_ids(services: Services, *ids: str) -> set[str]:
    rows = _sql(services, "SELECT id FROM pairing_codes WHERE id = ANY(CAST(:ids AS uuid[]))", ids=list(ids))
    return {str(row[0]) for row in rows}


def test_pairing_deletes_only_the_unused_one_expired_over_a_day_ago(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    session = as_user(make_user())
    old, recent, used = (session.post("/api/v1/devices/pairing-codes").json()["id"] for _ in range(3))
    _sql(services, "UPDATE pairing_codes SET expires_at = now() - interval '2 days' WHERE id = :id", id=old)
    # Edge: a recently expired one stays (the one-day window), and a used one stays even when old (it keeps the `token_id`).
    _sql(services, "UPDATE pairing_codes SET expires_at = now() - interval '1 hour' WHERE id = :id", id=recent)
    _sql(
        services,
        "UPDATE pairing_codes SET expires_at = now() - interval '2 days', used_at = now() - interval '2 days'"
        " WHERE id = :id",
        id=used,
    )
    assert _cron(services, expire_pairing_codes) >= 1
    assert _pairing_ids(services, old, recent, used) == {recent, used}
    assert _cron(services, expire_pairing_codes) == 0


def _reply_of(services: Services, owner: UUID) -> UUID:
    """A reply of the adjustment chat open for an hour, in a recording of its own."""
    sql = (
        "WITH r AS (INSERT INTO recordings (id, owner_id, title, status, source, recorded_at, size_bytes, content_type,"
        " content_hash) VALUES (gen_random_uuid(), :owner, 'x', 'transcribed', 'desktop', now(), 1, 'audio/ogg',"
        " gen_random_uuid()::text) RETURNING id, owner_id), t AS (INSERT INTO transcripts (owner_id, recording_id,"
        " revision, language, duration_ms) SELECT owner_id, id, 1, 'pt', 1 FROM r RETURNING id, owner_id, recording_id)"
        " INSERT INTO summary_chat_messages (owner_id, recording_id, transcript_id, role, status, created_at)"
        " SELECT owner_id, recording_id, id, 'assistant', 'running', now() - interval '1 hour' FROM t RETURNING id"
    )
    return _sql(services, sql, owner=owner)[0][0]


def _code_of(services: Services, owner: UUID) -> UUID:
    """A pairing code of the account expired for two days, never used."""
    sql = (
        "INSERT INTO pairing_codes (user_id, code_hmac, expires_at)"
        " VALUES (:owner, gen_random_uuid()::text, now() - interval '2 days') RETURNING id"
    )
    return _sql(services, sql, owner=owner)[0][0]


@pytest.mark.parametrize(
    ("make", "sweep", "stale"),
    [
        (_code_of, lambda engine: expire_pairing_codes({"engine": engine}), "pairing_codes WHERE used_at IS NULL"),
        (_reply_of, reap_stalled_chats, "summary_chat_messages WHERE status = 'running'"),
    ],
    ids=["codes", "replies"],
)
def test_a_sweep_leaves_the_row_somebody_holds_and_takes_the_others_of_the_account(
    make_user: Callable[..., Account],
    services: Services,
    make: Callable[[Services, UUID], UUID],
    sweep: Callable[[Any], Any],
    stale: str,
):
    """One that waited, as the deletion of the account does, could hold what the other wants."""
    owner = make_user().user_id
    rows = {make(services, owner) for _ in range(3)}
    held = sorted(rows)[1]
    left = text(f"SELECT id FROM {stale} AND id = ANY(:ids)")  # noqa: S608 — a literal of the parameters above

    async def go() -> list[set[UUID]]:
        engine = make_engine(services.settings.database_url)
        seen = []
        try:
            async with engine.connect() as holder:
                await holder.execute(text(f"SELECT 1 FROM {stale} AND id = :id FOR UPDATE"), {"id": held})  # noqa: S608
                async with asyncio.timeout(10):
                    await sweep(engine)
                seen.append(set((await holder.execute(left, {"ids": list(rows)})).scalars()))
            await sweep(engine)
            async with engine.connect() as conn:
                seen.append(set((await conn.execute(left, {"ids": list(rows)})).scalars()))
        finally:
            await engine.dispose()
        return seen

    assert run(go()) == [{held}, set()]


def _gpu_queue(services: Services) -> list[str]:
    async def read() -> list[str]:
        pool = await create_pool(RedisSettings.from_dsn(services.settings.redis_url))
        try:
            return [job_id.decode() for job_id in await pool.zrange(GPU_QUEUE, 0, -1)]
        finally:
            await pool.aclose()

    return run(read())


@pytest.fixture
def _drain_gpu(services: Services) -> Iterator[None]:
    """Finish by draining `eclume:gpu`: a dispatched and forgotten job would stay open for the other tests."""
    yield
    while _gpu_queue(services):
        run_gpu(services.settings)
        run_cpu(services.settings)


@pytest.mark.usefixtures("_drain_gpu")
def test_dispatch_puts_the_held_job_on_the_gpu_only_when_the_window_opens(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    override_quotas(services, api, {"gpu_minutes_24h": 2})
    first = upload_file(api, audio_bytes(2000, seed="crons-longa"), duration_ms=150_000)
    waiting = upload_file(api, audio_bytes(2000, seed="crons-espera"))
    run_gpu(services.settings)
    run_cpu(services.settings)
    job = transcribe_job_id(waiting["id"], 1)
    # Edge: with the 24 h minutes exceeded the account is held, and the cron dispatches nothing of it.
    # (the cron's return counts the whole database, so the proof is the queue and the recording's status.)
    _cron(services, dispatch_transcriptions)
    assert job not in _gpu_queue(services)
    assert api.get(f"/api/v1/recordings/{waiting['id']}").json()["status"] == "queued"

    # The window opens (the first one's dispatch leaves the 24 h): the cron dispatches the held one, once.
    _sql(
        services,
        "UPDATE transcription_jobs SET dispatched_at = now() - interval '25 hours' WHERE recording_id = :r",
        r=first["id"],
    )
    assert _cron(services, dispatch_transcriptions) >= 1
    assert _gpu_queue(services).count(job) == 1
    # A second pass does not repeat the dispatch.
    _cron(services, dispatch_transcriptions)
    assert _gpu_queue(services).count(job) == 1


def test_reconcile_queues_the_old_orphan_and_spares_the_recent_and_the_known(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
):
    api = as_user(make_user())
    kept = upload_file(api, audio_bytes(2000, seed="crons-conhecida"))
    kept_key = _sql(services, "SELECT audio_key FROM recordings WHERE id = :r", r=kept["id"])[0][0]
    s3, bucket = services.s3(), services.settings.s3_bucket
    tag = uuid4()
    orphan = f"users/{tag}/recordings/{tag}/audio"
    s3.put_object(Bucket=bucket, Key=orphan, Body=b"x")

    def queued() -> set[tuple[str | None, str | None]]:
        rows = _sql(services, "SELECT key, prefix FROM storage_deletions")
        return {(key, prefix) for key, prefix in rows}

    before = {row[0] for row in _sql(services, "SELECT id FROM storage_deletions")}
    try:
        # Edge: the freshly created object is inside the 24 h margin and stays out of the queue.
        _cron(services, reconcile_storage)
        assert not any(orphan in pair for pair in queued())

        # With the margin zeroed the orphan enters the queue; the audio of a recording in the database never does.
        monkeypatch.setattr(storage_deletions, "ORPHAN_AGE", -timedelta(hours=1))
        assert _cron(services, reconcile_storage) >= 1
        assert (orphan, None) in queued()
        assert not any(kept_key in pair or f"recordings/{kept['id']}/" in pair for pair in queued())
        # A second pass does not duplicate what is already queued.
        assert _cron(services, reconcile_storage) == 0
    finally:
        # Undo everything this pass queued, including other tests' orphans.
        _sql(services, "DELETE FROM storage_deletions WHERE id <> ALL(CAST(:ids AS uuid[]))", ids=list(before))
        s3.delete_object(Bucket=bucket, Key=orphan)
