"""The hold of the GPU while a game runs on the host (contract in docs/standards/api/jobs-transcricao.md).

`eclume:gpu:hold` is a lease the host's watcher (`deploy/game-hold.py`) renews: while it exists, this
worker takes no job, gives the running one back to the queue and unloads its models. The lease expires
by itself, so a watcher that died never leaves the transcription paused.

A job given back was neither cancelled nor tried: it keeps its place in arq's queue (the score is the
time it was enqueued) and loses the attempt arq counted, in one transaction. Before a job is asked to
stop, its id goes to the `eclume:gpu:returning` set, which that transaction clears: whatever a killed
process leaves there, the next one gives back.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import Any

from arq.constants import in_progress_key_prefix, job_key_prefix, retry_key_prefix

from eclume_worker.config import GPU_QUEUE
from eclume_worker.progress import progress_key
from eclume_worker.running import RUNNING_KEY, running_field

logger = logging.getLogger(__name__)

HOLD_KEY = "eclume:gpu:hold"
RETURNING_KEY = "eclume:gpu:returning"
# arq's own life of a queued job, counted from the enqueueing: a wait for a game must not use it up.
JOB_TTL_MS = 86_400_000


@dataclass
class RunningJob:
    """The `transcribe` in progress, as the hold sees it."""

    job_id: str
    recording_id: str
    revision: int
    # Seen by the engine's thread at its next batch; the cancellation sets it too.
    stop: threading.Event = field(default_factory=threading.Event)
    # The stop came from the hold.
    held: bool = False
    # Past its last checkpoint: it only hands its result over, and nothing stops it any more.
    closing: bool = False


class Hold:
    """The last state read of the lease, and the job it has to stop."""

    def __init__(self, redis: Any) -> None:  # noqa: ANN401 — ArqRedis
        """Not on hold until the first `refresh`."""
        self.redis = redis
        self.active = False
        self.job: RunningJob | None = None

    async def refresh(self) -> bool:
        """Read the lease; a Redis that does not answer keeps the last state."""
        try:
            self.active = bool(await self.redis.exists(HOLD_KEY))
        except Exception:
            logger.exception("the lease of the GPU hold could not be read")
        return self.active


async def give_back(redis: Any, job_id: str, recording_id: str, revision: int) -> None:  # noqa: ANN401 — ArqRedis
    """Leave a job as it was before it was picked: queued in its place, no attempt spent, no progress shown."""
    async with redis.pipeline(transaction=True) as pipe:
        # With `max_tries=1`, the attempt arq counted would end the next run before it starts.
        pipe.delete(retry_key_prefix + job_id, in_progress_key_prefix + job_id, progress_key(recording_id))
        pipe.hdel(RUNNING_KEY, running_field(recording_id, revision))
        pipe.srem(RETURNING_KEY, job_id)
        pipe.pexpire(job_key_prefix + job_id, JOB_TTL_MS, gt=True)
        await pipe.execute()


async def give_back_left(redis: Any) -> list[str]:  # noqa: ANN401 — ArqRedis
    """Give back the jobs a dead process was asked to stop and did not return; their ids."""
    returned = []
    for member in await redis.smembers(RETURNING_KEY):
        job_id = member.decode()
        if await redis.zscore(GPU_QUEUE, job_id) is None:
            # It ended before it could stop.
            await redis.srem(RETURNING_KEY, job_id)
            continue
        _, recording_id, revision = job_id.split(":")
        await give_back(redis, job_id, recording_id, int(revision))
        returned.append(job_id)
    return returned


async def keep_waiting(redis: Any) -> None:  # noqa: ANN401 — ArqRedis
    """Put the life of every queued job back to a whole day: arq drops one that waited longer."""
    for member in await redis.zrange(GPU_QUEUE, 0, -1):
        await redis.pexpire(job_key_prefix + member.decode(), JOB_TTL_MS, gt=True)
