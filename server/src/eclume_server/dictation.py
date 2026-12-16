"""Dictation: a short clip becomes text, and the account's templates rewrite it.

Nothing becomes a recording and neither the audio nor the text is stored or logged. Both calls are
request/reply over Redis pub/sub (`eclume_engines.rpc`), which keeps them in memory: the API asks
the GPU worker for the transcription and the CPU worker for the rewrite (it holds the providers'
credentials and egress). Contract in docs/standards/api/dictation.md.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, insert, select, update

from eclume_engines import rpc
from eclume_server.agents.base import GPU_BUSY, PROVIDER_NOT_CONFIGURED, ProviderError
from eclume_server.agents.prompting import REWRITE_SYSTEM, rewrite_prompt
from eclume_server.crypto import SecretDecryptError
from eclume_server.db import tables as t
from eclume_server.db.session import system_tx, user_tx
from eclume_server.problems import ApiProblemError, unsupported_media_type
from eclume_server.queue import transcribe_options
from eclume_server.quotas import agent_limit, effective, gpu_minutes_used, quota_exceeded, refunding, take_agent_request
from eclume_server.recordings import account_language, account_vocabulary
from eclume_server.summaries import load_provider, provider_config, provider_factory, provider_for

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncConnection

    from eclume_server.context import AppContext
    from eclume_server.locale import Locale
    from eclume_server.serialize import Row

log = logging.getLogger(__name__)

# The GPU worker's channel (its Redis user is granted this one only) and the CPU worker's.
ASR_CHANNEL = "eclume:gpu:dictation"
REWRITE_CHANNEL = "eclume:rewrite"
PURPOSE = "dictation"
MAX_TEXT = 20_000
MAX_NAME = 80
MAX_INSTRUCTION = 4000
MAX_POSITION = 10_000
MAX_TEMPLATES = 50
# Rewrites the CPU worker runs together, outside the arq slots.
REWRITE_CONCURRENCY = 4
# The worker gives up a little before the API stops waiting, so the failure arrives with its code.
REPLY_MARGIN_S = 2.0
# How long a stopping worker waits for the rewrites in flight.
DRAIN_S = 20.0
_ASR_OPTIONS = ("engine", "language", "model", "compute_type", "endpoint_url")

# The templates an account receives, as `(name, instruction, shortcut)`, by product locale.
DEFAULT_TEMPLATES: dict[str, tuple[tuple[str, str, int], ...]] = {
    "en": (
        (
            "Corporate e-mail",
            "Rewrite it as a corporate e-mail: greeting, clear and courteous body, and sign-off. Do not invent facts.",
            2,
        ),
        (
            "Prompt for an LLM",
            (
                "Rewrite it as a clear prompt for a language model: goal, context, constraints and expected "
                "format. Do not invent requirements."
            ),
            3,
        ),
    ),
    "pt-BR": (
        (
            "E-mail corporativo",
            "Reescreva como um e-mail corporativo: saudação, texto claro e cordial e despedida. Não invente fatos.",
            2,
        ),
        (
            "Prompt para uma LLM",
            (
                "Reescreva como um prompt claro para um modelo de linguagem: objetivo, contexto, restrições e "
                "formato esperado. Não invente requisitos."
            ),
            3,
        ),
    ),
}


async def seed_templates(conn: AsyncConnection, owner_id: UUID, locale: Locale) -> None:
    """Give the account the default templates, once in its life; a shortcut already taken is left empty."""
    u = t.users.c
    first = await conn.execute(
        update(t.users)
        .where(u.id == owner_id, u.dictation_seeded_at.is_(None))
        .values(dictation_seeded_at=func.now())
        .returning(u.id)
    )
    if first.first() is None:
        return
    d = t.dictation_templates.c
    rows = (await conn.execute(select(d.shortcut, d.position))).all()
    taken = {row.shortcut for row in rows}
    position = max((row.position + 1 for row in rows), default=0)
    for offset, (name, instruction, shortcut) in enumerate(DEFAULT_TEMPLATES[locale]):
        await conn.execute(
            insert(t.dictation_templates).values(
                owner_id=owner_id,
                name=name,
                instruction=instruction,
                shortcut=None if shortcut in taken else shortcut,
                position=min(position + offset, MAX_POSITION),
            )
        )


async def get_template(conn: AsyncConnection, template_id: UUID) -> Row:
    """The user's template, or 404 (under RLS another account's does not exist)."""
    query = select(t.dictation_templates).where(t.dictation_templates.c.id == template_id)
    row = (await conn.execute(query)).mappings().first()
    if row is None:
        raise ApiProblemError(404, "not_found", "Template does not exist or is not accessible.")
    return row


def _dictation_unavailable() -> ApiProblemError:
    return ApiProblemError(503, "dictation_unavailable", "No GPU worker can transcribe right now; try again.")


def _rewrite_unavailable() -> ApiProblemError:
    return ApiProblemError(503, "rewrite_unavailable", "No provider can rewrite right now.")


def _rewrite_failed() -> ApiProblemError:
    return ApiProblemError(502, "rewrite_failed", "The provider failed to rewrite the text.")


def _asr_problem(error_code: str | None) -> ApiProblemError:
    if error_code == "audio_decode_failed":
        return unsupported_media_type("The audio does not open.")
    if error_code == "audio_too_long":
        return ApiProblemError(422, "audio_too_long", "The clip is longer than 120 seconds.")
    return _dictation_unavailable()


async def asr_options(ctx: AppContext, owner_id: UUID) -> dict[str, Any]:
    """The GPU request options: the platform's ASR, the account's language and its vocabulary."""
    async with user_tx(ctx.engine, owner_id) as conn:
        limit = (await effective(conn, owner_id))["gpu_minutes_24h"]
        if limit is not None:
            used = await gpu_minutes_used(conn, owner_id)
            if used >= limit:
                raise quota_exceeded("gpu_minutes_24h", limit, used)
        platform = (
            (
                await conn.execute(
                    select(
                        t.platform_settings.c.asr,
                        t.platform_settings.c.diarization,
                        t.platform_settings.c.preprocessing,
                        t.platform_settings.c.voice_identification,
                    )
                )
            )
            .mappings()
            .one()
        )
        options = transcribe_options(platform, await account_language(conn, owner_id))
        vocabulary = await account_vocabulary(conn, owner_id)
    return {key: options[key] for key in _ASR_OPTIONS} | {"vocabulary": vocabulary}


async def transcribe(ctx: AppContext, options: dict[str, Any], audio: bytes) -> dict[str, Any]:
    """Ask the GPU worker for the text of the clip: its reply `{text, language, duration_ms}`."""
    try:
        reply = await rpc.call(
            ctx.queue.pool, ASR_CHANNEL, {"options": options}, audio, timeout=ctx.settings.dictation_asr_timeout_s
        )
    except (rpc.NoListenerError, rpc.ReplyTimeoutError) as exc:
        log.warning("dictation unavailable: %s", exc)
        raise _dictation_unavailable() from exc
    if not reply.get("ok"):
        raise _asr_problem(reply.get("error_code"))
    return reply


async def rewrite(ctx: AppContext, owner_id: UUID, instruction: str, text: str) -> str:
    """Rewrite `text` by the instruction, counting one agent request (refunded when it fails)."""
    redis = ctx.queue.pool
    async with user_tx(ctx.engine, owner_id) as conn:
        if await provider_for(conn, PURPOSE) is None:
            raise _rewrite_unavailable()
        quota = await agent_limit(conn, owner_id)
    async with refunding(redis, owner_id) as charge:
        charge.token = await take_agent_request(redis, owner_id, quota)  # never inside the transaction
        wait = ctx.settings.dictation_rewrite_timeout_s
        header = {"instruction": instruction, "timeout_s": max(wait - REPLY_MARGIN_S, wait / 2)}
        try:
            reply = await rpc.call(redis, REWRITE_CHANNEL, header, text.encode(), timeout=wait)
        except (rpc.NoListenerError, rpc.ReplyTimeoutError) as exc:
            log.warning("rewrite unavailable: %s", exc)
            raise _rewrite_unavailable() from exc
        if not reply.get("ok"):
            unavailable = reply.get("error_code") in {PROVIDER_NOT_CONFIGURED, GPU_BUSY}
            raise _rewrite_unavailable() if unavailable else _rewrite_failed()
    return reply["text"]


# --- the CPU worker's side -------------------------------------------------------------------------


async def handle_rewrite(ctx: dict[str, Any], header: dict[str, Any], body: bytes) -> dict[str, Any]:
    """Answer one rewrite: `{ok, text}` or `{ok: false, error_code}`. Neither text goes to the log."""
    try:
        async with system_tx(ctx["engine"]) as conn:
            public = await provider_for(conn, PURPOSE)
            row, platform_key = (None, None) if public is None else await load_provider(conn, public["id"])
        if row is None:
            return {"ok": False, "error_code": PROVIDER_NOT_CONFIGURED}
        provider = provider_factory(ctx)(provider_config(ctx["settings"], row, platform_key))
        async with asyncio.timeout(header["timeout_s"]):
            completion = await provider.complete(REWRITE_SYSTEM, rewrite_prompt(header["instruction"], body.decode()))
    except SecretDecryptError:
        return _failed(PROVIDER_NOT_CONFIGURED)
    except ProviderError as exc:
        return _failed(exc.code)
    except TimeoutError:
        return _failed("provider_timeout")
    except Exception as exc:  # noqa: BLE001 — the caller waits for a reply; the message may carry user text
        return _failed("internal_error", type(exc).__name__)
    text = completion.text.strip()
    return {"ok": True, "text": text} if text else _failed("provider_bad_output")


def _failed(code: str, kind: str = "") -> dict[str, Any]:
    log.warning("rewrite failed: %s %s", code, kind)
    return {"ok": False, "error_code": code}


class RewriteListener:
    """The CPU worker's subscription to the rewrite channel, beside its arq slots."""

    def __init__(self, ctx: dict[str, Any]) -> None:
        """Subscribe with the worker's `redis`, `engine` and `settings`."""
        self._stop = asyncio.Event()
        self._task = asyncio.create_task(
            rpc.serve(
                ctx["redis"],
                REWRITE_CHANNEL,
                functools.partial(handle_rewrite, ctx),
                concurrency=REWRITE_CONCURRENCY,
                stop=self._stop,
            )
        )

    async def close(self) -> None:
        """Stop listening and wait for the rewrites in flight, up to `DRAIN_S`."""
        self._stop.set()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._task, DRAIN_S)
