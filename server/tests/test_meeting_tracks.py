"""Meeting tracks: the parts protocol, resend, limits, isolation between accounts and expiry."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import Insert, Update, text
from sqlalchemy.ext.asyncio import AsyncConnection

from eclume_server import meeting_tracks
from eclume_server.db.session import make_engine
from eclume_server.splits import run_split
from eclume_server.storage import Storage
from eclume_server.worker import purge_stale_rows
from eclume_server_testing.api import PASSWORD, audio_bytes, upload_file
from eclume_server_testing.fakes import fake_cut, run_cpu, run_gpu
from eclume_server_testing.harness import run
from eclume_server_testing.overlap import Gate, overlapping, writes
from eclume_server_testing.tracks import (
    END,
    RECORDED_AT,
    captions,
    complete,
    execute_sql,
    send_track,
    speakers_of,
    title_field,
    track_url,
    transcribed_call,
    turn_of,
    two_known_people,
    unclosed_track,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    import httpx

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services

START = {"platform": "teams", "title": "Project weekly", "started_at": "2026-01-15T13:00:00Z"}


def _code(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["code"]


def test_sent_in_parts_and_safe_to_resend(as_user: Callable[[Account], Api], make_user: Callable[..., Account]):
    api = as_user(make_user())
    url = track_url()
    assert api.put(url, json=START).status_code == 201
    assert api.put(url, json=START).status_code == 200
    second = {"turns": [turn_of(start=2000, end=3000)]}
    assert api.put(f"{url}/parts/2", json=second).json()["parts"] == [2]
    assert _code(complete(api, url, 2)) == (409, "parts_missing")
    for _ in range(2):
        track = api.put(f"{url}/parts/1", json={"turns": [turn_of()]}).json()
        assert (track["parts"], track["turn_count"], track["state"]) == ([1, 2], 2, "open")
    assert _code(complete(api, url, 1)) == (409, "parts_missing")
    closed = complete(api, url, 2).json()
    assert (closed["state"], closed["ended_at"], closed["recording_id"]) == ("closed", END, None)
    assert closed["expires_at"]
    # Every call may be repeated after the close; only the same content.
    assert complete(api, url, 2).json() == closed
    assert api.put(url, json=START).json() == closed
    assert api.put(f"{url}/parts/2", json=second).json() == closed
    assert api.get(url).json() == closed
    assert _code(api.put(url, json={**START, "title": "Other"})) == (409, "track_closed")
    assert _code(api.put(f"{url}/parts/2", json={"turns": []})) == (409, "track_closed")
    assert _code(api.put(f"{url}/parts/3", json={"turns": []})) == (409, "track_closed")
    assert _code(complete(api, url, 2, "2026-01-15T13:11:00Z")) == (409, "track_closed")
    assert api.delete(url).status_code == 204
    assert api.get(url).status_code == 404


def test_field_and_size_limits(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], monkeypatch: pytest.MonkeyPatch
):
    api = as_user(make_user())
    url = track_url()
    assert api.put(url, json={**START, "title": "x" * 301}).status_code == 422
    assert api.put(url, json={**START, "platform": "zoom"}).status_code == 422
    assert api.put(url, json={**START, "started_at": "2026-01-15T13:00:00"}).status_code == 422
    assert api.put(url, json={**START, "title": "  "}).json()["title"] is None
    for turn in (turn_of(name="x" * 201), turn_of(text="x" * 2001), turn_of(start=5, end=1), turn_of(name="")):
        assert api.put(f"{url}/parts/1", json={"turns": [turn]}).status_code == 422
    assert api.put(f"{url}/parts/1", json={"turns": [turn_of()] * 1001}).status_code == 422
    assert api.put(f"{url}/parts/201", json={"turns": []}).status_code == 422
    huge = {"turns": [turn_of(text="x" * 2000)] * 600}
    assert _code(api.put(f"{url}/parts/1", json=huge)) == (413, "payload_too_large")
    assert complete(api, url, 0, "2026-01-15T12:59:00Z").status_code == 422
    assert complete(api, url, 0, "2026-01-16T13:00:01Z").status_code == 422
    monkeypatch.setattr(meeting_tracks, "MAX_TURNS", 3)
    assert api.put(f"{url}/parts/1", json={"turns": [turn_of()] * 2}).status_code == 200
    assert _code(api.put(f"{url}/parts/2", json={"turns": [turn_of()] * 2})) == (409, "track_limit")
    assert api.put(f"{url}/parts/1", json={"turns": [turn_of()] * 3}).status_code == 200
    monkeypatch.setattr(meeting_tracks, "MAX_UNMATCHED", 1)
    assert _code(api.put(track_url(), json=START)) == (409, "track_limit")
    assert api.put(url, json=START).status_code == 200


def test_another_account_and_missing_scope_get_nothing(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account]
):
    owner, other = as_user(make_user()), as_user(make_user())
    url = track_url()
    owner.put(url, json=START)
    assert other.get(url).status_code == 404
    assert other.put(f"{url}/parts/1", json={"turns": []}).status_code == 404
    assert complete(other, url, 0).status_code == 404
    assert other.delete(url).status_code == 404
    # The id is the account's own: the same one opens the other account's track.
    assert other.put(url, json={**START, "title": "Mine"}).status_code == 201
    assert owner.get(url).json()["title"] == "Project weekly"
    reader = owner.pat("recordings:read")
    assert reader.get(url).status_code == 200
    assert reader.put(url, json=START).status_code == 403
    assert owner.pat("recordings:write").put(url, json=START).status_code == 200


def test_unmatched_tracks_expire(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    url = track_url()
    api.put(url, json=START)
    api.put(f"{url}/parts/1", json={"turns": [turn_of()]})
    now = datetime.now(UTC)

    async def purge(days: int) -> None:
        engine = make_engine(services.settings.database_url)
        try:
            await purge_stale_rows(engine, now + timedelta(days=days))
        finally:
            await engine.dispose()

    run(purge(6))
    assert api.get(url).status_code == 200
    run(purge(8))
    assert api.get(url).status_code == 404


# --- matching and use ---------------------------------------------------------------------------------


def test_track_before_or_after_the_audio_gives_the_same_result(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    results = []
    for track_first in (True, False):
        api = as_user(make_user())
        turns = captions(api, services, {"S1": "Alex Example", "S2": "Sam Sample"})
        person = api.post("/api/v1/people", json={"name": "alex  example"}).json()
        if track_first:
            url = send_track(api, turns)
            recording = transcribed_call(api, services)
        else:
            recording = transcribed_call(api, services)
            url = send_track(api, turns)
        recording = api.get(f"/api/v1/recordings/{recording['id']}").json()
        track = api.get(url).json()
        assert (track["recording_id"], track["title_applied"], track["expires_at"]) == (recording["id"], True, None)
        first, second = speakers_of(api, recording)[:2]
        assert first["person"]["id"] == person["id"]
        assert first["auto_score"] >= 0.5
        assert second["person"] is None
        assert api.get(f"/api/v1/recordings/{recording['id']}/meeting-tracks").json()["items"] == [track]
        report = [(s["speaker_id"], s["name"], s["outcome"]) for s in track["speakers"]]
        results.append((recording["title"], report))
    assert results[0] == results[1]
    assert results[0] == (
        "Project weekly",
        [("S1", "Alex Example", "linked"), ("S2", "Sam Sample", "suggested")],
    )


def test_what_the_person_wrote_is_never_replaced(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    turns = captions(api, services, {"S1": "Alex Example", "S2": "Sam Sample"})
    api.post("/api/v1/people", json={"name": "Alex Example"})
    api.post("/api/v1/people", json={"name": "Sam Sample"})
    other = api.post("/api/v1/people", json={"name": "Other Person"}).json()
    recording = transcribed_call(api, services, title="My own title")
    speakers = f"/api/v1/transcripts/{recording['transcript_id']}/speakers"
    api.patch(f"{speakers}/S1", json={"person_id": other["id"]})
    api.patch(f"{speakers}/S2", json={"label": "The guest"})
    url = send_track(api, turns)
    assert api.get(url).json()["title_applied"] is False
    assert api.get(f"/api/v1/recordings/{recording['id']}").json()["title"] == "My own title"
    first, second = speakers_of(api, recording)[:2]
    assert (first["person"]["id"], second["person"], second["label"]) == (other["id"], None, "The guest")


def _retranscribe(api: Api, services: Services, recording: dict[str, Any]) -> None:
    assert api.post(f"/api/v1/recordings/{recording['id']}/retranscribe").status_code == 202
    run_gpu(services.settings)
    run_cpu(services.settings)


def _edit_speakers(api: Api, recording: dict[str, Any], edit: str, other_id: str) -> None:
    """One kind of edit a person makes to who speaks."""
    transcript = f"/api/v1/transcripts/{recording['transcript_id']}"
    read = api.get(transcript).json()
    segment = next(seg for seg in read["segments"] if seg["speaker_id"] == "S1")
    if edit == "rename":
        response = api.patch(f"{transcript}/speakers/S1", json={"label": "The guest"})
    elif edit == "link":
        response = api.patch(f"{transcript}/speakers/S1", json={"person_id": other_id})
    elif edit == "unlink":
        api.patch(f"{transcript}/speakers/S1", json={"person_id": other_id})
        response = api.patch(f"{transcript}/speakers/S1", json={"person_id": None})
    elif edit == "merge":
        body = {"source_speaker_ids": ["S2"], "target_speaker_id": "S1"}
        response = api.post(f"{transcript}/speakers/merge", json=body)
    elif edit == "segment":
        response = api.patch(f"{transcript}/segments/{segment['id']}", json={"speaker_id": "S2"})
    else:
        body = {"base_revision": read["revision"], "at_word": 1, "second_speaker_id": "S2"}
        response = api.post(f"{transcript}/segments/{segment['id']}/split", json=body)
    assert response.status_code == 200, response.text


def _only_suggested(api: Api, recording: dict[str, Any], url: str) -> None:
    """The track linked and labelled no speaker, and left its names as suggestions."""
    for speaker in speakers_of(api, recording)[:2]:
        assert speaker["person"] is None
        assert speaker["label"] in {"Locutor 1", "Locutor 2", "Speaker 1", "Speaker 2"}
    report = api.get(url).json()["speakers"]
    assert [(s["name"], s["outcome"]) for s in report] == [("Alex Example", "suggested"), ("Sam Sample", "suggested")]


@pytest.mark.parametrize("edit", ["rename", "unlink", "merge", "segment", "split"])
def test_after_a_person_edits_the_speakers_a_track_only_suggests(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services, edit: str
):
    api = as_user(make_user())
    turns, other = two_known_people(api, services)
    recording = transcribed_call(api, services)
    _edit_speakers(api, recording, edit, other)
    _retranscribe(api, services, recording)
    url = send_track(api, turns)
    _only_suggested(api, recording, url)
    _retranscribe(api, services, recording)  # the mark outlives every transcription
    _only_suggested(api, recording, url)


def test_after_a_person_links_a_speaker_the_track_names_no_other(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    turns, other = two_known_people(api, services)
    recording = transcribed_call(api, services)
    _edit_speakers(api, recording, "link", other)
    _retranscribe(api, services, recording)
    url = send_track(api, turns)
    first, second = speakers_of(api, recording)[:2]
    assert (first["person"]["id"], second["person"]) == (other, None)  # the link is kept by the retranscription
    assert [(s["speaker_id"], s["outcome"]) for s in api.get(url).json()["speakers"]] == [("S2", "suggested")]


def test_deleting_a_person_who_spoke_is_an_edit(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    turns = captions(api, services, {"S1": "Alex Example", "S2": "Sam Sample"})
    alex = api.post("/api/v1/people", json={"name": "Alex Example"}).json()
    recording = transcribed_call(api, services)
    url = send_track(api, turns)
    assert speakers_of(api, recording)[0]["person"]["id"] == alex["id"]
    assert api.delete(f"/api/v1/people/{alex['id']}").status_code == 204
    api.post("/api/v1/people", json={"name": "Sam Sample"})  # a name the track could now link
    _retranscribe(api, services, recording)
    _only_suggested(api, recording, url)


@pytest.mark.parametrize("edit", ["rename", "link", "unlink", "merge"])
def test_a_track_that_arrives_after_the_edit_only_suggests(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services, edit: str
):
    api = as_user(make_user())
    turns, other = two_known_people(api, services)
    recording = transcribed_call(api, services)
    _edit_speakers(api, recording, edit, other)
    before = [(s["id"], s["label"], s["person"]) for s in speakers_of(api, recording)]
    url = send_track(api, turns)
    assert [(s["id"], s["label"], s["person"]) for s in speakers_of(api, recording)] == before
    outcomes = {s["outcome"] for s in api.get(url).json()["speakers"]}
    assert outcomes == {"suggested"}


@pytest.mark.parametrize("edit", [None, "rename", "link", "unlink", "merge"])
def test_the_parts_of_a_split_recording_keep_the_edit(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services, edit: str | None
):
    """Without an edit (the control) the track names the part's speakers on its own."""
    api = as_user(make_user())
    turns, other = two_known_people(api, services)
    recording = transcribed_call(api, services)
    if edit:
        _edit_speakers(api, recording, edit, other)
    split = api.post(f"/api/v1/recordings/{recording['id']}/split", json={"at_ms": 60_000}).json()
    run_cpu(services.settings)
    for _ in range(2):  # one transcription of the account goes to the GPU queue at a time
        run_gpu(services.settings)
        run_cpu(services.settings)
    part_ids = api.get(f"/api/v1/recording-splits/{split['id']}").json()["recording_ids"]
    url = send_track(api, turns)
    part_id = api.get(url).json()["recording_id"]
    assert part_id in part_ids
    part = api.get(f"/api/v1/recordings/{part_id}").json()
    if edit:
        _only_suggested(api, part, url)
    else:
        assert [s["person"]["name"] for s in speakers_of(api, part)[:2]] == ["Alex Example", "Sam Sample"]


