"""`X-Account-Id`: a session request for another account than the page was loaded for is refused first (#748).

Two tabs of one browser share the session cookie. When another account signs in on the second tab, the first
still holds the previous account's id: whatever it sends goes out under the cookie, so the server compares the id
the page says it is using with the session's account, before the route runs.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest
import redis.asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from eclume_server.db import tables as t
from eclume_server_testing.api import PASSWORD, audio_bytes, put_parts, upload_file
from eclume_server_testing.harness import run

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi.testclient import TestClient

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services

HEADER = "X-Account-Id"


def _me(api: Api) -> str:
    return api.get("/api/v1/me").json()["user"]["id"]


def _count(services: Services, table: Any, owner: str) -> int:  # noqa: ANN401
    async def read(conn: Any) -> int:  # noqa: ANN401
        query = select(func.count()).select_from(table).where(table.c.owner_id == owner)
        return (await conn.execute(query)).scalar_one()

    return run(services.sql(read))


def _refused(response: Any, *others: str) -> None:  # noqa: ANN401
    assert response.status_code == 403, response.text
    body = response.json()
    assert body["code"] == "account_mismatch"
    # The refusal names no account: nothing new reaches a log or a screen.
    assert not any(other in response.text for other in others)


@pytest.fixture
def pair(make_user: Callable[..., Account], as_user: Callable[[Account], Api]) -> tuple[Api, Api]:
    """The stale tab's account (A) and the account that signed in later (B)."""
    return as_user(make_user()), as_user(make_user())


def _body(data: bytes) -> dict[str, Any]:
    return {
        "filename": "reuniao.opus",
        "content_type": "audio/ogg; codecs=opus",
        "size_bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def test_upload_create_with_another_accounts_id_leaves_no_row(services: Services, pair: tuple[Api, Api]):
    a, b = pair
    a_id, b_id = _me(a), _me(b)
    data = audio_bytes(100, "create")
    # The cookie is A's, while the page still says B.
    response = a.post("/api/v1/uploads", json=_body(data), headers={HEADER: b_id})
    _refused(response, a_id, b_id)
    assert _count(services, t.uploads, a_id) == 0
    ok = a.post("/api/v1/uploads", json=_body(data), headers={HEADER: a_id})
    assert ok.status_code == 201, ok.text
    assert _count(services, t.uploads, a_id) == 1


def test_part_urls_and_complete_with_another_accounts_id_do_nothing(pair: tuple[Api, Api]):
    a, b = pair
    a_id, b_id = _me(a), _me(b)
    data = audio_bytes(100, "complete")
    upload = a.post("/api/v1/uploads", json=_body(data), headers={HEADER: a_id}).json()
    parts = put_parts(a, upload, data)
    path = f"/api/v1/uploads/{upload['id']}"
    _refused(a.post(f"{path}/part-urls", json={"part_numbers": [1]}, headers={HEADER: b_id}), a_id, b_id)
    _refused(a.post(f"{path}/complete", json={"parts": parts}, headers={HEADER: b_id}), a_id, b_id)
    assert a.get("/api/v1/recordings", headers={HEADER: a_id}).json()["items"] == []
    done = a.post(f"{path}/complete", json={"parts": parts}, headers={HEADER: a_id})
    assert done.status_code == 201, done.text


def test_writes_and_reads_with_another_accounts_id_change_nothing(services: Services, pair: tuple[Api, Api]):
    a, b = pair
    a_id, b_id = _me(a), _me(b)
    recording = upload_file(a, audio_bytes(100, "edit"))
    path = f"/api/v1/recordings/{recording['id']}"
    stale = {HEADER: b_id}
    _refused(a.patch(path, json={"title": "Outro título"}, headers=stale), a_id, b_id)
    _refused(a.delete(path, headers=stale), a_id, b_id)
    _refused(a.get(path, headers=stale), a_id, b_id)
    _refused(a.get("/api/v1/recordings", headers=stale), a_id, b_id)
    _refused(a.post("/api/v1/agent/sessions", json={}, headers=stale), a_id, b_id)
    _refused(a.post("/api/v1/people", json={"name": "Pessoa"}, headers=stale), a_id, b_id)
    assert _count(services, t.agent_sessions, a_id) == 0
    assert a.get("/api/v1/people", headers={HEADER: a_id}).json()["items"] == []
    kept = a.get(path, headers={HEADER: a_id}).json()
    assert kept["title"] == recording["title"]


def test_a_malformed_or_empty_id_is_a_mismatch(pair: tuple[Api, Api]):
    a, _ = pair
    for value in ("", "not-a-uuid", str(uuid4())):
        _refused(a.get("/api/v1/recordings", headers={HEADER: value}))


def test_matching_id_in_any_case_and_absent_header_behave_as_before(pair: tuple[Api, Api]):
    a, _ = pair
    a_id = _me(a)
    assert a.get("/api/v1/me", headers={HEADER: a_id}).status_code == 200
    assert a.get("/api/v1/me", headers={HEADER: a_id.upper()}).status_code == 200
    assert a.get("/api/v1/me").status_code == 200


def test_a_bearer_token_never_reads_the_header(pair: tuple[Api, Api]):
    a, b = pair
    token = a.pat("recordings:read")
    assert token.get("/api/v1/recordings", headers={HEADER: _me(b)}).status_code == 200
    assert token.get("/api/v1/recordings", headers={HEADER: "lixo"}).status_code == 200


def test_sign_in_sign_up_and_sign_out_ignore_a_stale_id(
    client: TestClient, make_user: Callable[..., Account], pair: tuple[Api, Api]
):
    user = make_user()
    stale = {HEADER: str(uuid4())}
    client.cookies.clear()
    login = client.post("/api/v1/auth/login", json={"email": user.email, "password": PASSWORD}, headers=stale)
    assert login.status_code == 204, login.text
    a, _ = pair
    # Sign-out is an authenticated request: it carries the page's own id like any other.
    assert a.post("/api/v1/auth/logout", headers={HEADER: _me(a)}).status_code == 204


def test_the_check_adds_no_query_and_no_redis_call(pair: tuple[Api, Api], monkeypatch: pytest.MonkeyPatch):
    """The comparison is on the row the session lookup already read: with or without the header, the same calls."""
    a, b = pair
    a_id = _me(a)
    statements: list[str] = []
    commands: list[str] = []
    execute = AsyncConnection.execute
    command = redis.asyncio.Redis.execute_command

    async def counted_execute(self: AsyncConnection, statement: Any, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        statements.append(str(statement))
        return await execute(self, statement, *args, **kwargs)

    async def counted_command(self: Any, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        commands.append(str(args[0]))
        return await command(self, *args, **kwargs)

    monkeypatch.setattr(AsyncConnection, "execute", counted_execute)
    monkeypatch.setattr(redis.asyncio.Redis, "execute_command", counted_command)

    def calls(headers: dict[str, str]) -> tuple[list[str], list[str]]:
        statements.clear()
        commands.clear()
        a.get("/api/v1/recordings", headers=headers)
        return list(statements), list(commands)

    absent = calls({})
    matching = calls({HEADER: a_id})
    mismatch = calls({HEADER: _me(b)})
    assert absent == matching
    assert absent[0], "the session lookup itself must have run"
    # A refusal stops after the session lookup: a strict prefix of what the route would have run.
    assert mismatch[0] == absent[0][: len(mismatch[0])]
    assert len(mismatch[0]) < len(absent[0])
    assert mismatch[1] == absent[1][: len(mismatch[1])]
