"""The hold of the GPU while a game runs on the host (contract in docs/standards/api/jobs-transcricao.md).

`eclume:gpu:hold` is a lease the host's watcher (`deploy/game-hold.py`) renews: while it exists, this
worker takes no job, gives the running one back to the queue and unloads its models. The lease expires
by itself, so a watcher that died never leaves the transcription paused.

A stop the engine does not reach in time (a model loading, the alignment) ends the process instead: only
that is sure to give the card back, and the container starts it again on hold.

A job given back was neither cancelled nor tried: it keeps its place in arq's queue (the score is the
time it was enqueued) and loses the attempt arq counted, in one transaction. Before a job is asked to
stop, its id goes to the `eclume:gpu:returning` set, which that transaction clears: whatever a killed
process leaves there, the next one gives back.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from arq.constants import in_progress_key_prefix, job_key_prefix, retry_key_prefix

from eclume_worker.config import GPU_QUEUE
from eclume_worker.progress import progress_key
from eclume_worker.running import RUNNING_KEY, running_field

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from eclume_worker.jobs import EngineRegistry

logger = logging.getLogger(__name__)

HOLD_KEY = "eclume:gpu:hold"
RETURNING_KEY = "eclume:gpu:returning"
# arq's own life of a queued job, counted from the enqueueing: a wait for a game must not use it up.
JOB_TTL_MS = 86_400_000
KEEP_WAITING_EVERY_S = 600.0
# With the watcher's own 2 s, a game waits about 4 s for the stop to be asked.
HOLD_POLL_S = 2.0
# How long the engine has to reach a checkpoint. Loading a model takes up to 95 s and the alignment grows
# with the recording; a game that opens fills the card long before.
STOP_WAIT_S = 15.0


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
        # arq is taking a job off the queue: cut in the middle, it leaves the job marked as taken.
        self.picking = False
        self._recovered = False

    @property
    def picks(self) -> bool:
        """A job of the queue may start: no game, and what a dead process left is back."""
        return self._recovered and not self.active

    async def refresh(self) -> bool:
        """Read the lease; a Redis that does not answer keeps the last state."""
        try:
            self.active = bool(await self.redis.exists(HOLD_KEY))
        except Exception as exc:  # noqa: BLE001 — whatever Redis fails of, the last state stands
            # Only its type: a job that is failing looks here too, and a traceback would take its message along.
            logger.error("the lease of the GPU hold could not be read: %s", type(exc).__name__)  # noqa: TRY400
        return self.active

    async def recover(self) -> None:
        """Give back, once per process, the jobs a dead one was asked to stop."""
        if self._recovered:
            return
        try:
            for job_id in await give_back_left(self.redis):
                logger.info("%s: back in the queue, after a process that ended before returning it", job_id)
            self._recovered = True
        except Exception:
            logger.exception("the jobs of a dead process could not go back to the queue; trying again")

    async def stop_job(self) -> None:
        """Ask the running job, once, to go back to the queue; its mark reaches Redis before it is asked."""
        job = self.job
        if job is None or job.held or job.closing:
            return
        await self.redis.sadd(RETURNING_KEY, job.job_id)
        if job.closing or self.job is not job:
            # It ended while Redis answered.
            await self.redis.srem(RETURNING_KEY, job.job_id)
            return
        job.held = True
        job.stop.set()
        logger.info("recording %s: asked to stop, for a game", job.recording_id)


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


async def keep_running(redis: Any, job_id: str) -> None:  # noqa: ANN401 — ArqRedis
    """Do the same for the job that starts: one that expired while it ran could not go back to the queue.

    No job runs for a whole day. A Redis failure only goes to the log: the job itself does not need it.
    """
    try:
        await redis.pexpire(job_key_prefix + job_id, JOB_TTL_MS, gt=True)
    except Exception:
        logger.exception("%s: its life in the queue was not renewed", job_id)


class Enforcer:
    """What this process does about the hold, a round at a time."""

    def __init__(  # noqa: PLR0913 — how the process ends and its clock are injected, for the test
        self,
        hold: Hold,
        registry: EngineRegistry,
        *,
        recycle: bool,
        terminate: Callable[[], None],
        end: Callable[[], Awaitable[None]],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """`terminate` asks for a clean shutdown, `end` ends the process where it is; both only with `recycle`."""
        self.hold = hold
        self.registry = registry
        self.recycle = recycle
        self.terminate = terminate
        self.end = end
        self.clock = clock
        self._in_use_since: float | None = None
        self._kept_at: float | None = None
        self._ending = False

    async def round(self) -> None:
        """Obey the lease as last read."""
        self.registry.on_hold = self.hold.active
        if not self.hold.active:
            self._in_use_since = self._kept_at = None
            return
        await self.hold.stop_job()
        now = self.clock()
        if self._kept_at is None or now - self._kept_at >= KEEP_WAITING_EVERY_S:
            await keep_waiting(self.hold.redis)
            self._kept_at = now
        if self.hold.picking:
            # No other pick starts during the hold: the next round finds this job, or nothing.
            return
        if await asyncio.to_thread(self.registry.free):
            self._in_use_since = None
            if self.recycle and not self._ending and "torch" in sys.modules:
                # Unloaded models leave the CUDA context on the card, and the process in the RAM the game wants.
                logger.info("recycling the process, for a game")
                self._ending = True
                self.terminate()
            return
        if self._in_use_since is None:
            self._in_use_since = now
        job = self.hold.job
        if not self.recycle or now - self._in_use_since < STOP_WAIT_S or (job is not None and job.closing):
            return
        await self.end()


async def hold_loop(enforcer: Enforcer, every: float = HOLD_POLL_S) -> None:
    """Obey the lease until cancelled; a failure only goes to the log, and the next round tries again.

    A process that was told to end is obeyed for too: arq waits for the job it has, for up to its timeout.
    """
    while True:
        try:
            await enforcer.round()
        except Exception:
            logger.exception("the GPU hold could not be obeyed; trying again")
        await asyncio.sleep(every)
        await enforcer.hold.recover()
        await enforcer.hold.refresh()
