"""The Agent's conversations: sessions, messages and files in Postgres, and the `agent_turn` job.

Everything lives under the owner's RLS (`user_tx`): another account sees nothing, and the route answers
404. The question writes the `user` message, links the attachments to it, creates the `assistant` reply
as `queued` and, after the commit, enqueues `agent_turn` on the agents worker, which runs the loop of
`agents/agent.py` and writes the reply, the sources, the generated files (in the bucket, under the owner)
and the action proposals (`agent_actions.py`, which the person confirms later). The question may pick a
skill (`skill` or `/name` at the start of the text), stored in the message (holetz/eclume#145). The
account has up to `MAX_OPEN` open replies and the conversation, one. A reply open for longer than
`STALE_AFTER` becomes `failed` (`agent_expired`) on read. Contract in
docs/standards/code/server-agentes.md §Agente.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from sqlalchemy import and_, delete, func, insert, null, or_, select, tuple_, update

from eclume_server.agent_actions import Planner, actions_by_message, save_proposals
from eclume_server.agent_files import (
    MAX_INPUT_BYTES,
    MAX_INPUTS_PER_MESSAGE,
    MAX_INPUTS_PER_SESSION,
    Extracted,
    FileRejectedError,
    clean_name,
    extract_text,
    file_key,
    render_output,
)
from eclume_server.agent_skills import as_skill, enabled_skill, skill_briefs, split_prefix
from eclume_server.agents import ProviderError
from eclume_server.agents.agent import AgentContext, AttachedFile, run_agent
from eclume_server.agents.agent_tools import InputFile, ProposedAction, Skill, skill_name
from eclume_server.base_chat import BaseTools, ChatError, chat_provider
from eclume_server.db import tables as t
from eclume_server.db.session import account_gone, system_tx, user_tx
from eclume_server.db.violations import refusing
from eclume_server.locale import job_locale
from eclume_server.pagination import decode_cursor, encode_cursor, iso
from eclume_server.pipeline import hold_user
from eclume_server.problems import (
    ApiProblemError,
    conflict,
    invalid_field,
    not_found,
    payload_too_large,
    rate_limited,
    unsupported_media_type,
)
from eclume_server.queue import AGENT_QUEUE, enqueue
from eclume_server.summaries import INTERNAL_ERROR
from eclume_server.summary_chat import CHAT_TIMEOUT_S

if TYPE_CHECKING:
    from arq.connections import ArqRedis
    from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

    from eclume_server.serialize import Row
    from eclume_server.storage import Storage

MAX_OPEN = 2
MAX_TITLE = 120
MAX_MESSAGE = 4000
HISTORY = 10
STALE_AFTER = timedelta(seconds=CHAT_TIMEOUT_S + 600)
OPEN = ("queued", "running")
AGENT_EXPIRED = "agent_expired"
MISSING = "Conversation does not exist or belongs to another account."
log = logging.getLogger(__name__)

S, M, F = t.agent_sessions.c, t.agent_messages.c, t.agent_files.c


# --- views ---------------------------------------------------------------------------------------


def session_json(row: Row) -> dict[str, Any]:
    """Schema `AgentSession`."""
    return {
        "id": str(row["id"]),
        "title": row["title"],
        "created_at": iso(row["created_at"]),
        "updated_at": iso(row["updated_at"]),
    }


def file_json(row: Row) -> dict[str, Any]:
    """Schema `AgentFile`; the content is downloaded at `GET /agent/files/{id}/content`."""
    text = row.get("text_content")
    return {
        "id": str(row["id"]),
        "session_id": str(row["session_id"]),
        "message_id": str(row["message_id"]) if row["message_id"] else None,
        "direction": row["direction"],
        "name": row["name"],
        "media_type": row["media_type"],
        "size_bytes": row["size_bytes"],
        # Only the input has text; an attachment without readable text (scanned PDF) warns on screen.
        "text_chars": len(text) if text is not None else None,
        "created_at": iso(row["created_at"]),
    }


def message_json(row: Row, files: list[dict[str, Any]], actions: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Schema `AgentMessage`, with the files and the action proposals linked to it."""
    return {
        "id": str(row["id"]),
        "session_id": str(row["session_id"]),
        "role": row["role"],
        "content": row["content"],
        "status": row["status"],
        "sources": row["sources"] or [],
        "queries": row["queries"],
        "model": row["model"],
        "error": row["error"],
        "files": files,
        "skill": row.get("skill_name"),
        "actions": actions or [],
        "created_at": iso(row["created_at"]),
    }


