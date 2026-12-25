"""The arq (Redis) queue of the job contract: enqueue `transcribe` and read the GPU worker's progress.

Contract in docs/standards/api/jobs-transcricao.md.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from arq import create_pool
from arq.connections import ArqRedis, RedisSettings
from arq.constants import in_progress_key_prefix, job_key_prefix, result_key_prefix
from arq.jobs import serialize_job
from redis.asyncio import ConnectionPool
from redis.exceptions import RedisError

from eclume_engines.fila import desserializar
from eclume_server import quotas
from eclume_server.redis_answers import ask

if TYPE_CHECKING:
    from collections.abc import Awaitable, Sequence
    from uuid import UUID

log = logging.getLogger(__name__)

GPU_QUEUE = "eclume:gpu"
# Ingestion, GPU worker failures, purges and crons: it shares no slot with an agent call.
DEFAULT_QUEUE = "eclume:default"
# Agent jobs (agenda type, fields, summary, chats and previews), in the agent worker.
AGENT_QUEUE = "eclume:agents"
# The GPU worker heartbeat (a hash with a TTL), read by the admin panel's health.
GPU_HEALTH_KEY = "eclume:gpu:health"
# `updated_at` of the last heartbeat seen, written by the `reap_stalled_jobs` cron: the "down since".
GPU_LAST_SEEN_KEY = "eclume:gpu:last_seen"
DEFAULT_LANGUAGE = "pt"
AUTO_LANGUAGE = "auto"

# GPU worker stages → contract v1 `Job.stage`.
_STAGES = {
    "download": "asr",
    "preprocess": "preprocessing",
    "asr": "asr",
    "align": "alignment",
    "diarize": "diarization",
    "embed": "embeddings",
    "upload": "finalizing",
}


def transcribe_job_id(recording_id: UUID | str, revision: int) -> str:
    """The `transcribe` `_job_id`: one per recording and revision."""
    return f"transcribe:{recording_id}:{revision}"


def step_job_id(job: str, recording_id: UUID | str, revision: int) -> str:
    """The `_job_id` of a pipeline step (`fill_fields`, `detect_agenda_type`): one per revision."""
    return f"{job}:{recording_id}:{revision}"


def summarize_job_id(summary_id: UUID | str) -> str:
    """The `summarize` `_job_id`: one per summary."""
    return f"summarize:{summary_id}"


def summary_chat_job_id(message_id: UUID | str) -> str:
    """The `summary_chat` `_job_id`: one per chat reply."""
    return f"summary_chat:{message_id}"


def split_job_id(split_id: UUID | str) -> str:
    """`_job_id` of a recording split (`split_recording`): one job per split."""
    return f"split:{split_id}"


# Cancellation request of a `transcribe`, which the GPU worker checks (cooperative).
CANCEL_TTL_S = 7 * 24 * 3600


def cancel_key(recording_id: UUID | str, revision: int) -> str:
    """Key that asks the GPU worker to stop the revision's `transcribe`."""
    return f"eclume:cancel:{recording_id}:{revision}"


def progress_key(recording_id: UUID | str) -> str:
    """Progress hash the GPU worker writes."""
    return f"eclume:progress:{recording_id}"


def return_revision(job: str, recording_id: UUID | str, job_id: str | None) -> int | None:
    """The revision of the `_job_id` `{job}:{recording_id}:{revision}` of a GPU worker return job.

    `None` when the id does not have that shape (an old worker, a random arq id): the old rule
    holds, the recording's most recent job.
    """
    prefix = f"{job}:{recording_id}:"
    if not job_id or not job_id.startswith(prefix):
        return None
    tail = job_id.removeprefix(prefix)
    if not tail.isdigit() or int(tail) < 1:
        return None
    return int(tail)


def progress_of_revision(raw: dict[str, str] | None, revision: int) -> dict[str, str] | None:
    """The progress hash, if it belongs to the revision; a hash without `revision` (an old worker) counts."""
    if not raw or raw.get("revision", str(revision)) != str(revision):
        return None
    return raw


