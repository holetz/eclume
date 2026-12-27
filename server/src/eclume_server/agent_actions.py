"""The Agent's actions on the environment: the proposal, the confirmation, the execution and the audit log.

The agent only proposes (`agents/agent_tools.py`): `Planner` resolves the targets under the owner's RLS
and writes the card's summary; the `agent_turn` job writes the proposal to `agent_actions` (`proposed`).
The person confirms (`proposed → queued`, a conditional update: confirming again does not requeue) and
the `agent_action` job executes target by target through the functions of `operations.py` — the same as
MCP's —, each target in a transaction that performs the operation and writes its result, so a new run
skips what was already done. The row stays as an audit record, even after the conversation is gone.
Contract in docs/standards/code/server-agentes.md §Agente.
"""

from __future__ import annotations

import asyncio
import logging
import time
import weakref
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID

from arq.constants import in_progress_key_prefix, job_key_prefix
from redis.exceptions import RedisError
from sqlalchemy import and_, func, insert, or_, select, tuple_, update
from sqlalchemy.exc import IntegrityError

from eclume_server.agents.agent_tools import ACTION_SCOPES, ProposedAction
from eclume_server.db import tables as t
from eclume_server.db.session import system_tx, user_tx
from eclume_server.operations import (
    Regeneration,
    change_agenda_type,
    create_regeneration,
    edit_collections,
    edit_tags,
    prepare_regeneration,
)
from eclume_server.pagination import decode_cursor, encode_cursor, iso
from eclume_server.problems import ApiProblemError, conflict, insufficient_scope, not_found
from eclume_server.queue import AGENT_QUEUE, enqueue, enqueue_summary
from eclume_server.quotas import AgentCharge, enqueuing, refund_agent_request, refunding, take_agent_request
from eclume_server.recordings import Library
from eclume_server.summaries import TRANSCRIPT_MISSING, promote_done_summaries

if TYPE_CHECKING:
    from arq.connections import ArqRedis
    from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

    from eclume_server.auth import Principal
    from eclume_server.serialize import Row

PROPOSAL_TTL = timedelta(hours=24)
RETRY_DEFER_S = 30
# Between two tries to put the next run on the queue, with Redis silent.
RESCHEDULE_RETRY_S = 5.0
MAX_RETRIES = 120
# The floor of the stale rule, counted from the confirmation: the reschedule chain (`MAX_RETRIES` x
# `RETRY_DEFER_S` = 60 min) plus the arq tries (3 x the job timeout of 10 min, in `worker.py`, which imports
# this module) plus a margin. Past it, an open action is failed only if its job is gone from arq: a job
# still queued (the queue is shared and can be long, or the worker down) or running keeps it open.
STALE_AFTER = timedelta(minutes=100)
# How long the whole stale check (every stale action of the read, not each one) waits for Redis before it
# gives up and fails nothing; the read holds a database connection meanwhile.
REDIS_CHECK_TIMEOUT_S = 2.0
# After a check times out, the same Redis client is not asked again for this long: reads queued for a database
# connection behind the ones that timed out would otherwise each wait the limit in turn.
REDIS_COOLDOWN_S = 10.0
_unresponsive_until: weakref.WeakKeyDictionary[Any, float] = weakref.WeakKeyDictionary()
STALE_CODE = "action_stale"
STALE_MESSAGE = "A execução não terminou a tempo; parte das mudanças pode ter sido aplicada. Confira as gravações."
NOT_STARTED_CODE = "action_not_started"
STALE_NOT_STARTED_MESSAGE = "A execução não começou: o trabalho saiu da fila sem ser executado. Nada foi alterado."
OPEN = ("queued", "running")
FINAL = ("done", "failed", "cancelled", "expired")
log = logging.getLogger(__name__)

A = t.agent_actions.c
R = t.recordings.c


# --- views ---------------------------------------------------------------------------------------


