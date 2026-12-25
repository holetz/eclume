"""Every date the API and the MCP tools take, at the edges of the calendar (`input_limits.IN_RANGE`)."""

from __future__ import annotations

import asyncio
import base64
import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest

from eclume_server import splits
from eclume_server.agent_actions import Planner

from .test_mcp import call, token_of

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from fastapi.testclient import TestClient

    from eclume_server_testing.api import Account, Api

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
    for value in REFUSED:
        _refused(api.get(url, params={"cursor": _cursor(value)}), "cursor")
    for value in ACCEPTED:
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
