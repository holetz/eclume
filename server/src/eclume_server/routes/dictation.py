"""Dictation: `POST /dictation/transcriptions`, its warm-up, `POST /dictation/rewrite` and the user's templates.

Contract in docs/standards/api/dictation.md.
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from redis.exceptions import RedisError
from sqlalchemy import delete, func, insert, select, text, update

from eclume_server import dictation
from eclume_server import locale as product_locale
from eclume_server.auth import Principal, requires
from eclume_server.context import AppContext, get_ctx
from eclume_server.db import tables as t
from eclume_server.db.session import user_tx
from eclume_server.db.violations import refusing
from eclume_server.input_limits import StoredText
from eclume_server.limits import DICTATION_AUDIO_LIMIT
from eclume_server.pagination import iso
from eclume_server.problems import ApiProblemError, conflict, invalid_field, unsupported_media_type
from eclume_server.ratelimit import count_attempt

if TYPE_CHECKING:
    from eclume_server.serialize import Row

log = logging.getLogger(__name__)
router = APIRouter()
Ctx = Annotated[AppContext, Depends(get_ctx)]
Reader = Annotated[Principal, Depends(requires("recordings:read"))]
Writer = Annotated[Principal, Depends(requires("recordings:write"))]
SHORTCUT_TAKEN = "Another template already holds this shortcut."


class TemplateCreate(BaseModel):
    """Schema `DictationTemplateCreate`."""

    model_config = ConfigDict(extra="forbid")

    name: StoredText = Field(min_length=1, max_length=dictation.MAX_NAME)
    instruction: StoredText = Field(min_length=1, max_length=dictation.MAX_INSTRUCTION)
    shortcut: int | None = Field(default=None, ge=2, le=9)
    position: int | None = Field(default=None, ge=0, le=dictation.MAX_POSITION)


class TemplatePatch(BaseModel):
    """Schema `DictationTemplatePatch`."""

    model_config = ConfigDict(extra="forbid")

    name: StoredText | None = Field(default=None, min_length=1, max_length=dictation.MAX_NAME)
    instruction: StoredText | None = Field(default=None, min_length=1, max_length=dictation.MAX_INSTRUCTION)
    shortcut: int | None = Field(default=None, ge=2, le=9)
    position: int | None = Field(default=None, ge=0, le=dictation.MAX_POSITION)


class RewriteRequest(BaseModel):
    """Schema `DictationRewriteRequest`."""

    model_config = ConfigDict(extra="forbid")

    template_id: UUID
    text: str = Field(min_length=1, max_length=dictation.MAX_TEXT)


def template_json(row: Row) -> dict[str, Any]:
    """Schema `DictationTemplate`."""
    return {
        "id": str(row["id"]),
        "name": row["name"],
        "instruction": row["instruction"],
        "shortcut": row["shortcut"],
        "position": row["position"],
        "created_at": iso(row["created_at"]),
        "updated_at": iso(row["updated_at"]),
    }


def _stripped(values: dict[str, Any]) -> dict[str, Any]:
    for field in ("name", "instruction"):
        if field in values:
            values[field] = values[field].strip()
            if not values[field]:
                raise invalid_field(field, "cannot be empty")
    return values


async def _count(ctx: AppContext, principal: Principal, counter: str = "dictation") -> None:
    await count_attempt(ctx, f"{counter}:{principal.user_id}", ctx.settings.dictation_requests_per_minute)


@router.post("/dictation/warm-up", status_code=202)
async def warm_up_dictation(principal: Writer, ctx: Ctx) -> dict[str, str]:
    """Has the model loaded while the person records; answers at once with its state."""
    # Its own counter: a warm-up never takes the slot of the dictation it comes ahead of.
    await _count(ctx, principal, "dictation_warm_up")
    return {"model": await dictation.warm_up(ctx, principal.user_id)}


async def _transcribe_body(request: Request, ctx: AppContext, principal: Principal) -> tuple[dict[str, Any], int]:
    """The worker's reply for the clip in the body and how long it took; the clip is gone when it returns."""
    declared = request.headers.get("content-length", "")
    with dictation.clip_in_memory(ctx, int(declared) if declared.isdigit() else DICTATION_AUDIO_LIMIT):
        # Read into memory, never spooled to disk; `request.body()` would keep it until the answer.
        audio = b"".join([chunk async for chunk in request.stream()])
        if not audio:
            raise unsupported_media_type("The audio is empty.")
        started = time.monotonic()
        reply = await dictation.transcribe(ctx, principal.user_id, audio)
    return reply, round((time.monotonic() - started) * 1000)


