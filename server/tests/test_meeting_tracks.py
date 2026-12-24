"""Meeting tracks: the parts protocol, resend, limits, isolation between accounts and expiry."""

from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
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

if TYPE_CHECKING:
    from collections.abc import Callable

    import httpx

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services

START = {"platform": "teams", "title": "Project weekly", "started_at": "2026-01-15T13:00:00Z"}
END = "2026-01-15T13:10:00Z"


def _turn(name: str = "Alex Example", start: int = 0, end: int = 1000, text: str = "hello") -> dict[str, Any]:
    return {"name": name, "start_ms": start, "end_ms": end, "text": text}


def _url() -> str:
    return f"/api/v1/meeting-tracks/{uuid4()}"


def _complete(api: Api, url: str, parts: int, ended_at: str = END) -> httpx.Response:
    return api.post(f"{url}/complete", json={"ended_at": ended_at, "parts": parts})


def _code(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["code"]


def test_sent_in_parts_and_safe_to_resend(as_user: Callable[[Account], Api], make_user: Callable[..., Account]):
    api = as_user(make_user())
    url = _url()
    assert api.put(url, json=START).status_code == 201
    assert api.put(url, json=START).status_code == 200
    second = {"turns": [_turn(start=2000, end=3000)]}
    assert api.put(f"{url}/parts/2", json=second).json()["parts"] == [2]
    assert _code(_complete(api, url, 2)) == (409, "parts_missing")
    for _ in range(2):
        track = api.put(f"{url}/parts/1", json={"turns": [_turn()]}).json()
        assert (track["parts"], track["turn_count"], track["state"]) == ([1, 2], 2, "open")
    assert _code(_complete(api, url, 1)) == (409, "parts_missing")
    closed = _complete(api, url, 2).json()
    assert (closed["state"], closed["ended_at"], closed["recording_id"]) == ("closed", END, None)
    assert closed["expires_at"]
    # Every call may be repeated after the close; only the same content.
    assert _complete(api, url, 2).json() == closed
    assert api.put(url, json=START).json() == closed
    assert api.put(f"{url}/parts/2", json=second).json() == closed
    assert api.get(url).json() == closed
    assert _code(api.put(url, json={**START, "title": "Other"})) == (409, "track_closed")
    assert _code(api.put(f"{url}/parts/2", json={"turns": []})) == (409, "track_closed")
    assert _code(api.put(f"{url}/parts/3", json={"turns": []})) == (409, "track_closed")
    assert _code(_complete(api, url, 2, "2026-01-15T13:11:00Z")) == (409, "track_closed")
    assert api.delete(url).status_code == 204
    assert api.get(url).status_code == 404


def test_field_and_size_limits(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], monkeypatch: pytest.MonkeyPatch
):
    api = as_user(make_user())
    url = _url()
    assert api.put(url, json={**START, "title": "x" * 301}).status_code == 422
    assert api.put(url, json={**START, "platform": "zoom"}).status_code == 422
    assert api.put(url, json={**START, "started_at": "2026-01-15T13:00:00"}).status_code == 422
    assert api.put(url, json={**START, "title": "  "}).json()["title"] is None
    for turn in (_turn(name="x" * 201), _turn(text="x" * 2001), _turn(start=5, end=1), _turn(name="")):
        assert api.put(f"{url}/parts/1", json={"turns": [turn]}).status_code == 422
    assert api.put(f"{url}/parts/1", json={"turns": [_turn()] * 1001}).status_code == 422
    assert api.put(f"{url}/parts/201", json={"turns": []}).status_code == 422
    huge = {"turns": [_turn(text="x" * 2000)] * 600}
    assert _code(api.put(f"{url}/parts/1", json=huge)) == (413, "payload_too_large")
    assert _complete(api, url, 0, "2026-01-15T12:59:00Z").status_code == 422
    assert _complete(api, url, 0, "2026-01-16T13:00:01Z").status_code == 422
    monkeypatch.setattr(meeting_tracks, "MAX_TURNS", 3)
    assert api.put(f"{url}/parts/1", json={"turns": [_turn()] * 2}).status_code == 200
    assert _code(api.put(f"{url}/parts/2", json={"turns": [_turn()] * 2})) == (409, "track_limit")
    assert api.put(f"{url}/parts/1", json={"turns": [_turn()] * 3}).status_code == 200
    monkeypatch.setattr(meeting_tracks, "MAX_UNMATCHED", 1)
    assert _code(api.put(_url(), json=START)) == (409, "track_limit")
    assert api.put(url, json=START).status_code == 200