_FILE_COLUMNS = (
    F.id,
    F.session_id,
    F.message_id,
    F.direction,
    F.name,
    F.media_type,
    F.size_bytes,
    F.text_content,
    F.created_at,
)


# --- sessions ------------------------------------------------------------------------------------


async def _session(conn: AsyncConnection, session_id: UUID, *, lock: bool = False) -> Row:
    stmt = select(t.agent_sessions).where(S.id == session_id)
    if lock:
        stmt = stmt.with_for_update()
    row = (await conn.execute(stmt)).mappings().first()
    if row is None:
        raise not_found(MISSING)
    return row


def _title(value: str) -> str:
    return " ".join(value.split())[:MAX_TITLE]


async def list_sessions(conn: AsyncConnection, cursor: str | None, limit: int) -> dict[str, Any]:
    """The account's conversations, from the most recent to the oldest (`updated_at`)."""
    stmt = select(t.agent_sessions).order_by(S.updated_at.desc(), S.id.desc()).limit(limit + 1)
    if cursor:
        stmt = stmt.where(tuple_(S.updated_at, S.id) < decode_cursor(cursor))
    rows = (await conn.execute(stmt)).mappings().all()
    last = rows[limit - 1] if len(rows) > limit else None
    return {
        "items": [session_json(row) for row in rows[:limit]],
        "next_cursor": encode_cursor(last["updated_at"], last["id"]) if last else None,
    }


async def create_session(conn: AsyncConnection, owner_id: UUID, title: str) -> dict[str, Any]:
    """A new conversation; without a title, the first question gives the title."""
    stmt = insert(t.agent_sessions).values(owner_id=owner_id, title=_title(title)).returning(t.agent_sessions)
    row = (await conn.execute(stmt)).mappings().one()
    return session_json(row)


async def rename_session(conn: AsyncConnection, session_id: UUID, title: str) -> dict[str, Any]:
    """Changes the title (without touching the last activity)."""
    await _session(conn, session_id)
    stmt = update(t.agent_sessions).where(S.id == session_id).values(title=_title(title)).returning(t.agent_sessions)
    row = (await conn.execute(stmt)).mappings().first()
    if row is None:  # deleted since it was read
        raise not_found(MISSING)
    return session_json(row)


async def delete_session(conn: AsyncConnection, session_id: UUID) -> None:
    """Deletes the conversation; the messages and files go in cascade, and the trigger cleans the bucket."""
    await _session(conn, session_id)
    await conn.execute(delete(t.agent_sessions).where(S.id == session_id))


async def expire_stale(conn: AsyncConnection, session_id: UUID | None = None) -> None:
    """Marks as `failed` the replies open for longer than `STALE_AFTER` (the job died or vanished)."""
    stmt = (
        update(t.agent_messages)
        .where(and_(M.status.in_(OPEN), M.created_at < func.now() - STALE_AFTER))
        .values(status="failed", error={"code": AGENT_EXPIRED, "message": "A resposta passou do tempo limite."})
    )
    if session_id is not None:
        stmt = stmt.where(M.session_id == session_id)
    await conn.execute(stmt)


async def _files_by_message(
    conn: AsyncConnection, session_id: UUID
) -> tuple[dict[UUID, list[dict[str, Any]]], list[dict[str, Any]]]:
    stmt = select(*_FILE_COLUMNS).where(F.session_id == session_id).order_by(F.created_at, F.id)
    rows = (await conn.execute(stmt)).mappings().all()
    by_message: dict[UUID, list[dict[str, Any]]] = {}
    pending: list[dict[str, Any]] = []
    for row in rows:
        if row["message_id"] is None:
            pending.append(file_json(row))
        else:
            by_message.setdefault(row["message_id"], []).append(file_json(row))
    return by_message, pending


