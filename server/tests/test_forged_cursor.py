"""Every list that takes a cursor, against a real Postgres: a forged one is 422, one the server issued is followed."""

from __future__ import annotations

import base64
import json
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest

from eclume_server_testing.api import audio_bytes, upload_file
from eclume_server_testing.fakes import transcribed
from eclume_server_testing.tracks import execute_sql

from .test_mcp import call, token_of

if TYPE_CHECKING:
    from collections.abc import Callable

    import httpx
    from fastapi.testclient import TestClient

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services

ROW = str(uuid4())
INT4, INT8 = 2**31, 2**63
# What Postgres text cannot hold, or UTF-8 cannot write.
NOT_TEXT = ["\x00", "a\x00b", "\ud800", "a\udfff"]
NOT_A_NUMBER = [*NOT_TEXT, "", "x", "1.5", "²", "9" * 5000]

# By what the list is ordered by: the first value of the cursor.
REFUSED = {
    "date": [*NOT_TEXT, "", "x", "5", "2026-01-01T00:00:00Z\x00"],
    "position": [*NOT_A_NUMBER, str(INT4), str(-INT4 - 1), str(INT8)],
    "name": NOT_TEXT,
}
ACCEPTED = {
    "date": ["2026-01-01T00:00:00+00:00"],
    "position": ["0", "-1", str(INT4 - 1), str(-INT4)],
    "name": ["", "ana", "\x01\x1f", "\ufffe\uffff\U0010ffff", "'; --", '\\" \n', "e\u0301 \u202e \u200b"],
}
OFFSET_REFUSED = [*NOT_A_NUMBER, "-1", str(INT8)]
OFFSET_ACCEPTED = ["0", str(INT4), str(INT8 - 1)]

LISTS = [
    ("date", "/api/v1/recordings"),
    ("date", "/api/v1/transcripts"),
    ("date", "/api/v1/tokens"),
    ("date", "/api/v1/agent/sessions"),
    ("date", "/api/v1/agent/actions"),
    ("date", "/api/v1/people/{person}/transcripts"),
    ("date", "/api/v1/recordings/{recording}/summary/chat"),
    ("date", "/api/v1/admin/users"),
    ("date", "/api/v1/admin/agent-providers"),
    ("position", "/api/v1/fields"),
    ("position", "/api/v1/agenda-types"),
    ("position", "/api/v1/admin/default-agenda-types"),
    ("position", "/api/v1/transcripts/{transcript}/summaries"),
    ("name", "/api/v1/people"),
    ("name", "/api/v1/collections"),
]


def _cursor(*values: object) -> str:
    return base64.urlsafe_b64encode(json.dumps(values).encode()).decode().rstrip("=")


def _malformed(first: str) -> dict[str, str]:
    """A cursor of the list, cut, with a value of another type, one too many or too few, or an id that is not one."""
    whole = _cursor(first, ROW)
    return {
        "cut": whole[:-6],
        "one character": whole[:1],
        "a number": _cursor(5, ROW),
        "a null": _cursor(None, ROW),
        "a list": _cursor([first], ROW),
        "one value": _cursor(first),
        "three values": _cursor(first, ROW, ROW),
        "an id that is not one": _cursor(first, "x"),
        "an id with U+0000": _cursor(first, ROW + "\x00"),
    }


def _answer(ask: Callable[[], httpx.Response]) -> str:
    """The status and what the 422 says, or the error that is a 500 (the test client raises it)."""
    try:
        response = ask()
    except Exception as failure:  # noqa: BLE001
        return f"500 {type(getattr(failure, 'orig', None) or failure).__name__}"
    if response.status_code == 422:
        return f"422 {[(error['field'], error['message']) for error in response.json()['errors']]}"
    return str(response.status_code)


INVALID = "422 [('cursor', 'invalid cursor')]"
TOOL_INVALID = "error Error executing tool search_recordings: cursor: invalid cursor"


@pytest.fixture
def api(as_user: Callable[[Account], Api], make_user: Callable[..., Account]) -> Api:
    return as_user(make_user())


@pytest.fixture
def ask(request: pytest.FixtureRequest, api: Api, services: Services) -> Callable[..., httpx.Response]:
    """GET of a list, as who may read it, with what its address names already there."""

    def get(url: str, **params: Any) -> httpx.Response:  # noqa: ANN401
        return (admin or api).get(url.format(**ids), params=params)

    url = request.node.callspec.params["url"]
    admin = request.getfixturevalue("admin") if "/admin/" in url else None
    ids = {}
    if "{person}" in url:
        ids["person"] = api.post("/api/v1/people", json={"name": "Ana"}).json()["id"]
    if "{recording}" in url:
        ids["recording"] = upload_file(api, audio_bytes(300))["id"]
    if "{transcript}" in url:
        ids["transcript"] = transcribed(api, services.settings)["transcript_id"]
    return get


