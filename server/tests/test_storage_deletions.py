"""Bucket deletion queue: database triggers, drain with retry and reconciliation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from sqlalchemy import text

from eclume_server.db.session import make_engine
from eclume_server.storage import Storage
from eclume_server.storage_deletions import drain, reconcile, retry_delay
from eclume_server_testing.api import audio_bytes, upload_file
from eclume_server_testing.harness import run

if TYPE_CHECKING:
    from collections.abc import Callable

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services


def _sql(services: Services, statement: str, **params: Any) -> Any:  # noqa: ANN401
    async def go(conn: Any) -> Any:  # noqa: ANN401
        result = await conn.execute(text(statement), params)
        return result.all() if result.returns_rows else None

    return run(services.sql(go))


def _queued(services: Services, recording_id: str) -> set[tuple[str | None, str | None]]:
    rows = _sql(
        services,
        "SELECT key, prefix FROM storage_deletions WHERE key LIKE '%' || :r || '%' OR prefix LIKE '%' || :r || '%'",
        r=recording_id,
    )
    return {(key, prefix) for key, prefix in rows}


def test_deleting_the_recording_queues_audio_and_artifacts_in_the_same_transaction(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    recording = upload_file(api, audio_bytes(4200))
    audio_key = _sql(services, "SELECT audio_key FROM recordings WHERE id = :r", r=recording["id"])[0][0]
    assert _queued(services, recording["id"]) == set()
    assert api.delete(f"/api/v1/recordings/{recording['id']}").status_code == 204
    assert _queued(services, recording["id"]) == {(audio_key, None), (None, f"recordings/{recording['id']}/")}


def test_upload_in_progress_of_the_deleted_account_queues_the_abort(
    make_user: Callable[..., Account], as_user: Callable[[Account], Api], services: Services
):
    account = make_user()
    api = as_user(account)
    created = api.post(
        "/api/v1/uploads",
        json={"filename": "a.opus", "content_type": "audio/ogg; codecs=opus", "size_bytes": 1000, "sha256": "ab" * 32},
    )
    assert created.status_code == 201, created.text
    upload = _sql(services, "SELECT audio_key, s3_upload_id FROM uploads WHERE id = :u", u=created.json()["id"])[0]
    _sql(services, "DELETE FROM users WHERE id = :u", u=account.user_id)
    rows = _sql(
        services, "SELECT key, s3_upload_id FROM storage_deletions WHERE s3_upload_id = :s", s=upload.s3_upload_id
    )
    assert rows == [(upload.audio_key, upload.s3_upload_id)]


def _s3_keys(services: Services, prefix: str) -> list[str]:
    listed = services.s3().list_objects_v2(Bucket=services.settings.s3_bucket, Prefix=prefix)
    return [obj["Key"] for obj in listed.get("Contents", [])]


def _run_with_engine(services: Services, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
    async def go() -> Any:  # noqa: ANN401
        engine = make_engine(services.settings.database_url)
        try:
            return await fn(engine, *args, **kwargs)
        finally:
            await engine.dispose()

    return run(go())


def test_drain_deletes_key_prefix_and_multipart_and_empties_the_queue(services: Services):
    s3, bucket = services.s3(), services.settings.s3_bucket
    tag = uuid4()
    key, prefix = f"users/{tag}/recordings/{tag}/audio", f"recordings/{tag}/"
    for name in (key, f"{prefix}r1/transcript.raw.json", f"{prefix}transcript.raw.json"):
        s3.put_object(Bucket=bucket, Key=name, Body=b"x")
    upload_id = s3.create_multipart_upload(Bucket=bucket, Key=f"users/{tag}/pendente")["UploadId"]
    _sql(
        services,
        "INSERT INTO storage_deletions (key, prefix, s3_upload_id) VALUES "
        "(:k, NULL, NULL), (NULL, :p, NULL), (:m, NULL, :u)",
        k=key,
        p=prefix,
        m=f"users/{tag}/pendente",
        u=upload_id,
    )
    storage = Storage(services.settings)
    while _run_with_engine(services, drain, storage):
        pass
    assert _s3_keys(services, f"users/{tag}/") == []
    assert _s3_keys(services, prefix) == []
    pending = s3.list_multipart_uploads(Bucket=bucket, Prefix=f"users/{tag}/").get("Uploads", [])
    assert pending == []
    assert (
        _sql(
            services, "SELECT count(*) FROM storage_deletions WHERE key LIKE :t OR prefix = :p", t=f"%{tag}%", p=prefix
        )[0][0]
        == 0
    )


class _BrokenStorage:
    async def delete_keys(self, _keys: list[str]) -> None:
        msg = "S3 fora do ar"
        raise ConnectionError(msg)


def test_failure_postpones_with_growing_backoff_and_never_gives_up(services: Services):
    now = datetime.now(UTC) + timedelta(days=1)
    # A drain takes a batch, oldest first: what other tests left queued would keep this row out of it.
    while _run_with_engine(services, drain, Storage(services.settings), now=now):
        pass
    key = f"users/{uuid4()}/quebrado"
    _sql(services, "INSERT INTO storage_deletions (key) VALUES (:k)", k=key)
    for attempt, delay in ((1, timedelta(minutes=1)), (2, timedelta(minutes=2)), (3, timedelta(minutes=4))):
        _run_with_engine(services, drain, _BrokenStorage(), now=now)
        row = _sql(
            services, "SELECT attempts, last_error, next_attempt_at FROM storage_deletions WHERE key = :k", k=key
        )[0]
        assert (row.attempts, row.next_attempt_at - now) == (attempt, delay)
        assert row.last_error == "ConnectionError"
        now = row.next_attempt_at
    assert retry_delay(20) == timedelta(hours=1)
    _run_with_engine(services, drain, Storage(services.settings), now=now)
    assert _sql(services, "SELECT count(*) FROM storage_deletions WHERE key = :k", k=key)[0][0] == 0


class _RefusesOne:
    """A storage that refuses to delete one key and records the others."""

    def __init__(self, refused: str) -> None:
        self.refused = refused
        self.deleted: list[str] = []

    async def delete_keys(self, keys: list[str]) -> None:
        if self.refused in keys:
            msg = "access denied"
            raise PermissionError(msg)
        self.deleted.extend(keys)


def test_an_object_the_storage_refuses_does_not_hold_back_the_ones_queued_after_it(services: Services):
    tag = uuid4()
    refused, later = f"users/{tag}/refused", f"users/{tag}/later"
    # Due long before what any other test queues, so the batch holds only these two, the refused one first.
    due = datetime(2000, 1, 1, tzinfo=UTC)
    for key, at in ((refused, due), (later, due + timedelta(minutes=1))):
        _sql(services, "INSERT INTO storage_deletions (key, next_attempt_at) VALUES (:k, :at)", k=key, at=at)
    storage = _RefusesOne(refused)
    assert _run_with_engine(services, drain, storage, now=due + timedelta(hours=1)) == 1
    assert storage.deleted == [later]
    left = _sql(services, "SELECT key, attempts FROM storage_deletions WHERE key LIKE :t", t=f"users/{tag}/%")
    assert left == [(refused, 1)]
    _sql(services, "DELETE FROM storage_deletions WHERE key = :k", k=refused)


def test_reconciliation_queues_only_the_old_orphans(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    kept = upload_file(api, audio_bytes(4300))
    kept_key = _sql(services, "SELECT audio_key FROM recordings WHERE id = :r", r=kept["id"])[0][0]
    s3, bucket = services.s3(), services.settings.s3_bucket
    tag = uuid4()
    orphan_audio, orphan_prefix = f"users/{tag}/recordings/{tag}/audio", f"recordings/{tag}/"
    s3.put_object(Bucket=bucket, Key=orphan_audio, Body=b"x")
    s3.put_object(Bucket=bucket, Key=f"{orphan_prefix}r1/transcript.raw.json", Body=b"{}")
    orphan_upload = s3.create_multipart_upload(Bucket=bucket, Key=f"users/{tag}/pendente")["UploadId"]

    storage = Storage(services.settings)
    # Too recent: the 24 h margin protects them.
    _run_with_engine(services, reconcile, storage)
    assert (
        _sql(
            services,
            "SELECT count(*) FROM storage_deletions WHERE key LIKE :t OR prefix = :p",
            t=f"%{tag}%",
            p=orphan_prefix,
        )[0][0]
        == 0
    )

    later = datetime.now(UTC) + timedelta(days=2)
    _run_with_engine(services, reconcile, storage, now=later)
    queued = {
        (row.key, row.prefix, row.s3_upload_id)
        for row in _sql(services, "SELECT key, prefix, s3_upload_id FROM storage_deletions")
    }
    assert (orphan_audio, None, None) in queued
    assert (None, orphan_prefix, None) in queued
    assert (f"users/{tag}/pendente", None, orphan_upload) in queued
    assert not any(kept_key in (key, prefix) for key, prefix, _ in queued)
    assert (None, f"recordings/{kept['id']}/", None) not in queued
    # A second pass does not duplicate.
    before = _sql(services, "SELECT count(*) FROM storage_deletions")[0][0]
    _run_with_engine(services, reconcile, storage, now=later)
    assert _sql(services, "SELECT count(*) FROM storage_deletions")[0][0] == before


def test_reconciliation_keeps_an_old_agent_attachment(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    session = api.post("/api/v1/agent/sessions", json={"title": ""}).json()
    attached = api.post(
        f"/api/v1/agent/sessions/{session['id']}/files", files={"file": ("nota.txt", b"oi", "text/plain")}
    )
    assert attached.status_code == 201, attached.text
    [(key,)] = _sql(services, "SELECT storage_key FROM agent_files WHERE id = :f", f=attached.json()["id"])
    stray = f"users/{uuid4()}/agent/{uuid4()}/{uuid4()}"
    services.s3().put_object(Bucket=services.settings.s3_bucket, Key=stray, Body=b"x")

    later = datetime.now(UTC) + timedelta(days=2)
    _run_with_engine(services, reconcile, Storage(services.settings), now=later)
    queued = {row[0] for row in _sql(services, "SELECT key FROM storage_deletions WHERE key IS NOT NULL")}
    assert key not in queued
    assert stray in queued


def test_reconciliation_queues_the_renditions_a_purged_recording_left_behind(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    purged, retained = upload_file(api, audio_bytes(4301)), upload_file(api, audio_bytes(4302))
    s3, bucket = services.s3(), services.settings.s3_bucket
    stranded = f"recordings/{purged['id']}/r1/listening.ogg"
    kept = f"recordings/{retained['id']}/r1/listening.ogg"
    transcript = f"recordings/{purged['id']}/r1/transcript.raw.json"
    for key in (stranded, kept, transcript):
        s3.put_object(Bucket=bucket, Key=key, Body=b"x")
    _sql(
        services,
        "UPDATE recordings SET audio_key = NULL, audio_deleted_at = now() WHERE id = :r",
        r=purged["id"],
    )

    storage = Storage(services.settings)
    later = datetime.now(UTC) + timedelta(days=2)
    _run_with_engine(services, reconcile, storage)
    assert _sql(services, "SELECT count(*) FROM storage_deletions WHERE key = :k", k=stranded)[0][0] == 0
    _run_with_engine(services, reconcile, storage, now=later)
    queued = {row[0] for row in _sql(services, "SELECT key FROM storage_deletions WHERE key IS NOT NULL")}
    assert stranded in queued
    assert kept not in queued
    assert transcript not in queued
    _run_with_engine(services, reconcile, storage, now=later)
    assert _sql(services, "SELECT count(*) FROM storage_deletions WHERE key = :k", k=stranded)[0][0] == 1