async def session_detail(conn: AsyncConnection, redis: ArqRedis, session_id: UUID) -> dict[str, Any]:
    """Schema `AgentSessionDetail`: the conversation, the messages in order and the attachments not yet sent."""
    session = await _session(conn, session_id)
    await expire_stale(conn, session_id)
    by_message, pending = await _files_by_message(conn, session_id)
    stmt = select(t.agent_messages).where(M.session_id == session_id).order_by(M.created_at, M.id)
    rows = (await conn.execute(stmt)).mappings().all()
    actions = await actions_by_message(conn, redis, [row["id"] for row in rows if row["role"] == "assistant"])
    return session_json(session) | {
        "messages": [message_json(row, by_message.get(row["id"], []), actions.get(row["id"])) for row in rows],
        "pending_files": pending,
    }


async def read_message(conn: AsyncConnection, redis: ArqRedis, session_id: UUID, message_id: UUID) -> dict[str, Any]:
    """Schema `AgentMessage` (the reply's query until `done` or `failed`)."""
    await expire_stale(conn, session_id)
    row = (
        (await conn.execute(select(t.agent_messages).where(and_(M.id == message_id, M.session_id == session_id))))
        .mappings()
        .first()
    )
    if row is None:
        raise not_found("Message does not exist or belongs to another account.")
    files = (
        (await conn.execute(select(*_FILE_COLUMNS).where(F.message_id == message_id).order_by(F.created_at, F.id)))
        .mappings()
        .all()
    )
    actions = await actions_by_message(conn, redis, [message_id])
    return message_json(row, [file_json(item) for item in files], actions.get(message_id))


# --- attachments ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class PreparedFile:
    """The attachment with its text already extracted (or the refusal), ready for `add_input_file`."""

    name: str
    data: bytes
    extracted: Extracted | None = None
    rejection: FileRejectedError | None = None


async def prepare_input_file(name: str, data: bytes) -> PreparedFile:
    """Extracts the attachment's text in a thread, **before** the transaction that locks the conversation.

    Extracting a large PDF takes seconds; done inside the transaction, it would hold the conversation's
    row (`FOR UPDATE`) and a pool connection. The refusal is kept and only raised in
    `add_input_file`, at the usual point, so the order of the errors (413, 404, 409, 415) does not change.
    """
    filename = clean_name(name)
    if len(data) > MAX_INPUT_BYTES:
        return PreparedFile(filename, data)
    try:
        return PreparedFile(filename, data, extracted=await asyncio.to_thread(extract_text, filename, data))
    except FileRejectedError as exc:
        return PreparedFile(filename, data, rejection=exc)


async def add_input_file(
    conn: AsyncConnection, storage: Storage, owner_id: UUID, session_id: UUID, prepared: PreparedFile
) -> dict[str, Any]:
    """Stores the attachment and the extracted text; 413 above the ceiling, 415 outside the types, 409 on a full conversation."""
    data = prepared.data
    if len(data) > MAX_INPUT_BYTES:
        raise payload_too_large(MAX_INPUT_BYTES)
    if not await hold_user(conn, owner_id):
        raise account_gone()
    await _session(conn, session_id, lock=True)
    count = (
        await conn.execute(
            select(func.count())
            .select_from(t.agent_files)
            .where(and_(F.session_id == session_id, F.direction == "input"))
        )
    ).scalar_one()
    if count >= MAX_INPUTS_PER_SESSION:
        raise conflict(
            f"The conversation already has {MAX_INPUTS_PER_SESSION} attachments; start a new one.", "too_many_files"
        )
    filename = prepared.name
    if prepared.rejection is not None:
        raise unsupported_media_type(str(prepared.rejection)) from prepared.rejection
    extracted = prepared.extracted
    assert extracted is not None  # noqa: S101 — with no refusal and no excess size, the extraction exists
    file_id = uuid4()
    key = file_key(owner_id, session_id, file_id)
    row = (
        (
            await conn.execute(
                insert(t.agent_files)
                .values(
                    id=file_id,
                    owner_id=owner_id,
                    session_id=session_id,
                    direction="input",
                    name=filename,
                    media_type=extracted.media_type,
                    size_bytes=len(data),
                    storage_key=key,
                    text_content=extracted.text,
                )
                .returning(*_FILE_COLUMNS)
            )
        )
        .mappings()
        .one()
    )
    # Inside the transaction: if the bucket fails, the row does not stay.
    await storage.put_object(key, data, extracted.media_type)
    return file_json(row)


