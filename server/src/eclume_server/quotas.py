"""Per-account quotas: the effective quota (the account's override over the default), the usage and the checks.

The default quotas live in `platform_settings.quotas`; `users.quotas` keeps only the fields the
account overrides. `null` is "no limit". GPU minutes and agent requests count over a rolling 24 h
window: the minutes by the charge of the dispatched jobs (`transcription_jobs.dispatched_at`; the
settled `charged_ms`, else the recording's duration),
the requests in a per-account sorted set in Redis (`eclume:quota:agent:{owner}`), trimmed on every
read. Contract in docs/standards/code/server-nucleo.md (`§Upload e áudio`) and server-agentes.md.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from redis.exceptions import RedisError
from sqlalchemy import func, select

from eclume_server.db import tables as t
from eclume_server.problems import ApiProblemError, rate_limited
from eclume_server.redis_answers import ask, silence_limit

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
    from uuid import UUID

    from arq.connections import ArqRedis
    from sqlalchemy.ext.asyncio import AsyncConnection

FIELDS = ("storage_bytes", "file_bytes", "open_uploads", "gpu_minutes_24h", "agent_requests_24h")
WINDOW_S = 24 * 3600
_log = logging.getLogger(__name__)
# Queued or running summaries per account: each one occupies the agent.
MAX_OPEN_SUMMARIES = 3
# How long a request waits for Redis to answer: the quota counter, and every reply and write on the API's pool
# (`queue.Queue.connect`; the workers' pool has no limit of its own). The wait never happens inside a database
# transaction: a hung Redis must not hold the API's connections.
REDIS_TIMEOUT_S = 2.0
# The refund of a take whose reply was lost, and the refund of a failed request: shorter, it only tidies up.
REFUND_TIMEOUT_S = 1.0
# How long a refund that did not finish within `REFUND_TIMEOUT_S` keeps trying in the background.
LATE_REFUND_TIMEOUT_S = 30.0
LATE_REFUND_PAUSE_S = 1.0
_late_refunds: set[asyncio.Future[None]] = set()


def quota_exceeded(quota: str, limit: int, used: int) -> ApiProblemError:
    """403 — the account went over a quota; `quota`, `limit` and `used` say which and by how much."""
    return ApiProblemError(
        403,
        "quota_exceeded",
        f"The account's {quota} quota is {limit} and usage would reach {used}.",
        extra={"quota": quota, "limit": limit, "used": used},
    )


def counter_unavailable() -> ApiProblemError:
    """500 `internal_error` — the quota counter in Redis did not answer; the request is refused, never let through."""
    return ApiProblemError(500, "internal_error", "The agent-request counter did not answer; try again.")


def merge(default: dict[str, Any], override: dict[str, Any] | None) -> dict[str, int | None]:
    """Effective quota: the account's override, field by field, over the platform default."""
    override = override or {}
    return {field: override[field] if field in override else default.get(field) for field in FIELDS}


async def effective(conn: AsyncConnection, owner_id: UUID) -> dict[str, int | None]:
    """The account's effective quota (reads `platform_settings` and `users`)."""
    default = (await conn.execute(select(t.platform_settings.c.quotas))).scalar_one()
    override = (await conn.execute(select(t.users.c.quotas).where(t.users.c.id == owner_id))).scalar()
    return merge(default, override)


def _open_upload(now: datetime) -> Any:  # noqa: ANN401
    u = t.uploads.c
    return (u.status == "in_progress") & (u.expires_at > now)


async def storage_used(conn: AsyncConnection, owner_id: UUID) -> tuple[int, int]:
    """`(stored bytes, open uploads)`: the recordings' audio plus the uploads in progress."""
    now = datetime.now(UTC)
    recorded = (
        await conn.execute(
            select(func.coalesce(func.sum(t.recordings.c.size_bytes), 0)).where(t.recordings.c.owner_id == owner_id)
        )
    ).scalar_one()
    uploading, count = (
        await conn.execute(
            select(func.coalesce(func.sum(t.uploads.c.size_bytes), 0), func.count()).where(
                t.uploads.c.owner_id == owner_id, _open_upload(now)
            )
        )
    ).one()
    return int(recorded) + int(uploading), int(count)


async def gpu_minutes_used(conn: AsyncConnection, owner_id: UUID) -> int:
    """Minutes charged for the jobs dispatched to the GPU in the last 24 h (rounded up).

    A closed job charges its settled `charged_ms` (speech on success, 0 on failure); an open or
    cancelled one, the recording's full duration as the estimate.
    """
    jobs, recordings = t.transcription_jobs.c, t.recordings.c
    since = datetime.now(UTC) - timedelta(seconds=WINDOW_S)
    total_ms = (
        await conn.execute(
            select(func.coalesce(func.sum(func.coalesce(jobs.charged_ms, recordings.duration_ms, 0)), 0))
            .select_from(t.transcription_jobs.join(t.recordings, recordings.id == jobs.recording_id))
            .where(jobs.owner_id == owner_id, jobs.dispatched_at >= since)
        )
    ).scalar_one()
    return math.ceil(int(total_ms) / 60_000)


