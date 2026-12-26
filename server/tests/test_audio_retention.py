"""Audio retention: the account preference, the ceiling, the daily purge and a recording without audio."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from eclume_server.audio_retention import effective_days, purge_due_audio
from eclume_server.db.session import make_engine, system_tx
from eclume_server.storage import Storage
from eclume_server_testing.api import audio_bytes, upload_file
from eclume_server_testing.fakes import drain_storage, run_cpu, run_gpu, transcribed
from eclume_server_testing.harness import run

if TYPE_CHECKING:
    from collections.abc import Callable

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services

URL = "/api/v1/me/audio-retention"
ADMIN = "/api/v1/admin/settings"


def _sql(services: Services, statement: str, **params: Any) -> list[Any]:  # noqa: ANN401
    async def go(conn: Any) -> list[Any]:  # noqa: ANN401
        result = await conn.execute(text(statement), params)
        return result.all() if result.returns_rows else []

    return run(services.sql(go))


def _purge(services: Services, now: datetime) -> int:
    async def go() -> int:
        engine = make_engine(services.settings.database_url)
        try:
            return await purge_due_audio(engine, now)
        finally:
            await engine.dispose()

    return run(go())


def _object_count(services: Services, key: str) -> int:
    return services.s3().list_objects_v2(Bucket=services.settings.s3_bucket, Prefix=key)["KeyCount"]


def _keys(services: Services, prefix: str) -> list[str]:
    listed = services.s3().list_objects_v2(Bucket=services.settings.s3_bucket, Prefix=prefix)
    return [obj["Key"] for obj in listed.get("Contents", [])]


def _audio_key(services: Services, recording_id: str) -> str | None:
    return _sql(services, "SELECT audio_key FROM recordings WHERE id = :r", r=recording_id)[0][0]


def _listening_key(services: Services, recording_id: str) -> str | None:
    return _sql(services, "SELECT listening_audio_key FROM recordings WHERE id = :r", r=recording_id)[0][0]


def _queued(services: Services, *keys: str) -> set[str]:
    rows = _sql(services, "SELECT key FROM storage_deletions WHERE key = ANY(:keys)", keys=list(keys))
    return {row[0] for row in rows}


@pytest.mark.parametrize(
    ("user", "ceiling", "expected"),
    [(None, None, None), (None, 30, None), (90, None, 90), (90, 30, 30), (10, 30, 10)],
)
def test_effective_days(user: int | None, ceiling: int | None, expected: int | None):
    assert effective_days(user, ceiling) == expected


def test_preference_defaults_off_and_is_capped_by_the_ceiling(
    make_user: Callable[..., Account], as_user: Callable[[Account], Api], admin: Api
):
    owner = as_user(make_user())
    assert owner.get(URL).json() == {"days": None, "max_days": None, "effective_days": None}
    assert owner.patch(URL, json={"days": 90}).json() == {"days": 90, "max_days": None, "effective_days": 90}
    assert admin.patch(ADMIN, json={"retention": {"audio_max_days": 30}}).status_code == 200
    # The value typed stays; the window in force is the capped one.
    assert owner.get(URL).json() == {"days": 90, "max_days": 30, "effective_days": 30}
    assert owner.patch(URL, json={"days": None}).json() == {"days": None, "max_days": 30, "effective_days": None}
    assert admin.patch(ADMIN, json={"retention": {"audio_max_days": None}}).json()["retention"] == {
        "audio_max_days": None
    }


def test_preference_validation_and_scopes(make_user: Callable[..., Account], as_user: Callable[[Account], Api]):
    owner = as_user(make_user())
    for body in ({}, {"days": 0}, {"days": 3651}, {"days": "x"}, {"days": 5, "other": 1}):
        assert owner.patch(URL, json=body).status_code == 422, body
    owner.patch(URL, json={"days": 7})
    reader = owner.pat("recordings:read")
    assert reader.get(URL).json()["days"] == 7
    assert reader.patch(URL, json={"days": 8}).status_code == 403
    assert owner.pat("people:read").get(URL).status_code == 403


def test_purge_removes_only_the_audio_of_due_recordings(
    make_user: Callable[..., Account], as_user: Callable[[Account], Api], services: Services
):
    off, on = as_user(make_user()), as_user(make_user())
    kept = transcribed(off, services.settings)
    old = transcribed(on, services.settings)
    key = _audio_key(services, old["id"])
    listening = _listening_key(services, old["id"])
    assert key is not None
    assert listening == f"recordings/{old['id']}/r1/listening.ogg"
    assert _object_count(services, listening) == 1
    on.patch(URL, json={"days": 30})

    # The purge covers the whole database, and other tests leave due recordings: its count is not this test's.
    _purge(services, datetime.now(UTC) + timedelta(days=10))
    assert _audio_key(services, old["id"]) == key
    assert _queued(services, key, listening) == set()

    assert _purge(services, datetime.now(UTC) + timedelta(days=40)) >= 1
    assert _audio_key(services, old["id"]) is None
    assert _listening_key(services, old["id"]) is None
    # The original and its rendition leave together.
    assert _queued(services, key, listening) == {key, listening}
    assert _audio_key(services, kept["id"]) is not None
    assert _listening_key(services, kept["id"]) is not None
    drain_storage(services.settings)
    assert _object_count(services, key) == 0
    assert _object_count(services, listening) == 0

    body = on.get(f"/api/v1/recordings/{old['id']}").json()
    assert body["audio_deleted_at"] is not None
    assert body["transcript_id"] == old["transcript_id"]
    assert on.get(f"/api/v1/transcripts/{old['transcript_id']}").status_code == 200
    assert off.get(f"/api/v1/recordings/{kept['id']}").json()["audio_deleted_at"] is None
    # A second run finds nothing left to delete for this recording.
    assert _purge(services, datetime.now(UTC) + timedelta(days=41)) == 0


def test_ceiling_does_not_delete_for_an_account_that_left_it_off(
    make_user: Callable[..., Account], as_user: Callable[[Account], Api], admin: Api, services: Services
):
    owner = as_user(make_user())
    recording = upload_file(owner, audio_bytes(4601))
    assert admin.patch(ADMIN, json={"retention": {"audio_max_days": 1}}).status_code == 200
    _purge(services, datetime.now(UTC) + timedelta(days=400))
    assert _audio_key(services, recording["id"]) is not None
    assert admin.patch(ADMIN, json={"retention": {"audio_max_days": None}}).status_code == 200


def test_a_recording_with_an_open_job_is_skipped(
    make_user: Callable[..., Account], as_user: Callable[[Account], Api], services: Services
):
    owner = as_user(make_user())
    owner.patch(URL, json={"days": 1})
    recording = upload_file(owner, audio_bytes(4602))
    assert recording["status"] in {"queued", "processing"}
    _purge(services, datetime.now(UTC) + timedelta(days=10))
    assert _audio_key(services, recording["id"]) is not None


def test_a_recording_without_audio_answers_410_and_refuses_retranscription(
    make_user: Callable[..., Account], as_user: Callable[[Account], Api], services: Services
):
    owner = as_user(make_user())
    recording = transcribed(owner, services.settings)
    assert recording["listening_audio"] is True
    audio = f"/api/v1/recordings/{recording['id']}/audio"
    location = owner.get(audio, follow_redirects=False).headers["location"]
    listening = owner.get(audio, params={"variant": "listening"}, follow_redirects=False).headers["location"]
    owner.patch(URL, json={"days": 1})
    _purge(services, datetime.now(UTC) + timedelta(days=5))

    for params in ({}, {"variant": "listening"}):
        gone = owner.get(audio, params=params, follow_redirects=False)
        assert gone.status_code == 410
        assert gone.json()["code"] == "audio_deleted"
    for signed_url in (location, listening):
        signed = owner.client.get(signed_url)
        assert signed.status_code == 410
        assert signed.json()["code"] == "audio_deleted"
    assert owner.get(f"/api/v1/recordings/{recording['id']}").json()["listening_audio"] is False

    again = owner.post(f"/api/v1/recordings/{recording['id']}/retranscribe")
    assert again.status_code == 409
    assert again.json()["code"] == "audio_deleted"


def test_no_voice_sample_from_a_recording_without_audio(
    make_user: Callable[..., Account], as_user: Callable[[Account], Api], admin: Api, services: Services
):
    assert admin.patch(ADMIN, json={"voice_identification": {"enabled": True}}).status_code == 200
    owner = as_user(make_user())
    person = owner.post("/api/v1/people", json={"name": "Person One"}).json()
    kept = transcribed(owner, services.settings)
    gone = transcribed(owner, services.settings)
    _sql(
        services,
        "UPDATE recordings SET audio_key = NULL, listening_audio_key = NULL, audio_deleted_at = now() WHERE id = :r",
        r=gone["id"],
    )
    for recording in (gone, kept):
        link = owner.patch(
            f"/api/v1/transcripts/{recording['transcript_id']}/speakers/S2", json={"person_id": person["id"]}
        )
        assert link.status_code == 200, link.text
    assert owner.get(f"/api/v1/people/{person['id']}/voiceprint").json()["sample_count"] == 1


def test_a_purged_recording_cannot_keep_a_rendition(
    make_user: Callable[..., Account], as_user: Callable[[Account], Api], services: Services
):
    owner = as_user(make_user())
    recording = transcribed(owner, services.settings)
    with pytest.raises(IntegrityError, match="recordings_listening_deleted_consistent"):
        _sql(
            services,
            "UPDATE recordings SET audio_key = NULL, audio_deleted_at = now(), "
            "listening_audio_key = 'recordings/x/r1/listening.ogg' WHERE id = :r",
            r=recording["id"],
        )


def test_a_recording_without_a_rendition_still_purges(
    make_user: Callable[..., Account], as_user: Callable[[Account], Api], services: Services
):
    owner = as_user(make_user())
    recording = upload_file(owner, audio_bytes(4603))
    run_gpu(services.settings, rendition="skipped")
    run_cpu(services.settings)
    key = _audio_key(services, recording["id"])
    assert key is not None
    assert _listening_key(services, recording["id"]) is None
    owner.patch(URL, json={"days": 1})
    assert _purge(services, datetime.now(UTC) + timedelta(days=5)) >= 1
    assert _audio_key(services, recording["id"]) is None
    assert _queued(services, key) == {key}


def test_purge_after_a_retranscription_leaves_no_rendition_behind(
    make_user: Callable[..., Account],
    as_user: Callable[[Account], Api],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
):
    owner = as_user(make_user())
    recording = upload_file(owner, audio_bytes(4604))
    run_gpu(services.settings)
    run_cpu(services.settings)
    rid = recording["id"]

    async def failing(*_args: object) -> None:
        raise OSError("bucket unavailable")

    # The cleanup after the commit fails: the previous revision's rendition stays in the bucket.
    monkeypatch.setattr(Storage, "delete_other_revisions", failing)
    assert owner.post(f"/api/v1/recordings/{rid}/retranscribe").status_code == 202
    run_gpu(services.settings)
    run_cpu(services.settings)
    previous = f"recordings/{rid}/r1/listening.ogg"
    current = f"recordings/{rid}/r2/listening.ogg"
    assert _listening_key(services, rid) == current
    assert _object_count(services, previous) == 1

    owner.patch(URL, json={"days": 1})
    assert _purge(services, datetime.now(UTC) + timedelta(days=5)) >= 1
    drain_storage(services.settings)
    assert [key for key in _keys(services, f"recordings/{rid}/") if key.endswith("/listening.ogg")] == []


def test_purge_after_a_failed_ingestion_leaves_no_rendition_behind(
    make_user: Callable[..., Account], as_user: Callable[[Account], Api], services: Services
):
    owner = as_user(make_user())
    recording = upload_file(owner, audio_bytes(4605))
    rid = recording["id"]
    # The worker uploaded the rendition, then the job was failed (the reaper) before the ingestion.
    run_gpu(services.settings)
    _sql(services, "UPDATE transcription_jobs SET state = 'failed' WHERE recording_id = :r", r=rid)
    run_cpu(services.settings)
    stranded = f"recordings/{rid}/r1/listening.ogg"
    assert _listening_key(services, rid) is None
    assert _object_count(services, stranded) == 1

    owner.patch(URL, json={"days": 1})
    assert _purge(services, datetime.now(UTC) + timedelta(days=5)) >= 1
    assert _queued(services, stranded) == {stranded}
    drain_storage(services.settings)
    assert _keys(services, f"recordings/{rid}/r1/listening") == []


def test_a_retained_recording_keeps_its_rendition_when_a_later_revision_failed(
    make_user: Callable[..., Account], as_user: Callable[[Account], Api], services: Services
):
    owner = as_user(make_user())
    recording = transcribed(owner, services.settings)
    rid = recording["id"]
    current = _listening_key(services, rid)
    assert current is not None
    assert owner.post(f"/api/v1/recordings/{rid}/retranscribe").status_code == 202
    run_gpu(services.settings)
    _sql(services, "UPDATE transcription_jobs SET state = 'failed' WHERE recording_id = :r AND revision = 2", r=rid)
    run_cpu(services.settings)
    # Not due: the purge leaves everything in place.
    _purge(services, datetime.now(UTC))
    assert _queued(services, current) == set()
    drain_storage(services.settings)
    assert _listening_key(services, rid) == current
    assert _object_count(services, current) == 1

    owner.patch(URL, json={"days": 1})
    assert _purge(services, datetime.now(UTC) + timedelta(days=5)) >= 1
    drain_storage(services.settings)
    assert [key for key in _keys(services, f"recordings/{rid}/") if key.endswith("/listening.ogg")] == []


def test_a_listening_copy_uploaded_after_the_purge_is_queued_at_once(
    make_user: Callable[..., Account], as_user: Callable[[Account], Api], services: Services
):
    owner = as_user(make_user())
    recording = upload_file(owner, audio_bytes(4606))
    rid = recording["id"]
    late = f"recordings/{rid}/r1/listening.ogg"
    run_gpu(services.settings)
    _sql(services, "UPDATE transcription_jobs SET state = 'failed' WHERE recording_id = :r", r=rid)
    owner.patch(URL, json={"days": 1})
    assert _purge(services, datetime.now(UTC) + timedelta(days=5)) >= 1
    drain_storage(services.settings)
    assert _object_count(services, late) == 0
    # The worker's upload lands after the purge; its ingestion is then obsolete.
    services.s3().put_object(Bucket=services.settings.s3_bucket, Key=late, Body=b"late")
    run_cpu(services.settings)
    assert _listening_key(services, rid) is None
    assert _queued(services, late) == {late}
    drain_storage(services.settings)
    assert _object_count(services, late) == 0


def test_a_purge_waiting_for_the_lock_honours_a_job_committed_meanwhile(
    make_user: Callable[..., Account], as_user: Callable[[Account], Api], services: Services
):
    owner = as_user(make_user())
    recording = transcribed(owner, services.settings)
    rid = recording["id"]
    owner.patch(URL, json={"days": 1})

    async def go() -> None:
        engine = make_engine(services.settings.database_url)
        try:
            async with system_tx(engine) as holder:
                await holder.execute(text("SELECT 1 FROM recordings WHERE id = :r FOR UPDATE"), {"r": rid})
                purge = asyncio.create_task(purge_due_audio(engine, datetime.now(UTC) + timedelta(days=5)))
                # The purge selected its candidate and now waits for the row lock.
                for _ in range(100):
                    await asyncio.sleep(0.05)
                    waiting = await holder.execute(
                        text(
                            "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
                            "AND datname = current_database() AND query LIKE '%FOR UPDATE OF r%'"
                        )
                    )
                    if waiting.scalar_one():
                        break
                await holder.execute(
                    text("UPDATE transcription_jobs SET state = 'queued' WHERE recording_id = :r"), {"r": rid}
                )
            await purge
        finally:
            await engine.dispose()

    run(go())
    assert _audio_key(services, rid) is not None
    assert _listening_key(services, rid) is not None
    assert _queued(services, f"recordings/{rid}/r1/listening.ogg") == set()