async def delete_input_file(conn: AsyncConnection, session_id: UUID, file_id: UUID) -> None:
    """Removes an attachment not yet sent; one already sent with a question stays in the history (409)."""
    stmt = select(F.message_id, F.direction).where(and_(F.id == file_id, F.session_id == session_id))
    row = (await conn.execute(stmt)).mappings().first()
    if row is None or row["direction"] != "input":
        raise not_found("Attachment does not exist or belongs to another account.")
    if row["message_id"] is not None:
        raise conflict("The attachment was already sent with a question and stays in the history.")
    await conn.execute(delete(t.agent_files).where(F.id == file_id))


async def file_for_download(conn: AsyncConnection, file_id: UUID) -> Row:
    """The name, type and key of an account file, or 404."""
    row = (
        (await conn.execute(select(F.name, F.media_type, F.storage_key, F.size_bytes).where(F.id == file_id)))
        .mappings()
        .first()
    )
    if row is None:
        raise not_found("File does not exist or belongs to another account.")
    return row


# --- the question --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Turn:
    """The question and the queued reply, and what the job needs."""

    question: dict[str, Any]
    answer: dict[str, Any]
    answer_id: UUID


def _no_skill(name: str) -> ApiProblemError:
    return invalid_field("skill", f"skill /{name} does not exist or is turned off")


async def _chosen_skill(conn: AsyncConnection, message: str, skill: str | None) -> tuple[Row | None, str]:
    """The requested skill (`skill` or `/name` at the start) and the question without the prefix; 422 if invalid."""
    prefixed, rest = split_prefix(message)
    chosen = skill_name(skill) or prefixed
    if chosen is None:
        return None, message
    skill_row = await enabled_skill(conn, chosen)
    if skill_row is None:
        raise _no_skill(chosen)
    if prefixed is not None:
        message = rest
    if not message.strip():
        raise invalid_field("message", "write the request after the skill name")
    return skill_row, message


async def _pending_attachments(conn: AsyncConnection, session_id: UUID, attachments: list[UUID]) -> list[UUID]:
    """The requested attachments, deduplicated; 422 above the ceiling or on an attachment not pending in this conversation."""
    wanted = list(dict.fromkeys(attachments))
    if len(wanted) > MAX_INPUTS_PER_MESSAGE:
        raise invalid_field("attachments", f"up to {MAX_INPUTS_PER_MESSAGE} attachments per question")
    if not wanted:
        return wanted
    found = (
        (
            await conn.execute(
                select(F.id).where(
                    and_(
                        F.id.in_(wanted),
                        F.session_id == session_id,
                        F.direction == "input",
                        F.message_id.is_(None),
                    )
                )
            )
        )
        .scalars()
        .all()
    )
    if len(found) != len(wanted):
        raise invalid_field(
            "attachments", "attachment does not exist, belongs to another conversation or was already sent"
        )
    return wanted


