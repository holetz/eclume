"""Every date the API and the MCP tools take, at the edges of the calendar (`input_limits.IN_RANGE`)."""

from __future__ import annotations

import asyncio
import base64
import json
import time
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest

from eclume_server import splits
from eclume_server.agent_actions import Planner
from eclume_server_testing.api import audio_bytes, upload_file
from eclume_server_testing.fakes import run_cpu, run_gpu
from eclume_server_testing.tracks import execute_sql

from .test_mcp import call, token_of
from .test_people import link

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from fastapi.testclient import TestClient

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services

# Outside: within a day of the first or the last date there is, with and without an offset.
REFUSED = [
    "0001-01-01T00:00:00+14:00",
    "9999-12-31T23:50:00-12:00",
    "0001-01-01T00:00:00",
    "9999-12-31T23:59:59Z",
]
ACCEPTED = ["0001-01-02T12:00:00Z", "0001-01-02T12:00:00", "9999-12-30T11:00:00-12:00", "9999-12-30T11:00:00+14:00"]

QUERIES = [
    ("/api/v1/recordings", "since"),
    ("/api/v1/recordings", "from"),
    ("/api/v1/recordings", "to"),
    ("/api/v1/transcripts", "since"),
    ("/api/v1/search", "from"),
    ("/api/v1/search", "to"),
]
# A cursor holds a date the server issued: only one that cannot be turned into UTC is refused.
CURSOR_REFUSED = ["0001-01-01T00:00:00+14:00", "9999-12-31T23:50:00-12:00"]
CURSOR_ACCEPTED = [*ACCEPTED, "0001-01-01T00:00:00Z", "9999-12-31T23:59:59Z"]
CURSORS = ["/api/v1/recordings", "/api/v1/transcripts", "/api/v1/tokens", "/api/v1/agent/sessions"]


def _cursor(value: str) -> str:
    return base64.urlsafe_b64encode(json.dumps([value, str(uuid4())]).encode()).decode().rstrip("=")


def _refused(response: Any, field: str) -> None:  # noqa: ANN401
    assert response.status_code == 422, response.text
    assert response.headers["content-type"].startswith("application/problem+json")
    assert [error["field"] for error in response.json()["errors"]] == [field]


@pytest.fixture
def api(as_user: Callable[[Account], Api], make_user: Callable[..., Account]) -> Api:
    return as_user(make_user())


@pytest.mark.parametrize(("url", "name"), QUERIES)
def test_a_date_in_the_query(api: Api, url: str, name: str):
    base = {"q": "word"} if url.endswith("search") else {}
    for value in REFUSED:
        _refused(api.get(url, params={**base, name: value}), name)
    for value in ACCEPTED:
        response = api.get(url, params={**base, name: value})
        assert response.status_code == 200, f"{value}: {response.text}"


@pytest.mark.parametrize("url", CURSORS)
def test_a_date_in_a_cursor(api: Api, url: str):
    for value in CURSOR_REFUSED:
        _refused(api.get(url, params={"cursor": _cursor(value)}), "cursor")
    for value in CURSOR_ACCEPTED:
        response = api.get(url, params={"cursor": _cursor(value)})
        assert response.status_code == 200, f"{value}: {response.text}"


def test_the_expiry_of_a_token(api: Api):
    body = {"name": "edge", "scopes": ["recordings:read"]}
    for value in ["9999-12-31T23:50:00-12:00", "9999-12-31T23:59:59Z", "0001-01-01T00:00:00+14:00"]:
        _refused(api.post("/api/v1/tokens", json={**body, "expires_at": value}), "expires_at")
    accepted = api.post("/api/v1/tokens", json={**body, "expires_at": "9999-12-30T11:00:00-12:00"})
    assert accepted.status_code == 201, accepted.text


@pytest.mark.parametrize("name", ["started_from", "started_to"])
@pytest.mark.parametrize("query", [None, "word"])
def test_a_date_of_the_mcp_search(client: TestClient, api: Api, name: str, query: str | None):
    token = token_of(api.pat("recordings:read", "transcripts:read"))
    words = {"query": query} if query else {}
    for value in REFUSED:
        result = call(client, token, "search_recordings", **words, **{name: value})
        assert result["isError"] is True, value
        assert "too close to the first or the last date" in result["content"][0]["text"]
    for value in ACCEPTED:
        assert call(client, token, "search_recordings", **words, **{name: value})["isError"] is False, value