@router.post("/dictation/transcriptions")
async def create_dictation_transcription(
    request: Request, principal: Writer, ctx: Ctx, template_id: UUID | None = None
) -> dict[str, Any]:
    """The text of a short clip sent as the body and, with `template_id`, its rewrite."""
    await _count(ctx, principal)
    if not request.headers.get("content-type", "").lower().startswith("audio/"):
        raise unsupported_media_type("Send the audio as the body, with an audio/* content type.")
    instruction = None
    if template_id is not None:
        async with user_tx(ctx.engine, principal.user_id) as conn:
            instruction = (await dictation.get_template(conn, template_id))["instruction"]
    reply, processing_ms = await _transcribe_body(request, ctx, principal)
    said = reply["text"].strip()
    rewritten, error = None, None
    if instruction is not None and said:
        try:
            rewritten = await dictation.rewrite(ctx, principal.user_id, instruction, said[: dictation.MAX_TEXT])
        except ApiProblemError as exc:
            # The raw text is not lost with the rewrite. A quota counter that Redis did not answer is the same
            # outage as below, not an error of its own.
            unanswered = isinstance(exc.__cause__, (RedisError, OSError))
            error = "rewrite_unavailable" if unanswered else exc.code
        except (RedisError, OSError) as exc:  # nor with a Redis or a database that stops answering meanwhile
            log.warning("rewrite unavailable, a service did not answer: %r", exc)
            error = "rewrite_unavailable"
    return {
        "text": said,
        "language": reply["language"],
        "duration_ms": reply["duration_ms"],
        "processing_ms": processing_ms,
        "template_id": str(template_id) if template_id else None,
        "rewritten_text": rewritten,
        "rewrite_error": error,
    }


@router.post("/dictation/rewrite")
async def rewrite_dictation(body: RewriteRequest, principal: Writer, ctx: Ctx) -> dict[str, Any]:
    """Rewrites a dictated text with one of the user's templates; the text is not stored."""
    if not body.text.strip():
        raise invalid_field("text", "cannot be empty")
    await _count(ctx, principal)
    async with user_tx(ctx.engine, principal.user_id) as conn:
        instruction = (await dictation.get_template(conn, body.template_id))["instruction"]
    rewritten = await dictation.rewrite(ctx, principal.user_id, instruction, body.text)
    return {"template_id": str(body.template_id), "text": rewritten}


@router.get("/dictation/templates")
async def list_dictation_templates(request: Request, principal: Reader, ctx: Ctx) -> dict[str, Any]:
    """The user's templates in their order; the first read seeds the default ones."""
    d = t.dictation_templates.c
    async with user_tx(ctx.engine, principal.user_id) as conn:
        chosen = await product_locale.account_locale(conn, principal.user_id)
        locale = product_locale.resolve(chosen, request.headers.get("accept-language"))
        await dictation.seed_templates(conn, principal.user_id, locale)
        rows = (
            (await conn.execute(select(t.dictation_templates).order_by(d.position, d.created_at, d.id)))
            .mappings()
            .all()
        )
    return {"items": [template_json(row) for row in rows], "next_cursor": None}


@router.post("/dictation/templates", status_code=201)
async def create_dictation_template(body: TemplateCreate, principal: Writer, ctx: Ctx) -> dict[str, Any]:
    """Creates a template; without `position`, it goes last."""
    values = _stripped(body.model_dump())
    d = t.dictation_templates.c
    with refusing("dictation_templates_shortcut_idx", conflict(SHORTCUT_TAKEN, "shortcut_taken")):
        async with user_tx(ctx.engine, principal.user_id) as conn:
            # Serializes the account's creations, so the ceiling holds.
            lock = text("SELECT pg_advisory_xact_lock(hashtext(:key))")
            await conn.execute(lock, {"key": f"dictation_templates:{principal.user_id}"})
            count, last = (await conn.execute(select(func.count(), func.max(d.position)))).one()
            if count >= dictation.MAX_TEMPLATES:
                raise conflict(f"An account holds at most {dictation.MAX_TEMPLATES} templates.")
            if values["position"] is None:
                values["position"] = 0 if last is None else min(last + 1, dictation.MAX_POSITION)
            query = insert(t.dictation_templates).values(owner_id=principal.user_id, **values)
            row = (await conn.execute(query.returning(t.dictation_templates))).mappings().one()
    return template_json(row)


@router.patch("/dictation/templates/{template_id}")
async def update_dictation_template(
    template_id: UUID, body: TemplatePatch, principal: Writer, ctx: Ctx
) -> dict[str, Any]:
    """Changes the fields sent; a null `shortcut` frees the slot."""
    values = body.model_dump(exclude_unset=True)
    if not values:
        raise invalid_field("body", "send at least one field")
    if any(value is None for key, value in values.items() if key != "shortcut"):
        raise invalid_field("body", "only shortcut accepts null")
    values = _stripped(values)
    with refusing("dictation_templates_shortcut_idx", conflict(SHORTCUT_TAKEN, "shortcut_taken")):
        async with user_tx(ctx.engine, principal.user_id) as conn:
            await dictation.get_template(conn, template_id)
            await conn.execute(
                update(t.dictation_templates)
                .where(t.dictation_templates.c.id == template_id)
                .values(**values, updated_at=datetime.now(UTC))
            )
            return template_json(await dictation.get_template(conn, template_id))


@router.delete("/dictation/templates/{template_id}", status_code=204)
async def delete_dictation_template(template_id: UUID, principal: Writer, ctx: Ctx) -> Response:
    """Deletes the template."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        await dictation.get_template(conn, template_id)
        await conn.execute(delete(t.dictation_templates).where(t.dictation_templates.c.id == template_id))
    return Response(status_code=204)