def agent_key(owner_id: UUID | str) -> str:
    """Sorted set (by instant) of the account's agent requests."""
    return f"eclume:quota:agent:{owner_id}"


async def agent_requests_used_many(redis: ArqRedis, owner_ids: Sequence[UUID]) -> list[int]:
    """Agent requests in the last 24 h of each account, trimming the oldest ones: one pipeline, one time limit.

    500 `internal_error` if Redis does not answer within `REDIS_TIMEOUT_S`: the published schema requires the figure.
    """
    if not owner_ids:
        return []
    horizon = time.time() - WINDOW_S
    try:
        async with asyncio.timeout(REDIS_TIMEOUT_S):
            pipe = redis.pipeline(transaction=False)
            for owner_id in owner_ids:
                pipe.zremrangebyscore(agent_key(owner_id), "-inf", horizon)
                pipe.zcard(agent_key(owner_id))
            replies = await pipe.execute()
    except (RedisError, OSError, TimeoutError) as exc:
        _log.warning("agent-request counter unreadable", exc_info=True)
        raise counter_unavailable() from exc
    return [int(count) for count in replies[1::2]]


async def agent_requests_used(redis: ArqRedis, owner_id: UUID) -> int:
    """Agent requests in the last 24 h, trimming the oldest ones."""
    return (await agent_requests_used_many(redis, [owner_id]))[0]


async def usage_stored(conn: AsyncConnection, owner_id: UUID) -> dict[str, Any]:
    """Schema `Usage` without `agent_requests_24h`, which lives in Redis: read it after the transaction ends."""
    storage, open_uploads = await storage_used(conn, owner_id)
    return {
        "usage": {
            "storage_bytes": storage,
            "open_uploads": open_uploads,
            "gpu_minutes_24h": await gpu_minutes_used(conn, owner_id),
        },
        "quotas": await effective(conn, owner_id),
    }


# First key of the upload's `pg_advisory_xact_lock(int, int)`; the second is the account (dispatch uses 98).
_UPLOAD_LOCK_CLASS = 613


async def lock_owner_uploads(conn: AsyncConnection, owner_id: UUID) -> None:
    """Serialize one account's upload quota check and recording creation until the transaction ends."""
    await conn.execute(select(func.pg_advisory_xact_lock(_UPLOAD_LOCK_CLASS, func.hashtext(str(owner_id)))))


async def check_upload(conn: AsyncConnection, owner_id: UUID, size_bytes: int) -> None:
    """Refuse a new upload that exceeds the per-file size, the storage or the open uploads.

    Takes the account's upload lock first: two parallel requests must not both read the old totals.
    """
    await lock_owner_uploads(conn, owner_id)
    quotas = await effective(conn, owner_id)
    file_limit = quotas["file_bytes"]
    if file_limit is not None and size_bytes > file_limit:
        raise quota_exceeded("file_bytes", file_limit, size_bytes)
    storage, open_uploads = await storage_used(conn, owner_id)
    open_limit = quotas["open_uploads"]
    if open_limit is not None and open_uploads + 1 > open_limit:
        raise quota_exceeded("open_uploads", open_limit, open_uploads + 1)
    storage_limit = quotas["storage_bytes"]
    if storage_limit is not None and storage + size_bytes > storage_limit:
        raise quota_exceeded("storage_bytes", storage_limit, storage + size_bytes)


async def within_gpu_minutes(conn: AsyncConnection, owner_id: UUID) -> bool:
    """Whether the account still has GPU minutes in the 24 h window."""
    limit = (await effective(conn, owner_id))["gpu_minutes_24h"]
    return limit is None or await gpu_minutes_used(conn, owner_id) < limit


async def agent_limit(conn: AsyncConnection, owner_id: UUID) -> int | None:
    """Effective quota of agent requests in 24 h."""
    return (await effective(conn, owner_id))["agent_requests_24h"]


# Trims the window, compares and adds in a single Redis round trip: concurrent requests of the same
# account never read the same usage. Returns 0 when it counted and `usage + 1` when it refused. ARGV:
# now, window, limit (-1 for no limit), member.
_TAKE = """
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', tonumber(ARGV[1]) - tonumber(ARGV[2]))
local used = redis.call('ZCARD', KEYS[1])
local limit = tonumber(ARGV[3])
if limit >= 0 and used + 1 > limit then
  return used + 1
end
redis.call('ZADD', KEYS[1], ARGV[1], ARGV[4])
redis.call('EXPIRE', KEYS[1], ARGV[2])
return 0
"""


