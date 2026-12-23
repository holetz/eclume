"""Dictation: a short clip becomes text, and the account's templates rewrite it.

Nothing becomes a recording and neither the audio nor the text is stored or logged. Both calls are
request/reply over Redis pub/sub (`eclume_engines.rpc`), which keeps them in memory: the API asks
the GPU worker for the transcription and the CPU worker for the rewrite (it holds the providers'
credentials and egress). A warm-up, sent when a recording starts, has the GPU worker load the model
ahead of the clip. While a game holds the GPU, both are refused here, with a code of their own.
Contract in docs/standards/api/dictation.md.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import func, insert, select, update

from eclume_engines import rpc
from eclume_server.agents.base import GPU_BUSY, PROVIDER_NOT_CONFIGURED, ProviderError
from eclume_server.agents.prompting import REWRITE_SYSTEM, rewrite_prompt
from eclume_server.crypto import SecretDecryptError
from eclume_server.db import tables as t
from eclume_server.db.session import system_tx, user_tx
from eclume_server.health import models_json
from eclume_server.problems import ApiProblemError, unsupported_media_type
from eclume_server.queue import GPU_HEALTH_KEY, transcribe_options
from eclume_server.quotas import agent_limit, effective, gpu_minutes_used, quota_exceeded, refunding, take_agent_request
from eclume_server.recordings import account_language, account_vocabulary
from eclume_server.summaries import load_provider, provider_config, provider_factory, provider_for

if TYPE_CHECKING:
    from collections.abc import Iterator
    from uuid import UUID

    from arq.connections import ArqRedis
    from sqlalchemy.ext.asyncio import AsyncConnection

    from eclume_server.context import AppContext
    from eclume_server.locale import Locale
    from eclume_server.serialize import Row

log = logging.getLogger(__name__)

# The GPU worker's channels (its Redis user is granted `eclume:gpu:dictation*` only) and the CPU worker's.
ASR_CHANNEL = "eclume:gpu:dictation"
WARM_UP_CHANNEL = "eclume:gpu:dictation:warm-up"
REWRITE_CHANNEL = "eclume:rewrite"
# The GPU worker writes it before a restart of its own; with nobody listening and no such key, it is down.
RESTARTING_KEY = "eclume:gpu:restarting"
# A warm-up that met the restart, for the new process: the ASR options alone, no name nor text.
PENDING_WARM_UP_KEY = "eclume:gpu:dictation:warm-up:pending"
PENDING_WARM_UP_TTL_S = 120
# After a warm-up no dictation followed, how long the account's next one is not passed on.
UNUSED_WARM_UP_S = 15 * 60
# The engine that holds a model on the GPU; the others have nothing to load ahead.
MODEL_ENGINE = "whisperx-local"
# The worker's refusal while a game holds the GPU, and the problem's code.
HOST_IN_USE = "host_in_use"
PURPOSE = "dictation"
MAX_TEXT = 20_000
MAX_NAME = 80
MAX_INSTRUCTION = 4000
MAX_POSITION = 10_000
MAX_TEMPLATES = 50
# Rewrites the CPU worker runs together, outside the arq slots.
REWRITE_CONCURRENCY = 4
# A slow local model writes about this many characters a second: past 2,400 of them the setting's 60 s are
# short, and five minutes of speech are 5,000 to 7,500. The ceiling is below the clients' own limit.
REWRITE_CHARS_PER_S = 40
REWRITE_MAX_S = 240.0
# Clips this process holds at once: 27 of five minutes, or hundreds of short ones. One stays for up to 300 s,
# and without a ceiling the requests of a single account would pass the container's memory (768 MiB).
CLIPS_IN_MEMORY = 256 * 1024 * 1024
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


def _dictation_unavailable(detail: str = "No GPU worker can transcribe right now; try again.") -> ApiProblemError:
    return ApiProblemError(503, "dictation_unavailable", detail)


def _host_in_use() -> ApiProblemError:
    return ApiProblemError(503, HOST_IN_USE, "A game is using the machine that transcribes; try again after it.")


@contextlib.contextmanager
def clip_in_memory(ctx: AppContext, size: int) -> Iterator[None]:
    """Count a clip of `size` bytes while the block holds it; refuse the one that would pass the ceiling."""
    if ctx.clip_bytes + size > CLIPS_IN_MEMORY:
        log.warning("dictation refused: %d bytes of clips in memory", ctx.clip_bytes)
        raise _dictation_unavailable("Too many dictations are waiting; try again.")
    ctx.clip_bytes += size
    try:
        yield
    finally:
        ctx.clip_bytes -= size


def _rewrite_unavailable() -> ApiProblemError:
    return ApiProblemError(503, "rewrite_unavailable", "No provider can rewrite right now.")


def _rewrite_failed() -> ApiProblemError:
    return ApiProblemError(502, "rewrite_failed", "The provider failed to rewrite the text.")


async def _asr_problem(ctx: AppContext, error_code: str | None = None) -> ApiProblemError:
    if error_code == "audio_decode_failed":
        return unsupported_media_type("The audio does not open.")
    if error_code == "audio_too_long":
        return ApiProblemError(422, "audio_too_long", "The clip is longer than 5 minutes.")
    # A game that opens takes the memory first, then the worker: any other failure during one is its doing.
    if error_code == HOST_IN_USE or await ctx.queue.hold():
        return _host_in_use()
    return _dictation_unavailable()


async def asr_options(ctx: AppContext, owner_id: UUID, *, vocabulary: bool = True) -> dict[str, Any]:
    """The GPU request options: the platform's ASR, the account's language and, for a clip, its vocabulary."""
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
        extra = {"vocabulary": await account_vocabulary(conn, owner_id)} if vocabulary else {}
    return {key: options[key] for key in _ASR_OPTIONS} | extra


async def transcribe(ctx: AppContext, owner_id: UUID, audio: bytes) -> dict[str, Any]:
    """Ask the GPU worker for the text of the clip: its reply `{text, language, duration_ms}`.

    Refused at once while a game holds the GPU. The wait covers a model that is loading and a worker that
    is restarting; one that is down fails at once, and one that dies with the request, once its heartbeat
    expires or its next process says it does not have the clip.
    """
    options = await asr_options(ctx, owner_id)
    if await ctx.queue.hold():
        raise _host_in_use()
    redis = ctx.queue.pool
    try:
        reply = await rpc.call(
            redis,
            ASR_CHANNEL,
            {"options": options},
            audio,
            timeout=ctx.settings.dictation_asr_timeout_s,
            returning=functools.partial(_exists, redis, RESTARTING_KEY),
            alive=functools.partial(_exists, redis, GPU_HEALTH_KEY),
            sending=ctx.sending_clips,
        )
    except (rpc.NoListenerError, rpc.ReplyTimeoutError) as exc:
        log.warning("dictation unavailable: %s", exc)
        raise await _asr_problem(ctx) from exc
    if not reply.get("ok"):
        raise await _asr_problem(ctx, reply.get("error_code"))
    await redis.delete(_unused_warm_up_key(owner_id))
    return reply


async def _exists(redis: ArqRedis, key: str) -> bool:
    return bool(await redis.exists(key))


def _unused_warm_up_key(owner_id: UUID) -> str:
    return f"eclume:dictation:warmed:{owner_id}"


async def warm_up(ctx: AppContext, owner_id: UUID) -> Literal["ready", "loading", "unavailable", "on_hold"]:
    """Have the GPU worker load the model for the clip being recorded, or keep it; return its state now.

    Refuses an account out of its GPU minutes, as the dictation would. An account whose last warm-up no
    dictation followed is answered without passing this one on, so it cannot keep the GPU busy.
    """
    options = await asr_options(ctx, owner_id, vocabulary=False)
    if await ctx.queue.hold():
        return "on_hold"
    redis = ctx.queue.pool
    beat = await ctx.queue.gpu_health()
    if beat is None and not await _exists(redis, RESTARTING_KEY):
        return "unavailable"
    if options["engine"] != MODEL_ENGINE or (beat is not None and beat.get("engine") != MODEL_ENGINE):
        return "ready"
    if await redis.set(_unused_warm_up_key(owner_id), 1, nx=True, ex=UNUSED_WARM_UP_S):
        # Also with the model loaded: idle now, it would be unloaded while the person speaks.
        await _pass_on_warm_up(redis, options)
    return "ready" if any(model["kind"] == "asr" for model in models_json(beat)) else "loading"


async def _pass_on_warm_up(redis: ArqRedis, options: dict[str, Any]) -> None:
    header = {"options": options}
    if await rpc.notify(redis, WARM_UP_CHANNEL, header) or not await _exists(redis, RESTARTING_KEY):
        # Heard, or a worker from before the warm-up: the dictation loads the model itself.
        return
    await redis.set(PENDING_WARM_UP_KEY, json.dumps(options), ex=PENDING_WARM_UP_TTL_S)
    if await rpc.notify(redis, WARM_UP_CHANNEL, header):
        # The new process looked for the key before it was there, and heard this instead.
        await redis.delete(PENDING_WARM_UP_KEY)


def rewrite_wait(setting: float, text: str) -> float:
    """How long to wait for the rewrite of `text`: the setting, or more for a long one."""
    return max(setting, min(len(text) / REWRITE_CHARS_PER_S, REWRITE_MAX_S))


async def rewrite(ctx: AppContext, owner_id: UUID, instruction: str, text: str) -> str:
    """Rewrite `text` by the instruction, counting one agent request (refunded when it fails)."""
    redis = ctx.queue.pool
    async with user_tx(ctx.engine, owner_id) as conn:
        if await provider_for(conn, PURPOSE) is None:
            raise _rewrite_unavailable()
        quota = await agent_limit(conn, owner_id)
    async with refunding(redis, owner_id) as charge:
        charge.token = await take_agent_request(redis, owner_id, quota)  # never inside the transaction
        wait = rewrite_wait(ctx.settings.dictation_rewrite_timeout_s, text)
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