def action_json(row: Row) -> dict[str, Any]:
    """Schema `AgentAction`: the proposal, the state and the result per target."""
    results: dict[str, Any] = row["results"] or {}
    counts = {"done": 0, "skipped": 0, "failed": 0}
    for outcome in results.values():
        counts[outcome["status"]] = counts.get(outcome["status"], 0) + 1
    targets = row["targets"] or []
    return {
        "id": str(row["id"]),
        "session_id": str(row["session_id"]) if row["session_id"] else None,
        "message_id": str(row["message_id"]) if row["message_id"] else None,
        "tool": row["tool"],
        "params": row["params"],
        "summary": row["summary"],
        "targets": [{**item, "result": results.get(item["recording_id"])} for item in targets],
        "status": row["status"],
        "counts": {**counts, "pending": max(len(targets) - len(results), 0)},
        "error": row["error"],
        "confirmed_via": row["confirmed_via"],
        "created_at": iso(row["created_at"]),
        "decided_at": iso(row["decided_at"]) if row["decided_at"] else None,
        "finished_at": iso(row["finished_at"]) if row["finished_at"] else None,
    }


# --- the proposal --------------------------------------------------------------------------------


def _uuid(value: str) -> UUID | None:
    try:
        return UUID(value)
    except ValueError:
        return None


async def _by_name(conn: AsyncConnection, table: Any, value: str) -> Row | None:  # noqa: ANN401 — the table
    """An agenda type or a collection of the owner, by id or by name (case-insensitive)."""
    rid = _uuid(value)
    condition = table.c.id == rid if rid is not None else func.lower(table.c.name) == value.lower()
    return (await conn.execute(select(table.c.id, table.c.name).where(condition).limit(1))).mappings().first()


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


class PlanError(Exception):
    """The reason, for the agent, why there is no proposal."""


class Planner:
    """Resolves the targets and writes a proposal's summary, under the owner's RLS."""

    def __init__(self, engine: AsyncEngine, owner_id: UUID) -> None:
        """The proposal planner of an account."""
        self.engine = engine
        self.owner_id = owner_id

    async def plan(self, tool: str, params: dict[str, Any], limit: int) -> ProposedAction | str:
        """The proposal, or the reason (text) when there is no target, a name does not exist or the limit is exceeded."""
        try:
            async with user_tx(self.engine, self.owner_id) as conn:
                extra = await self._resolve(conn, tool, params)
                targets = await self._targets(conn, tool, params["targets"], limit)
        except PlanError as exc:
            return str(exc)
        normalized = {**params, **extra}
        return ProposedAction(tool, normalized, _summary(tool, normalized, len(targets)), targets)

    async def _resolve(self, conn: AsyncConnection, tool: str, params: dict[str, Any]) -> dict[str, Any]:
        if tool == "collect_recordings":
            resolved: dict[str, Any] = {}
            for key in ("add", "remove"):
                found = []
                for value in params[key]:
                    row = await _by_name(conn, t.collections, value)
                    if row is None:
                        raise PlanError(f'a coleção "{value}" não existe; o agente não cria coleções')
                    found.append({"id": str(row["id"]), "name": row["name"]})
                resolved[key] = found
            return resolved
        if tool == "set_agenda_type":
            row = await _by_name(conn, t.agenda_types, params["agenda_type"])
            if row is None:
                raise PlanError(f'o tipo de agenda "{params["agenda_type"]}" não existe')
            return {"agenda_type": {"id": str(row["id"]), "name": row["name"]}}
        return {}

    async def _targets(
        self, conn: AsyncConnection, tool: str, targets: dict[str, Any], limit: int
    ) -> list[tuple[UUID, str]]:
        if "recording_ids" in targets:
            conditions = [R.id.in_([UUID(item) for item in targets["recording_ids"]])]
        else:
            conditions = await self._filter(conn, targets)
        if tool == "regenerate_summaries":
            conditions.append(R.status == "transcribed")
        stmt = select(R.id, R.title).where(*conditions).order_by(R.recorded_at.desc(), R.id.desc()).limit(limit + 1)
        rows = (await conn.execute(stmt)).all()
        if not rows:
            raise PlanError("nenhuma gravação (transcrita, para resumos) corresponde aos alvos")
        if len(rows) > limit:
            total = (await conn.execute(select(func.count()).select_from(t.recordings).where(*conditions))).scalar_one()
            raise PlanError(
                f"os alvos somam {total} gravações, acima do limite de {limit} desta ação; estreite o pedido "
                "(período, tipo, coleção ou tag) ou divida em partes"
            )
        return [(row.id, row.title or "Sem título") for row in rows]

    async def _filter(self, conn: AsyncConnection, targets: dict[str, Any]) -> list[Any]:
        agenda_type = collection = None
        if "agenda_type" in targets:
            row = await _by_name(conn, t.agenda_types, targets["agenda_type"])
            if row is None:
                raise PlanError(f'o tipo de agenda "{targets["agenda_type"]}" não existe')
            agenda_type = [row["id"]]
        if "collection" in targets:
            row = await _by_name(conn, t.collections, targets["collection"])
            if row is None:
                raise PlanError(f'a coleção "{targets["collection"]}" não existe')
            collection = [row["id"]]
        start = _day(targets.get("from"))
        end = _day(targets.get("to"))
        library = Library(
            since=None,
            from_=start,
            # `to` is the last day, inclusive.
            # The last day there is has no next one, and nothing comes after it to leave out.
            to=end + timedelta(days=1) if end and end.date() < date.max else None,
            kind=None,
            status=None,
            tag=[targets["tag"]] if "tag" in targets else None,
            collection=collection,
            person=None,
            agenda_type=agenda_type,
        )
        return library.filters()


