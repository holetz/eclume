"""A recording or account deleted during a transcription leaves nothing of the worker in the bucket.

The drain empties the folder the moment the row goes; the GPU worker keeps writing after that (the
transcript, the embeddings, the listening copy), so what it writes last is cleaned by whatever message
ends the job: the failure, the cancellation (a message of its own) or the ingestion. Every cleanup goes
through the durable deletion queue, so a storage failure is retried by the drain. A recording that still
exists never loses anything to a failure or a cancellation.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import text

from eclume_server import worker
from eclume_server.db.session import make_engine
from eclume_server.storage import Storage, artifacts_prefix
from eclume_server.storage_deletions import drain
from eclume_server.worker import ingest_transcript, transcription_failed
from eclume_server_testing.api import audio_bytes, upload_file
from eclume_server_testing.fakes import ENGINE_INFO, LISTENING_AUDIO, raw_transcript, run_cpu, run_gpu
from eclume_server_testing.fakes import _put_json as put_json
from eclume_server_testing.harness import run

if TYPE_CHECKING:
    from collections.abc import Callable

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services


class _Redis:
    """The two calls the return jobs make on Redis after the database work."""

    def __init__(self) -> None:
        self.jobs: list[tuple[Any, ...]] = []

    async def delete(self, *_keys: str) -> None:
        return None

    async def hget(self, _key: str, _field: str) -> None:
        return None

    async def enqueue_job(self, *args: Any, **_kwargs: Any) -> None:  # noqa: ANN401
        self.jobs.append(args)


class _FlakyStorage(Storage):
    """Every deletion fails until `broken` is cleared: the bucket is down while the drain tries."""

    broken = False

    async def delete_keys(self, keys: list[str]) -> None:
        if self.broken:
            msg = "bucket unavailable"
            raise OSError(msg)
        await super().delete_keys(keys)


def _sql(services: Services, statement: str, **params: Any) -> Any:  # noqa: ANN401
    async def go(conn: Any) -> Any:  # noqa: ANN401
        result = await conn.execute(text(statement), params)
        return result.all() if result.returns_rows else None

    return run(services.sql(go))


def _keys(services: Services, recording_id: str) -> list[str]:
    listed = services.s3().list_objects_v2(Bucket=services.settings.s3_bucket, Prefix=artifacts_prefix(recording_id))
    return sorted(obj["Key"] for obj in listed.get("Contents", []))


def _queued(services: Services, recording_id: str) -> list[Any]:
    """The recording's own rows of the deletion queue, which also holds what other tests left."""
    query = "SELECT key, prefix FROM storage_deletions WHERE concat(key, prefix) LIKE '%' || :r || '%'"
    return _sql(services, query, r=recording_id)


def _drain_all(services: Services, storage: Storage | None = None) -> None:
    async def go() -> None:
        engine = make_engine(services.settings.database_url)
        try:
            while await drain(engine, storage or Storage(services.settings)):
                pass
        finally:
            await engine.dispose()

    run(go())


def _deliver(  # noqa: PLR0913
    services: Services,
    function: Any,  # noqa: ANN401
    job: str,
    rid: str,
    *args: Any,  # noqa: ANN401
    versioned: bool = True,
    revision: int = 1,
) -> _Redis:
    """Run a return job outside arq; `versioned=False` is an old worker, whose `_job_id` carries no revision."""

    async def go() -> _Redis:
        engine = make_engine(services.settings.database_url)
        redis = _Redis()
        ctx = {
            "engine": engine,
            "storage": Storage(services.settings),
            "redis": redis,
            "job_id": f"{job}:{rid}:{revision}" if versioned else None,
        }
        try:
            await function(ctx, rid, *args)
        finally:
            await engine.dispose()
        return redis

    return run(go())


def _write(services: Services, rid: str, *names: str, revision: int = 1) -> None:
    """What the GPU worker puts in the bucket, by name."""
    storage = Storage(services.settings)
    prefix = f"{artifacts_prefix(rid)}r{revision}/"

    async def go() -> None:
        for name in names:
            if name == "listening.ogg":
                await asyncio.to_thread(
                    storage._s3.put_object,  # noqa: SLF001
                    Bucket=storage.bucket,
                    Key=prefix + name,
                    Body=LISTENING_AUDIO,
                )
            else:
                await put_json(storage, prefix + name, raw_transcript())

    run(go())


def _delete(kind: str, api: Api, account: Account, services: Services, rid: str) -> None:
    if kind == "recording":
        assert api.delete(f"/api/v1/recordings/{rid}").status_code == 204
    else:
        _sql(services, "DELETE FROM users WHERE id = :u", u=account.user_id)