async def send_message(  # noqa: PLR0913 — the conversation, the owner, the question, the attachments and the skill
    conn: AsyncConnection,
    owner_id: UUID,
    session_id: UUID,
    message: str,
    attachments: list[UUID],
    *,
    skill: str | None = None,
) -> Turn:
    """Writes the question with the attachments and the `queued` reply; the caller enqueues after the commit.

    409 with another open reply in the conversation, 429 with `MAX_OPEN` on the account, 422 on an attachment
    that is not from this conversation or was already sent, and on a skill (`skill` or `/name` at the
    start) that does not exist or is disabled.
    """
    if not await hold_user(conn, owner_id):
        raise account_gone()
    session = await _session(conn, session_id, lock=True)
    skill_row, message = await _chosen_skill(conn, message, skill)
    await expire_stale(conn)
    open_rows = (await conn.execute(select(M.session_id).where(and_(M.role == "assistant", M.status.in_(OPEN))))).all()
    if any(row.session_id == session_id for row in open_rows):
        raise conflict("This conversation already has an answer in progress; wait for it to finish.")
    if len(open_rows) >= MAX_OPEN:
        raise rate_limited(f"There are already {MAX_OPEN} questions in progress; wait for one to finish.")
    wanted = await _pending_attachments(conn, session_id, attachments)
    text = message.strip()
    used = skill_row["name"] if skill_row else None
    asked = insert(t.agent_messages).values(
        session_id=session_id,
        owner_id=owner_id,
        role="user",
        content=text,
        status="done",
        skill_id=skill_row["id"] if skill_row else None,
        skill_name=used,
    )
    with refusing("agent_messages_skill_id_fkey", _no_skill(used or "")):  # deleted since it was read
        question = (await conn.execute(asked.returning(t.agent_messages))).mappings().one()
    if wanted:
        await conn.execute(update(t.agent_files).where(F.id.in_(wanted)).values(message_id=question["id"]))
    answer = (
        (
            await conn.execute(
                insert(t.agent_messages)
                .values(session_id=session_id, owner_id=owner_id, role="assistant", status="queued")
                .returning(t.agent_messages)
            )
        )
        .mappings()
        .one()
    )
    values: dict[str, Any] = {"updated_at": func.now()}
    if not session["title"]:
        values["title"] = _title(text)
    await conn.execute(update(t.agent_sessions).where(S.id == session_id).values(**values))
    files = (
        (await conn.execute(select(*_FILE_COLUMNS).where(F.message_id == question["id"]).order_by(F.created_at)))
        .mappings()
        .all()
    )
    return Turn(
        question=message_json(question, [file_json(item) for item in files]),
        answer=message_json(answer, []),
        answer_id=answer["id"],
    )


async def enqueue_turn(
    redis: ArqRedis, message_id: UUID, *, transcripts: bool, scopes: frozenset[str] = frozenset()
) -> None:
    """Enqueues `agent_turn` (after the commit, so the job sees the rows).

    `scopes` are the credential's write scopes: they decide which actions the agent may propose.
    """
    await enqueue(
        redis,
        "agent_turn",
        str(message_id),
        transcripts,
        sorted(scopes),
        job_id=f"agent:{message_id}",
        queue=AGENT_QUEUE,
    )


# --- the `agent_turn` job ------------------------------------------------------------------------


@dataclass(frozen=True)
class SessionEnv:
    """`agents.agent_tools.AgentEnv` over the database: the base and this conversation's attachments, as the owner."""

    engine: AsyncEngine
    owner_id: UUID
    session_id: UUID

    @property
    def base(self) -> BaseTools:
        """The owner's recordings base."""
        return BaseTools(self.engine, self.owner_id)

    async def read_file(self, file_id: UUID) -> InputFile | None:
        """An attachment sent in this conversation."""
        stmt = select(F.name, F.text_content).where(
            and_(
                F.id == file_id,
                F.session_id == self.session_id,
                F.direction == "input",
                F.message_id.is_not(None),
            )
        )
        async with user_tx(self.engine, self.owner_id) as conn:
            row = (await conn.execute(stmt)).first()
        return InputFile(file_id, row.name, row.text_content or "") if row else None

    async def skill(self, name: str) -> Skill | None:
        """The owner's enabled skill with that name."""
        async with user_tx(self.engine, self.owner_id) as conn:
            row = await enabled_skill(conn, name)
        return as_skill(row) if row else None

    async def plan_action(self, tool: str, params: dict[str, Any], limit: int) -> ProposedAction | str:
        """The action proposal, with the targets resolved under the owner's RLS."""
        return await Planner(self.engine, self.owner_id).plan(tool, params, limit)