def _day(value: str | None) -> datetime | None:
    if value is None:
        return None
    return datetime.combine(date.fromisoformat(value), datetime.min.time(), tzinfo=UTC)


def _summary(tool: str, params: dict[str, Any], count: int) -> str:
    """The text of the confirmation card."""
    recordings = _plural(count, "gravação", "gravações")
    if tool == "regenerate_summaries":
        return f"Gerar de novo o resumo de {recordings}, pelas instruções do tipo de agenda de cada uma."
    if tool == "tag_recordings":
        parts = []
        if params["add"]:
            parts.append("aplicar " + ", ".join(f'"{tag}"' for tag in params["add"]))
        if params["remove"]:
            parts.append("remover " + ", ".join(f'"{tag}"' for tag in params["remove"]))
        return f"Nas tags de {recordings}: {' e '.join(parts)}."
    if tool == "collect_recordings":
        parts = []
        if params["add"]:
            parts.append("incluir em " + ", ".join(f'"{item["name"]}"' for item in params["add"]))
        if params["remove"]:
            parts.append("tirar de " + ", ".join(f'"{item["name"]}"' for item in params["remove"]))
        return f"Coleções de {recordings}: {' e '.join(parts)}."
    return f'Trocar o tipo de agenda de {recordings} para "{params["agenda_type"]["name"]}" (abre um resumo novo).'


async def save_proposals(
    conn: AsyncConnection, owner_id: UUID, session_id: UUID, message_id: UUID, proposals: list[ProposedAction]
) -> None:
    """Writes the reply's proposals as `proposed`, with the targets frozen."""
    for item in proposals:
        await conn.execute(
            insert(t.agent_actions).values(
                owner_id=owner_id,
                session_id=session_id,
                message_id=message_id,
                tool=item.tool,
                params=item.params,
                summary=item.summary,
                targets=[{"recording_id": str(rid), "title": title} for rid, title in item.targets],
            )
        )


async def actions_by_message(
    conn: AsyncConnection, redis: ArqRedis, message_ids: list[UUID]
) -> dict[UUID, list[dict[str, Any]]]:
    """The proposals of each reply, in order."""
    if not message_ids:
        return {}
    await _expire(conn, redis)
    rows = (
        (await conn.execute(select(t.agent_actions).where(A.message_id.in_(message_ids)).order_by(A.created_at, A.id)))
        .mappings()
        .all()
    )
    found: dict[UUID, list[dict[str, Any]]] = {}
    for row in rows:
        found.setdefault(row["message_id"], []).append(action_json(row))
    return found


# --- confirm, discard, read ----------------------------------------------------------------------


async def expire_proposals(conn: AsyncConnection) -> None:
    """The owner's proposals older than `PROPOSAL_TTL` become `expired`."""
    await conn.execute(
        update(t.agent_actions)
        .where(and_(A.status == "proposed", A.created_at < func.now() - PROPOSAL_TTL))
        .values(status="expired", decided_at=func.now())
    )


def _job_keys(action_id: UUID) -> list[str]:
    """The arq job keys an action can be waiting under: the first job and each reschedule."""
    ids = [f"agent_action:{action_id}", *(f"agent_action:{action_id}:{n}" for n in range(1, MAX_RETRIES + 1))]
    return [job_key_prefix + job_id for job_id in ids]


def _in_progress_keys(action_id: UUID) -> list[str]:
    """The keys a worker holds while it runs the first job or a reschedule of the action."""
    ids = [f"agent_action:{action_id}", *(f"agent_action:{action_id}:{n}" for n in range(1, MAX_RETRIES + 1))]
    return [in_progress_key_prefix + job_id for job_id in ids]


