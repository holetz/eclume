"""Multipart upload: signed parts, dedup and resume by hash, mismatched hash and enqueueing."""

from __future__ import annotations

import asyncio
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
import redis
from arq.connections import RedisSettings, create_pool
from sqlalchemy import text

from eclume_server import upload_completion
from eclume_server.storage import Storage
from eclume_server.worker import complete_uploads, expire_uploads, shutdown, startup
from eclume_server_testing.api import PASSWORD, audio_bytes, put_parts, upload_file
from eclume_server_testing.harness import run

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator

    from sqlalchemy.ext.asyncio import AsyncConnection

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services

MIB = 1024 * 1024


def _body(data: bytes, **fields: object) -> dict[str, object]:
    return {
        "filename": "2026-09-18 11-00 Teams.opus",
        "content_type": "audio/ogg; codecs=opus",
        "size_bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        **fields,
    }


def _queued_job(services: Services, job_id: str) -> tuple[str, tuple, dict] | None:
    import pickle  # noqa: PLC0415 — arq serializes the job with pickle

    client = redis.Redis.from_url(services.settings.redis_url)
    raw = client.get(f"arq:job:{job_id}")
    in_queue = client.zscore("eclume:gpu", job_id) is not None
    if raw is None or not in_queue:
        return None
    job = pickle.loads(raw)  # noqa: S301 — data the test itself enqueued
    return job["f"], job["a"], job["k"]