def test_one_name_for_two_voices_or_two_people_is_only_suggested(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    turns = captions(api, services, {"S1": "Meeting Room", "S2": "Meeting Room"})
    api.post("/api/v1/people", json={"name": "Meeting Room"})
    url = send_track(api, turns)
    recording = transcribed_call(api, services)
    assert [s["person"] for s in speakers_of(api, recording)[:2]] == [None, None]
    assert [s["outcome"] for s in api.get(url).json()["speakers"]] == ["suggested", "suggested"]


def test_a_recording_dated_by_its_upload_is_not_matched(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account]
):
    api = as_user(make_user())
    url = track_url()
    now = datetime.now(UTC)
    api.put(url, json={**START, "started_at": (now - timedelta(minutes=1)).isoformat()})
    complete(api, url, 0, (now + timedelta(minutes=1)).isoformat())
    upload_file(api, audio_bytes(300), duration_ms=60_000)
    assert api.get(url).json()["recording_id"] is None


def test_another_accounts_track_never_touches_a_recording(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account]
):
    owner, other = as_user(make_user()), as_user(make_user())
    url = send_track(other, [turn_of(end=60_000)])
    recording = upload_file(owner, audio_bytes(300), recorded_at=RECORDED_AT, source="desktop", duration_ms=60_000)
    assert other.get(url).json()["recording_id"] is None
    assert owner.get(f"/api/v1/recordings/{recording['id']}/meeting-tracks").json()["items"] == []
    assert other.get(f"/api/v1/recordings/{recording['id']}/meeting-tracks").status_code == 404