async def expire_stale_actions(conn: AsyncConnection, redis: ArqRedis) -> None:
    """The owner's confirmed actions open past `STALE_AFTER` whose job is gone from arq become `failed`.

    arq sets `arq:job:<id>` with a 24 h TTL at enqueue and never renews it, so a job queued, deferred or
    waiting for a retry is alive while that key exists; a running job is alive while the worker holds
    `arq:in-progress:<id>`, even after the job key expired. Either key keeps the action open however long it
    waited. One limit, `REDIS_CHECK_TIMEOUT_S`, covers the whole check of a read however many actions are
    stale (the API pool's limit is on each reply, not on their sum): if Redis cannot be read or does not answer in time, the actions it did
    not confirm gone stay open and the next read decides.
    """
    stmt = select(A.id, A.status).where(and_(A.status.in_(OPEN), A.decided_at < func.now() - STALE_AFTER))
    candidates = (await conn.execute(stmt)).all()
    if not candidates or _unresponsive_until.get(redis, 0.0) > time.monotonic():
        return  # nothing stale, or it did not answer a moment ago: decide on a later read
    gone: list[tuple[Any, str]] = []
    try:
        async with asyncio.timeout(REDIS_CHECK_TIMEOUT_S):
            for action_id, status in candidates:
                if not await redis.exists(*_job_keys(action_id), *_in_progress_keys(action_id)):
                    gone.append((action_id, status))
    except (RedisError, OSError, TimeoutError) as exc:
        if isinstance(exc, TimeoutError):
            _unresponsive_until[redis] = time.monotonic() + REDIS_COOLDOWN_S
        log.warning("stale actions: Redis unreadable, failing none that it did not confirm", exc_info=True)
    # Only the actions Redis confirmed gone: an unanswered one stays open and the next read decides.
    for action_id, status in gone:
        code, message = (
            (NOT_STARTED_CODE, STALE_NOT_STARTED_MESSAGE) if status == "queued" else (STALE_CODE, STALE_MESSAGE)
        )
        # Conditional on the status read above: a job that started (or finished) while Redis was asked
        # leaves the row untouched, so it is neither failed nor given the never-started code.
        await conn.execute(
            update(t.agent_actions)
            .where(and_(A.id == action_id, A.status == status))
            .values(status="failed", error={"code": code, "message": message}, finished_at=func.now())
        )


async def _expire(conn: AsyncConnection, redis: ArqRedis | None) -> None:
    await expire_proposals(conn)
    if redis is not None:
        await expire_stale_actions(conn, redis)


async def _action(conn: AsyncConnection, action_id: UUID, *, lock: bool = False, redis: ArqRedis | None = None) -> Row:
    await _expire(conn, redis)
    stmt = select(t.agent_actions).where(A.id == action_id)
    if lock:
        stmt = stmt.with_for_update()
    row = (await conn.execute(stmt)).mappings().first()
    if row is None:
        raise not_found("Action does not exist or is not accessible.")
    return row


async def read_action(conn: AsyncConnection, redis: ArqRedis, action_id: UUID) -> dict[str, Any]:
    """An action of the account."""
    return action_json(await _action(conn, action_id, redis=redis))


async def list_actions(conn: AsyncConnection, redis: ArqRedis, cursor: str | None, limit: int) -> dict[str, Any]:
    """The audit log: the account's actions, from the most recent backwards."""
    await _expire(conn, redis)
    stmt = select(t.agent_actions).order_by(A.created_at.desc(), A.id.desc()).limit(limit + 1)
    if cursor:
        stmt = stmt.where(tuple_(A.created_at, A.id) < decode_cursor(cursor))
    rows = (await conn.execute(stmt)).mappings().all()
    last = rows[limit - 1] if len(rows) > limit else None
    return {
        "items": [action_json(row) for row in rows[:limit]],
        "next_cursor": encode_cursor(last["created_at"], last["id"]) if last else None,
    }