def test_upload_in_parts_creates_recording_and_enqueues_transcribe(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    account = make_user(name="Mariana Couto")
    pat = as_user(account).pat("recordings:write", "recordings:read")
    data = audio_bytes(12 * MIB)
    created = pat.post(
        "/api/v1/uploads",
        json=_body(
            data,
            title="Alinhamento do programa de lideranças",
            recorded_at="2026-09-18T14:00:05Z",
            language="pt-BR",
            source="desktop",
            capture={"meeting_app": "teams", "device_name": "NB-MARIANA", "client_version": "eclume-desktop/0.3.0"},
            tags=["programa-liderancas"],
            metadata={"cliente": "Metalúrgica Serra Azul"},
        ),
    )
    assert created.status_code == 201
    upload = created.json()
    assert upload["status"] == "in_progress"
    assert upload["part_size"] == 5 * MIB
    assert upload["part_count"] == 3
    assert [p["part_number"] for p in upload["parts"]] == [1, 2, 3]
    assert upload["parts"][0]["url"].startswith("https://testserver/api/v1/uploads/")
    assert upload["recording_id"] is None

    parts = put_parts(pat, upload, data)
    completed = pat.post(f"/api/v1/uploads/{upload['id']}/complete", json={"parts": parts})
    assert completed.status_code == 201
    recording = completed.json()
    assert recording["status"] == "queued"
    assert recording["title"] == "Alinhamento do programa de lideranças"
    assert recording["source"] == "desktop"
    assert recording["owner"] == {"id": str(account.user_id), "name": "Mariana Couto"}
    assert recording["content_hash"] == f"sha256:{upload['sha256']}"
    assert recording["job"]["state"] == "queued"
    assert recording["job"]["error"] is None
    assert recording["capture"]["meeting_app"] == "teams"

    job = _queued_job(services, f"transcribe:{recording['id']}:1")
    assert job is not None
    function, args, _ = job
    assert function == "transcribe"
    recording_id, key, options = args
    assert recording_id == recording["id"]
    assert key == f"users/{account.user_id}/recordings/{recording['id']}/audio"
    assert options == {
        "language": "pt",
        "min_speakers": None,
        "max_speakers": None,
        "engine": "whisperx-local",
        "model": "large-v3-turbo",
        "compute_type": "int8_float16",
        "batch_size": None,
        "fallback_model": "medium",
        "endpoint_url": None,
        "decoding": "sequential",
        "people_hotwords": False,
        "diarize": True,
        "diarization_model": "pyannote/speaker-diarization-community-1",
        "embeddings": False,
        "preprocess": {
            "highpass": {"enabled": True, "frequency_hz": 80},
            "denoise": {"enabled": True, "method": "rnnoise", "strength": 0.6},
            "loudnorm": {"enabled": True, "target_lufs": -16, "true_peak_db": -1.5, "lra": 11},
            "trim_silence": {"enabled": True, "min_silence_s": 3, "threshold_db": -50},
            "compact_silence": {"enabled": True, "threshold_db": -40, "min_silence_s": 3, "keep_s": 0.5},
            "split_channels": {"enabled": False},
        },
    }
    stored = services.s3().get_object(Bucket=services.settings.s3_bucket, Key=key)["Body"].read()
    assert stored == data

    again = pat.post(f"/api/v1/uploads/{upload['id']}/complete", json={"parts": parts})
    assert again.status_code == 201
    assert again.json()["id"] == recording["id"]
    assert pat.get(f"/api/v1/uploads/{upload['id']}").json()["status"] == "completed"


def test_same_hash_deduplicates_without_transfer(as_user: Callable[[Account], Api], make_user: Callable[..., Account]):
    api = as_user(make_user())
    data = audio_bytes(1000)
    recording = upload_file(api, data)
    response = api.post("/api/v1/uploads", json=_body(data))
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "deduplicated"
    assert body["recording_id"] == recording["id"]
    assert body["parts"] == []
    assert body["part_count"] == 0

    other = as_user(make_user())
    assert other.post("/api/v1/uploads", json=_body(data)).status_code == 201  # dedup is per user


def test_resume_by_hash_and_by_get(as_user: Callable[[Account], Api], make_user: Callable[..., Account]):
    api = as_user(make_user())
    data = audio_bytes(11 * MIB)
    upload = api.post("/api/v1/uploads", json=_body(data)).json()
    first = put_parts(api, upload, data, only={1})

    state = api.get(f"/api/v1/uploads/{upload['id']}").json()
    assert [p["part_number"] for p in state["parts_received"]] == [1]
    assert state["parts_received"][0]["etag"] == first[0]["etag"]
    assert state["parts_received"][0]["size_bytes"] == 5 * MIB

    resumed = api.post("/api/v1/uploads", json=_body(data))
    assert resumed.status_code == 201
    assert resumed.json()["id"] == upload["id"]
    assert [p["part_number"] for p in resumed.json()["parts"]] == [2, 3]

    urls = api.post(f"/api/v1/uploads/{upload['id']}/part-urls", json={"part_numbers": [2, 3]})
    assert urls.status_code == 200
    rest = put_parts(api, {**upload, "parts": urls.json()["parts"]}, data)
    assert api.post(f"/api/v1/uploads/{upload['id']}/part-urls", json={"part_numbers": [4]}).status_code == 422
    done = api.post(f"/api/v1/uploads/{upload['id']}/complete", json={"parts": first + rest})
    assert done.status_code == 201
    assert api.post(f"/api/v1/uploads/{upload['id']}/part-urls", json={"part_numbers": [1]}).status_code == 409


def _multipart(services: Services, upload_id: str) -> tuple[str, str]:
    async def go(conn: Any) -> Any:  # noqa: ANN401
        query = text("SELECT audio_key, s3_upload_id FROM uploads WHERE id = :u")
        return (await conn.execute(query, {"u": upload_id})).one()

    return tuple(run(services.sql(go)))


def _lose_multipart(services: Services, upload_id: str) -> None:
    """The multipart vanishes from the bucket (MinIO expired it or someone aborted it)."""
    key, s3_upload_id = _multipart(services, upload_id)
    services.s3().abort_multipart_upload(Bucket=services.settings.s3_bucket, Key=key, UploadId=s3_upload_id)


def test_vanished_multipart_is_expired_and_same_hash_opens_another(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    data = audio_bytes(1200)
    upload = api.post("/api/v1/uploads", json=_body(data)).json()
    _lose_multipart(services, upload["id"])

    state = api.get(f"/api/v1/uploads/{upload['id']}")
    assert state.status_code == 200
    assert (state.json()["status"], state.json()["parts_received"]) == ("expired", [])
    again = api.post("/api/v1/uploads", json=_body(data))
    assert again.status_code == 201
    assert again.json()["id"] != upload["id"]
    assert again.json()["status"] == "in_progress"


def test_resume_by_hash_with_vanished_multipart_opens_another(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    data = audio_bytes(1300)
    upload = api.post("/api/v1/uploads", json=_body(data)).json()
    _lose_multipart(services, upload["id"])
    again = api.post("/api/v1/uploads", json=_body(data))
    assert again.status_code == 201
    assert again.json()["id"] != upload["id"]
    assert api.get(f"/api/v1/uploads/{upload['id']}").json()["status"] == "expired"


def test_part_and_complete_with_vanished_multipart_return_409_upload_expired(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    data = audio_bytes(1400)
    upload = api.post("/api/v1/uploads", json=_body(data)).json()
    _lose_multipart(services, upload["id"])
    part = upload["parts"][0]
    put = api.client.put(part["url"], content=data, headers=part["headers"])
    assert (put.status_code, put.json()["code"]) == (409, "upload_expired")

    other = api.post("/api/v1/uploads", json=_body(audio_bytes(1500))).json()
    sent = put_parts(api, other, audio_bytes(1500))
    _lose_multipart(services, other["id"])
    done = api.post(f"/api/v1/uploads/{other['id']}/complete", json={"parts": sent})
    assert (done.status_code, done.json()["code"]) == (409, "upload_expired")
    assert api.get(f"/api/v1/uploads/{other['id']}").json()["status"] == "expired"


def test_repeated_complete_after_object_assembled_completes(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    data = audio_bytes(1600)
    upload = api.post("/api/v1/uploads", json=_body(data)).json()
    sent = put_parts(api, upload, data)
    # The previous `complete` assembled the object, but the commit failed: the upload stays `in_progress`.
    key, s3_upload_id = _multipart(services, upload["id"])
    services.s3().complete_multipart_upload(
        Bucket=services.settings.s3_bucket,
        Key=key,
        UploadId=s3_upload_id,
        MultipartUpload={"Parts": [{"PartNumber": p["part_number"], "ETag": p["etag"]} for p in sent]},
    )
    done = api.post(f"/api/v1/uploads/{upload['id']}/complete", json={"parts": sent})
    assert done.status_code == 201, done.text
    assert done.json()["status"] == "queued"


def _assembled(api: Api, data: bytes, monkeypatch: pytest.MonkeyPatch, **fields: object) -> dict[str, Any]:
    """An upload whose `complete` failed after the storage assembled the object."""
    upload = api.post("/api/v1/uploads", json=_body(data, **fields)).json()
    sent = put_parts(api, upload, data)

    async def fail(*_args: object) -> None:
        raise RuntimeError

    with monkeypatch.context() as patch:
        patch.setattr("eclume_server.upload_completion._finish", fail)
        with pytest.raises(RuntimeError):
            api.post(f"/api/v1/uploads/{upload['id']}/complete", json={"parts": sent})
    return upload


@pytest.mark.parametrize("overdue", [False, True])
def test_an_assembled_upload_is_never_expired_and_completes_without_its_parts(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    overdue: bool,  # noqa: FBT001
):
    api = as_user(make_user())
    data = audio_bytes(6 * MIB)
    upload = _assembled(api, data, monkeypatch)
    if overdue:
        _age(services, upload["id"])
        run(_sweep(services))
    else:
        part = upload["parts"][1]
        late = api.client.put(part["url"], content=data[5 * MIB :], headers=part["headers"])
        assert late.status_code == 200, late.text

    read = api.get(f"/api/v1/uploads/{upload['id']}").json()
    again = api.post("/api/v1/uploads", json=_body(data)).json()
    for answer in (read, again):
        assert (answer["id"], answer["status"], answer["parts"]) == (upload["id"], "in_progress", [])
        assert [(p["part_number"], p["size_bytes"]) for p in answer["parts_received"]] == [(1, 5 * MIB), (2, MIB)]

    parts = [{"part_number": p["part_number"], "etag": p["etag"]} for p in read["parts_received"]]
    done = api.post(f"/api/v1/uploads/{upload['id']}/complete", json={"parts": parts})
    assert (done.status_code, done.json()["status"]) == (201, "queued"), done.text


def test_a_storage_that_does_not_answer_expires_nothing_and_another_size_does(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
):
    api = as_user(make_user())
    data = audio_bytes(1650)
    upload = api.post("/api/v1/uploads", json=_body(data)).json()
    key, _ = _multipart(services, upload["id"])
    _lose_multipart(services, upload["id"])
    services.s3().put_object(Bucket=services.settings.s3_bucket, Key=key, Body=data[1:])

    async def silent(*_args: object) -> None:
        raise ConnectionError

    async def status(conn: AsyncConnection) -> str:
        return (await conn.execute(text("SELECT status FROM uploads WHERE id = :u"), {"u": upload["id"]})).scalar_one()

    with monkeypatch.context() as patch:
        patch.setattr(Storage, "object_size", silent)
        with pytest.raises(ConnectionError):
            api.get(f"/api/v1/uploads/{upload['id']}")
        with pytest.raises(ConnectionError):
            api.post("/api/v1/uploads", json=_body(data))
    assert run(services.sql(status)) == "in_progress"
    assert api.get(f"/api/v1/uploads/{upload['id']}").json()["status"] == "expired"


def test_aborting_an_assembled_upload_removes_its_object(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
):
    api = as_user(make_user())
    upload = _assembled(api, audio_bytes(1660), monkeypatch)
    key, _ = _multipart(services, upload["id"])
    assert api.delete(f"/api/v1/uploads/{upload['id']}").status_code == 204
    assert services.s3().list_objects_v2(Bucket=services.settings.s3_bucket, Prefix=key)["KeyCount"] == 0


def test_a_complete_whose_upload_is_aborted_before_the_hash_answers_the_409_of_an_aborted_one(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], monkeypatch: pytest.MonkeyPatch
):
    api = as_user(make_user())
    data = audio_bytes(1665)
    upload = api.post("/api/v1/uploads", json=_body(data)).json()
    url = f"/api/v1/uploads/{upload['id']}"
    sent = put_parts(api, upload, data)
    digest = Storage.sha256

    async def aborted_first(storage: Storage, key: str) -> str:
        assert (await asyncio.to_thread(api.delete, url)).status_code == 204
        return await digest(storage, key)

    monkeypatch.setattr(Storage, "sha256", aborted_first)
    done = api.post(f"{url}/complete", json={"parts": sent})
    assert (done.status_code, done.json()["code"]) == (409, "conflict"), done.text
    assert api.get(url).json()["status"] == "aborted"


def test_complete_whose_assembly_is_repeated_by_the_s3_client_completes(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], monkeypatch: pytest.MonkeyPatch
):
    api = as_user(make_user())
    data = audio_bytes(1670)
    upload = api.post("/api/v1/uploads", json=_body(data)).json()
    sent = put_parts(api, upload, data)
    assemble = Storage.complete_multipart

    async def twice(*args: Any) -> None:  # noqa: ANN401
        await assemble(*args)
        await assemble(*args)  # the first answer was lost: the retry finds no multipart

    monkeypatch.setattr(Storage, "complete_multipart", twice)
    done = api.post(f"/api/v1/uploads/{upload['id']}/complete", json={"parts": sent})
    assert (done.status_code, done.json().get("status")) == (201, "queued"), done.text


def test_mismatched_hash_becomes_job_failure(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    data = audio_bytes(2000)
    declared = hashlib.sha256(b"outro conteudo").hexdigest()
    upload = api.post("/api/v1/uploads", json=_body(data, sha256=declared)).json()
    parts = put_parts(api, upload, data)
    recording = api.post(f"/api/v1/uploads/{upload['id']}/complete", json={"parts": parts}).json()
    assert recording["status"] == "failed"
    assert recording["job"]["state"] == "failed"
    assert recording["job"]["error"]["code"] == "hash_mismatch"
    assert recording["content_hash"] == f"sha256:{hashlib.sha256(data).hexdigest()}"
    assert _queued_job(services, f"transcribe:{recording['id']}:1") is None
    # The declared hash was not tied to the failed recording: a new upload of it starts normally.
    assert api.post("/api/v1/uploads", json=_body(b"outro conteudo")).status_code == 201


def test_invalid_parts(as_user: Callable[[Account], Api], make_user: Callable[..., Account]):
    api = as_user(make_user())
    data = audio_bytes(6 * MIB)
    upload = api.post("/api/v1/uploads", json=_body(data)).json()
    url = upload["parts"][0]["url"]
    client = api.client

    assert client.put(url, content=b"curta").status_code == 409
    assert client.put(url.replace("sig=", "sig=0"), content=data[: 5 * MIB]).status_code == 401
    assert client.put(url.split("?")[0], content=data[: 5 * MIB]).status_code == 401
    forged = url.replace("/parts/1?", "/parts/2?")
    assert client.put(forged, content=data[5 * MIB :]).status_code == 401

    one = put_parts(api, upload, data, only={1})
    missing = api.post(f"/api/v1/uploads/{upload['id']}/complete", json={"parts": one})
    assert missing.status_code == 422
    wrong_etag = api.post(
        f"/api/v1/uploads/{upload['id']}/complete",
        json={"parts": [*one, {"part_number": 2, "etag": '"nao-existe"'}]},
    )
    assert wrong_etag.status_code == 422
    assert wrong_etag.json()["errors"][0]["field"] == "parts[1].etag"

    assert api.delete(f"/api/v1/uploads/{upload['id']}").status_code == 204
    assert api.get(f"/api/v1/uploads/{upload['id']}").json()["status"] == "aborted"
    assert client.put(url, content=data[: 5 * MIB]).status_code == 409


def test_creation_validation(as_user: Callable[[Account], Api], make_user: Callable[..., Account]):
    api = as_user(make_user())
    data = audio_bytes(100)
    cases = [
        ({"sha256": "ABC"}, "sha256"),
        ({"content_type": "text/plain"}, "content_type"),
        ({"size_bytes": 0}, "size_bytes"),
        ({"size_bytes": 10_001 * 5 * MIB}, "size_bytes"),
        ({"language": "portugues"}, "language"),
        ({"collection_ids": ["01928f3a-1c00-7a00-8000-000000000801"]}, "collection_ids"),
        ({"kind": "palestra"}, "kind"),
        ({"recorded_at_source": "capture"}, "recorded_at_source"),
    ]
    for fields, field in cases:
        response = api.post("/api/v1/uploads", json=_body(data, **fields))
        assert response.status_code == 422, fields
        assert response.json()["errors"][0]["field"] == field


def test_date_source_and_kind(as_user: Callable[[Account], Api], make_user: Callable[..., Account]):
    api = as_user(make_user())
    when = "2026-09-18T14:00:05Z"

    def origin(**fields: object) -> tuple[str, str, str]:
        recording = upload_file(api, audio_bytes(100), **fields)
        return recording["recorded_at_source"], recording["kind"], recording["recorded_at"]

    # The apps (desktop and mobile) send the capture clock; the browser, the date the person
    # confirmed or typed.
    assert origin(source="desktop", recorded_at=when) == ("capture", "meeting", when)
    assert origin(source="mobile", recorded_at=when) == ("capture", "meeting", when)
    assert origin(recorded_at=when) == ("user", "meeting", when)
    assert origin(recorded_at=when, recorded_at_source="file_metadata", kind="note") == ("file_metadata", "note", when)
    source, kind, recorded_at = origin()
    assert (source, kind) == ("upload", "meeting")
    assert recorded_at != when


def test_upload_scope_and_owner(as_user: Callable[[Account], Api], make_user: Callable[..., Account]):
    owner = as_user(make_user())
    reader = owner.pat("recordings:read")
    data = audio_bytes(100)
    denied = reader.post("/api/v1/uploads", json=_body(data))
    assert denied.status_code == 403
    assert denied.json() | {"detail": None} == {
        "type": "https://eclume.dev/problems/insufficient-scope",
        "title": "Insufficient scope",
        "status": 403,
        "code": "insufficient_scope",
        "detail": None,
        "required_scopes": ["recordings:write"],
    }
    upload = owner.post("/api/v1/uploads", json=_body(data)).json()
    stranger = as_user(make_user())
    assert stranger.get(f"/api/v1/uploads/{upload['id']}").status_code == 404
    assert json.loads(stranger.delete(f"/api/v1/uploads/{upload['id']}").text)["code"] == "not_found"


def _age(services: Services, upload_id: str) -> str:
    """Puts the deadline of the upload in the past and returns its multipart."""

    async def age(conn: AsyncConnection) -> str:
        query = "UPDATE uploads SET expires_at = now() - interval '1 minute' WHERE id = :id RETURNING s3_upload_id"
        return (await conn.execute(text(query), {"id": upload_id})).scalar_one()

    return run(services.sql(age))


async def _sweep(services: Services, cron: Callable[[dict[str, Any]], Awaitable[int]] = expire_uploads) -> int:
    ctx: dict[str, Any] = {"settings": services.settings}
    ctx["redis"] = await create_pool(RedisSettings.from_dsn(services.settings.redis_url))
    await startup(ctx)
    try:
        return await cron(ctx)
    finally:
        await shutdown(ctx)
        await ctx["redis"].aclose()


def test_expired_uploads_are_discarded_by_worker(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    upload = api.post("/api/v1/uploads", json=_body(audio_bytes(100))).json()

    s3_upload_id = _age(services, upload["id"])
    assert api.get(f"/api/v1/uploads/{upload['id']}").json()["status"] == "expired"

    assert run(_sweep(services)) >= 1
    assert api.get(f"/api/v1/uploads/{upload['id']}").json()["status"] == "expired"
    pending = services.s3().list_multipart_uploads(Bucket=services.settings.s3_bucket).get("Uploads", [])
    assert s3_upload_id not in {u["UploadId"] for u in pending}


def test_the_server_ends_an_assembled_upload_no_client_completed(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
):
    api = as_user(make_user())
    data = audio_bytes(1680)
    upload = _assembled(api, data, monkeypatch, title="Kept")
    url = f"/api/v1/uploads/{upload['id']}"
    parts = {"parts": [{"part_number": 1, "etag": "any"}]}
    digest = Storage.sha256
    meanwhile = []

    async def client_comes_back(storage: Storage, key: str) -> str:
        meanwhile.append(await asyncio.to_thread(api.post, f"{url}/complete", json=parts))
        return await digest(storage, key)

    monkeypatch.setattr(Storage, "sha256", client_comes_back)
    run(_sweep(services, complete_uploads))
    assert (meanwhile, api.get(url).json()["status"]) == ([], "in_progress"), "its client still has its hour"
    monkeypatch.setattr(upload_completion, "CLIENT_WAIT", timedelta(0))
    assert run(_sweep(services, complete_uploads)) == 1
    assert [(r.status_code, r.json()["code"]) for r in meanwhile] == [(409, "upload_completing")]

    read = api.get(url).json()
    assert read["status"] == "completed"
    completed, created = api.post(f"{url}/complete", json=parts), api.post("/api/v1/uploads", json=_body(data))
    assert (completed.status_code, created.status_code) == (201, 200)
    assert completed.json()["id"] == created.json()["recording_id"] == read["recording_id"]
    recording = completed.json()
    assert (recording["title"], recording["status"], recording["source"]) == ("Kept", "queued", "upload")
    key, _ = _multipart(services, upload["id"])
    assembled_at = services.s3().head_object(Bucket=services.settings.s3_bucket, Key=key)["LastModified"]
    assert datetime.fromisoformat(recording["recorded_at"]) == assembled_at
    assert _queued_job(services, f"transcribe:{recording['id']}:1") is not None


def test_an_upload_the_server_cannot_end_goes_after_the_others_and_has_a_limit_of_tries(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
):
    api = as_user(make_user())
    broken, sound = (_assembled(api, audio_bytes(size), monkeypatch) for size in (1690, 1695))
    key, _ = _multipart(services, broken["id"])
    digest = Storage.sha256
    tries = []

    async def fails(storage: Storage, asked: str) -> str:
        if asked != key:
            return await digest(storage, asked)
        tries.append(asked)
        raise ConnectionError

    monkeypatch.setattr(Storage, "sha256", fails)
    monkeypatch.setattr(upload_completion, "CLIENT_WAIT", timedelta(0))
    monkeypatch.setattr(upload_completion, "ENDED_PER_RUN", 1)
    ended = [run(_sweep(services, complete_uploads)) for _ in range(upload_completion.MAX_TRIES + 3)]
    assert ended[:3] == [0, 1, 0]
    assert len(tries) == upload_completion.MAX_TRIES
    states = [api.get(f"/api/v1/uploads/{upload['id']}").json()["status"] for upload in (broken, sound)]
    assert states == ["in_progress", "completed"]


@pytest.mark.parametrize("change", ["aborted", "deleted", "deactivated"])
def test_the_server_ends_no_upload_that_was_aborted_or_whose_account_is_gone(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
):
    account = make_user()
    api = as_user(account)
    upload = _assembled(api, audio_bytes(1710), monkeypatch)
    digest = Storage.sha256

    async def meanwhile(storage: Storage, key: str) -> str:
        actual = await digest(storage, key)
        if change == "aborted":
            gone = await asyncio.to_thread(api.delete, f"/api/v1/uploads/{upload['id']}")
        else:
            gone = await asyncio.to_thread(api.post, "/api/v1/me/delete", json={"password": PASSWORD})
        assert gone.status_code == 204, gone.text
        return actual

    async def recordings(conn: AsyncConnection) -> int:
        query = text("SELECT count(*) FROM recordings WHERE owner_id = :u")
        return (await conn.execute(query, {"u": account.user_id})).scalar_one()

    async def deactivate(conn: AsyncConnection) -> None:
        await conn.execute(text("UPDATE users SET active = false WHERE id = :u"), {"u": account.user_id})

    if change == "deactivated":
        run(services.sql(deactivate))
    else:
        monkeypatch.setattr(Storage, "sha256", meanwhile)
    monkeypatch.setattr(upload_completion, "CLIENT_WAIT", timedelta(0))
    assert run(_sweep(services, complete_uploads)) == 0
    assert run(services.sql(recordings)) == 0


def test_part_without_content_length_above_expected_is_413(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account]
):
    api = as_user(make_user())
    data = audio_bytes(1700)
    upload = api.post("/api/v1/uploads", json=_body(data)).json()
    part = upload["parts"][0]

    def chunks() -> Iterator[bytes]:
        yield data
        yield b"sobra"

    put = api.client.put(part["url"], content=chunks(), headers=part["headers"])
    assert (put.status_code, put.json()["code"]) == (413, "payload_too_large")
    assert put_parts(api, upload, data)


def test_complete_with_another_in_progress_is_409_upload_completing_and_expired_lock_is_resumed(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    data = audio_bytes(1800)
    upload = api.post("/api/v1/uploads", json=_body(data)).json()
    sent = put_parts(api, upload, data)
    key = f"eclume:upload:completing:{upload['id']}"
    conn = redis.Redis.from_url(services.settings.redis_url)
    conn.set(key, "outro-processo", ex=120)
    busy = api.post(f"/api/v1/uploads/{upload['id']}/complete", json={"parts": sent})
    assert (busy.status_code, busy.json()["code"]) == (409, "upload_completing")
    assert int(busy.headers["Retry-After"]) > 0
    assert api.get(f"/api/v1/uploads/{upload['id']}").json()["status"] == "in_progress"

    # The dead process's lock expired: the next `complete` completes and leaves no lock.
    conn.delete(key)
    done = api.post(f"/api/v1/uploads/{upload['id']}/complete", json={"parts": sent})
    assert done.status_code == 201, done.text
    assert conn.exists(key) == 0


def test_complete_unique_violation_is_409_not_500(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    monkeypatch: Any,  # noqa: ANN401
):
    api = as_user(make_user())
    data = audio_bytes(1600, seed="conflito")
    upload = api.post("/api/v1/uploads", json=_body(data)).json()
    sent = put_parts(api, upload, data)

    async def collide(conn: AsyncConnection, *_args: object) -> None:
        name = "recordings_owner_id_content_hash_key"
        await conn.execute(text(f"DO $$ BEGIN RAISE unique_violation USING CONSTRAINT = '{name}'; END $$"))

    monkeypatch.setattr("eclume_server.upload_completion._finish", collide)
    response = api.post(f"/api/v1/uploads/{upload['id']}/complete", json={"parts": sent})
    assert response.status_code == 409, response.text


def test_concurrent_complete_of_the_same_content_never_fails(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account]
):
    api = as_user(make_user())
    data = audio_bytes(1600, seed="mesmo-conteudo")
    uploads = []
    for n in range(3):  # the default quota allows three open uploads
        # A declared hash that differs from the content: every completion stores the real hash.
        declared = hashlib.sha256(f"declarado-{n}".encode()).hexdigest()
        upload = api.post("/api/v1/uploads", json=_body(data, sha256=declared)).json()
        uploads.append((upload, put_parts(api, upload, data)))

    def complete(item: tuple[dict[str, Any], list[dict[str, Any]]]) -> Any:  # noqa: ANN401
        upload, sent = item
        return api.post(f"/api/v1/uploads/{upload['id']}/complete", json={"parts": sent})

    with ThreadPoolExecutor(max_workers=len(uploads)) as pool:
        results = list(pool.map(complete, uploads))
    assert [r.status_code for r in results] == [201] * len(uploads), [r.text for r in results]
    assert len({r.json()["id"] for r in results}) == 1
