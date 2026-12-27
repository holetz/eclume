"""Two tags are the same exactly when the registry's unique index says so."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unicodedata import normalize

import pytest
from sqlalchemy import text

from eclume_server.tags import keys, written
from eclume_server_testing.api import audio_bytes, upload_file
from eclume_server_testing.harness import run
from eclume_server_testing.tracks import execute_sql

if TYPE_CHECKING:
    from collections.abc import Callable

    from starlette.testclient import TestClient

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services

# "мой" decomposed is "мои" and a loose accent, which the index drops; the last two are only accents.
DISTINCT = ["会議", "発表", normalize("NFD", "мой"), "мои", "\u0301", "\u0302"]
KEPT = [normalize("NFC", name) for name in DISTINCT]
WORDS = (
    "Reunião REUNIÃO Straße STRASSE ẞ İstanbul \u0131stanbul ISTANBUL ﬁm Œuvre ﾃｽﾄ テスト Мой мои ёлка ΟΔΟΣ Οδός οδοσ "
    "会議 會議 がく かく ガク 회의 발표 أجتماع اجتماع عَرَض שָׁלוֹם की ที่ nghị 👍 👍🏽 ❤️ ½ № — --- a\u0302\u0323 \u0301 \u0302\u0301"
)


def _registry(api: Api) -> set[str]:
    return {item["name"] for item in api.get("/api/v1/tags").json()["items"]}


def _write(door: str, api: Api, client: TestClient, tags: list[str]) -> list[str]:
    """The tags, sent through one of the ways in, as the server answers them."""
    if door == "upload":
        return upload_file(api, audio_bytes(100), tags=tags)["tags"]
    if door == "default tags":
        body = {"name": "New", "summary_instructions": "Summarize.", "default_tags": tags}
        return api.post("/api/v1/agenda-types", json=body).json()["default_tags"]
    url = f"/api/v1/recordings/{upload_file(api, audio_bytes(100))['id']}"
    if door == "edit":
        return api.patch(url, json={"tags": tags}).json()["tags"]
    if door == "field":
        field = next(item["id"] for item in api.get("/api/v1/fields").json()["items"] if item["builtin"] == "tags")
        assert api.put(f"{url}/fields/{field}", json={"value": tags}).status_code == 200
        return api.get(url).json()["tags"]
    token = api.pat("recordings:write").token
    arguments = {"recording_id": url.rsplit("/", 1)[1], "tags": tags}
    call = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "update_fields", "arguments": arguments},
    }
    headers = {"Accept": "application/json, text/event-stream", "Authorization": f"Bearer {token}"}
    client.cookies.clear()
    fields = client.post("/mcp", json=call, headers=headers).json()["result"]["structuredContent"]["fields"]
    return next(field["value"] for field in fields if field["name"] == "Tags")


@pytest.mark.parametrize("door", ["upload", "edit", "field", "mcp", "default tags"])
def test_a_tag_is_never_replaced_by_a_different_one(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], client: TestClient, door: str
):
    api = as_user(make_user())
    before = _registry(api)
    assert _write(door, api, client, DISTINCT) == KEPT
    # The index takes the last two for one tag: the registry has the first.
    assert _registry(api) - before == set(KEPT[:-1])


def test_a_tag_registered_decomposed_does_not_take_the_place_of_another(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    account = make_user()
    api = as_user(account)
    sql = "INSERT INTO tags (owner_id, name) VALUES (:owner, :name)"
    execute_sql(services, sql, owner=account.user_id, name=DISTINCT[2])
    assert upload_file(api, audio_bytes(100), tags=["мои", "Мой"])["tags"] == ["мои", DISTINCT[2]]


def test_the_comparison_is_the_expression_of_the_unique_index(services: Services):
    characters = [chr(code) for code in range(1, 0x30000) if not 0xD800 <= code <= 0xDFFF]
    names = [name for word in [*WORDS.split(), *characters] if (name := written(word))]

    async def read(conn: Any) -> tuple[dict[str, str], dict[str, str]]:  # noqa: ANN401
        index = (
            "SELECT pg_get_expr(indexprs, indrelid) FROM pg_index WHERE indexrelid = 'tags_owner_name_idx'::regclass"
        )
        expression = (await conn.execute(text(index))).scalar_one()
        query = text(f"SELECT name, {expression} FROM unnest(CAST(:names AS text[])) AS name")  # noqa: S608
        return await keys(conn, names), dict((await conn.execute(query, {"names": names})).all())

    ours, index = run(services.sql(read))
    different = {name for name in names if ours[name] != index[name]}
    # Left: a name that is only accents, compared by itself, and one kept as typed because composing makes it longer.
    assert {name for name in different if index[name].strip() and normalize("NFC", name) == name} == set()
    assert all(ours[name] == name for name in different if not index[name].strip())
    assert all(written(normalize("NFD", word)) == written(word) for word in WORDS.split())