def _speaker_limits(
    diarization: dict[str, Any], speakers: tuple[int | None, int | None] | None
) -> tuple[int | None, int | None]:
    """The requested `(min, max)` with each empty side filled from the platform limits.

    If filling would invert the pair (min above max), the explicit side wins and the filled one is dropped.
    """
    platform = (diarization.get("min_speakers"), diarization.get("max_speakers"))
    if speakers is None:
        return platform
    low, high = speakers
    if low is not None and high is not None:
        return low, high
    if low is None:
        low = platform[0]
        return (None if low is not None and high is not None and low > high else low), high
    high = platform[1]
    return low, (None if high is not None and low > high else high)


def decoder_recovers(asr: dict[str, Any]) -> bool:
    """Whether the configured decoding re-decodes a chunk whose output collapses (#471's sequential mode).

    The single seam between the people-name hotwords and the decoding mode: batched decoding has no check
    that catches a chunk a bad hotword wiped out.
    """
    return asr.get("decoding") == "sequential"


def people_hotwords(asr: dict[str, Any]) -> bool:
    """The effective `asr.people_hotwords`: `on` always, `off` never, `auto` (or absent) with a recovering decoder."""
    mode = asr.get("people_hotwords") or "auto"
    return mode == "on" or (mode == "auto" and decoder_recovers(asr))


def transcribe_options(
    platform: Any,  # noqa: ANN401 — a platform_settings row
    language: str | None,
    *,
    keep_samples: bool = True,
    speakers: tuple[int | None, int | None] | None = None,
) -> dict[str, Any]:
    """The `transcribe` `options`, from the platform and account settings; the worker does not read the database.

    `speakers` is the `(min, max)` pair of speakers that overrides the admin limits (the note and the request);
    an empty side of the pair keeps the platform limit.
    """
    asr = platform["asr"]
    diarization = platform["diarization"]
    low, high = _speaker_limits(diarization, speakers)
    chosen = language or asr.get("default_language") or DEFAULT_LANGUAGE
    return {
        # ASR receives the language without a region (`pt-BR` → `pt`); `auto` becomes `null`, and the engine detects.
        "language": None if chosen == AUTO_LANGUAGE else chosen.split("-", 1)[0],
        "min_speakers": low,
        "max_speakers": high,
        "engine": asr["engine"],
        "model": asr["model"],
        "compute_type": asr["compute_type"],
        "batch_size": asr.get("batch_size"),
        "fallback_model": asr.get("fallback_model"),
        "endpoint_url": asr.get("endpoint_url"),
        # The ASR decoding mode; an old worker ignores it, and a missing key decodes batched.
        "decoding": asr.get("decoding"),
        # Whether the payload carries the account's people names as hotwords; traceable per job, and a job
        # queued without the key keeps sending them (`recordings.transcribe_payload`).
        "people_hotwords": people_hotwords(asr),
        "diarize": bool(diarization.get("enabled")),
        "diarization_model": diarization.get("model"),
        # Voiceprint only with voice identification turned on for the platform and the account keeping
        # samples (LGPD).
        "embeddings": keep_samples and bool(platform["voice_identification"].get("enabled")),
        # The audio processing before ASR; an old worker ignores the key.
        "preprocess": platform["preprocessing"],
    }


# arq's `enqueue_job` (0.28) in one command: nothing if the job or its result exists, else the job and its place.
_ENQUEUE = """
if redis.call('EXISTS', KEYS[1], KEYS[2]) > 0 then return 0 end
redis.call('PSETEX', KEYS[1], ARGV[1], ARGV[2])
redis.call('ZADD', KEYS[3], ARGV[3], ARGV[4])
return 1
"""