async def take_agent_request(redis: ArqRedis, owner_id: UUID, limit: int | None) -> str:
    """Count one of the person's agent requests, atomically; return the token `refund_agent_request` refunds.

    Over the 24 h quota, 403 `quota_exceeded`. A counter that does not answer within `REDIS_TIMEOUT_S` refuses the
    request with 500 `internal_error`, never lets it through; the script may have run before the reply was lost,
    so the token (born here) is refunded before the error leaves.
    """
    member = str(uuid4())
    values = (time.time(), WINDOW_S, -1 if limit is None else limit, member)
    try:
        refused = int(await ask(redis, REDIS_TIMEOUT_S, "EVAL", _TAKE, 1, agent_key(owner_id), *values))
    except (RedisError, OSError) as exc:
        _log.warning("agent quota of %s: the counter did not answer", owner_id, exc_info=True)
        await refund_through_cancellation(redis, owner_id, member)  # a cancel during it wins
        raise counter_unavailable() from exc
    except asyncio.CancelledError:
        # Cancelled with the reply on its way: the script may have run, and the caller never sees the token.
        await refund_through_cancellation(redis, owner_id, member)
        raise
    if refused:
        raise quota_exceeded("agent_requests_24h", limit, refused)
    return member


async def _zrem_late(redis: ArqRedis, owner_id: UUID, token: str) -> None:
    """The refund itself: a `zrem`, tried again for up to `LATE_REFUND_TIMEOUT_S`; it logs its failure and never raises.

    A silent Redis fails each try (the pool's limit); the `zrem` is safe to repeat.
    """
    try:
        async with asyncio.timeout(LATE_REFUND_TIMEOUT_S):
            while True:
                try:
                    await redis.zrem(agent_key(owner_id), token)
                    break
                except (RedisError, OSError):
                    await asyncio.sleep(LATE_REFUND_PAUSE_S)
    except asyncio.CancelledError:
        _log.warning("the agent quota refund of %s was cut short (shutdown)", owner_id)
        raise
    except Exception:  # noqa: BLE001 — the refund never masks the original error
        _log.exception("could not refund the agent quota of %s", owner_id)


async def refund_agent_request(redis: ArqRedis, owner_id: UUID, token: str) -> None:
    """Give back the quota of a request that did not go out; idempotent, never raises, waits at most `REFUND_TIMEOUT_S`.

    A refund that has not reached Redis by then goes on in the background (a held task that owns no database
    connection, ended by `cancel_late_refunds`) for up to `LATE_REFUND_TIMEOUT_S`: the caller's answer stays
    bounded, and a slow Redis still gets the one `zrem`.
    """
    task = asyncio.ensure_future(_zrem_late(redis, owner_id, token))
    _late_refunds.add(task)
    task.add_done_callback(_late_refunds.discard)
    await asyncio.wait({task}, timeout=REFUND_TIMEOUT_S)  # the wait never cancels the task
    if not task.done():
        _log.warning("the agent quota refund of %s goes on in the background", owner_id)


async def cancel_late_refunds() -> None:
    """End the refunds still going on in the background (shutdown), and wait for them to end."""
    pending = list(_late_refunds)
    for task in pending:
        task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)


async def _finish_through_cancellation(task: asyncio.Future[Any]) -> asyncio.CancelledError | None:
    """Wait for `task` to end even if the caller is cancelled meanwhile; return the first cancellation, if any.

    A cancel scope of anyio cancels again at every checkpoint, so the wait goes on in a loop (it ends with the
    task, which the refund bounds and the save ends by itself) rather than once through `asyncio.shield`. The task
    is never cancelled by this wait.
    """
    cancelled: asyncio.CancelledError | None = None
    while not task.done():
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError as exc:
            cancelled = cancelled or exc
    return cancelled


async def refund_through_cancellation(redis: ArqRedis, owner_id: UUID, token: str) -> None:
    """`refund_agent_request` that a cancellation of the caller does not cut short: still bounded, never raises.

    A cancellation that arrived meanwhile is re-raised once the refund is done, so it is never lost.
    """
    cancelled = await _finish_through_cancellation(asyncio.ensure_future(refund_agent_request(redis, owner_id, token)))
    if cancelled is not None:
        raise cancelled


class AgentCharge:
    """The token of the quota spent inside `refunding`; empty until the charge happens."""

    token: str | None = None
    # The request is stored: a cancellation from now on (the enqueue, the response) keeps the charge, because the
    # work may already be on the queue. Set by `committing`; any other error still refunds.
    saved: bool = False