def test_another_account_and_missing_scope_get_nothing(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account]
):
    owner, other = as_user(make_user()), as_user(make_user())
    url = _url()
    owner.put(url, json=START)
    assert other.get(url).status_code == 404
    assert other.put(f"{url}/parts/1", json={"turns": []}).status_code == 404
    assert _complete(other, url, 0).status_code == 404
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
    url = _url()
    api.put(url, json=START)
    api.put(f"{url}/parts/1", json={"turns": [_turn()]})
    now = datetime.now(UTC)
    run(services.sql(lambda conn: purge_stale_rows(conn, now + timedelta(days=6))))
    assert api.get(url).status_code == 200
    run(services.sql(lambda conn: purge_stale_rows(conn, now + timedelta(days=8))))
    assert api.get(url).status_code == 404


# --- matching and use ---------------------------------------------------------------------------------

RECORDED_AT = "2026-01-15T13:00:00Z"


def _transcribed(api: Api, services: Services, *, seed: str = "", **fields: Any) -> dict[str, Any]:  # noqa: ANN401
    """An upload of the call of `RECORDED_AT`, transcribed by the fake worker."""
    fields = {"recorded_at": RECORDED_AT, "source": "desktop", **fields}
    recording = upload_file(api, audio_bytes(3000, seed), **fields)
    run_gpu(services.settings)
    run_cpu(services.settings)
    return api.get(f"/api/v1/recordings/{recording['id']}").json()


def _speakers(api: Api, recording: dict[str, Any]) -> list[dict[str, Any]]:
    return api.get(f"/api/v1/transcripts/{recording['transcript_id']}").json()["speakers"]


def _captions(api: Api, services: Services, names: dict[str, str]) -> list[dict[str, Any]]:
    """Turns that follow the fake transcript's speech, as a page with captions 3 s behind would show it."""
    recording = _transcribed(api, services, seed="probe", recorded_at="2025-06-01T10:00:00Z")
    transcript = api.get(f"/api/v1/transcripts/{recording['transcript_id']}").json()
    api.delete(f"/api/v1/recordings/{recording['id']}")
    return [
        _turn(names[seg["speaker_id"]], seg["start_ms"] + 3000, seg["end_ms"] + 3000)
        for seg in transcript["segments"]
        if seg["speaker_id"] in names
    ]


def _send(api: Api, turns: list[dict[str, Any]], *, title: str | None = "Project weekly", at: int = 0) -> str:
    """A closed track of a call starting `at` seconds after `RECORDED_AT`, long enough for its turns."""
    url = _url()
    start = datetime.fromisoformat(RECORDED_AT) + timedelta(seconds=at)
    api.put(url, json={"platform": "teams", "title": title, "started_at": start.isoformat()})
    api.put(f"{url}/parts/1", json={"turns": turns})
    seconds = max(turn["end_ms"] for turn in turns) / 1000 + 1
    assert _complete(api, url, 1, (start + timedelta(seconds=seconds)).isoformat()).status_code == 200
    return url


def _sql(services: Services, sql: str, **params: Any) -> None:  # noqa: ANN401
    run(services.sql(lambda conn: conn.execute(text(sql), params)))


