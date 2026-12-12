"""The proper-noun correction in the chain: after the agenda type is settled, before the fields.

Every term, name and sentence here is invented: no production recording, transcript or account vocabulary.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Any
from uuid import UUID

import pytest
from sqlalchemy import select

from eclume_server import worker
from eclume_server.db import tables as t
from eclume_server.glossary import CORRECTION_THRESHOLD, correct_recording
from eclume_server_testing import fakes
from eclume_server_testing.api import agenda_types, audio_bytes, upload_file
from eclume_server_testing.fakes import run_cpu, run_gpu
from eclume_server_testing.harness import run

if TYPE_CHECKING:
    from collections.abc import Callable

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services


def _words(sentence: str, start: int) -> list[dict[str, Any]]:
    return [
        {"text": token, "start_ms": start + 400 * i, "end_ms": start + 400 * i + 350, "confidence": 0.9}
        for i, token in enumerate(sentence.split())
    ]


def _segment(index: int, sentence: str, *, timed: bool = True) -> dict[str, Any]:
    start = 5000 * index
    return {
        "id": f"seg-{index:04d}",
        "speaker_id": "S1",
        "start_ms": start,
        "end_ms": start + 4000,
        "text": sentence,
        "confidence": 0.9,
        "words": _words(sentence, start) if timed else None,
    }


SEGMENTS = [
    _segment(1, "Ontem visitamos a Zorvanda com a equipe."),
    _segment(2, "A Quelmyra Tusk falou sobre a ponte nova."),
    # Not timed by the aligner (no words): stays as the ASR wrote it.
    _segment(3, "Depois a Zorvanda respondeu.", timed=False),
]


def _raw() -> dict[str, Any]:
    return {
        "schema_version": "1.3",
        "language": "pt",
        "duration_ms": 20000,
        "engine": fakes.contract_transcript()["engine"],
        "speakers": [{"id": "S1", "label": "Locutor 1"}],
        "segments": SEGMENTS,
    }


PROVIDER = {"name": "Agente de teste", "kind": "claude-cli", "model": "sonnet"}
FIELD = {"name": "Lugar", "kind": "text", "instructions": "O lugar visitado."}


@pytest.fixture
def synthetic(monkeypatch: pytest.MonkeyPatch, admin: Api) -> None:
    """The fake GPU worker returns the synthetic transcript above; a provider fills the fields."""
    monkeypatch.setattr(fakes, "raw_transcript", _raw)
    assert admin.post("/api/v1/admin/agent-providers", json=PROVIDER).status_code == 201


def _job(services: Services, recording_id: str) -> dict[str, Any]:
    async def read(conn: Any) -> dict[str, Any]:  # noqa: ANN401
        jobs = t.transcription_jobs.c
        query = select(jobs.revision, jobs.engine_info).where(jobs.recording_id == UUID(recording_id))
        return dict((await conn.execute(query)).mappings().one())

    return run(services.sql(read))


def _prepared(api: Api, services: Services, account: Account) -> dict[str, Any]:
    """An account with a glossary on its "1:1" type and one person; returns the type."""
    one_on_one = next(item for item in agenda_types(services, account.user_id) if item["name"] == "1:1")
    patched = api.patch(f"/api/v1/agenda-types/{one_on_one['id']}", json={"glossary": ["Zorvanta"]})
    assert patched.status_code == 200, patched.text
    assert api.post("/api/v1/people", json={"name": "Quelmira Tusk"}).status_code == 201
    assert api.post("/api/v1/fields", json=FIELD).status_code == 201
    return one_on_one


def test_the_chain_corrects_proper_nouns_and_records_what_ran(
    synthetic: None, as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    del synthetic
    account = make_user()
    api = as_user(account)
    one_on_one = _prepared(api, services, account)
    recording = upload_file(api, audio_bytes(1500, "glossary"), title="Visita", agenda_type_id=str(one_on_one["id"]))
    run_gpu(services.settings)
    agents = run_cpu(services.settings)
    # The fields ran after the correction and read the corrected text.
    assert agents.of("fields")
    assert any("Zorvanta" in prompt for _, _, prompt in agents.of("fields"))

    done = api.get(f"/api/v1/recordings/{recording['id']}").json()
    transcript = api.get(f"/api/v1/transcripts/{done['transcript_id']}", params={"include": "words"}).json()
    texts = [segment["text"] for segment in transcript["segments"]]
    assert texts == [
        "Ontem visitamos a Zorvanta com a equipe.",
        "A Quelmira Tusk falou sobre a ponte nova.",
        "Depois a Zorvanda respondeu.",
    ]
    corrected = [w for segment in transcript["segments"] for w in segment.get("words") or [] if "original" in w]
    assert [(w["text"], w["original"]) for w in corrected] == [("Zorvanta", "Zorvanda"), ("Quelmira", "Quelmyra")]
    # The change bumped the transcript's revision, for `?since=` clients and the synced folder.
    assert transcript["revision"] == 2

    job = _job(services, recording["id"])
    vocabulary = hashlib.sha256(b"Zorvanta\nQuelmira Tusk").hexdigest()
    assert job["engine_info"]["correction"] == {
        "glossary_terms": 1,
        "people_terms": 1,
        "sha256": vocabulary,
        "threshold": CORRECTION_THRESHOLD,
        "corrected": 2,
        "agenda_type_id": str(one_on_one["id"]),
    }
    # The rest of the job's engine_info is kept; no term or text is recorded there.
    assert job["engine_info"]["engine"] == fakes.ENGINE_INFO["engine"]
    assert "Zorvanta" not in str(job["engine_info"])
    assert "Quelmira" not in str(job["engine_info"])

    # A re-run is idempotent: nothing left to rewrite, no new revision.
    async def again(conn: Any) -> dict[str, Any] | None:  # noqa: ANN401
        return await correct_recording(conn, UUID(recording["id"]), job["revision"])

    assert run(services.sql(again))["corrected"] == 0
    assert api.get(f"/api/v1/transcripts/{done['transcript_id']}").json()["revision"] == 2


def test_an_edited_segment_is_never_rewritten(
    synthetic: None, as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    del synthetic
    account = make_user()
    api = as_user(account)
    _prepared(api, services, account)
    recording = upload_file(api, audio_bytes(1500, "edited"), title="Editada")
    run_gpu(services.settings)
    run_cpu(services.settings)
    done = api.get(f"/api/v1/recordings/{recording['id']}").json()
    base = f"/api/v1/transcripts/{done['transcript_id']}"
    # A person writes the ASR spelling back; the edit discards the segment's words.
    edited = api.patch(f"{base}/segments/seg-0001", json={"text": "Ontem visitamos a Zorvanda com a equipe."})
    assert edited.status_code == 200, edited.text
    job = _job(services, recording["id"])

    async def again(conn: Any) -> dict[str, Any] | None:  # noqa: ANN401
        return await correct_recording(conn, UUID(recording["id"]), job["revision"])

    run(services.sql(again))
    segments = api.get(base, params={"include": "words"}).json()["segments"]
    assert segments[0]["text"] == "Ontem visitamos a Zorvanda com a equipe."


def test_a_stale_revision_corrects_nothing(
    synthetic: None, as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    del synthetic
    account = make_user()
    api = as_user(account)
    _prepared(api, services, account)
    recording = upload_file(api, audio_bytes(1500, "stale"), title="Antiga")
    run_gpu(services.settings)
    run_cpu(services.settings)
    job = _job(services, recording["id"])

    async def older(conn: Any) -> dict[str, Any] | None:  # noqa: ANN401
        return await correct_recording(conn, UUID(recording["id"]), job["revision"] - 1)

    assert run(services.sql(older)) is None


def test_a_correction_failure_is_recorded_and_the_fields_still_run(
    synthetic: None,
    monkeypatch: pytest.MonkeyPatch,
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
):
    del synthetic

    async def broken(*_args: object, **_kwargs: object) -> None:
        msg = "boom"
        raise RuntimeError(msg)

    monkeypatch.setattr(worker, "correct_recording", broken)
    account = make_user()
    api = as_user(account)
    _prepared(api, services, account)
    recording = upload_file(api, audio_bytes(1500, "broken"), title="Falhou")
    run_gpu(services.settings)
    agents = run_cpu(services.settings)
    assert agents.of("fields")
    assert _job(services, recording["id"])["engine_info"]["correction"] == {"error": "RuntimeError"}
    done = api.get(f"/api/v1/recordings/{recording['id']}").json()
    transcript = api.get(f"/api/v1/transcripts/{done['transcript_id']}").json()
    assert transcript["segments"][0]["text"] == "Ontem visitamos a Zorvanda com a equipe."