# --- an edit and a track apply at once: two connections, ordered by events -------------------------------


def _writes_speakers(_conn: AsyncConnection, statement: Any, *_: Any) -> bool:  # noqa: ANN401
    return isinstance(statement, Update) and statement.table.name == "speakers"


@pytest.mark.parametrize("edit", ["link", "unlink", "merge", "delete"])
def test_an_edit_committed_while_a_track_is_applied_is_not_overwritten(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    edit: str,
):
    api = as_user(make_user())
    turns = captions(api, services, {"S1": "Alex Example", "S2": "Sam Sample"})
    alex = api.post("/api/v1/people", json={"name": "Alex Example"}).json()["id"]
    api.post("/api/v1/people", json={"name": "Sam Sample"})
    other = api.post("/api/v1/people", json={"name": "Other Person"}).json()["id"]
    recording = transcribed_call(api, services)
    transcript = f"/api/v1/transcripts/{recording['transcript_id']}"
    speaker = f"{transcript}/speakers/S1"
    requests: dict[str, Callable[[], httpx.Response]] = {
        "link": lambda: api.patch(speaker, json={"person_id": other, "label": "The guest"}),
        "unlink": lambda: api.patch(speaker, json={"person_id": None}),
        "merge": lambda: api.post(
            f"{transcript}/speakers/merge", json={"source_speaker_ids": ["S2"], "target_speaker_id": "S1"}
        ),
        "delete": lambda: api.delete(f"/api/v1/people/{alex}"),
    }
    # No title, so nothing but the speakers is written; held after the mark and the speakers were read.
    complete = unclosed_track(api, turns, title=None)
    gate = Gate(monkeypatch, meeting_tracks, "people_named")
    applied, edited = overlapping(services, gate, complete, requests[edit])
    assert (applied.status_code, edited.status_code) == (200, 204 if edit == "delete" else 200), edited.text
    first = speakers_of(api, recording)[0]
    person = first["person"] and first["person"]["id"]
    if edit == "link":
        assert (person, first["label"]) == (other, "The guest")
    elif edit == "merge":
        assert (person, [s["id"] for s in speakers_of(api, recording)].count("S2")) == (alex, 0)
    else:
        assert person is None