def test_the_second_part_of_a_split_stays_in_range(tmp_path: Path):
    audio = tmp_path / "part.ogg"
    audio.write_bytes(b"audio")
    recorded_at = datetime(9999, 12, 30, 23, 0, tzinfo=UTC)
    original = dict.fromkeys((*splits._COPIED, *splits._COPIED_TOO), None)  # noqa: SLF001
    original |= {"owner_id": uuid4(), "title": "Call", "recorded_at": recorded_at}
    at_ms = 48 * 3_600_000
    original["duration_ms"] = at_ms * 2
    split = {"at_ms": at_ms, "part_ids": [uuid4(), uuid4()]}
    second = splits._part_values(original, split, 1, audio)  # noqa: SLF001
    assert second["recorded_at"] == datetime.max.replace(tzinfo=UTC) - timedelta(days=1)


def test_the_agent_filter_up_to_the_last_day():
    planner = Planner(None, uuid4())  # ty: ignore[invalid-argument-type] — the filter reads no database here
    conditions = asyncio.run(planner._filter(None, {"from": "0001-01-01", "to": "9999-12-31"}))  # noqa: SLF001
    assert len(conditions) == 1  # only the lower bound: the last day has no next one


# Within a day of the edges once in UTC, though the clock as written is not: (as written, the instant).
BEYOND = [
    ("9999-12-30T23:00:00-12:00", "9999-12-31T11:00:00Z"),
    ("0001-01-02T00:00:00+14:00", "0001-01-01T10:00:00Z"),
    ("9999-12-30T23:59:59.999999", "9999-12-31T02:59:59.999999Z"),
]
# Rows stored before the rule, at the instants above and one more.
OLD = [*(instant for _, instant in BEYOND), "9999-12-31T12:00:00Z"]


@pytest.fixture
def west_of_utc(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The process's time zone, in which the database driver reads a date with no offset."""
    monkeypatch.setenv("TZ", "America/Sao_Paulo")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def _follow(api: Api, url: str, **params: str) -> list[str]:
    """The ids of every page, one item each, to the last one."""
    seen: list[str] = []
    cursor: dict[str, str] = {}
    while True:
        response = api.get(url, params={**params, **cursor, "limit": 1})
        assert response.status_code == 200, response.text
        page = response.json()
        seen += [item["id"] for item in page["items"]]
        if page["next_cursor"] is None:
            return seen
        cursor = {"cursor": page["next_cursor"]}


def _store(services: Services, recording_id: str, instant: str) -> None:
    sql = "UPDATE recordings SET recorded_at = CAST(CAST(:at AS text) AS timestamptz) WHERE id = :id"
    execute_sql(services, sql, at=instant, id=recording_id)


@pytest.mark.usefixtures("west_of_utc")
def test_a_date_past_the_margin_as_an_instant_is_not_written(api: Api):
    recording = upload_file(api, audio_bytes(300, "margin"))
    url = f"/api/v1/recordings/{recording['id']}"
    for written, _ in BEYOND:
        _refused(api.patch(url, json={"recorded_at": written}), "recorded_at")
    # And the other way round: the clock as written is past the margin, the instant is not.
    for written in ["9999-12-31T10:00:00+14:00", "0001-01-01T20:00:00-12:00"]:
        response = api.patch(url, json={"recorded_at": written})
        assert response.status_code == 200, f"{written}: {response.text}"


@pytest.mark.parametrize("sort", ["recorded_desc", "recorded_asc"])
def test_the_cursor_of_an_old_row_is_followed(api: Api, services: Services, sort: str):
    ids = []
    for number, instant in enumerate([*OLD, "2026-01-01T00:00:00Z"]):
        recording = upload_file(api, audio_bytes(300, f"old-{number}"))
        _store(services, recording["id"], instant)
        ids.append(recording["id"])
    assert sorted(_follow(api, "/api/v1/recordings", sort=sort)) == sorted(ids)


def test_the_cursor_of_a_persons_old_transcripts_is_followed(api: Api, services: Services):
    person = api.post("/api/v1/people", json={"name": "Rafael Lima"}).json()
    ids = []
    for number, instant in enumerate(OLD):
        uploaded = upload_file(api, audio_bytes(1000, f"person-{number}"), title=f"Old {number}")
        run_gpu(services.settings)
        run_cpu(services.settings)
        recording = api.get(f"/api/v1/recordings/{uploaded['id']}").json()
        link(services, recording["transcript_id"], "S1", person["id"])
        _store(services, recording["id"], instant)
        ids.append(recording["transcript_id"])
    assert sorted(_follow(api, f"/api/v1/people/{person['id']}/transcripts")) == sorted(ids)