async def enqueue(
    redis: ArqRedis,
    function: str,
    *args: Any,  # noqa: ANN401
    job_id: str,
    queue: str,
    defer_s: int = 0,
) -> bool:
    """`ArqRedis.enqueue_job` for a request, which ends when Redis goes silent; False if the job was already there.

    arq's own takes a `WATCH` and three replies: silent in the middle it waits with no limit, and a connection lost
    at the `EXEC` passes for a job already there. Raises `RedisError` within `REDIS_TIMEOUT_S` of the last reply; the
    job may still have landed, and the `job_id` keeps a second enqueue from doubling it.
    """
    now_ms = int(time.time() * 1000)
    job = serialize_job(function, args, {}, None, now_ms, serializer=redis.job_serializer)
    keys = (job_key_prefix + job_id, result_key_prefix + job_id, queue)
    values = (defer_s * 1000 + redis.expires_extra_ms, job, now_ms + defer_s * 1000, job_id)
    return bool(await ask(redis, quotas.REDIS_TIMEOUT_S, "EVAL", _ENQUEUE, len(keys), *keys, *values))


# The state of a request the agent worker answers (a hash), its place among the account's open ones, and its job.
_OPEN_AND_ENQUEUE = """
redis.call('HSET', KEYS[1], unpack(ARGV, 8))
redis.call('EXPIRE', KEYS[1], ARGV[1])
redis.call('ZADD', KEYS[2], ARGV[2], ARGV[3])
redis.call('EXPIRE', KEYS[2], ARGV[1])
redis.call('PSETEX', KEYS[3], ARGV[4], ARGV[5])
redis.call('ZADD', KEYS[4], ARGV[6], ARGV[7])
"""


async def open_and_enqueue(  # noqa: PLR0913 — the request's two keys and its job, all named
    redis: ArqRedis,
    function: str,
    request_id: UUID,
    *,
    state_key: str,
    open_key: str,
    ttl_s: int,
    state: dict[str, str],
    job_id: str,
) -> None:
    """Write a request's state, count it as open and enqueue its job, all in one command.

    Raises `RedisError` within `REDIS_TIMEOUT_S` of the last reply. Either the three happened or none did, so a
    failure never leaves an entry that holds one of the account's open places and that no job will close.
    """
    now = time.time()
    job = serialize_job(function, (str(request_id),), {}, None, int(now * 1000), serializer=redis.job_serializer)
    keys = (state_key, open_key, job_key_prefix + job_id, AGENT_QUEUE)
    fields = [item for pair in state.items() for item in pair]
    # The open set is scored in seconds; arq's queue, in milliseconds.
    values = (ttl_s, now, str(request_id), redis.expires_extra_ms, job, int(now * 1000), job_id)
    await ask(redis, quotas.REDIS_TIMEOUT_S, "EVAL", _OPEN_AND_ENQUEUE, len(keys), *keys, *values, *fields)


async def enqueue_summary(pool: ArqRedis, summary_id: UUID | str) -> None:
    """Enqueue a summary's `summarize` on the agent worker's queue."""
    await enqueue(pool, "summarize", str(summary_id), job_id=summarize_job_id(summary_id), queue=AGENT_QUEUE)


async def enqueue_split(pool: ArqRedis, split_id: UUID | str) -> None:
    """Enqueue a split's `split_recording` on the CPU worker's queue."""
    await enqueue(pool, "split_recording", str(split_id), job_id=split_job_id(split_id), queue=DEFAULT_QUEUE)


async def resume_chains(redis: ArqRedis, released: Sequence[tuple[UUID, int]]) -> None:
    """Enqueue the agent chain of each `(recording, revision)` a commit released; never raises.

    The commit is done, so a silent Redis costs one wait and no error: the `resume_pipelines` cron puts back
    the chains left out.
    """
    try:
        for recording_id, revision in released:
            job_id = step_job_id("detect_agenda_type", recording_id, revision)
            await enqueue(redis, "detect_agenda_type", str(recording_id), revision, job_id=job_id, queue=AGENT_QUEUE)
    except (RedisError, OSError) as exc:
        log.warning("%d released chain(s) not all enqueued, Redis did not answer: %r", len(released), exc)


def job_progress(raw: dict[str, str] | None) -> tuple[str | None, float] | None:
    """`(stage, progress from 0 to 1)` of the progress hash, or `None` if the worker has not started yet."""
    if not raw:
        return None
    try:
        pct = float(raw.get("pct", 0))
    except ValueError:
        pct = 0.0
    return _STAGES.get(raw.get("stage", "")), max(0.0, min(pct, 100.0)) / 100