def test_an_edit_made_during_the_matching_does_not_wait_and_the_track_only_suggests(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
):
    api = as_user(make_user())
    turns, _ = two_known_people(api, services)
    recording = transcribed_call(api, services)
    speaker = f"/api/v1/transcripts/{recording['transcript_id']}/speakers/S1"
    complete = unclosed_track(api, turns, title="Project weekly")
    gate = Gate(monkeypatch, meeting_tracks, "_hear")
    with ThreadPoolExecutor(1) as pool:
        applied = pool.submit(complete)
        try:
            assert gate.reached.wait(30)
            # Answered while the apply is still held: it waits for nothing.
            assert api.patch(speaker, json={"label": "The guest"}).status_code == 200
        finally:
            gate.release.set()
        assert applied.result(30).status_code == 200
    first, second = speakers_of(api, recording)[:2]
    assert (first["label"], first["person"], second["person"]) == ("The guest", None, None)


@pytest.mark.parametrize("arrives_first", ["apply", "edit"])
def test_an_edit_and_a_track_apply_on_one_speaker_do_not_deadlock(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    arrives_first: str,
):
    api = as_user(make_user())
    turns, other = two_known_people(api, services)
    recording = transcribed_call(api, services)
    speaker = f"/api/v1/transcripts/{recording['transcript_id']}/speakers/S1"
    complete = unclosed_track(api, turns, title="Project weekly")

    def edit() -> httpx.Response:
        return api.patch(speaker, json={"person_id": other})

    if arrives_first == "apply":  # held with the recording and the speaker rows written
        gate = Gate(monkeypatch, meeting_tracks, "_update", lambda *_, **values: "applied_revision" in values)
        applied, edited = overlapping(services, gate, complete, edit)
    else:  # held right after the speaker row was written, before the edit does anything else
        gate = Gate(monkeypatch, AsyncConnection, "execute", _writes_speakers, after=True)
        edited, applied = overlapping(services, gate, edit, complete)
    assert (applied.status_code, edited.status_code) == (200, 200), (applied.text, edited.text)
    assert speakers_of(api, recording)[0]["person"]["id"] == other