@pytest.mark.parametrize(("kind", "url"), LISTS)
def test_a_forged_cursor_is_refused(ask: Callable[..., httpx.Response], kind: str, url: str):
    forged = {repr(first)[:40]: _cursor(first, ROW) for first in REFUSED[kind]} | _malformed(ACCEPTED[kind][0])
    answers = {name: _answer(lambda c=cursor: ask(url, cursor=c)) for name, cursor in forged.items()}
    assert answers == dict.fromkeys(forged, INVALID)


@pytest.mark.parametrize(("kind", "url"), LISTS)
def test_a_cursor_the_server_could_issue_is_taken(ask: Callable[..., httpx.Response], kind: str, url: str):
    cursors = {"none": ""} | {repr(first): _cursor(first, ROW) for first in ACCEPTED[kind]}
    answers = {name: _answer(lambda c=cursor: ask(url, cursor=c)) for name, cursor in cursors.items()}
    assert answers == dict.fromkeys(cursors, "200")


def _tool(client: TestClient, token: str, **arguments: str) -> str:
    result = call(client, token, "search_recordings", **arguments)
    return f"error {result['content'][0]['text']}" if result["isError"] else "200"


def _searches(client: TestClient, api: Api) -> dict[str, Callable[[str], str]]:
    """The search by route and by MCP tool: both page by an offset."""
    token = token_of(api.pat("recordings:read", "transcripts:read"))
    return {
        "route": lambda cursor: _answer(lambda: api.get("/api/v1/search", params={"q": "word", "cursor": cursor})),
        "tool": lambda cursor: _tool(client, token, query="word", cursor=cursor),
    }


@pytest.mark.parametrize(("by", "invalid"), [("route", INVALID), ("tool", TOOL_INVALID)])
def test_the_cursor_of_a_search(client: TestClient, api: Api, by: str, invalid: str):
    search = _searches(client, api)[by]
    refused = {repr(offset)[:40]: _cursor(offset) for offset in OFFSET_REFUSED}
    refused |= {"cut": _cursor("50")[:-3], "a number": _cursor(50), "two values": _cursor("50", ROW)}
    accepted = {"none": ""} | {offset: _cursor(offset) for offset in OFFSET_ACCEPTED}
    answers = {name: search(cursor) for name, cursor in (refused | accepted).items()}
    assert answers == dict.fromkeys(refused, invalid) | dict.fromkeys(accepted, "200")


def test_the_cursor_of_the_mcp_library(client: TestClient, api: Api):
    token = token_of(api.pat("recordings:read"))
    answers = {repr(first): _tool(client, token, cursor=_cursor(first, ROW)) for first in REFUSED["date"]}
    assert answers == dict.fromkeys(answers, TOOL_INVALID)


def _follow(api: Api, url: str, **params: Any) -> list[Any]:  # noqa: ANN401
    """The items of every page, one each, to the last one."""
    seen: list[Any] = []
    cursor = None
    while True:
        response = api.get(url, params={**params, "limit": 1} | ({"cursor": cursor} if cursor else {}))
        assert response.status_code == 200, response.text
        page = response.json()
        seen += page["items"]
        cursor = page["next_cursor"]
        if cursor is None:
            return seen


@pytest.mark.parametrize("url", ["/api/v1/people", "/api/v1/collections"])
def test_the_pages_of_unusual_names_are_followed(api: Api, url: str):
    names = [name for name in ACCEPTED["name"] if name.strip()] + ["\U0001f468\u200d\U0001f469", "\u0130\u1e9e\ufb01"]
    stored = []
    for name in names:
        response = api.post(url, json={"name": name})
        assert response.status_code == 201, f"{name!r}: {response.text}"
        stored.append(response.json()["name"])
    assert sorted(item["name"] for item in _follow(api, url)) == sorted(stored)


@pytest.mark.parametrize("table", ["fields", "agenda_types"])
def test_the_pages_at_the_limits_of_the_position_are_followed(api: Api, services: Services, table: str):
    url = f"/api/v1/{table.replace('_', '-')}"
    ids = [item["id"] for item in api.get(url).json()["items"]]
    assert len(ids) > 1
    for item, position in zip(ids, [INT4 - 1, INT4 - 1, 0, 0], strict=False):
        execute_sql(services, f"UPDATE {table} SET position = :p WHERE id = :id", p=position, id=item)  # noqa: S608
    assert sorted(item["id"] for item in _follow(api, url)) == sorted(ids)