class LiveDataUnavailable(Exception):  # noqa: N818 — a signal: the answer goes on without the live data
    """Redis did not answer a read that only adds live data (progress, queue wait) to what the database has."""


class RedisBudget:
    """One time limit shared by the Redis waits of a response; the database time between them does not count."""

    def __init__(self, limit_s: float) -> None:
        """Start with the whole limit."""
        self._left = limit_s

    async def wait[T](self, reply: Awaitable[T]) -> T:
        """Await a Redis reply within what is left of the limit; `LiveDataUnavailable` if it fails or does not come."""
        started = time.monotonic()
        try:
            async with asyncio.timeout(self._left):
                return await reply
        except (RedisError, OSError, TimeoutError) as exc:
            raise LiveDataUnavailable from exc
        finally:
            self._left = max(0.0, self._left - (time.monotonic() - started))


class _AbortsCutWrite:
    """Drop the socket of a write that was cut short, by the silence limit or by a cancellation.

    redis-py only closes it, and a close waits for the buffered bytes to leave: a Redis that stopped reading would
    keep the socket open, outside the pool's count.
    """

    async def _send_packed_command(self, command: Any) -> None:  # noqa: ANN401
        try:
            await super()._send_packed_command(command)  # type: ignore[misc]
        except asyncio.CancelledError:
            self._writer.transport.abort()  # type: ignore[attr-defined]
            raise


class _ApiPool(ConnectionPool):
    """redis-py's pool, connecting outside its lock: behind it, every request would queue behind a silent handshake."""

    async def get_connection(self, command_name: Any = None, *keys: Any, **options: Any) -> Any:  # noqa: ANN401, ARG002
        connection = self.get_available_connection()
        try:
            await self.ensure_connection(connection)
        except BaseException:
            await self.release(connection)
            raise
        return connection


async def _limit_silence(redis: ArqRedis, limit_s: float) -> None:
    """Give up on any reply or write of `redis` that takes more than `limit_s`, the handshake's included.

    It is a limit on each one, not on a conversation: a Redis that is slow and answers is not cut.
    """
    old = redis.connection_pool
    options = old.connection_kwargs | {"socket_timeout": limit_s, "socket_connect_timeout": limit_s}
    connection_class = type("_ApiConnection", (_AbortsCutWrite, old.connection_class), {})
    redis.connection_pool = _ApiPool(connection_class=connection_class, max_connections=old.max_connections, **options)
    await old.disconnect()