@pytest.mark.parametrize("arrives_first", ["apply", "edit"])
@pytest.mark.parametrize("route", ["field", "agenda-type"])
def test_a_title_edit_and_a_track_title_do_not_deadlock(  # noqa: PLR0913, PLR0917
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
    arrives_first: str,
):
    api = as_user(make_user())
    if route == "field":  # no transcript yet: the lock is the recording's own
        recording = upload_file(api, audio_bytes(300), recorded_at=RECORDED_AT, source="desktop", duration_ms=60_000)
        url = f"/api/v1/recordings/{recording['id']}/fields/{title_field(api, recording)['field']['id']}"
        first_write = writes(Insert, "field_values")
    else:
        recording = transcribed_call(api, services)
        url = f"/api/v1/recordings/{recording['id']}"
        kind = {"name": "Mentoring", "title_pattern": "Mentoring · {assunto}", "identify": "x"}
        type_id = api.post("/api/v1/agenda-types", json={**kind, "summary_instructions": "x"}).json()["id"]
        first_write = writes(Update, "transcripts")
    complete = unclosed_track(api, [turn_of(end=59_000)], title="Project weekly")

    def edit() -> httpx.Response:
        if route == "field":
            return api.put(url, json={"value": "My own title"})
        return api.patch(url, json={"agenda_type_id": type_id})

    if arrives_first == "apply":  # held with the recording locked, before the title is written
        gate = Gate(monkeypatch, meeting_tracks, "set_value")
        applied, edited = overlapping(services, gate, complete, edit)
    else:  # held right after the edit's first write
        gate = Gate(monkeypatch, AsyncConnection, "execute", first_write, after=True)
        edited, applied = overlapping(services, gate, edit, complete)
    assert (applied.status_code, edited.status_code) == (200, 200), (applied.text, edited.text)
    title = api.get(f"/api/v1/recordings/{recording['id']}").json()["title"]
    assert title == ("My own title" if route == "field" else "Mentoring · Project weekly")