async def confirm_action(conn: AsyncConnection, principal: Principal, action_id: UUID) -> tuple[dict[str, Any], bool]:
    """`proposed → queued`; returns the action and whether it must be enqueued.

    Already confirmed (or finished), it returns the current state without requeuing: confirming is
    idempotent. Expired or discarded, 409. A PAT without the tool's scope, 403.
    """
    row = await _action(conn, action_id, lock=True)
    scope = ACTION_SCOPES[row["tool"]]
    if principal.method == "pat" and scope not in principal.scopes:
        raise insufficient_scope([scope])
    if row["status"] in {"expired", "cancelled"}:
        raise conflict("This proposal expired or was discarded; ask the Agent again.", code=f"action_{row['status']}")
    if row["status"] != "proposed":
        return action_json(row), False
    updated = (
        (
            await conn.execute(
                update(t.agent_actions)
                .where(and_(A.id == action_id, A.status == "proposed"))
                .values(
                    status="queued",
                    decided_at=func.now(),
                    confirmed_via=principal.method if principal.method in {"session", "pat"} else "session",
                    token_id=principal.token_id,
                )
                .returning(t.agent_actions)
            )
        )
        .mappings()
        .one()
    )
    return action_json(updated), True


async def cancel_action(conn: AsyncConnection, action_id: UUID) -> dict[str, Any]:
    """Discards the proposal; only from `proposed` (otherwise 409)."""
    row = await _action(conn, action_id, lock=True)
    if row["status"] == "cancelled":
        return action_json(row)
    if row["status"] != "proposed":
        raise conflict("Only a proposal not yet confirmed can be discarded.", code="action_not_proposed")
    updated = (
        (
            await conn.execute(
                update(t.agent_actions)
                .where(A.id == action_id)
                .values(status="cancelled", decided_at=func.now())
                .returning(t.agent_actions)
            )
        )
        .mappings()
        .one()
    )
    return action_json(updated)


async def enqueue_action(redis: ArqRedis, action_id: UUID, attempt: int = 0) -> None:
    """Enqueues `agent_action` (after the commit); the job id deduplicates a repeated confirmation."""
    suffix = f":{attempt}" if attempt else ""
    await enqueue(
        redis,
        "agent_action",
        str(action_id),
        attempt,
        job_id=f"agent_action:{action_id}{suffix}",
        queue=AGENT_QUEUE,
        defer_s=RETRY_DEFER_S if attempt else 0,
    )


async def _fail_unstarted(engine: AsyncEngine, owner_id: UUID, action_id: UUID) -> None:
    """Fail an action whose job was not enqueued, unless the worker already took it."""
    error = {"code": NOT_STARTED_CODE, "message": STALE_NOT_STARTED_MESSAGE}
    async with user_tx(engine, owner_id) as conn:
        await conn.execute(
            update(t.agent_actions)
            .where(and_(A.id == action_id, A.status == "queued"))
            .values(status="failed", error=error, finished_at=func.now())
        )


async def start_action(engine: AsyncEngine, redis: ArqRedis, owner_id: UUID, action: dict[str, Any]) -> dict[str, Any]:
    """Enqueue an action just confirmed; return it as it stands: `queued`, or `failed` if its job did not go out.

    Failed rather than back to `proposed`: a late job that ran and was skipped keeps its id taken in arq, so a
    second confirmation would enqueue nothing. Nothing was changed, and the person asks the Agent again.
    """
    action_id = UUID(action["id"])
    try:
        # Nothing is charged here; `enqueuing` gives the limit, and the mark even if the client leaves.
        await enqueuing(
            AgentCharge(),
            lambda: enqueue_action(redis, action_id),
            lambda: _fail_unstarted(engine, owner_id, action_id),
        )
    except (RedisError, OSError, TimeoutError):
        log.warning("action %s: not enqueued, Redis did not answer", action_id, exc_info=True)
        async with user_tx(engine, owner_id) as conn:
            return action_json(await _action(conn, action_id))
    return action


# --- the `agent_action` job ----------------------------------------------------------------------


class _Retry(Exception):  # noqa: N818 — internal signal, not an error
    """The open summaries are at the ceiling: the job comes back in `RETRY_DEFER_S`."""


class _Abandoned(Exception):  # noqa: N818 — internal signal, not an error
    """The action was failed (stale) or deleted with its account while the job ran.

    The target's operation rolls back and the job stops, returning the message.
    """


_DELETED = {"status": "skipped", "detail": "gravação inexistente ou excluída"}