class Queue:
    """The arq pool shared by the API."""

    def __init__(self, pool: ArqRedis) -> None:
        """Wrap an already open pool."""
        self.pool = pool

    @classmethod
    async def connect(cls, redis_url: str) -> Queue:
        """Open the pool from the Redis URL."""
        # Phase A of the pickle-free queue (holetz/eclume#94): reads JSON and pickle without globals; writes pickle.
        pool = await create_pool(
            RedisSettings.from_dsn(redis_url), default_queue_name=DEFAULT_QUEUE, job_deserializer=desserializar
        )
        # Somebody is waiting on every call of this pool (the workers' pool is arq's own, and waits an outage out).
        await _limit_silence(pool, quotas.REDIS_TIMEOUT_S)
        return cls(pool)

    async def close(self) -> None:
        """Close the pool."""
        await self.pool.aclose()

    async def enqueue_summarize(self, summary_id: UUID) -> None:
        """Enqueue `summarize` on the agent worker; one job per summary."""
        await enqueue_summary(self.pool, summary_id)

    async def enqueue_summary_chat(self, message_id: UUID) -> None:
        """Enqueue `summary_chat` on the agent worker; one job per chat reply."""
        await enqueue(
            self.pool, "summary_chat", str(message_id), job_id=summary_chat_job_id(message_id), queue=AGENT_QUEUE
        )

    async def resume_chains(self, released: Sequence[tuple[UUID, int]]) -> None:
        """Enqueue the chains a commit released; never raises (`resume_chains` of this module)."""
        await resume_chains(self.pool, released)

    async def request_cancel(self, jobs: list[tuple[UUID, int]]) -> None:
        """Ask the GPU worker to stop the `transcribe` jobs of `(recording, revision)`; never raises.

        It comes after the commit that cancelled or deleted them, so a Redis that fails or goes silent for
        `REDIS_TIMEOUT_S` only costs GPU time: the worker finishes and the late result is discarded.
        """
        if not jobs:
            return
        # One command for all of them: the time to give up does not grow with the jobs.
        keys = [cancel_key(recording_id, revision) for recording_id, revision in jobs]
        script = "for _, key in ipairs(KEYS) do redis.call('SET', key, '1', 'EX', ARGV[1]) end"
        try:
            await ask(self.pool, quotas.REDIS_TIMEOUT_S, "EVAL", script, len(keys), *keys, CANCEL_TTL_S)
        except (RedisError, OSError) as exc:
            log.warning("%d transcription(s) not asked to stop, Redis did not answer: %r", len(jobs), exc)

    async def enqueue_purge_embedding_objects(self, owner_id: UUID | None = None) -> None:
        """Enqueue on the CPU worker the removal of the `speaker_embeddings.json` of the platform, or of one account only.

        It comes after the commit that switched voices off, so it never raises: the weekly `reconcile_storage`
        removes the files this job would have.
        """
        args = (str(owner_id),) if owner_id is not None else ()
        try:
            await enqueue(self.pool, "purge_embedding_objects", *args, job_id=uuid4().hex, queue=DEFAULT_QUEUE)
        except (RedisError, OSError) as exc:
            log.warning("embedding files not all removed now, Redis did not answer: %r", exc)

    async def enqueue_split(self, split_id: UUID) -> None:
        """Enqueue `split_recording` on the CPU worker; one job per split; never raises.

        It comes after the commit that stored the split, which `resume_pipelines` enqueues if this does not.
        """
        try:
            await enqueue_split(self.pool, split_id)
        except (RedisError, OSError) as exc:
            log.warning("split %s not enqueued, Redis did not answer: %r", split_id, exc)

    async def raw_progress(self, recording_ids: list[UUID]) -> dict[UUID, dict[str, str]]:
        """Progress hashes published by the GPU worker, per recording (only those present)."""
        if not recording_ids:
            return {}
        pipe = self.pool.pipeline(transaction=False)
        for recording_id in recording_ids:
            pipe.hgetall(progress_key(recording_id))
        raw = await pipe.execute()
        return {
            recording_id: _decode(values) for recording_id, values in zip(recording_ids, raw, strict=True) if values
        }

    async def progress(self, open_jobs: dict[UUID, int]) -> dict[UUID, tuple[str | None, float]]:
        """Progress published by the GPU worker, per recording, only that of the open job's revision."""
        raw = await self.raw_progress(list(open_jobs))
        return {
            recording_id: parsed
            for recording_id, values in raw.items()
            if (parsed := job_progress(progress_of_revision(values, open_jobs[recording_id])))
        }

    async def depth(self, queue_name: str) -> tuple[int, int]:
        """`(queued, running)` of an arq queue: the zset holds both until the job finishes."""
        job_ids = await self.pool.zrange(queue_name, 0, -1)
        if not job_ids:
            return 0, 0
        pipe = self.pool.pipeline(transaction=False)
        for job_id in job_ids:
            pipe.exists(in_progress_key_prefix + job_id.decode())
        running = sum(await pipe.execute())
        return len(job_ids) - running, running

    async def gpu_health(self) -> dict[str, str] | None:
        """The GPU worker's last heartbeat, or `None` if it expired (worker stopped for more than 45 s)."""
        values = await self.pool.hgetall(GPU_HEALTH_KEY)
        return _decode(values) if values else None


def _decode(values: dict[bytes, bytes]) -> dict[str, str]:
    return {k.decode(): v.decode() for k, v in values.items()}