@pytest.mark.parametrize("title", ["Project weekly", "Other title"])
def test_two_first_calls_of_one_track_at_once_open_one_track(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    title: str,
):
    api = as_user(make_user())
    url = track_url()
    gate = Gate(monkeypatch, AsyncConnection, "execute", writes(Insert, "meeting_tracks"), after=True)
    first, second = overlapping(
        services, gate, lambda: api.put(url, json=START), lambda: api.put(url, json={**START, "title": title})
    )
    assert (first.status_code, second.status_code) == (201, 200), second.text
    # The later one is a resend: on an open track, what it says replaces what was there.
    assert api.get(url).json()["title"] == second.json()["title"] == title


@pytest.mark.parametrize("name", ["Alex Example", "Sam Sample"])
def test_one_part_sent_twice_at_once_is_kept_once(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
):
    api = as_user(make_user())
    url = track_url()
    api.put(url, json=START)
    gate = Gate(monkeypatch, AsyncConnection, "execute", writes(Insert, "meeting_track_parts"), after=True)
    first, second = overlapping(
        services,
        gate,
        lambda: api.put(f"{url}/parts/1", json={"turns": [turn_of()]}),
        lambda: api.put(f"{url}/parts/1", json={"turns": [turn_of(name)]}),
    )
    assert (first.status_code, second.status_code) == (200, 200), second.text
    assert (second.json()["parts"], second.json()["turn_count"]) == ([1], 1)