async def _context(  # noqa: PLR0913 — the session, the answer, the credential and the locale
    conn: AsyncConnection,
    session_id: UUID,
    answer: Row,
    *,
    transcripts: bool,
    scopes: frozenset[str],
    locale: str,
) -> AgentContext:
    rows = (
        await conn.execute(
            select(M.role, M.content, M.skill_id)
            .where(and_(M.session_id == session_id, M.status == "done", M.created_at < answer["created_at"]))
            .order_by(M.created_at.desc(), M.id.desc())
            .limit(HISTORY + 1)
        )
    ).all()
    turns = [(row.role, row.content) for row in reversed(rows)]
    if not turns or turns[-1][0] != "user":
        raise ChatError(INTERNAL_ERROR, "A pergunta desta resposta sumiu.")
    files = (
        await conn.execute(
            select(F.id, F.name, func.coalesce(func.char_length(F.text_content), 0).label("chars"))
            .where(and_(F.session_id == session_id, F.direction == "input", F.message_id.is_not(None)))
            .order_by(F.created_at)
        )
    ).all()
    skill = None
    question_skill = rows[0].skill_id
    if question_skill is not None:
        found = (
            (await conn.execute(select(t.agent_skills).where(t.agent_skills.c.id == question_skill))).mappings().first()
        )
        skill = as_skill(found) if found else None
    return AgentContext(
        history=turns[:-1][-HISTORY:],
        question=turns[-1][1],
        files=[AttachedFile(row.id, row.name, row.chars) for row in files],
        transcripts=transcripts,
        scopes=scopes,
        skill=skill,
        skills=await skill_briefs(conn),
        locale=locale,
    )


class _Abandoned(Exception):  # noqa: N818 — a control signal, not an error
    """The answer was marked failed (`abandon_answer`) while its job ran: the result is dropped."""


async def abandon_answer(engine: AsyncEngine, owner_id: UUID, message_id: UUID) -> None:
    """Fails the answer whose job did not enter the queue, only while it is still open; this frees the conversation.

    A job that already started still runs, but finds the answer failed when it comes to write and drops its result.
    """
    error = {"code": INTERNAL_ERROR, "message": "O pedido não chegou ao worker; envie a pergunta de novo."}
    async with user_tx(engine, owner_id) as conn:
        await conn.execute(
            update(t.agent_messages)
            .where(and_(M.id == message_id, M.status.in_(OPEN)))
            .values(status="failed", error=error)
        )


async def _answer(
    ctx: dict[str, Any], owner_id: UUID, answer: Row, *, transcripts: bool, scopes: frozenset[str]
) -> None:
    engine: AsyncEngine = ctx["engine"]
    storage: Storage = ctx["storage"]
    session_id = answer["session_id"]
    async with system_tx(engine) as conn:
        locale = await job_locale(conn, owner_id)
    async with user_tx(engine, owner_id) as conn:
        context = await _context(conn, session_id, answer, transcripts=transcripts, scopes=scopes, locale=locale)
    provider = await chat_provider(ctx)
    result = await run_agent(provider, context, SessionEnv(engine, owner_id, session_id))
    rendered = [await asyncio.to_thread(render_output, item.name, item.format, item.content) for item in result.files]
    # The files go to the bucket first, with no transaction open: no lock and no connection is held while the
    # network works.
    files = [(uuid4(), item) for item in rendered]
    uploaded: list[str] = []
    try:
        for file_id, item in files:
            key = file_key(owner_id, session_id, file_id)
            await storage.put_object(key, item.data, item.media_type)
            uploaded.append(key)
        async with user_tx(engine, owner_id) as conn:
            await _deliver(conn, owner_id, answer, files, result)
    except _Abandoned:
        # The one case that is known: the reply was refused (the conversation is gone, or the answer was failed and
        # refunded) and nothing was committed, so its files belong to nobody and go now.
        await _discard(storage, uploaded)
        raise
    # Any other error, timeout or cancellation (the upload included) leaves the files where they are: a commit may
    # have landed with its reply lost, and a delivered reply must keep its files. If no row owns them,
    # `storage_deletions.reconcile` queues them once past `ORPHAN_AGE` (24 h), at its weekly run (Sunday 04:00).


async def _discard(storage: Storage, keys: list[str]) -> None:
    if not keys:
        return
    try:
        await storage.delete_keys(keys)
    except Exception:
        log.warning("agent: could not remove %d file(s) of a reply that was not delivered", len(keys), exc_info=True)


