"""Meeting tracks: the parts protocol, resend, limits, isolation between accounts and expiry."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from eclume_server import meeting_tracks
from eclume_server.worker import purge_stale_rows
from eclume_server_testing.harness import run

if TYPE_CHECKING:
    from collections.abc import Callable

    import httpx
    import pytest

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
