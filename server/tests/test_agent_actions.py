"""Skills in the chat and the Agent's actions: proposal, confirmation, execution and audit."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any, Self
from uuid import UUID

import pytest
import redis
import redis.asyncio as aioredis
from arq import create_pool
from arq.connections import RedisSettings
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from eclume_server import agent_actions, operations, quotas, worker
from eclume_server.agents.agent import AGENT_SYSTEM_PREFIX
from eclume_server.db import session
from eclume_server_testing.fakes import FakeAgents, run_cpu, transcribed
from eclume_server_testing.harness import run

if TYPE_CHECKING:
    from collections.abc import Callable

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services

CLAUDE = {"name": "Claude (servidor)", "kind": "claude-cli", "model": "sonnet"}
SESSIONS = "/api/v1/agent/sessions"
ACTIONS = "/api/v1/agent/actions"


def _json(**action: Any) -> str:  # noqa: ANN401
    return json.dumps(action, ensure_ascii=False)


def _sql(services: Services, statement: str, **params: Any) -> Any:  # noqa: ANN401
    async def go(conn: Any) -> Any:  # noqa: ANN401
        result = await conn.execute(text(statement), params)
        return result.all() if result.returns_rows else None

    return run(services.sql(go))


@pytest.fixture
def user(admin: Api, as_user: Callable[[Account], Api], make_user: Callable[..., Account]) -> Api:
    assert admin.post("/api/v1/admin/agent-providers", json=CLAUDE).status_code == 201
    return as_user(make_user())


def _turn(
    api: Api,
    services: Services,
    replies: list[str],
    message: str = "Faça isso",
    **body: Any,  # noqa: ANN401
) -> dict[str, Any]:
    session = api.post(SESSIONS, json={}).json()
    created = api.post(f"{SESSIONS}/{session['id']}/messages", json={"message": message, **body})
    assert created.status_code == 202, created.text
    run_cpu(services.settings, FakeAgents(replies={"agent": replies}))
    answer = created.json()["answer"]
    done = api.get(f"{SESSIONS}/{session['id']}/messages/{answer['id']}").json()
    assert done["status"] == "done", done
    return {"session": session, "question": created.json()["question"], "answer": done}


def _propose_tags(api: Api, services: Services) -> dict[str, Any]:
    turn = _turn(
        api,
        services,
        [
            _json(action="tag_recordings", targets={"tag": "cliente-aurora"}, add=["auditoria"]),
            _json(action="reply", message="Proponho aplicar a tag auditoria; confirme no cartão."),
        ],
        "Ponha a tag auditoria nas gravações da Aurora",
    )
    [action] = turn["answer"]["actions"]
    return turn | {"action": action}


def test_confirmed_proposal_runs_once_and_stays_in_the_audit(user: Api, services: Services):
    first = transcribed(user, services.settings, tags=["cliente-aurora"])
    second = transcribed(user, services.settings, tags=["cliente-aurora"])
    transcribed(user, services.settings, tags=["outro"])
    turn = _propose_tags(user, services)
    action = turn["action"]
    assert (action["tool"], action["status"]) == ("tag_recordings", "proposed")
    assert action["summary"] == 'Nas tags de 2 gravações: aplicar "auditoria".'
    assert {item["recording_id"] for item in action["targets"]} == {first["id"], second["id"]}
    # Nothing changed before the confirmation.
    assert "auditoria" not in user.get(f"/api/v1/recordings/{first['id']}").json()["tags"]

    confirmed = user.post(f"{ACTIONS}/{action['id']}/confirm")
    assert confirmed.status_code == 202, confirmed.text
    assert confirmed.json()["status"] == "queued"
    again = user.post(f"{ACTIONS}/{action['id']}/confirm")
    assert (again.status_code, again.json()["status"]) == (202, "queued")
    run_cpu(services.settings, FakeAgents())

    done = user.get(f"{ACTIONS}/{action['id']}").json()
    assert done["status"] == "done"
    assert done["counts"] == {"done": 2, "skipped": 0, "failed": 0, "pending": 0}
    assert done["confirmed_via"] == "session"
    for recording in (first, second):
        assert user.get(f"/api/v1/recordings/{recording['id']}").json()["tags"] == ["cliente-aurora", "auditoria"]
    assert user.post(f"{ACTIONS}/{action['id']}/confirm").json()["status"] == "done"
    assert user.post(f"{ACTIONS}/{action['id']}/cancel").status_code == 409

    # The audit outlives the chat.
    assert user.delete(f"{SESSIONS}/{turn['session']['id']}").status_code == 204
    [audited] = user.get(ACTIONS).json()["items"]
    assert (audited["id"], audited["session_id"], audited["status"]) == (action["id"], None, "done")


def test_resumed_execution_skips_the_targets_already_done(user: Api, services: Services):
    first = transcribed(user, services.settings, tags=["cliente-aurora"])
    second = transcribed(user, services.settings, tags=["cliente-aurora"])
    action = _propose_tags(user, services)["action"]
    assert user.post(f"{ACTIONS}/{action['id']}/confirm").status_code == 202
    # As if an earlier execution had done the first target and crashed.
    _sql(
        services,
        'UPDATE agent_actions SET results = jsonb_build_object(CAST(:rid AS text), \'{"status": "done"}\'::jsonb)'
        " WHERE id = :id",
        rid=first["id"],
        id=action["id"],
    )
    run_cpu(services.settings, FakeAgents())
    done = user.get(f"{ACTIONS}/{action['id']}").json()
    assert done["status"] == "done"
    assert "auditoria" not in user.get(f"/api/v1/recordings/{first['id']}").json()["tags"]
    assert "auditoria" in user.get(f"/api/v1/recordings/{second['id']}").json()["tags"]


def test_regenerate_summaries_opens_one_summary_per_target(user: Api, services: Services):
    recording = transcribed(user, services.settings)
    count = "SELECT count(*) FROM summaries s JOIN transcripts t ON t.id = s.transcript_id WHERE t.recording_id = :id"
    before = _sql(services, count, id=recording["id"])[0][0]
    turn = _turn(
        user,
        services,
        [
            _json(action="regenerate_summaries", targets={"recording_ids": [recording["id"]]}),
            _json(action="reply", message="Proponho regenerar 1 resumo."),
        ],
    )
    [action] = turn["answer"]["actions"]
    assert action["summary"].startswith("Gerar de novo o resumo de 1 gravação")
    assert user.post(f"{ACTIONS}/{action['id']}/confirm").status_code == 202
    run_cpu(services.settings, FakeAgents())
    done = user.get(f"{ACTIONS}/{action['id']}").json()
    assert done["status"] == "done"
    [target] = done["targets"]
    assert target["result"]["status"] == "done"
    assert target["result"]["summary_id"]
    after = _sql(services, count, id=recording["id"])[0][0]
    assert after == before + 1


def _confirmed_regeneration(user: Api, services: Services, recording_id: str) -> str:
    """A confirmed action that regenerates one summary, with its job taken off the queue (the test runs it)."""
    replies = [
        _json(action="regenerate_summaries", targets={"recording_ids": [recording_id]}),
        _json(action="reply", message="Proponho regenerar 1 resumo."),
    ]
    [action] = _turn(user, services, replies)["answer"]["actions"]
    assert user.post(f"{ACTIONS}/{action['id']}/confirm").status_code == 202
    _drop_job(services, action["id"])
    return str(action["id"])


def test_a_regeneration_waits_for_a_hung_redis_with_no_transaction_open(user: Api, services: Services):
    recording = transcribed(user, services.settings)
    action_id = _confirmed_regeneration(user, services, recording["id"])
    summaries = "SELECT count(*) FROM summaries s JOIN transcripts t ON t.id = s.transcript_id WHERE recording_id = :id"
    before = _sql(services, summaries, id=recording["id"])[0][0]

    async def go() -> tuple[int, str]:
        async def silent(_reader: asyncio.StreamReader, _writer: asyncio.StreamWriter) -> None:
            await asyncio.sleep(60)  # accepts, never answers

        server = await asyncio.start_server(silent, "127.0.0.1", 0)
        client = aioredis.Redis(host="127.0.0.1", port=server.sockets[0].getsockname()[1])
        engine = session.make_runtime_engine(services.settings, worker=True)
        try:
            job = asyncio.ensure_future(
                agent_actions.run_agent_action_job({"engine": engine, "redis": client}, action_id)
            )
            await asyncio.sleep(1)  # the job is waiting for the quota counter
            assert not job.done()
            held = engine.pool.checkedout()  # type: ignore[attr-defined]
            return held, await asyncio.wait_for(job, timeout=15)
        finally:
            await client.aclose()
            server.close()
            await engine.dispose()

    held, outcome = run(go())
    assert held == 0, "the worker awaits Redis with a transaction open"
    assert outcome == "done"
    [target] = user.get(f"{ACTIONS}/{action_id}").json()["targets"]
    assert (target["result"]["status"], target["result"]["code"]) == ("failed", "internal_error")
    assert _sql(services, summaries, id=recording["id"])[0][0] == before


def test_concurrent_regenerations_never_pass_the_open_limit(
    user: Api, services: Services, monkeypatch: pytest.MonkeyPatch
):
    recordings = [transcribed(user, services.settings) for _ in range(2)]
    actions = [_confirmed_regeneration(user, services, recording["id"]) for recording in recordings]
    for _ in range(quotas.MAX_OPEN_SUMMARIES - 1):  # one place left for the two actions
        transcript_id = user.get(f"/api/v1/recordings/{recordings[0]['id']}").json()["transcript_id"]
        assert user.post(f"/api/v1/transcripts/{transcript_id}/summaries", json={}).status_code == 202
    charged = user.get("/api/v1/me/usage").json()["usage"]["agent_requests_24h"]
    create = operations.create_summary

    async def slow(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        await asyncio.sleep(0.3)  # both actions count before either inserts
        return await create(*args, **kwargs)

    monkeypatch.setattr(operations, "create_summary", slow)

    async def go() -> list[str]:
        engine = session.make_runtime_engine(services.settings, worker=True)
        pool = await create_pool(RedisSettings.from_dsn(services.settings.redis_url))
        ctx = {"engine": engine, "redis": pool}
        try:
            outcomes = await asyncio.gather(*(agent_actions.run_agent_action_job(ctx, a) for a in actions))
            for action_id in actions:  # the rescheduled one must not reach another test
                await pool.zrem(agent_actions.AGENT_QUEUE, f"agent_action:{action_id}:1")
                await pool.delete(f"{_job_key(action_id)}:1")
            return outcomes
        finally:
            await pool.aclose()
            await engine.dispose()

    assert sorted(run(go())) == ["done", "reagendada: resumos em aberto no teto"]
    owner = user.get("/api/v1/me").json()["user"]["id"]
    still_open = "SELECT count(*) FROM summaries WHERE owner_id = :o AND status IN ('queued', 'running')"
    assert _sql(services, still_open, o=owner)[0][0] == quotas.MAX_OPEN_SUMMARIES
    assert user.get("/api/v1/me/usage").json()["usage"]["agent_requests_24h"] == charged + 1


def test_a_recording_deleted_after_the_charge_is_skipped_and_refunded(
    user: Api, services: Services, monkeypatch: pytest.MonkeyPatch
):
    recording = transcribed(user, services.settings)
    action_id = _confirmed_regeneration(user, services, recording["id"])
    charged = user.get("/api/v1/me/usage").json()["usage"]["agent_requests_24h"]
    take = agent_actions.take_agent_request

    async def take_then_delete(*args: Any) -> str:  # noqa: ANN401
        token = await take(*args)

        async def delete(conn: Any) -> None:  # noqa: ANN401
            await conn.execute(text("DELETE FROM recordings WHERE id = :id"), {"id": recording["id"]})

        await services.sql(delete)
        return token

    monkeypatch.setattr(agent_actions, "take_agent_request", take_then_delete)

    async def go() -> str:
        engine = session.make_runtime_engine(services.settings, worker=True)
        client = aioredis.Redis.from_url(services.settings.redis_url)
        try:
            return await agent_actions.run_agent_action_job({"engine": engine, "redis": client}, action_id)
        finally:
            await client.aclose()
            await engine.dispose()

    assert run(go()) == "done"
    [target] = user.get(f"{ACTIONS}/{action_id}").json()["targets"]
    assert target["result"]["status"] == "skipped"
    assert user.get("/api/v1/me/usage").json()["usage"]["agent_requests_24h"] == charged


def test_unknown_agenda_type_does_not_become_a_proposal(user: Api, services: Services):
    transcribed(user, services.settings, tags=["cliente-aurora"])
    turn = _turn(
        user,
        services,
        [
            _json(action="set_agenda_type", targets={"tag": "cliente-aurora"}, agenda_type="Tipo que não existe"),
            _json(action="reply", message="Esse tipo não existe."),
        ],
    )
    assert turn["answer"]["actions"] == []


def test_discard_expiry_and_pat_scope(user: Api, services: Services):
    transcribed(user, services.settings, tags=["cliente-aurora"])
    discarded = _propose_tags(user, services)["action"]
    cancelled = user.post(f"{ACTIONS}/{discarded['id']}/cancel")
    assert (cancelled.status_code, cancelled.json()["status"]) == (200, "cancelled")
    refused = user.post(f"{ACTIONS}/{discarded['id']}/confirm")
    assert (refused.status_code, refused.json()["code"]) == (409, "action_cancelled")

    old = _propose_tags(user, services)["action"]
    _sql(services, "UPDATE agent_actions SET created_at = now() - interval '25 hours' WHERE id = :id", id=old["id"])
    assert user.get(f"{ACTIONS}/{old['id']}").json()["status"] == "expired"
    expired = user.post(f"{ACTIONS}/{old['id']}/confirm")
    assert (expired.status_code, expired.json()["code"]) == (409, "action_expired")

    fresh = _propose_tags(user, services)["action"]
    reader = user.pat("summaries:read")
    assert reader.post(f"{ACTIONS}/{fresh['id']}/confirm").status_code == 403
    writer = user.pat("summaries:read", "recordings:write", name="escrita")
    confirmed = writer.post(f"{ACTIONS}/{fresh['id']}/confirm")
    assert (confirmed.status_code, confirmed.json()["confirmed_via"]) == (202, "pat")


def test_another_account_neither_sees_nor_confirms(
    user: Api, services: Services, as_user: Callable[[Account], Api], make_user: Callable[..., Account]
):
    transcribed(user, services.settings, tags=["cliente-aurora"])
    action = _propose_tags(user, services)["action"]
    stranger = as_user(make_user())
    assert stranger.get(f"{ACTIONS}/{action['id']}").status_code == 404
    assert stranger.post(f"{ACTIONS}/{action['id']}/confirm").status_code == 404
    assert stranger.get(ACTIONS).json()["items"] == []


def test_skill_by_slash_or_by_body(user: Api, services: Services):
    skill = {
        "name": "ata",
        "description": "Escreve a ata de uma reunião.",
        "instructions": "Liste decisões, prazos e responsáveis.",
        "allowed_tools": ["search_summaries", "read_summary"],
    }
    assert user.post("/api/v1/agent/skills", json=skill).status_code == 201
    agents = FakeAgents(replies={"agent": [_json(action="reply", message="A ata.")]})
    session = user.post(SESSIONS, json={}).json()
    created = user.post(f"{SESSIONS}/{session['id']}/messages", json={"message": "/ata da reunião de ontem"})
    assert created.status_code == 202, created.text
    assert (created.json()["question"]["content"], created.json()["question"]["skill"]) == (
        "da reunião de ontem",
        "ata",
    )
    run_cpu(services.settings, agents)
    [call] = agents.of("agent")
    system = call[1]
    assert system.startswith(AGENT_SYSTEM_PREFIX)
    assert "### Habilidade /ata" in system
    assert "Liste decisões, prazos e responsáveis." in system
    assert "search_transcripts" not in system

    by_body = user.post(f"{SESSIONS}/{session['id']}/messages", json={"message": "Faça a ata", "skill": "ata"})
    assert by_body.json()["question"]["skill"] == "ata"
    run_cpu(services.settings, FakeAgents(replies={"agent": [_json(action="reply", message="Ok.")]}))

    unknown = user.post(f"{SESSIONS}/{session['id']}/messages", json={"message": "/nada faça"})
    assert unknown.status_code == 422
    only_prefix = user.post(f"{SESSIONS}/{session['id']}/messages", json={"message": "/ata"})
    assert only_prefix.status_code == 422


def test_enabled_skills_listed_to_the_agent(user: Api, services: Services):
    for name, enabled in (("ata", True), ("rascunho", False)):
        body = {"name": name, "description": f"Habilidade {name}.", "instructions": "Faça.", "enabled": enabled}
        assert user.post("/api/v1/agent/skills", json=body).status_code == 201
    agents = FakeAgents(replies={"agent": [_json(action="reply", message="Ok.")]})
    session = user.post(SESSIONS, json={}).json()
    assert user.post(f"{SESSIONS}/{session['id']}/messages", json={"message": "Oi"}).status_code == 202
    run_cpu(services.settings, agents)
    system = agents.of("agent")[0][1]
    assert "- ata: Habilidade ata." in system
    assert "rascunho" not in system
    assert "regenerate_summaries" in system


def _age(services: Services, action_id: str, *, status: str, seconds: float) -> None:
    """As if the action had been confirmed `seconds` ago and its job were in `status`."""
    _sql(
        services,
        "UPDATE agent_actions SET status = :status, decided_at = now() - make_interval(secs => :seconds)"
        " WHERE id = :id",
        status=status,
        seconds=seconds,
        id=action_id,
    )


def _job_key(action_id: str) -> str:
    return f"arq:job:agent_action:{action_id}"


def _redis(services: Services) -> redis.Redis:
    return redis.Redis.from_url(services.settings.redis_url)


def _drop_job(services: Services, action_id: str) -> None:
    """As if the job were gone from arq (expired, flushed, never enqueued)."""
    client = _redis(services)
    client.delete(_job_key(action_id), f"arq:in-progress:agent_action:{action_id}")
    client.zrem(agent_actions.AGENT_QUEUE, f"agent_action:{action_id}")


def _confirmed(user: Api, services: Services) -> tuple[dict[str, Any], dict[str, Any]]:
    recording = transcribed(user, services.settings, tags=["cliente-aurora"])
    action = _propose_tags(user, services)["action"]
    assert user.post(f"{ACTIONS}/{action['id']}/confirm").status_code == 202
    assert _redis(services).exists(_job_key(action["id"])) == 1  # the real job is waiting in the queue
    return recording, action


def _tags(user: Api, recording: dict[str, Any]) -> list[str]:
    return user.get(f"/api/v1/recordings/{recording['id']}").json()["tags"]


def test_action_whose_job_is_gone_fails_with_the_reason_and_a_late_job_changes_nothing(user: Api, services: Services):
    recording, action = _confirmed(user, services)
    _age(services, action["id"], status="running", seconds=3 * 3600)
    _drop_job(services, action["id"])

    failed = user.get(f"{ACTIONS}/{action['id']}").json()
    assert failed["status"] == "failed"
    assert failed["error"]["code"] == "action_stale"
    assert "aplicad" in failed["error"]["message"]  # it started: part of the change may have been applied
    assert failed["finished_at"] is not None
    [listed] = user.get(ACTIONS).json()["items"]
    assert (listed["id"], listed["status"]) == (action["id"], "failed")

    # A job that shows up late does not apply the change afterwards.
    async def late() -> None:
        pool = await create_pool(RedisSettings.from_dsn(services.settings.redis_url))
        try:
            await agent_actions.enqueue_action(pool, UUID(action["id"]))
        finally:
            await pool.aclose()

    run(late())
    run_cpu(services.settings, FakeAgents())
    assert user.get(f"{ACTIONS}/{action['id']}").json()["status"] == "failed"
    assert "auditoria" not in _tags(user, recording)


def test_queued_action_whose_job_is_gone_says_it_never_started(user: Api, services: Services):
    _, action = _confirmed(user, services)
    _age(services, action["id"], status="queued", seconds=3 * 3600)
    _drop_job(services, action["id"])

    failed = user.get(f"{ACTIONS}/{action['id']}").json()
    assert (failed["status"], failed["error"]["code"]) == ("failed", "action_not_started")
    assert "aplicad" not in failed["error"]["message"]  # nothing ran: it does not claim part was applied
    assert "não começou" in failed["error"]["message"]


def test_action_whose_job_is_still_queued_is_never_failed_and_is_applied_when_its_turn_comes(
    user: Api, services: Services
):
    recording, action = _confirmed(user, services)
    # Behind a long queue (or a worker outage) for far longer than the limit.
    _age(services, action["id"], status="queued", seconds=5 * 3600)

    waiting = user.get(f"{ACTIONS}/{action['id']}").json()
    assert (waiting["status"], waiting["error"]) == ("queued", None)
    assert user.get(ACTIONS).json()["items"][0]["status"] == "queued"
    assert "auditoria" not in _tags(user, recording)

    run_cpu(services.settings, FakeAgents())
    done = user.get(f"{ACTIONS}/{action['id']}").json()
    assert (done["status"], done["counts"]["done"]) == ("done", 1)
    assert "auditoria" in _tags(user, recording)


def test_action_whose_job_is_in_progress_is_never_failed(user: Api, services: Services):
    _, action = _confirmed(user, services)
    _age(services, action["id"], status="running", seconds=5 * 3600)
    _redis(services).set(f"arq:in-progress:agent_action:{action['id']}", b"1")  # a worker holds the job

    running = user.get(f"{ACTIONS}/{action['id']}").json()
    assert (running["status"], running["error"]) == ("running", None)


def test_in_progress_job_whose_key_expired_keeps_the_action_open(user: Api, services: Services):
    # arq sets `arq:job:<id>` with a 24 h TTL at enqueue and never renews it; the in-progress key is what a
    # running job keeps.
    _, action = _confirmed(user, services)
    _age(services, action["id"], status="running", seconds=5 * 3600)
    _drop_job(services, action["id"])
    _redis(services).set(f"arq:in-progress:agent_action:{action['id']}", b"1")

    running = user.get(f"{ACTIONS}/{action['id']}").json()
    assert (running["status"], running["error"]) == ("running", None)


def test_a_hung_redis_fails_nothing_and_releases_the_connection(user: Api, services: Services):
    _, action = _confirmed(user, services)
    _age(services, action["id"], status="running", seconds=5 * 3600)
    _drop_job(services, action["id"])

    async def hung() -> float:
        async def silent(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            await asyncio.sleep(60)  # accepts, never answers
            writer.close()

        server = await asyncio.start_server(silent, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        client = aioredis.Redis(host="127.0.0.1", port=port)
        started = asyncio.get_running_loop().time()

        async def expire(conn: Any) -> None:  # noqa: ANN401
            await agent_actions.expire_stale_actions(conn, client)  # type: ignore[arg-type]

        try:
            # The outer limit only turns a hang into a failure; the check must return well inside it.
            await asyncio.wait_for(services.sql(expire), timeout=10)
        finally:
            await client.aclose()
            server.close()
        return asyncio.get_running_loop().time() - started

    assert run(hung()) < 6
    # Read from the table: a normal read with a healthy Redis would (rightly) fail this job-less action.
    assert _sql(services, "SELECT status FROM agent_actions WHERE id = :id", id=action["id"])[0][0] == "running"


def test_concurrent_reads_against_a_hung_redis_return_together_and_free_the_pool(user: Api, services: Services):
    _, action = _confirmed(user, services)
    _age(services, action["id"], status="running", seconds=5 * 3600)
    _drop_job(services, action["id"])
    reads = session.API_POOL[0] + session.API_POOL[1] + 4  # more than the API pool holds

    async def hung() -> dict[str, Any]:
        async def silent(_reader: asyncio.StreamReader, _writer: asyncio.StreamWriter) -> None:
            await asyncio.sleep(120)  # accepts, never answers

        server = await asyncio.start_server(silent, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        client = aioredis.Redis(host="127.0.0.1", port=port)
        engine = session.make_runtime_engine(services.settings)
        clock = asyncio.get_running_loop().time
        started = clock()

        async def read() -> float:
            async with session.system_tx(engine) as conn:
                await agent_actions.expire_stale_actions(conn, client)  # type: ignore[arg-type]
            return clock() - started

        try:
            tasks = [asyncio.ensure_future(read()) for _ in range(reads)]
            done, pending = await asyncio.wait(tasks, timeout=15)
            for task in pending:
                task.cancel()
            took = sorted(task.result() for task in done)
            checked_out = engine.pool.checkedout()  # type: ignore[attr-defined]
            async with session.system_tx(engine) as conn:
                probe_started = clock()
                await asyncio.wait_for(conn.execute(text("SELECT 1")), timeout=1)
                probe = clock() - probe_started
            return {"reads": reads, "took": took, "pending": len(pending), "checked_out": checked_out, "probe": probe}
        finally:
            await client.aclose()
            server.close()
            await engine.dispose()

    result = run(hung())
    assert result["pending"] == 0, "reads still hung after 15 s"
    assert max(result["took"]) < 3.5  # one wait of the limit, not one per read queued for the pool
    assert result["checked_out"] == 0
    assert result["probe"] < 0.5
    assert _sql(services, "SELECT status FROM agent_actions WHERE id = :id", id=action["id"])[0][0] == "running"


def test_a_rescheduled_job_keeps_the_action_alive(user: Api, services: Services):
    _, action = _confirmed(user, services)
    _age(services, action["id"], status="running", seconds=5 * 3600)
    _drop_job(services, action["id"])
    _redis(services).set(_job_key(f"{action['id']}:7"), b"1")  # the 7th reschedule is waiting

    assert user.get(f"{ACTIONS}/{action['id']}").json()["status"] == "running"


def test_nothing_is_failed_when_redis_cannot_be_read(user: Api, services: Services):
    _, action = _confirmed(user, services)
    _age(services, action["id"], status="running", seconds=5 * 3600)

    class Broken:
        async def exists(self, *_keys: str) -> int:
            raise redis.exceptions.ConnectionError

    async def expire(conn: Any) -> None:  # noqa: ANN401
        await agent_actions.expire_stale_actions(conn, Broken())  # type: ignore[arg-type]

    run(services.sql(expire))
    assert user.get(f"{ACTIONS}/{action['id']}").json()["status"] == "running"


def test_a_job_that_starts_between_the_check_and_the_update_is_not_failed(user: Api, services: Services):
    _, action = _confirmed(user, services)
    _age(services, action["id"], status="queued", seconds=5 * 3600)

    class Racing:
        async def exists(self, *_keys: str) -> int:
            # The worker picks the job up after the status was read and before the update.
            await services.sql(
                lambda conn: conn.execute(
                    text("UPDATE agent_actions SET status = 'running' WHERE id = :id"), {"id": action["id"]}
                )
            )
            return 0

    async def expire(conn: Any) -> None:  # noqa: ANN401
        await agent_actions.expire_stale_actions(conn, Racing())  # type: ignore[arg-type]

    run(services.sql(expire))
    now = user.get(f"{ACTIONS}/{action['id']}").json()
    assert (now["status"], now["error"]) == ("running", None)


def test_action_still_inside_the_limit_is_never_failed(user: Api, services: Services):
    _, action = _confirmed(user, services)
    _drop_job(services, action["id"])  # even with no job: inside the limit nothing is decided
    _age(services, action["id"], status="running", seconds=85 * 60)
    still = user.get(f"{ACTIONS}/{action['id']}").json()
    assert (still["status"], still["error"]) == ("running", None)
    assert user.get(ACTIONS).json()["items"][0]["status"] == "running"


def test_the_limit_outlasts_the_longest_life_of_a_live_job():
    # The reschedule chain plus every arq try at the job timeout; a shorter limit would fail a live action.
    longest = agent_actions.MAX_RETRIES * agent_actions.RETRY_DEFER_S + worker.AGENT_ACTION_TIMEOUT_S * 3
    assert agent_actions.STALE_AFTER.total_seconds() > longest


def test_a_job_in_flight_cannot_overwrite_a_failed_action(user: Api, services: Services):
    recording = transcribed(user, services.settings, tags=["cliente-aurora"])
    action = _propose_tags(user, services)["action"]
    assert user.post(f"{ACTIONS}/{action['id']}/confirm").status_code == 202
    owner = _sql(services, "SELECT owner_id FROM agent_actions WHERE id = :id", id=action["id"])[0][0]
    _age(services, action["id"], status="running", seconds=3 * 3600)
    _drop_job(services, action["id"])
    assert user.get(f"{ACTIONS}/{action['id']}").json()["status"] == "failed"

    async def late(conn: Any) -> None:  # noqa: ANN401
        await agent_actions._record(conn, UUID(action["id"]), recording["id"], {"status": "done"})  # noqa: SLF001

    with pytest.raises(agent_actions._Abandoned):  # noqa: SLF001
        run(services.sql(late))

    async def finish() -> None:
        engine = create_async_engine(services.settings.database_url)
        try:
            await agent_actions._finish(engine, owner, UUID(action["id"]), status="done")  # noqa: SLF001
        finally:
            await engine.dispose()

    run(finish())
    assert user.get(f"{ACTIONS}/{action['id']}").json()["status"] == "failed"


class _SlowRedis:
    """A RESP server that answers `EXISTS` after `delay` s with `alive` (1 or 0), or never when `hung`."""

    def __init__(self) -> None:
        self.delay = 0.0
        self.alive = 1
        self.hung = False
        self.asked = 0
        self.port = 0
        self._server: asyncio.Server | None = None

    async def __aenter__(self) -> Self:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_exc: object) -> None:
        assert self._server is not None
        self._server.close()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while header := await reader.readline():
                words = []
                for _ in range(int(header[1:])):
                    length = int((await reader.readline())[1:])
                    words.append((await reader.readexactly(length + 2))[:-2])
                if words[0].upper() == b"EXISTS":
                    self.asked += 1
                    await asyncio.sleep(3600 if self.hung else self.delay)
                    writer.write(b":%d\r\n" % self.alive)
                else:
                    writer.write(b"+OK\r\n")
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, asyncio.CancelledError):
            pass
        finally:
            writer.close()


def _stale(user: Api, services: Services, extra: int) -> list[str]:
    """One confirmed action aged past the limit with its job gone, plus `extra` copies of its row."""
    _, action = _confirmed(user, services)
    _age(services, action["id"], status="running", seconds=5 * 3600)
    _drop_job(services, action["id"])
    columns = [
        name
        for (name,) in _sql(
            services,
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'agent_actions'"
            " AND column_name <> 'id' AND is_generated = 'NEVER'",
        )
    ]
    listed = ", ".join(columns)
    ids = [str(action["id"])]
    for _ in range(extra):
        copy = _sql(
            services,
            f"INSERT INTO agent_actions (id, {listed}) SELECT gen_random_uuid(), {listed} FROM agent_actions"  # noqa: S608
            " WHERE id = :id RETURNING id",
            id=action["id"],
        )
        ids.append(str(copy[0][0]))
    return ids


def _statuses(services: Services, ids: list[str]) -> set[str]:
    rows = _sql(services, "SELECT status FROM agent_actions WHERE id = ANY(CAST(:ids AS uuid[]))", ids=ids)
    return {row[0] for row in rows}


def test_one_limit_covers_the_whole_check_however_many_actions_are_stale(user: Api, services: Services):
    ids = _stale(user, services, extra=4)
    assert len(ids) >= 5

    async def check() -> float:
        async with _SlowRedis() as slow:
            slow.delay = 1.5  # each reply is inside the 2 s limit; together they are not
            client = aioredis.Redis(host="127.0.0.1", port=slow.port)
            clock = asyncio.get_running_loop().time
            started = clock()

            async def expire(conn: Any) -> None:  # noqa: ANN401
                await agent_actions.expire_stale_actions(conn, client)  # type: ignore[arg-type]

            try:
                await asyncio.wait_for(services.sql(expire), timeout=15)
            finally:
                await client.aclose()
            return clock() - started

    took = run(check())
    assert took < 3.5, f"the check took {took:.1f} s: the limit is per action, not per read"
    assert _statuses(services, ids) == {"running"}


def test_the_check_runs_again_after_the_pause(user: Api, services: Services, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(agent_actions, "REDIS_COOLDOWN_S", 0.5)
    [action_id] = _stale(user, services, extra=0)

    async def check() -> tuple[int, int, int]:
        async with _SlowRedis() as slow:
            client = aioredis.Redis(host="127.0.0.1", port=slow.port)

            async def expire(conn: Any) -> None:  # noqa: ANN401
                await agent_actions.expire_stale_actions(conn, client)  # type: ignore[arg-type]

            try:
                slow.hung, slow.alive = True, 0
                await services.sql(expire)  # times out: nothing failed, the pause starts
                asked_first = slow.asked
                slow.hung = False
                await services.sql(expire)  # inside the pause: Redis is not asked
                asked_paused = slow.asked
                await asyncio.sleep(0.6)
                await services.sql(expire)  # after the pause: asked again, the job is gone
                return asked_first, asked_paused, slow.asked
            finally:
                await client.aclose()

    first, paused, after = run(check())
    # Other tests leave stale actions behind, so Redis is asked once per candidate: count only the pauses.
    assert first == 1  # the hung reply ended the check at its first question
    assert paused == first  # inside the pause Redis is not asked
    assert after > paused  # the check ran again after it
    assert _statuses(services, [action_id]) == {"failed"}