async def _deliver(conn: AsyncConnection, owner_id: UUID, answer: Row, files: list[Any], result: Any) -> None:  # noqa: ANN401
    """Writes the finished answer in one short transaction, and refuses it if the request was refunded.

    The conversation is locked first (`FOR NO KEY UPDATE`, which conflicts with the `FOR UPDATE` of its deletion, and
    that deletion locks it before its messages), so deleting it meanwhile waits or finds it gone, never deadlocks. The answer is then written by a
    single conditional update: it matches a running answer, or one that a poll marked `agent_expired` (the work
    finished, the user was charged: it is delivered), and never one failed by `abandon_answer` (its enqueue failed
    and the quota was refunded), which `_Abandoned` drops.
    """
    message_id, session_id = answer["id"], answer["session_id"]
    if not await hold_user(conn, owner_id):
        raise _Abandoned
    alive = await conn.execute(
        select(S.id).where(S.id == session_id).with_for_update(key_share=True)
    )  # FOR NO KEY UPDATE
    if alive.first() is None:
        raise _Abandoned  # the conversation was deleted meanwhile
    delivered = await conn.execute(
        update(t.agent_messages)
        .where(
            and_(
                M.id == message_id,
                or_(M.status == "running", and_(M.status == "failed", M.error["code"].astext == AGENT_EXPIRED)),
            )
        )
        .values(
            status="done",
            error=null(),
            content=result.message,
            sources=[{"recording_id": str(rid), "title": title} for rid, title in result.sources],
            queries=len(result.calls),
            model=result.completion.model if result.completion else None,
        )
        .returning(M.id)
    )
    if delivered.first() is None:
        raise _Abandoned
    for file_id, item in files:
        await conn.execute(
            insert(t.agent_files).values(
                id=file_id,
                owner_id=owner_id,
                session_id=session_id,
                message_id=message_id,
                direction="output",
                name=item.name,
                media_type=item.media_type,
                size_bytes=len(item.data),
                storage_key=file_key(owner_id, session_id, file_id),
            )
        )
    await save_proposals(conn, owner_id, session_id, message_id, result.proposals)
    await conn.execute(update(t.agent_sessions).where(S.id == session_id).values(updated_at=func.now()))


async def run_agent_turn_job(
    ctx: dict[str, Any],
    message_id: str,
    transcripts: bool = True,  # noqa: FBT001, FBT002 — positional argument of the job
    scopes: list[str] | None = None,
) -> str:
    """The `agent_turn` job: answers the question and writes the reply (or the error) in the conversation."""
    engine: AsyncEngine = ctx["engine"]
    async with system_tx(engine) as conn:
        found = (await conn.execute(select(M.owner_id).where(M.id == UUID(message_id)))).first()
    if found is None:
        return "resposta sumiu (conversa excluída)"
    owner_id = found.owner_id
    async with user_tx(engine, owner_id) as conn:
        answer = (
            (
                await conn.execute(
                    update(t.agent_messages)
                    .where(and_(M.id == UUID(message_id), M.status == "queued"))
                    .values(status="running")
                    .returning(t.agent_messages)
                )
            )
            .mappings()
            .first()
        )
    if answer is None:
        return "resposta fora da fila"
    try:
        async with asyncio.timeout(CHAT_TIMEOUT_S):
            await _answer(ctx, owner_id, answer, transcripts=transcripts, scopes=frozenset(scopes or []))
    except _Abandoned:
        return "resposta abandonada"
    except (ChatError, ProviderError) as exc:
        error = {"code": exc.code, "message": exc.message}
    except TimeoutError:
        error = {"code": "provider_timeout", "message": "A resposta passou do tempo limite."}
    except Exception as exc:
        log.exception("agent %s: unexpected failure", message_id)
        error = {"code": INTERNAL_ERROR, "message": type(exc).__name__}
    else:
        return "done"
    async with user_tx(engine, owner_id) as conn:
        await conn.execute(
            update(t.agent_messages)
            .where(and_(M.id == answer["id"], M.status.in_(OPEN)))
            .values(status="failed", error=error)
        )
    return f"falhou: {error['code']}"


__all__ = [
    "PreparedFile",
    "abandon_answer",
    "add_input_file",
    "create_session",
    "delete_input_file",
    "delete_session",
    "enqueue_turn",
    "file_for_download",
    "list_sessions",
    "read_message",
    "rename_session",
    "run_agent_turn_job",
    "send_message",
    "session_detail",
]