async def committing[T](
    charge: AgentCharge,
    save: Callable[[], Awaitable[T]],
    enqueue: Callable[[T], Awaitable[None]],
    abandon: Callable[[T], Awaitable[None]] | None = None,
) -> T:
    """Save a charged request and enqueue its job, both to their end even if the caller is cancelled meanwhile.

    A cancellation in the middle of a commit leaves nobody knowing whether the row exists; here the answer is
    always known before the cancellation is re-raised. A save that committed marks the charge `saved` (kept, even
    when the cancellation then leaves `refunding`); one that failed leaves it to be refunded. The save holds its
    own connection and has released it by the time any refund runs.

    A save that committed goes straight on to `enqueuing` (no await point between them where a cancellation could
    be lost), so a charged row is never left `queued` with no job; the cancellation is re-raised after it.
    """
    task = asyncio.ensure_future(save())
    cancelled = await _finish_through_cancellation(task)
    if task.cancelled() or task.exception() is not None:
        if cancelled is not None:
            raise cancelled  # the caller's own cancellation, so its scope recognises it
        return task.result()  # the save's own error
    charge.saved = True
    result = task.result()
    try:
        await enqueuing(charge, lambda: enqueue(result), (lambda: abandon(result)) if abandon else None)
    except asyncio.CancelledError:
        raise
    except BaseException:
        if cancelled is not None:
            raise cancelled from None  # a cancellation that came first wins over the enqueue's error
        raise
    if cancelled is not None:
        raise cancelled
    return result


async def enqueuing(
    charge: AgentCharge, enqueue: Callable[[], Awaitable[None]], abandon: Callable[[], Awaitable[None]] | None = None
) -> None:
    """Enqueue the job of a request that was saved, to its end even if the caller is cancelled while it runs.

    Cancelled after the save and before the job is on the queue, the request would be charged with no job; so the
    enqueue finishes first, unless Redis is silent for `REDIS_TIMEOUT_S` (a failed enqueue; a job that still lands
    afterwards is skipped by the worker, which only runs a request that is open). If it fails, `abandon` marks the
    saved request failed (once, also through a cancellation), the charge stops being `saved` so `refunding` gives it
    back once, and the error (or the cancellation, if one arrived) goes on. One that succeeded keeps its charge.
    """

    async def bounded() -> None:
        async with silence_limit(REDIS_TIMEOUT_S):  # the whole enqueue, whatever pool it is on
            await enqueue()

    task = asyncio.ensure_future(bounded())
    cancelled = await _finish_through_cancellation(task)
    if not task.cancelled() and task.exception() is None:
        if cancelled is not None:
            raise cancelled
        return
    charge.saved = False
    if abandon is not None:
        mark = asyncio.ensure_future(abandon())
        again = await _finish_through_cancellation(mark)
        cancelled = cancelled or again
        if not mark.cancelled() and mark.exception() is not None:
            _log.error("could not mark an unqueued request as failed", exc_info=mark.exception())
    if cancelled is not None:
        raise cancelled
    task.result()  # the enqueue's own error


@asynccontextmanager
async def refunding(redis: ArqRedis, owner_id: UUID) -> AsyncIterator[AgentCharge]:
    """Refund the charged quota (`charge.token`) if the block fails afterwards; re-raise the error.

    The refund survives a cancellation of the caller (one attempt, bounded by `REFUND_TIMEOUT_S`, then the
    cancellation goes on). A cancellation after the request was saved (`charge.saved`) refunds nothing.
    """
    charge = AgentCharge()
    try:
        yield charge
    except BaseException as exc:
        if charge.token is not None and not (charge.saved and isinstance(exc, asyncio.CancelledError)):
            await refund_through_cancellation(redis, owner_id, charge.token)
        raise


async def check_open_summaries(conn: AsyncConnection, owner_id: UUID) -> None:
    """With `MAX_OPEN_SUMMARIES` summaries queued or running, 429 `rate_limited`.

    Alone it only spares a busy account the charge; what keeps the limit is `claim_open_summary`.
    """
    s = t.summaries.c
    count = (
        await conn.execute(select(func.count()).where(s.owner_id == owner_id, s.status.in_(("queued", "running"))))
    ).scalar_one()
    if count >= MAX_OPEN_SUMMARIES:
        raise rate_limited(f"There are already {MAX_OPEN_SUMMARIES} summaries in progress; wait for one to finish.")


# First key of the open summaries' `pg_advisory_xact_lock(int, int)`; the second is the account.
_SUMMARY_LOCK_CLASS = 738


async def claim_open_summary(conn: AsyncConnection, owner_id: UUID) -> None:
    """`check_open_summaries` in the transaction that inserts the summary, one request of the account at a time.

    The lock comes first and lasts until the commit, so the count sees every request that got in before. Nothing
    slow (Redis, files) may be awaited after it, and it is taken before the transcript's `lock_versions`.
    """
    await conn.execute(select(func.pg_advisory_xact_lock(_SUMMARY_LOCK_CLASS, func.hashtext(str(owner_id)))))
    await check_open_summaries(conn, owner_id)