def test_track_before_or_after_the_audio_gives_the_same_result(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    results = []
    for track_first in (True, False):
        api = as_user(make_user())
        turns = _captions(api, services, {"S1": "Alex Example", "S2": "Sam Sample"})
        person = api.post("/api/v1/people", json={"name": "alex  example"}).json()
        if track_first:
            url = _send(api, turns)
            recording = _transcribed(api, services)
        else:
            recording = _transcribed(api, services)
            url = _send(api, turns)
        recording = api.get(f"/api/v1/recordings/{recording['id']}").json()
        track = api.get(url).json()
        assert (track["recording_id"], track["title_applied"], track["expires_at"]) == (recording["id"], True, None)
        first, second = _speakers(api, recording)[:2]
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
    turns = _captions(api, services, {"S1": "Alex Example", "S2": "Sam Sample"})
    api.post("/api/v1/people", json={"name": "Alex Example"})
    api.post("/api/v1/people", json={"name": "Sam Sample"})
    other = api.post("/api/v1/people", json={"name": "Other Person"}).json()
    recording = _transcribed(api, services, title="My own title")
    speakers = f"/api/v1/transcripts/{recording['transcript_id']}/speakers"
    api.patch(f"{speakers}/S1", json={"person_id": other["id"]})
    api.patch(f"{speakers}/S2", json={"label": "The guest"})
    url = _send(api, turns)
    assert api.get(url).json()["title_applied"] is False
    assert api.get(f"/api/v1/recordings/{recording['id']}").json()["title"] == "My own title"
    first, second = _speakers(api, recording)[:2]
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
    for speaker in _speakers(api, recording)[:2]:
        assert speaker["person"] is None
        assert speaker["label"] in {"Locutor 1", "Locutor 2", "Speaker 1", "Speaker 2"}
    report = api.get(url).json()["speakers"]
    assert [(s["name"], s["outcome"]) for s in report] == [("Alex Example", "suggested"), ("Sam Sample", "suggested")]


def _two_known_people(api: Api, services: Services) -> tuple[list[dict[str, Any]], str]:
    """Captions of two people in the directory, and the id of a third one."""
    turns = _captions(api, services, {"S1": "Alex Example", "S2": "Sam Sample"})
    api.post("/api/v1/people", json={"name": "Alex Example"})
    api.post("/api/v1/people", json={"name": "Sam Sample"})
    return turns, api.post("/api/v1/people", json={"name": "Other Person"}).json()["id"]


@pytest.mark.parametrize("edit", ["rename", "unlink", "merge", "segment", "split"])
def test_after_a_person_edits_the_speakers_a_track_only_suggests(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services, edit: str
):
    api = as_user(make_user())
    turns, other = _two_known_people(api, services)
    recording = _transcribed(api, services)
    _edit_speakers(api, recording, edit, other)
    _retranscribe(api, services, recording)
    url = _send(api, turns)
    _only_suggested(api, recording, url)
    _retranscribe(api, services, recording)  # the mark outlives every transcription
    _only_suggested(api, recording, url)


def test_after_a_person_links_a_speaker_the_track_names_no_other(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    turns, other = _two_known_people(api, services)
    recording = _transcribed(api, services)
    _edit_speakers(api, recording, "link", other)
    _retranscribe(api, services, recording)
    url = _send(api, turns)
    first, second = _speakers(api, recording)[:2]
    assert (first["person"]["id"], second["person"]) == (other, None)  # the link is kept by the retranscription
    assert [(s["speaker_id"], s["outcome"]) for s in api.get(url).json()["speakers"]] == [("S2", "suggested")]


def test_deleting_a_person_who_spoke_is_an_edit(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    turns = _captions(api, services, {"S1": "Alex Example", "S2": "Sam Sample"})
    alex = api.post("/api/v1/people", json={"name": "Alex Example"}).json()
    recording = _transcribed(api, services)
    url = _send(api, turns)
    assert _speakers(api, recording)[0]["person"]["id"] == alex["id"]
    assert api.delete(f"/api/v1/people/{alex['id']}").status_code == 204
    api.post("/api/v1/people", json={"name": "Sam Sample"})  # a name the track could now link
    _retranscribe(api, services, recording)
    _only_suggested(api, recording, url)


@pytest.mark.parametrize("edit", ["rename", "link", "unlink", "merge"])
def test_a_track_that_arrives_after_the_edit_only_suggests(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services, edit: str
):
    api = as_user(make_user())
    turns, other = _two_known_people(api, services)
    recording = _transcribed(api, services)
    _edit_speakers(api, recording, edit, other)
    before = [(s["id"], s["label"], s["person"]) for s in _speakers(api, recording)]
    url = _send(api, turns)
    assert [(s["id"], s["label"], s["person"]) for s in _speakers(api, recording)] == before
    outcomes = {s["outcome"] for s in api.get(url).json()["speakers"]}
    assert outcomes == {"suggested"}


@pytest.mark.parametrize("edit", [None, "rename", "link", "unlink", "merge"])
def test_the_parts_of_a_split_recording_keep_the_edit(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services, edit: str | None
):
    """Without an edit (the control) the track names the part's speakers on its own."""
    api = as_user(make_user())
    turns, other = _two_known_people(api, services)
    recording = _transcribed(api, services)
    if edit:
        _edit_speakers(api, recording, edit, other)
    split = api.post(f"/api/v1/recordings/{recording['id']}/split", json={"at_ms": 60_000}).json()
    run_cpu(services.settings)
    for _ in range(2):  # one transcription of the account goes to the GPU queue at a time
        run_gpu(services.settings)
        run_cpu(services.settings)
    part_ids = api.get(f"/api/v1/recording-splits/{split['id']}").json()["recording_ids"]
    url = _send(api, turns)
    part_id = api.get(url).json()["recording_id"]
    assert part_id in part_ids
    part = api.get(f"/api/v1/recordings/{part_id}").json()
    if edit:
        _only_suggested(api, part, url)
    else:
        assert [s["person"]["name"] for s in _speakers(api, part)[:2]] == ["Alex Example", "Sam Sample"]


def test_one_name_for_two_voices_or_two_people_is_only_suggested(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    turns = _captions(api, services, {"S1": "Meeting Room", "S2": "Meeting Room"})
    api.post("/api/v1/people", json={"name": "Meeting Room"})
    url = _send(api, turns)
    recording = _transcribed(api, services)
    assert [s["person"] for s in _speakers(api, recording)[:2]] == [None, None]
    assert [s["outcome"] for s in api.get(url).json()["speakers"]] == ["suggested", "suggested"]


def test_a_recording_dated_by_its_upload_is_not_matched(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account]
):
    api = as_user(make_user())
    url = _url()
    now = datetime.now(UTC)
    api.put(url, json={**START, "started_at": (now - timedelta(minutes=1)).isoformat()})
    _complete(api, url, 0, (now + timedelta(minutes=1)).isoformat())
    upload_file(api, audio_bytes(300), duration_ms=60_000)
    assert api.get(url).json()["recording_id"] is None


def test_another_accounts_track_never_touches_a_recording(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account]
):
    owner, other = as_user(make_user()), as_user(make_user())
    url = _send(other, [_turn(end=60_000)])
    recording = upload_file(owner, audio_bytes(300), recorded_at=RECORDED_AT, source="desktop", duration_ms=60_000)
    assert other.get(url).json()["recording_id"] is None
    assert owner.get(f"/api/v1/recordings/{recording['id']}/meeting-tracks").json()["items"] == []
    assert other.get(f"/api/v1/recordings/{recording['id']}/meeting-tracks").status_code == 404


# --- an edit and a track apply at once: two connections, ordered by events -------------------------------


class _Gate:
    """Holds the first call of `target.name` that matches, until `release`; `reached` says it got there.

    Held before the call or, with `after`, once it ran.
    """

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        target: Any,  # noqa: ANN401
        name: str,
        matches: Callable[..., bool] = lambda *_, **__: True,
        *,
        after: bool = False,
    ) -> None:
        self.reached, self.release = threading.Event(), threading.Event()
        original = getattr(target, name)

        async def wait() -> None:
            self.reached.set()
            assert await asyncio.to_thread(self.release.wait, 30)

        async def held(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
            hold = not self.reached.is_set() and matches(*args, **kwargs)
            if hold and not after:
                await wait()
            result = await original(*args, **kwargs)
            if hold and after:
                await wait()
            return result

        monkeypatch.setattr(target, name, held)


def _finished_or_blocked(services: Services, other: Future[httpx.Response]) -> None:
    """Return once the second request ended or a lock made it wait."""
    waiting: list[int] = []

    async def read(conn: Any) -> None:  # noqa: ANN401
        sql = (
            "SELECT count(*) FROM pg_stat_activity "
            "WHERE datname = current_database() AND cardinality(pg_blocking_pids(pid)) > 0"
        )
        waiting.append((await conn.execute(text(sql))).scalar_one())

    deadline = time.monotonic() + 30
    while not other.done():
        run(services.sql(read))
        if waiting[-1]:
            return
        assert time.monotonic() < deadline


def _overlapping(
    services: Services,
    gate: _Gate,
    held: Callable[[], httpx.Response],
    other: Callable[[], httpx.Response],
) -> tuple[httpx.Response, httpx.Response]:
    """Run `held` up to the gate, then `other` until it ends or waits, then let both finish."""
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(held)
        try:
            assert gate.reached.wait(30)
            second = pool.submit(other)
            _finished_or_blocked(services, second)
        finally:
            gate.release.set()
        return first.result(30), second.result(30)


def _unclosed(api: Api, turns: list[dict[str, Any]], *, title: str | None) -> Callable[[], httpx.Response]:
    """A track of the call of `RECORDED_AT` with its turns sent; calling the result closes and applies it."""
    url = _url()
    start = datetime.fromisoformat(RECORDED_AT)
    api.put(url, json={"platform": "teams", "title": title, "started_at": start.isoformat()})
    api.put(f"{url}/parts/1", json={"turns": turns})
    seconds = max(turn["end_ms"] for turn in turns) / 1000 + 1
    ended_at = (start + timedelta(seconds=seconds)).isoformat()
    return lambda: _complete(api, url, 1, ended_at)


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
    turns = _captions(api, services, {"S1": "Alex Example", "S2": "Sam Sample"})
    alex = api.post("/api/v1/people", json={"name": "Alex Example"}).json()["id"]
    api.post("/api/v1/people", json={"name": "Sam Sample"})
    other = api.post("/api/v1/people", json={"name": "Other Person"}).json()["id"]
    recording = _transcribed(api, services)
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
    complete = _unclosed(api, turns, title=None)
    gate = _Gate(monkeypatch, meeting_tracks, "people_named")
    applied, edited = _overlapping(services, gate, complete, requests[edit])
    assert (applied.status_code, edited.status_code) == (200, 204 if edit == "delete" else 200), edited.text
    first = _speakers(api, recording)[0]
    person = first["person"] and first["person"]["id"]
    if edit == "link":
        assert (person, first["label"]) == (other, "The guest")
    elif edit == "merge":
        assert (person, [s["id"] for s in _speakers(api, recording)].count("S2")) == (alex, 0)
    else:
        assert person is None


def test_an_edit_made_during_the_matching_does_not_wait_and_the_track_only_suggests(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
):
    api = as_user(make_user())
    turns, _ = _two_known_people(api, services)
    recording = _transcribed(api, services)
    speaker = f"/api/v1/transcripts/{recording['transcript_id']}/speakers/S1"
    complete = _unclosed(api, turns, title="Project weekly")
    gate = _Gate(monkeypatch, meeting_tracks, "_hear")
    with ThreadPoolExecutor(1) as pool:
        applied = pool.submit(complete)
        try:
            assert gate.reached.wait(30)
            # Answered while the apply is still held: it waits for nothing.
            assert api.patch(speaker, json={"label": "The guest"}).status_code == 200
        finally:
            gate.release.set()
        assert applied.result(30).status_code == 200
    first, second = _speakers(api, recording)[:2]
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
    turns, other = _two_known_people(api, services)
    recording = _transcribed(api, services)
    speaker = f"/api/v1/transcripts/{recording['transcript_id']}/speakers/S1"
    complete = _unclosed(api, turns, title="Project weekly")

    def edit() -> httpx.Response:
        return api.patch(speaker, json={"person_id": other})

    if arrives_first == "apply":  # held with the recording and the speaker rows written
        gate = _Gate(monkeypatch, meeting_tracks, "_update", lambda *_, **values: "applied_revision" in values)
        applied, edited = _overlapping(services, gate, complete, edit)
    else:  # held right after the speaker row was written, before the edit does anything else
        gate = _Gate(monkeypatch, AsyncConnection, "execute", _writes_speakers, after=True)
        edited, applied = _overlapping(services, gate, edit, complete)
    assert (applied.status_code, edited.status_code) == (200, 200), (applied.text, edited.text)
    assert _speakers(api, recording)[0]["person"]["id"] == other


def _writes(kind: type, table: str) -> Callable[..., bool]:
    return lambda _conn, statement, *_, **__: isinstance(statement, kind) and statement.table.name == table


def _title_field(api: Api, recording: dict[str, Any]) -> dict[str, Any]:
    items = api.get(f"/api/v1/recordings/{recording['id']}/fields").json()["items"]
    return next(item for item in items if item["field"]["builtin"] == "title")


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
        url = f"/api/v1/recordings/{recording['id']}/fields/{_title_field(api, recording)['field']['id']}"
        first_write = _writes(Insert, "field_values")
    else:
        recording = _transcribed(api, services)
        url = f"/api/v1/recordings/{recording['id']}"
        kind = {"name": "Mentoring", "title_pattern": "Mentoring · {assunto}", "identify": "x"}
        type_id = api.post("/api/v1/agenda-types", json={**kind, "summary_instructions": "x"}).json()["id"]
        first_write = _writes(Update, "transcripts")
    complete = _unclosed(api, [_turn(end=59_000)], title="Project weekly")

    def edit() -> httpx.Response:
        if route == "field":
            return api.put(url, json={"value": "My own title"})
        return api.patch(url, json={"agenda_type_id": type_id})

    if arrives_first == "apply":  # held with the recording locked, before the title is written
        gate = _Gate(monkeypatch, meeting_tracks, "set_value")
        applied, edited = _overlapping(services, gate, complete, edit)
    else:  # held right after the edit's first write
        gate = _Gate(monkeypatch, AsyncConnection, "execute", first_write, after=True)
        edited, applied = _overlapping(services, gate, edit, complete)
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
    url = _url()
    gate = _Gate(monkeypatch, AsyncConnection, "execute", _writes(Insert, "meeting_tracks"), after=True)
    first, second = _overlapping(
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
    url = _url()
    api.put(url, json=START)
    gate = _Gate(monkeypatch, AsyncConnection, "execute", _writes(Insert, "meeting_track_parts"), after=True)
    first, second = _overlapping(
        services,
        gate,
        lambda: api.put(f"{url}/parts/1", json={"turns": [_turn()]}),
        lambda: api.put(f"{url}/parts/1", json={"turns": [_turn(name)]}),
    )
    assert (first.status_code, second.status_code) == (200, 200), second.text
    assert (second.json()["parts"], second.json()["turn_count"]) == ([1], 1)


def test_a_refused_edit_does_not_mark_the_speakers_as_edited(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    turns, _ = _two_known_people(api, services)
    recording = _transcribed(api, services)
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
    url = _send(api, turns)
    assert [s["outcome"] for s in api.get(url).json()["speakers"]] == ["linked", "linked"]


def test_two_calls_in_one_recording_offer_the_split_and_each_part_takes_its_own(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr("eclume_server.dispatch.enqueue", AsyncMock())  # the parts are not transcribed here
    api = as_user(make_user())
    first = _send(api, [_turn(end=200_000)], title="First call")
    second = _send(api, [_turn(end=300_000)], title="Second call", at=300)
    upload = upload_file(api, audio_bytes(300), recorded_at=RECORDED_AT, source="desktop", duration_ms=600_000)
    listed = api.get(f"/api/v1/recordings/{upload['id']}/meeting-tracks").json()["items"]
    assert [(track["title"], track["split_at_ms"]) for track in listed] == [
        ("First call", None),
        ("Second call", 250_500),
    ]
    _sql(services, "UPDATE transcription_jobs SET state = 'succeeded' WHERE recording_id = :id", id=upload["id"])
    _sql(services, "UPDATE recordings SET status = 'transcribed' WHERE id = :id", id=upload["id"])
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
    _sql(services, "UPDATE transcription_jobs SET state = 'succeeded' WHERE recording_id = :id", id=recording["id"])
    _sql(services, "UPDATE recordings SET status = 'transcribed' WHERE id = :id", id=recording["id"])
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
        _sql(services, "UPDATE field_values SET origin = 'auto' WHERE recording_id = :id", id=recording["id"])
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
    urls = [_send(api, [_turn(end=290_000)], title=f"Call {at}", at=at) for at in (0, 300)[: len(parts)]]
    assert [api.get(url).json()["recording_id"] for url in urls] == parts
    after = [api.get(f"/api/v1/recordings/{part}").json()["title"] for part in parts]
    origins = {_title_field(api, {"id": part})["origin"] for part in parts}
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
    url = _send(api, [_turn(end=60_000)])
    recording = upload_file(api, audio_bytes(300), recorded_at=RECORDED_AT, source="desktop", duration_ms=60_000)
    assert api.get(url).json()["recording_id"] == recording["id"]
    assert api.delete(f"/api/v1/recordings/{recording['id']}").status_code == 204
    assert api.get(url).status_code == 404
    waiting = _send(api, [_turn(end=60_000)])
    assert api.post("/api/v1/me/delete", json={"password": PASSWORD}).status_code == 204
    count: list[int] = []

    async def read(conn: Any) -> None:  # noqa: ANN401
        sql = "SELECT count(*) FROM meeting_tracks WHERE id = :id"
        count.append((await conn.execute(text(sql), {"id": waiting.rsplit("/", 1)[1]})).scalar_one())

    run(services.sql(read))
    assert count == [0]
