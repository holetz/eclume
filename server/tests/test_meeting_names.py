"""What a person decides about the names a meeting track gave: the matrix of holetz/eclume#808."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

import pytest

from eclume_server import meeting_names, meeting_tracks
from eclume_server.routes import meeting_tracks as routes
from eclume_server.routes import transcripts
from eclume_server_testing import tracks
from eclume_server_testing.fakes import run_cpu, run_gpu
from eclume_server_testing.overlap import Gate, overlapping
from eclume_server_testing.tracks import (
    captions,
    send_track,
    speakers_of,
    title_field,
    transcribed_call,
    unclosed_track,
)
from test_meeting_tracks import _retranscribe

if TYPE_CHECKING:
    from collections.abc import Callable

    import httpx

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services

NAMES = {"S1": "Alex Example", "S2": "Sam Sample"}


def _listing(api: Api, recording: dict[str, Any]) -> dict[str, Any]:
    response = api.get(f"/api/v1/recordings/{recording['id']}/meeting-tracks")
    assert response.status_code == 200, response.text
    return response.json()


def _offered(api: Api, recording: dict[str, Any]) -> list[tuple[str, str]]:
    return [(name["speaker_id"], name["name"]) for name in _listing(api, recording)["names"]]


def _decide(
    api: Api,
    recording: dict[str, Any],
    what: str,
    speaker_id: str,
    name: str,
    **body: Any,  # noqa: ANN401
) -> httpx.Response:
    url = f"/api/v1/recordings/{recording['id']}/meeting-names/{what}"
    return api.post(url, json={"speaker_id": speaker_id, "name": name, **body})


def _code(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["code"]


def _person(api: Api, name: str) -> str:
    return api.post("/api/v1/people", json={"name": name}).json()["id"]


def _call(api: Api, services: Services) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """A transcribed recording and the captions of its two speakers."""
    turns = captions(api, services, NAMES)
    return turns, transcribed_call(api, services)


def _named(api: Api, recording: dict[str, Any]) -> list[tuple[str, str | None, bool]]:
    return [
        (s["label"], None if s["person"] is None else s["person"]["id"], s["from_meeting"])
        for s in speakers_of(api, recording)[:2]
    ]


def _unnamed(api: Api, recording: dict[str, Any]) -> bool:
    return all(
        label.startswith(("Locutor", "Speaker")) and person is None for label, person, _ in _named(api, recording)
    )


def _split(api: Api, services: Services, recording: dict[str, Any]) -> list[dict[str, Any]]:
    split = api.post(f"/api/v1/recordings/{recording['id']}/split", json={"at_ms": 60_000}).json()
    run_cpu(services.settings)
    for _ in range(2):
        run_gpu(services.settings)
        run_cpu(services.settings)
    ids = api.get(f"/api/v1/recording-splits/{split['id']}").json()["recording_ids"]
    return [api.get(f"/api/v1/recordings/{part}").json() for part in ids]


def test_nothing_is_offered_without_a_track(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    _, recording = _call(api, services)
    assert _listing(api, recording) == {"items": [], "title_from_meeting": False, "names": []}
    assert _code(_decide(api, recording, "accept", "S1", "Alex Example")) == (409, "suggestion_gone")
    assert _code(_decide(api, recording, "refuse", "S1", "Alex Example")) == (409, "suggestion_gone")


def test_accept_links_the_only_person_and_is_safe_to_resend(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    turns, recording = _call(api, services)
    send_track(api, turns)
    # Registered after the track: the suggestion offers the people of the name as they are now.
    person = _person(api, "alex  example")
    first = _listing(api, recording)["names"][0]
    assert (first["speaker_id"], first["people"]) == ("S1", [{"id": person, "name": "alex  example"}])
    # With somebody of that name, the person is chosen; a bare name would not say who.
    assert _code(_decide(api, recording, "accept", "S1", "Alex Example")) == (409, "suggestion_gone")
    other = _person(api, "Other Person")
    assert _decide(api, recording, "accept", "S1", "Alex Example", person_id=other).status_code == 422
    for _ in range(2):  # the answer of the first one is lost
        response = _decide(api, recording, "accept", "S1", "Alex Example", person_id=person)
        assert response.status_code == 200, response.text
    assert [name["speaker_id"] for name in response.json()["names"]] == ["S2"]
    speaker = speakers_of(api, recording)[0]
    assert (speaker["person"]["id"], speaker["auto_score"], speaker["from_meeting"]) == (person, None, False)


def test_accept_names_a_speaker_nobody_is_called(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    turns, recording = _call(api, services)
    send_track(api, turns)
    assert _offered(api, recording) == [("S1", "Alex Example"), ("S2", "Sam Sample")]
    for _ in range(2):
        assert _decide(api, recording, "accept", "S2", "Sam Sample").status_code == 200
    assert _named(api, recording)[1] == ("Sam Sample", None, False)
    assert _offered(api, recording) == [("S1", "Alex Example")]


@pytest.mark.parametrize("edit", ["rename", "link", "unlink", "merge", "accept"])
def test_accept_is_gone_once_the_person_named_the_speaker(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services, edit: str
):
    api = as_user(make_user())
    turns, recording = _call(api, services)
    send_track(api, turns)
    person = _person(api, "Sam Sample")
    other = _person(api, "Other Person")
    transcript = f"/api/v1/transcripts/{recording['transcript_id']}"
    if edit == "rename":
        api.patch(f"{transcript}/speakers/S2", json={"label": "The guest"})
    elif edit == "link":
        api.patch(f"{transcript}/speakers/S2", json={"person_id": other})
    elif edit == "unlink":
        api.patch(f"{transcript}/speakers/S2", json={"person_id": other})
        api.patch(f"{transcript}/speakers/S2", json={"person_id": None})
    elif edit == "merge":
        api.post(f"{transcript}/speakers/merge", json={"source_speaker_ids": ["S2"], "target_speaker_id": "S1"})
    else:  # the same suggestion accepted elsewhere at the same time, for the other choice
        assert _decide(api, recording, "accept", "S2", "Sam Sample", person_id=person).status_code == 200
    before = speakers_of(api, recording)
    stale = {} if edit == "accept" else {"person_id": person}
    assert _code(_decide(api, recording, "accept", "S2", "Sam Sample", **stale)) == (409, "suggestion_gone")
    assert _code(_decide(api, recording, "refuse", "S2", "Sam Sample")) == (409, "suggestion_gone")
    assert speakers_of(api, recording) == before


@pytest.mark.parametrize("how", ["linked", "accepted", "person renamed"])
def test_unlinking_a_meeting_name_keeps_it_out(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services, how: str
):
    api = as_user(make_user())
    turns, recording = _call(api, services)
    person = None if how == "accepted" else _person(api, "Alex Example")
    send_track(api, turns)
    if how == "accepted":
        person = _person(api, "Alex Example")
        assert _decide(api, recording, "accept", "S1", "Alex Example", person_id=person).status_code == 200
    speaker = f"/api/v1/transcripts/{recording['transcript_id']}/speakers/S1"
    assert speakers_of(api, recording)[0]["from_meeting"] is (how != "accepted")
    if how == "person renamed":  # the name refused is the meeting's, not the one the person has now
        assert api.patch(f"/api/v1/people/{person}", json={"name": "Alexandra Other"}).status_code == 200
    if how == "linked":  # confirming it first changes nothing about where it came from
        assert api.patch(speaker, json={"person_id": person}).json()["from_meeting"] is False
    assert api.patch(speaker, json={"person_id": None}).status_code == 200
    _retranscribe(api, services, recording)
    recording = api.get(f"/api/v1/recordings/{recording['id']}").json()
    send_track(api, turns)  # and a late track of the same call
    assert _named(api, recording)[0][1] is None
    assert [name for _, name in _offered(api, recording)] == ["Sam Sample"]


@pytest.mark.parametrize("meeting", ["linked by the meeting", "name accepted with no person"])
def test_unlinking_the_persons_own_link_refuses_nothing(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services, meeting: str
):
    api = as_user(make_user())
    turns, recording = _call(api, services)
    if meeting == "linked by the meeting":
        _person(api, "Alex Example")
    send_track(api, turns)
    if meeting != "linked by the meeting":
        assert _decide(api, recording, "accept", "S1", "Alex Example").status_code == 200
    speaker = f"/api/v1/transcripts/{recording['transcript_id']}/speakers/S1"
    other = _person(api, "Other Person")
    assert api.patch(speaker, json={"person_id": other}).status_code == 200  # relinked by hand
    assert api.patch(speaker, json={"person_id": None}).status_code == 200
    _retranscribe(api, services, recording)
    recording = api.get(f"/api/v1/recordings/{recording['id']}").json()
    send_track(api, turns)
    assert ("S1", "Alex Example") in _offered(api, recording)


def test_an_accepted_link_stays_from_the_meeting_after_retranscription(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    turns, recording = _call(api, services)
    linked = _person(api, "Alex Example")
    send_track(api, turns)
    accepted = _person(api, "Sam Sample")
    assert _decide(api, recording, "accept", "S2", "Sam Sample", person_id=accepted).status_code == 200
    _retranscribe(api, services, recording)
    recording = api.get(f"/api/v1/recordings/{recording['id']}").json()
    assert [(person, meeting) for _, person, meeting in _named(api, recording)] == [(linked, True), (accepted, False)]
    # Still known as the meeting's: undoing it after the retranscription refuses it.
    speakers = f"/api/v1/transcripts/{recording['transcript_id']}/speakers"
    api.patch(f"{speakers}/S2", json={"person_id": None})
    _retranscribe(api, services, recording)
    recording = api.get(f"/api/v1/recordings/{recording['id']}").json()
    assert _named(api, recording)[1][1] is None
    assert _offered(api, recording) == []


def test_a_refused_name_is_neither_suggested_nor_linked_again(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    turns, recording = _call(api, services)
    # Refused before the person exists, so a later apply would otherwise link them.
    send_track(api, turns)
    for _ in range(2):
        response = _decide(api, recording, "refuse", "S1", "Alex Example")
        assert response.status_code == 200, response.text
        assert [name["name"] for name in response.json()["names"]] == ["Sam Sample"]
    _person(api, "Alex Example")
    send_track(api, turns)  # a new match
    assert _offered(api, recording) == [("S2", "Sam Sample")]
    _retranscribe(api, services, recording)
    recording = api.get(f"/api/v1/recordings/{recording['id']}").json()
    send_track(api, turns)  # a late track
    assert _unnamed(api, recording)
    assert _offered(api, recording) == [("S2", "Sam Sample")]


@pytest.mark.parametrize("how", ["refused", "unlinked"])
def test_the_parts_of_a_split_keep_the_refusal(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services, how: str
):
    api = as_user(make_user())
    turns, recording = _call(api, services)
    if how == "unlinked":
        _person(api, "Alex Example")
    send_track(api, turns)
    if how == "refused":
        assert _decide(api, recording, "refuse", "S1", "Alex Example").status_code == 200
        _person(api, "Alex Example")
    else:
        speaker = f"/api/v1/transcripts/{recording['transcript_id']}/speakers/S1"
        assert api.patch(speaker, json={"person_id": None}).status_code == 200
    parts = _split(api, services, recording)
    send_track(api, turns)
    heard = [part for part in parts if _listing(api, part)["items"]]
    assert heard
    for part in heard:
        assert _named(api, part)[0][1] is None
        assert "Alex Example" not in [name for _, name in _offered(api, part)]
        assert "Sam Sample" in [name for _, name in _offered(api, part)]


@pytest.mark.parametrize("person", [True, False], ids=["a person", "a name with no person"])
def test_the_parts_of_a_split_do_not_keep_an_accepted_name(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services, *, person: bool
):
    """A part is transcribed anew: the name is offered there again, and the accept stays an edit."""
    api = as_user(make_user())
    turns, recording = _call(api, services)
    send_track(api, turns)
    chosen = {"person_id": _person(api, "Alex Example")} if person else {}
    assert _decide(api, recording, "accept", "S1", "Alex Example", **chosen).status_code == 200
    parts = _split(api, services, recording)
    send_track(api, turns)
    heard = [part for part in parts if _listing(api, part)["items"]]
    assert heard
    for part in heard:
        assert _unnamed(api, part)
        assert "Alex Example" in [name for _, name in _offered(api, part)]


@pytest.mark.parametrize("edit", ["rename", "link", "unlink"])
def test_an_accept_and_an_edit_at_the_same_instant_keep_the_edit(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    edit: str,
):
    """The accept is held after reading what is open; the edit waits for its recording lock and lands last."""
    api = as_user(make_user())
    turns, recording = _call(api, services)
    send_track(api, turns)
    # The people exist only after the apply, so both names are still suggestions.
    person, other = _person(api, "Alex Example"), _person(api, "Other Person")
    speaker = f"/api/v1/transcripts/{recording['transcript_id']}/speakers/S1"
    body = {"rename": {"label": "The guest"}, "link": {"person_id": other}, "unlink": {"person_id": None}}[edit]
    gate = Gate(monkeypatch, meeting_names, "people_named")
    accepted, edited = overlapping(
        services,
        gate,
        lambda: _decide(api, recording, "accept", "S1", "Alex Example", person_id=person),
        lambda: api.patch(speaker, json=body),
    )
    assert (accepted.status_code, edited.status_code) == (200, 200), (accepted.text, edited.text)
    first = speakers_of(api, recording)[0]
    linked = first["person"] and first["person"]["id"]
    if edit == "rename":
        assert (linked, first["label"]) == (person, "The guest")
    elif edit == "link":
        assert linked == other
    else:
        assert linked is None
        _retranscribe(api, services, recording)
        recording = api.get(f"/api/v1/recordings/{recording['id']}").json()
        assert "Alex Example" not in [name for _, name in _offered(api, recording)]


@pytest.mark.parametrize("when", ["before the split", "at the same instant as the matching"])
def test_a_deleted_track_leaves_nothing_to_split_or_suggest(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    when: str,
):
    api = as_user(make_user())
    turns, recording = _call(api, services)
    _person(api, "Alex Example")
    if when == "before the split":
        assert api.delete(send_track(api, turns)).status_code == 204
        for part in _split(api, services, recording):
            assert _listing(api, part) == {"items": [], "title_from_meeting": False, "names": []}
            assert _unnamed(api, part)
        return
    url = tracks.track_url()
    monkeypatch.setattr(tracks, "track_url", lambda: url)
    complete = unclosed_track(api, turns, title=None)
    gate = Gate(monkeypatch, meeting_tracks, "_hear")
    applied, deleted = overlapping(services, gate, complete, lambda: api.delete(url))
    assert (applied.status_code, deleted.status_code) == (200, 204), applied.text
    assert _listing(api, recording) == {"items": [], "title_from_meeting": False, "names": []}
    # The delete waited for the apply, so what it linked stays, as with any deleted track.
    assert _named(api, recording)[0][0::2] == ("Alex Example", True)


def test_a_refusal_made_during_the_matching_is_respected(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
):
    again = as_user(make_user())
    turns, recording = _call(again, services)
    send_track(again, turns)
    assert _decide(again, recording, "refuse", "S2", "Sam Sample").status_code == 200
    _person(again, "Alex Example")
    complete = unclosed_track(again, turns, title=None)
    gate = Gate(monkeypatch, meeting_tracks, "_hear")
    with ThreadPoolExecutor(1) as pool:
        applied = pool.submit(complete)
        try:
            assert gate.reached.wait(30)
            # Answered while the apply is held: the apply reads the refusal under its lock.
            assert _decide(again, recording, "refuse", "S1", "Alex Example").status_code == 200
        finally:
            gate.release.set()
        assert applied.result(30).status_code == 200
    assert _unnamed(again, recording)
    assert _offered(again, recording) == []


@pytest.mark.parametrize("what", ["accept", "refuse", "rename", "unlink"])
def test_a_failed_save_changes_nothing(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    what: str,
):
    api = as_user(make_user())
    turns, recording = _call(api, services)
    person = _person(api, "Alex Example") if what == "unlink" else None
    send_track(api, turns)
    before = (speakers_of(api, recording), _offered(api, recording))

    async def broken(*_: Any, **__: Any) -> None:  # noqa: ANN401
        msg = "storage is down"
        raise RuntimeError(msg)

    # The failure comes after the write of the choice, inside its transaction.
    if what == "accept":
        monkeypatch.setattr(routes, "bump_revision", broken)
        send = lambda: _decide(api, recording, "accept", "S1", "Alex Example")  # noqa: E731
    elif what == "refuse":
        monkeypatch.setattr(routes, "meeting_json", broken)
        send = lambda: _decide(api, recording, "refuse", "S1", "Alex Example")  # noqa: E731
    else:
        monkeypatch.setattr(transcripts, "bump_revision", broken)
        speaker = f"/api/v1/transcripts/{recording['transcript_id']}/speakers/S1"
        assert _named(api, recording)[0][1] == person
        body = {"label": "The guest"} if what == "rename" else {"person_id": None}
        send = lambda: api.patch(speaker, json=body)  # noqa: E731
    try:
        status = send().status_code
    except RuntimeError:
        status = 500
    assert status == 500
    monkeypatch.undo()
    assert (speakers_of(api, recording), _offered(api, recording)) == before
    if what == "unlink":
        _retranscribe(api, services, recording)
        recording = api.get(f"/api/v1/recordings/{recording['id']}").json()
        assert _named(api, recording)[0][1] == person


@pytest.mark.parametrize("choice", ["same words", "other words"])
def test_title_origin_is_said_only_while_it_is_the_meetings(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services, choice: str
):
    api = as_user(make_user())
    turns, recording = _call(api, services)
    assert _listing(api, recording)["title_from_meeting"] is False
    send_track(api, turns)
    assert _listing(api, recording)["title_from_meeting"] is True
    _retranscribe(api, services, recording)
    assert _listing(api, recording)["title_from_meeting"] is True
    title = "Project weekly" if choice == "same words" else "My own title"
    field = title_field(api, recording)
    response = api.patch(f"/api/v1/recordings/{recording['id']}", json={"title": title})
    assert response.status_code == 200, (response.text, field)
    assert _listing(api, recording)["title_from_meeting"] is False


def test_a_deleted_track_takes_its_suggestions_and_keeps_what_it_linked(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    turns, recording = _call(api, services)
    person = _person(api, "Alex Example")
    url = send_track(api, turns)
    assert _offered(api, recording) == [("S2", "Sam Sample")]
    assert api.delete(url).status_code == 204
    assert _listing(api, recording) == {"items": [], "title_from_meeting": False, "names": []}
    assert _named(api, recording)[0][1:] == (person, True)
    assert _code(_decide(api, recording, "accept", "S2", "Sam Sample")) == (409, "suggestion_gone")


def test_only_the_owner_in_a_session_accepts_or_refuses(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api, other = as_user(make_user()), as_user(make_user())
    turns, recording = _call(api, services)
    send_track(api, turns)
    for what in ("accept", "refuse"):
        assert _decide(other, recording, what, "S1", "Alex Example").status_code == 404
    token = api.post("/api/v1/tokens", json={"name": "t", "scopes": ["recordings:write", "transcripts:write"]})
    assert token.status_code == 201, token.text
    by_token = type(api)(api.client, token=token.json()["secret"])
    for what in ("accept", "refuse"):
        assert _decide(by_token, recording, what, "S1", "Alex Example").status_code == 403
    assert len(_offered(api, recording)) == 2


def test_names_follow_the_current_transcript(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    turns, recording = _call(api, services)
    send_track(api, turns)
    transcript = f"/api/v1/transcripts/{recording['transcript_id']}"
    api.post(f"{transcript}/speakers/merge", json={"source_speaker_ids": ["S2"], "target_speaker_id": "S1"})
    assert _offered(api, recording) == [("S1", "Alex Example")]
    assert api.post(f"/api/v1/recordings/{recording['id']}/retranscribe").status_code == 202
    assert _offered(api, recording) == []
    assert _code(_decide(api, recording, "accept", "S1", "Alex Example")) == (409, "suggestion_gone")
    run_gpu(services.settings)
    run_cpu(services.settings)
    assert _offered(api, recording) == [("S1", "Alex Example"), ("S2", "Sam Sample")]