async def _record(conn: AsyncConnection, action_id: UUID, rid: str, outcome: dict[str, Any]) -> None:
    found = (await conn.execute(select(A.status, A.results).where(A.id == action_id).with_for_update())).first()
    if found is None:
        raise _Abandoned("ação sumiu")
    status, current = found
    if status not in OPEN:
        raise _Abandoned("abandonada: a ação já falhou por tempo")
    await conn.execute(update(t.agent_actions).where(A.id == action_id).values(results={**current, rid: outcome}))


async def _deleted(engine: AsyncEngine, owner_id: UUID, rid: UUID) -> bool:
    async with user_tx(engine, owner_id) as conn:
        return (await conn.execute(select(R.id).where(R.id == rid))).first() is None


async def _plan(conn: AsyncConnection, owner_id: UUID, row: Row, rid: UUID) -> Regeneration | None:
    """The checks of a regeneration, before its charge; `None` for the other tools and a recording that is gone."""
    if row["tool"] != "regenerate_summaries":
        return None
    if (await conn.execute(select(R.id).where(R.id == rid))).first() is None:
        return None
    return await prepare_regeneration(conn, owner_id, rid)


async def _apply(  # noqa: PLR0913 — the connection, owner, target, what was charged and where promotions are deferred
    conn: AsyncConnection,
    owner_id: UUID,
    row: Row,
    rid: UUID,
    *,
    plan: Regeneration | None,
    promotions: list[tuple[UUID, int]],
) -> tuple[dict[str, Any], UUID | None]:
    """Executes the action on one target; returns the result and the summary to enqueue."""
    params, tool = row["params"], row["tool"]
    current = (await conn.execute(select(R.id, R.agenda_type_id).where(R.id == rid))).first()
    if current is None:
        return _DELETED, None
    if plan is not None:
        summary_id = await create_regeneration(conn, owner_id, rid, plan)
        return {"status": "done", "summary_id": str(summary_id)}, summary_id
    if tool == "tag_recordings":
        changed = await edit_tags(conn, owner_id, rid, add=params["add"], remove=params["remove"])
        unchanged = {"status": "skipped", "detail": "as tags já estavam assim"}
        return ({"status": "done"} if changed else unchanged), None
    if tool == "collect_recordings":
        add = [UUID(item["id"]) for item in params["add"]]
        remove = [UUID(item["id"]) for item in params["remove"]]
        changed = await edit_collections(conn, owner_id, rid, add=add, remove=remove)
        unchanged = {"status": "skipped", "detail": "as coleções já estavam assim"}
        return ({"status": "done"} if changed else unchanged), None
    agenda_type_id = UUID(params["agenda_type"]["id"])
    if current.agenda_type_id == agenda_type_id:
        return {"status": "skipped", "detail": "já era deste tipo"}, None
    summary_id = await change_agenda_type(conn, rid, agenda_type_id, deferred=promotions)
    return {"status": "done", "summary_id": str(summary_id) if summary_id else None}, summary_id


async def _one(ctx: dict[str, Any], owner_id: UUID, row: Row, rid: str) -> bool:
    """One target in one transaction (the operation and the result together); `False` ends the rest (quota).

    A regeneration is checked and charged before it: Redis is never awaited with a transaction open.
    """
    engine: AsyncEngine = ctx["engine"]
    redis: ArqRedis = ctx["redis"]
    promotions: list[tuple[UUID, int]] = []
    async with refunding(redis, owner_id) as charge:
        try:
            async with user_tx(engine, owner_id) as conn:
                plan = await _plan(conn, owner_id, row, UUID(rid))
            if plan is not None:
                charge.token = await take_agent_request(redis, owner_id, plan.quota)
            async with user_tx(engine, owner_id) as conn:
                outcome, summary_id = await _apply(conn, owner_id, row, UUID(rid), plan=plan, promotions=promotions)
                await _record(conn, row["id"], rid, outcome)
            if summary_id is None and charge.token is not None:  # the recording was deleted after the charge
                await refund_agent_request(redis, owner_id, charge.token)
        except (ApiProblemError, IntegrityError) as exc:
            # The transaction was rolled back: the request did not go out, the charged quota comes back.
            if charge.token is not None:
                await refund_agent_request(redis, owner_id, charge.token)
            go_on = True
            if await _deleted(engine, owner_id, UUID(rid)):  # deleted meanwhile: as if it had been before
                outcome = _DELETED
            elif isinstance(exc, IntegrityError):
                raise
            elif exc.status_code == 429:  # noqa: PLR2004 — the open summaries at the ceiling
                raise _Retry from exc
            elif exc.code == TRANSCRIPT_MISSING:
                outcome = {"status": "skipped", "detail": "a gravação ainda não tem transcrição"}
            else:
                outcome = {"status": "failed", "code": exc.code, "detail": exc.detail or exc.code}
                go_on = exc.code != "quota_exceeded"
            async with user_tx(engine, owner_id) as conn:
                await _record(conn, row["id"], rid, outcome)
            return go_on
        await promote_done_summaries(engine, UUID(rid), promotions)
        if summary_id is not None:
            await _enqueue_stored_summary(redis, summary_id)
    return True