def _setup(
    kind: str,
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    seed: int,
) -> tuple[str, Callable[[], None]]:
    """A recording whose transcription is on the GPU, deleted (or its account) and drained before the worker writes."""
    account = make_user()
    api = as_user(account)
    rid = upload_file(api, audio_bytes(seed))["id"]
    _delete(kind, api, account, services, rid)
    _drain_all(services)
    assert _keys(services, rid) == []
    return rid, lambda: None


KINDS = ["recording", "account"]
ALL = ("transcript.raw.json", "speaker_embeddings.json", "listening.ogg")


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("versioned", [True, False])
def test_failure_after_the_embeddings_upload_failed_leaves_nothing(
    kind: str,
    versioned: bool,  # noqa: FBT001
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
):
    """The embeddings upload failed: the transcript is already in the bucket."""
    rid, _ = _setup(kind, as_user, make_user, services, 9100 + (kind == "account") * 10 + versioned)
    _write(services, rid, "transcript.raw.json")
    assert _keys(services, rid)
    _deliver(
        services, transcription_failed, "transcription_failed", rid, "upload_failed", "x", "upload", versioned=versioned
    )
    _drain_all(services)
    assert _keys(services, rid) == []


@pytest.mark.parametrize("kind", KINDS)
def test_failure_after_all_the_uploads_leaves_nothing(
    kind: str,
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
):
    rid, _ = _setup(kind, as_user, make_user, services, 9120 + (kind == "account"))
    _write(services, rid, *ALL)
    _deliver(services, transcription_failed, "transcription_failed", rid, "engine_error", "x", "upload")
    _drain_all(services)
    assert _keys(services, rid) == []


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("written", [ALL[:2], ALL])
def test_cancellation_leaves_nothing(
    kind: str,
    written: tuple[str, ...],
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
):
    """Cancel seen, deleted before the transcript upload or during the listening upload."""
    rid, _ = _setup(kind, as_user, make_user, services, 9140 + (kind == "account") * 10 + len(written))
    _write(services, rid, *written)
    assert _keys(services, rid)
    _deliver(services, worker.transcription_cancelled, "transcription_cancelled", rid)
    _drain_all(services)
    assert _keys(services, rid) == []


@pytest.mark.parametrize("kind", KINDS)
def test_ingestion_of_a_deleted_recording_queues_the_cleanup_and_a_storage_failure_retries(
    kind: str,
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
):
    rid, _ = _setup(kind, as_user, make_user, services, 9160 + (kind == "account"))
    _write(services, rid, *ALL)
    storage = _FlakyStorage(services.settings)
    storage.broken = True

    async def go() -> None:
        engine = make_engine(services.settings.database_url)
        ctx = {"engine": engine, "storage": storage, "redis": _Redis(), "job_id": f"ingest_transcript:{rid}:1"}
        try:
            key = f"{artifacts_prefix(rid)}r1/transcript.raw.json"
            await ingest_transcript(ctx, rid, key, None, ENGINE_INFO)
        finally:
            await engine.dispose()

    run(go())  # the broken bucket does not fail the message
    queued = _sql(services, "SELECT count(*) FROM storage_deletions WHERE prefix = :p", p=artifacts_prefix(rid))
    assert queued == [(1,)]
    _drain_all(services, storage)  # still down: nothing is lost, the row stays and is postponed
    assert _keys(services, rid)
    assert _sql(services, "SELECT attempts FROM storage_deletions WHERE prefix = :p", p=artifacts_prefix(rid)) == [(1,)]
    _sql(services, "UPDATE storage_deletions SET next_attempt_at = now() WHERE prefix = :p", p=artifacts_prefix(rid))
    storage.broken = False
    _drain_all(services, storage)
    assert _keys(services, rid) == []


