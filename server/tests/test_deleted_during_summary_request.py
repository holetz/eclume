"""A summary request whose recording or account is deleted while it runs answers as if the deletion came first.

The deletion runs on another connection, committed, after the request read the transcript and before its insert:
on the API, the adjustment chat, the MCP tool and the Agent's bulk regeneration.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from importlib import import_module
from typing import TYPE_CHECKING, Any
from uuid import UUID

import pytest
import redis
from sqlalchemy import delete, text

from eclume_server import agent_actions
from eclume_server.accounts import purge_user
from eclume_server.db import tables as t
from eclume_server.quotas import agent_key
from eclume_server_testing.fakes import FakeAgents, run_cpu, transcribed
from eclume_server_testing.harness import run

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi.testclient import TestClient

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services

CLAUDE = {"name": "Claude (servidor)", "kind": "claude-cli", "model": "sonnet"}
ALL = ("recordings:read", "transcripts:read", "summaries:read", "summaries:write")
WHAT = ("recording", "account")


@dataclass
class _Target:
    user_id: UUID
    api: Api
    recording_id: str
    transcript_id: str


@pytest.fixture
def target(
    admin: Api, as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
) -> _Target:
    assert admin.post("/api/v1/admin/agent-providers", json=CLAUDE).status_code == 201
    user = make_user()
    api = as_user(user)
    recording = transcribed(api, services.settings)

    async def transcript_of(conn: Any) -> str:  # noqa: ANN401
        query = text("SELECT id FROM transcripts WHERE recording_id = :r")
        return str((await conn.execute(query, {"r": recording["id"]})).scalar_one())

    return _Target(user.user_id, api, recording["id"], run(services.sql(transcript_of)))


def _delete_after_the_read(monkeypatch: pytest.MonkeyPatch, target: _Target, what: str, function: str) -> list[str]:
    """`function` of the save's transaction (it runs before the insert) deletes, on another connection, first.

    Returns a list that gets an entry when the deletion ran.
    """
    module, name = function.rsplit(".", 1)
    original = getattr(import_module(module), name)
    deleted: list[str] = []

    async def delete_then(conn: Any, *args: Any) -> Any:  # noqa: ANN401
        result = await original(conn, *args)
        async with conn.engine.begin() as other:  # the engine of the request or of the job's own loop
            if what == "account":
                assert await purge_user(other, target.user_id)
            else:
                await other.execute(delete(t.recordings).where(t.recordings.c.id == UUID(target.recording_id)))
        deleted.append(what)
        return result

    monkeypatch.setattr(function, delete_then)
    return deleted


def _charged(services: Services, user_id: UUID) -> int:
    client = redis.Redis.from_url(services.settings.redis_url)
    try:
        return int(client.zcard(agent_key(user_id)))
    finally:
        client.close()


def _saved(services: Services, target: _Target) -> int:
    async def count(conn: Any) -> int:  # noqa: ANN401
        query = text(
            "SELECT (SELECT count(*) FROM summaries WHERE owner_id = :o AND trigger = 'manual')"
            " + (SELECT count(*) FROM summary_chat_messages WHERE owner_id = :o)"
        )
        return int((await conn.execute(query, {"o": target.user_id})).scalar_one())

    return int(run(services.sql(count)))


NEXT_VERSION = "eclume_server.summaries.next_version"  # after the version lock, right before the insert
CURRENT_VERSION = "eclume_server.summary_chat.current_version"  # before the chat's two inserts


@pytest.mark.parametrize("what", WHAT)
@pytest.mark.parametrize("path", ["summary", "chat"])
def test_the_api_answers_as_if_the_deletion_came_first(
    target: _Target,
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    what: str,
):
    url, body, seam = {
        "summary": (f"/api/v1/transcripts/{target.transcript_id}/summaries", {}, NEXT_VERSION),
        "chat": (
            f"/api/v1/recordings/{target.recording_id}/summary/chat",
            {"message": "Mais curto."},
            CURRENT_VERSION,
        ),
    }[path]
    deleted = _delete_after_the_read(monkeypatch, target, what, seam)
    answer = target.api.post(url, json=body)
    assert deleted == [what]
    monkeypatch.undo()
    later = target.api.post(url, json=body)  # the deletion really came first
    expected = {"recording": (404, "not_found"), "account": (401, "unauthorized")}[what]
    assert (later.status_code, later.json()["code"]) == expected
    assert (answer.status_code, answer.json()) == (later.status_code, later.json())
    assert _saved(services, target) == 0
    assert _charged(services, target.user_id) == 0


@pytest.mark.parametrize("case", [(i, w) for i in ("", "Mais curto.") for w in WHAT], ids="-".join)
def test_the_mcp_tool_answers_as_if_the_deletion_came_first(
    client: TestClient,
    target: _Target,
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    case: tuple[str, str],
):
    instruction, what = case
    token = target.api.pat(*ALL).token
    arguments = {"recording_id": target.recording_id, "instruction": instruction}
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "request_summary", "arguments": arguments},
    }
    headers = {"Accept": "application/json, text/event-stream", "Authorization": f"Bearer {token}"}
    seam = CURRENT_VERSION if instruction else NEXT_VERSION
    deleted = _delete_after_the_read(monkeypatch, target, what, seam)
    client.cookies.clear()
    answer = client.post("/mcp", json=body, headers=headers).json()["result"]
    assert deleted == [what]
    monkeypatch.undo()
    later = client.post("/mcp", json=body, headers=headers)
    assert answer["isError"] is True
    if what == "recording":
        assert answer == later.json()["result"]
    else:
        # A tool call already under way has no HTTP status left to give: the text is authentication's.
        assert later.status_code == 401
        assert later.json()["detail"] in answer["content"][0]["text"]
    assert _saved(services, target) == 0
    assert _charged(services, target.user_id) == 0


@pytest.mark.parametrize("what", WHAT)
def test_the_agents_regeneration_ends_as_if_the_deletion_came_first(
    target: _Target, services: Services, monkeypatch: pytest.MonkeyPatch, what: str
):
    api = target.api
    chat = api.post("/api/v1/agent/sessions", json={}).json()
    created = api.post(f"/api/v1/agent/sessions/{chat['id']}/messages", json={"message": "Refaça o resumo"})
    assert created.status_code == 202, created.text
    proposal = {"action": "regenerate_summaries", "targets": {"recording_ids": [target.recording_id]}}
    replies = [json.dumps(proposal), json.dumps({"action": "reply", "message": "Confirme no cartão."})]
    run_cpu(services.settings, FakeAgents(replies={"agent": replies}))
    answer = api.get(f"/api/v1/agent/sessions/{chat['id']}/messages/{created.json()['answer']['id']}").json()
    [action] = answer["actions"]
    assert api.post(f"/api/v1/agent/actions/{action['id']}/confirm").status_code == 202
    used = _charged(services, target.user_id)  # the turn that proposed the action was charged

    deleted = _delete_after_the_read(monkeypatch, target, what, NEXT_VERSION)
    broken: list[str] = []  # the worker's loggers do not reach `caplog`
    monkeypatch.setattr(agent_actions.log, "exception", lambda message, *_: broken.append(message))
    run_cpu(services.settings, FakeAgents())
    assert deleted == [what]
    assert _saved(services, target) == 0
    assert _charged(services, target.user_id) == used
    assert broken == []  # nor did the job break on the action that went away with its account

    if what == "recording":
        done = api.get(f"/api/v1/agent/actions/{action['id']}").json()
        assert done["status"] == "done"
        assert done["counts"] == {"done": 0, "skipped": 1, "failed": 0, "pending": 0}