async def _enqueue_stored_summary(redis: ArqRedis, summary_id: UUID) -> None:
    """Enqueue a summary already stored; if Redis does not take it, `resume_pipelines` does, and the action goes on."""
    try:
        await enqueue_summary(redis, summary_id)
    except (RedisError, OSError) as exc:
        log.warning("summary %s not enqueued, Redis did not answer: %r", summary_id, exc)


async def _reschedule(redis: ArqRedis, action_id: UUID, attempt: int) -> None:
    """Enqueue the next run of the action, trying until Redis takes it: nobody waits, and the job's limit ends it.

    A try whose reply was lost adds no second job: the job id is the same.
    """
    while True:
        try:
            await enqueue_action(redis, action_id, attempt)
        except (RedisError, OSError) as exc:
            log.warning("action %s: not rescheduled, Redis did not answer: %r", action_id, exc)
            await asyncio.sleep(RESCHEDULE_RETRY_S)
        else:
            return


async def _finish(engine: AsyncEngine, owner_id: UUID, action_id: UUID, **values: Any) -> None:  # noqa: ANN401
    async with user_tx(engine, owner_id) as conn:
        await conn.execute(
            update(t.agent_actions)
            .where(and_(A.id == action_id, A.status.in_(OPEN)))
            .values(**values, finished_at=func.now())
        )


async def run_agent_action_job(ctx: dict[str, Any], action_id: str, attempt: int = 0) -> str:  # noqa: PLR0911 — one outcome per return
    """The `agent_action` job: executes the confirmed action, target by target, until `done`."""
    engine: AsyncEngine = ctx["engine"]
    aid = UUID(action_id)
    async with system_tx(engine) as conn:
        found = (await conn.execute(select(A.owner_id).where(A.id == aid))).first()
    if found is None:
        return "ação sumiu"
    owner_id = found.owner_id
    async with user_tx(engine, owner_id) as conn:
        row = (
            (
                await conn.execute(
                    update(t.agent_actions)
                    .where(and_(A.id == aid, or_(A.status == "queued", A.status == "running")))
                    .values(status="running")
                    .returning(t.agent_actions)
                )
            )
            .mappings()
            .first()
        )
    if row is None:
        return "ação fora da fila"
    pending = [item["recording_id"] for item in row["targets"] if item["recording_id"] not in (row["results"] or {})]
    try:
        for index, rid in enumerate(pending):
            if not await _one(ctx, owner_id, row, rid):
                rest = pending[index + 1 :]
                skipped = {"status": "failed", "code": "quota_exceeded", "detail": "cota de 24 h do agente esgotada"}
                async with user_tx(engine, owner_id) as conn:
                    for other in rest:
                        await _record(conn, aid, other, skipped)
                break
    except _Abandoned as stop:
        return str(stop)
    except _Retry:
        if attempt >= MAX_RETRIES:
            error = {"code": "rate_limited", "message": "Os resumos em aberto não liberaram a tempo."}
            await _finish(engine, owner_id, aid, status="failed", error=error)
            return "falhou: rate_limited"
        await _reschedule(ctx["redis"], aid, attempt + 1)
        return "reagendada: resumos em aberto no teto"
    except Exception as exc:
        log.exception("action %s: unexpected failure", action_id)
        error = {"code": "internal_error", "message": type(exc).__name__}
        await _finish(engine, owner_id, aid, status="failed", error=error)
        return "falhou: internal_error"
    await _finish(engine, owner_id, aid, status="done")
    return "done"


__all__ = [
    "Planner",
    "action_json",
    "actions_by_message",
    "cancel_action",
    "confirm_action",
    "enqueue_action",
    "list_actions",
    "read_action",
    "run_agent_action_job",
    "save_proposals",
    "start_action",
]