def test_a_duplicated_late_message_queues_a_cleanup_each_time_and_the_drain_empties_them_all(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    """A row already waiting does not stop the next one: a row being drained looks waiting until its batch commits."""
    rid, _ = _setup("recording", as_user, make_user, services, 9180)
    _write(services, rid, "transcript.raw.json")
    for _ in range(3):
        _deliver(services, transcription_failed, "transcription_failed", rid, "engine_error", "x", "asr")
        _deliver(services, worker.transcription_cancelled, "transcription_cancelled", rid)
    queued = _sql(services, "SELECT count(*) FROM storage_deletions WHERE prefix = :p", p=artifacts_prefix(rid))
    assert queued == [(6,)]
    _drain_all(services)
    assert _keys(services, rid) == []
    assert _sql(services, "SELECT count(*) FROM storage_deletions WHERE prefix = :p", p=artifacts_prefix(rid)) == [(0,)]


class _RacingStorage(Storage):
    """After the drain empties the folder and before its batch commits, the worker uploads and its message arrives."""

    def __init__(self, settings: Any, prefix: str, during: Callable[[], Any]) -> None:  # noqa: ANN401
        super().__init__(settings)
        self.prefix = prefix
        self.during = during
        self.fired = False
        self._listed: str | None = None

    async def list_keys(self, prefix: str) -> list[str]:
        self._listed = prefix
        return await super().list_keys(prefix)

    async def delete_keys(self, keys: list[str]) -> None:
        await super().delete_keys(keys)
        if not self.fired and self._listed == self.prefix:
            self.fired = True
            await self.during()


@pytest.mark.parametrize("message", ["cancelled", "failed", "ingested"])
def test_an_upload_and_its_message_during_the_drain_of_the_same_recording_leave_nothing(
    message: str,
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
):
    """The row being drained is still in the table when the message arrives: the message queues its own row."""
    api = as_user(make_user())
    rid = upload_file(api, audio_bytes(9185 + len(message)))["id"]
    assert api.delete(f"/api/v1/recordings/{rid}").status_code == 204
    assert _sql(services, "SELECT count(*) FROM storage_deletions WHERE prefix = :p", p=artifacts_prefix(rid)) == [(1,)]

    async def during() -> None:
        storage = Storage(services.settings)
        prefix = f"{artifacts_prefix(rid)}r1/"
        for name in ALL:
            await put_json(storage, prefix + name, raw_transcript())
        engine = make_engine(services.settings.database_url)
        ctx = {"engine": engine, "storage": storage, "redis": _Redis(), "job_id": f"x:{rid}:1"}
        try:
            if message == "cancelled":
                await worker.transcription_cancelled(ctx, rid)
            elif message == "failed":
                await transcription_failed(ctx, rid, "engine_error", "x", "asr")
            else:
                await ingest_transcript(ctx, rid, prefix + "transcript.raw.json", None, ENGINE_INFO)
        finally:
            await engine.dispose()

    racing = _RacingStorage(services.settings, artifacts_prefix(rid), during)
    _drain_all(services, racing)
    assert racing.fired
    _drain_all(services)
    assert _keys(services, rid) == []


def test_an_existing_recording_loses_nothing_to_a_failure_or_a_cancellation(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    """Including a retranscription: revision 1 is in use, revision 2 failed or was cancelled."""
    api = as_user(make_user())
    rid = upload_file(api, audio_bytes(9200))["id"]
    run_gpu(services.settings)
    run_cpu(services.settings)
    assert api.post(f"/api/v1/recordings/{rid}/retranscribe").status_code == 202
    _write(services, rid, *ALL, revision=2)
    before = _keys(services, rid)
    assert any("/r1/" in key for key in before)

    for revision in (1, 2):
        _deliver(services, worker.transcription_cancelled, "transcription_cancelled", rid, revision=revision)
    _deliver(services, worker.transcription_cancelled, "transcription_cancelled", rid, versioned=False)
    _deliver(services, transcription_failed, "transcription_failed", rid, "engine_error", "x", "upload", revision=1)
    assert _queued(services, rid) == []
    _drain_all(services)
    assert _keys(services, rid) == before
    # A cancellation message never touches the open job: the database already holds its state.
    body = api.get(f"/api/v1/recordings/{rid}").json()
    assert (body["status"], body["job"]["state"]) == ("queued", "queued")


def test_two_workers_telling_of_a_dead_job_of_an_existing_recording_lose_it_nothing(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    """A live worker reaping a dead one's job and the dead one's own restart both send the message, with no `_job_id`."""
    api = as_user(make_user())
    rid = upload_file(api, audio_bytes(9210))["id"]
    run_gpu(services.settings)
    run_cpu(services.settings)
    assert api.post(f"/api/v1/recordings/{rid}/retranscribe").status_code == 202
    _write(services, rid, *ALL, revision=2)
    before = _keys(services, rid)

    async def both() -> None:
        engine = make_engine(services.settings.database_url)
        ctx = {"engine": engine, "storage": Storage(services.settings), "redis": _Redis(), "job_id": None}
        try:
            await asyncio.gather(
                worker.transcription_cancelled(ctx, rid), worker.transcription_cancelled(dict(ctx), rid)
            )
        finally:
            await engine.dispose()

    run(both())
    assert _queued(services, rid) == []
    _drain_all(services)
    assert _keys(services, rid) == before
    body = api.get(f"/api/v1/recordings/{rid}").json()
    assert (body["status"], body["job"]["state"]) == ("queued", "queued")