def test_a_refused_edit_does_not_mark_the_speakers_as_edited(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    turns, _ = two_known_people(api, services)
    recording = transcribed_call(api, services)
    transcript = f"/api/v1/transcripts/{recording['transcript_id']}"
    read = api.get(transcript).json()
    segment = f"{transcript}/segments/{read['segments'][0]['id']}"
    refused = [
        api.patch(f"{transcript}/speakers/S9", json={"label": "x"}),
        api.patch(f"{transcript}/speakers/S1", json={"person_id": str(uuid4())}),
        api.post(f"{transcript}/speakers/merge", json={"source_speaker_ids": ["S9"], "target_speaker_id": "S1"}),
        api.patch(segment, json={"speaker_id": "S9"}),
        api.post(f"{segment}/split", json={"base_revision": 999, "at_word": 1, "second_speaker_id": "S2"}),
    ]
    assert [response.status_code for response in refused] == [404, 422, 422, 422, 409]
    url = send_track(api, turns)
    assert [s["outcome"] for s in api.get(url).json()["speakers"]] == ["linked", "linked"]


def test_two_calls_in_one_recording_offer_the_split_and_each_part_takes_its_own(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr("eclume_server.dispatch.enqueue", AsyncMock())  # the parts are not transcribed here
    api = as_user(make_user())
    first = send_track(api, [turn_of(end=200_000)], title="First call")
    second = send_track(api, [turn_of(end=300_000)], title="Second call", at=300)
    upload = upload_file(api, audio_bytes(300), recorded_at=RECORDED_AT, source="desktop", duration_ms=600_000)
    listed = api.get(f"/api/v1/recordings/{upload['id']}/meeting-tracks").json()["items"]
    assert [(track["title"], track["split_at_ms"]) for track in listed] == [
        ("First call", None),
        ("Second call", 250_500),
    ]
    execute_sql(services, "UPDATE transcription_jobs SET state = 'succeeded' WHERE recording_id = :id", id=upload["id"])
    execute_sql(services, "UPDATE recordings SET status = 'transcribed' WHERE id = :id", id=upload["id"])
    split = api.post(f"/api/v1/recordings/{upload['id']}/split", json={"at_ms": 250_500}).json()

    async def cut() -> str:
        engine = make_engine(services.settings.database_url)
        try:
            return await run_split(engine, Storage(services.settings), AsyncMock(), split["id"], fake_cut)
        finally:
            await engine.dispose()

    assert run(cut()) == "done"
    parts = api.get(f"/api/v1/recording-splits/{split['id']}").json()["recording_ids"]
    assert [api.get(url).json()["recording_id"] for url in (first, second)] == parts
    assert [api.get(f"/api/v1/recordings/{part}").json()["title"] for part in parts] == ["First call", "Second call"]


def _split_parts(api: Api, services: Services, recording: dict[str, Any], **body: Any) -> list[str]:  # noqa: ANN401
    """The parts of the uploaded recording cut at 300 s."""
    execute_sql(
        services, "UPDATE transcription_jobs SET state = 'succeeded' WHERE recording_id = :id", id=recording["id"]
    )
    execute_sql(services, "UPDATE recordings SET status = 'transcribed' WHERE id = :id", id=recording["id"])
    split = api.post(f"/api/v1/recordings/{recording['id']}/split", json={"at_ms": 300_000, **body}).json()
    run_cpu(services.settings)
    return api.get(f"/api/v1/recording-splits/{split['id']}").json()["recording_ids"]


def _titled(api: Api, services: Services, written: str) -> dict[str, Any]:
    """A 600 s upload whose title the person typed at upload, edited or accepted, or nobody wrote."""
    typed = {"title": "My own title"} if written == "uploaded" else {}
    recording = upload_file(
        api, audio_bytes(300), recorded_at=RECORDED_AT, source="desktop", duration_ms=600_000, **typed
    )
    url = f"/api/v1/recordings/{recording['id']}"
    if written in {"edited", "accepted"}:
        assert api.patch(url, json={"title": "My own title"}).status_code == 200
    if written == "accepted":
        execute_sql(services, "UPDATE field_values SET origin = 'auto' WHERE recording_id = :id", id=recording["id"])
        assert api.post(f"{url}/fields/accept").status_code == 200
    return recording


@pytest.mark.parametrize("discard_after", [False, True], ids=["two-parts", "one-part"])
@pytest.mark.parametrize("written", ["uploaded", "edited", "accepted", "automatic"])
def test_a_title_the_person_wrote_outlives_a_split_before_any_track(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    written: str,
    *,
    discard_after: bool,
):
    """The control, an automatic title, still takes the meeting's."""
    api = as_user(make_user())
    parts = _split_parts(api, services, _titled(api, services, written), discard_after=discard_after)
    before = [api.get(f"/api/v1/recordings/{part}").json()["title"] for part in parts]
    urls = [send_track(api, [turn_of(end=290_000)], title=f"Call {at}", at=at) for at in (0, 300)[: len(parts)]]
    assert [api.get(url).json()["recording_id"] for url in urls] == parts
    after = [api.get(f"/api/v1/recordings/{part}").json()["title"] for part in parts]
    origins = {title_field(api, {"id": part})["origin"] for part in parts}
    if written == "automatic":
        assert (after, origins) == (["Call 0", "Call 300"][: len(parts)], {"auto"})
    else:
        assert before == (["My own title"] if discard_after else ["My own title (1/2)", "My own title (2/2)"])
        assert (after, origins) == (before, {"accepted" if written == "accepted" else "edited"})


@pytest.mark.parametrize("written", ["uploaded", "automatic"])
def test_the_type_pattern_only_replaces_an_automatic_title_on_a_part(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services, written: str
):
    api = as_user(make_user())
    part = _split_parts(api, services, _titled(api, services, written))[0]
    kind = {"name": "Mentoring", "title_pattern": "Mentoring · {assunto}", "identify": "x", "summary_instructions": "x"}
    type_id = api.post("/api/v1/agenda-types", json=kind).json()["id"]
    title = api.patch(f"/api/v1/recordings/{part}", json={"agenda_type_id": type_id}).json()["title"]
    assert title == ("My own title (1/2)" if written == "uploaded" else "Mentoring · reuniao (1/2)")


def test_deleting_the_recording_or_the_account_deletes_the_track(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    url = send_track(api, [turn_of(end=60_000)])
    recording = upload_file(api, audio_bytes(300), recorded_at=RECORDED_AT, source="desktop", duration_ms=60_000)
    assert api.get(url).json()["recording_id"] == recording["id"]
    assert api.delete(f"/api/v1/recordings/{recording['id']}").status_code == 204
    assert api.get(url).status_code == 404
    waiting = send_track(api, [turn_of(end=60_000)])
    assert api.post("/api/v1/me/delete", json={"password": PASSWORD}).status_code == 204
    count: list[int] = []

    async def read(conn: Any) -> None:  # noqa: ANN401
        sql = "SELECT count(*) FROM meeting_tracks WHERE id = :id"
        count.append((await conn.execute(text(sql), {"id": waiting.rsplit("/", 1)[1]})).scalar_one())

    run(services.sql(read))
    assert count == [0]
