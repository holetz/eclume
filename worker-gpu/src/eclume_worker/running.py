"""What a stopped or killed GPU worker leaves behind: the uploads still in flight and the jobs it was running.

Two facts the cancellation message of a job that did not end by itself needs:

- **The upload in flight.** Uploads run in a thread, and cancelling the coroutine does not stop the thread:
  the message that asks the server to clean up goes only after the last one ended, or the file lands after
  the drain looked.
- **The jobs a dead process was running.** The work directories do not survive a recreated container, so
  each running job is also written to the `eclume:gpu:running` hash in Redis (`recording:revision` -> the
  process token) and each process keeps `eclume:gpu:alive:<token>` fresh. An entry whose process has no
  `alive` key belongs to a process that died: whichever live worker removes it (`HDEL` answers 1 to
  exactly one) sends the cancellation message. A recording that still exists is never touched by that
  message, so a wrong guess about who is alive costs only a no-op job. Both keys lie under the
  `eclume:gpu*` pattern the GPU worker's Redis user already owns.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import uuid
from typing import TYPE_CHECKING, Any, TypeVar

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)

T = TypeVar("T")

RUNNING_KEY = "eclume:gpu:running"
ALIVE_PREFIX = "eclume:gpu:alive:"
# The `alive` key outlives a missed round or two; a process that died is seen within this after its last refresh.
ALIVE_TTL_SECONDS = 45
REAP_EVERY_SECONDS = 15.0
# The longest the message of a stopped job waits for an upload in flight (the S3 client's own timeouts come first).
UPLOAD_WAIT_SECONDS = 300.0
# One token per process: a recreated container has a new one, which is how its entries are told apart.
PROCESS_TOKEN = uuid.uuid4().hex


class Uploads:
    """The uploads a job has running in threads; `drained` waits for them even after the coroutine was cancelled."""

    def __init__(self) -> None:
        """Nothing running."""
        self._lock = threading.Lock()
        self._active = 0
        self._idle = threading.Event()
        self._idle.set()

    async def run(self, call: Callable[..., T], *args: Any) -> T:  # noqa: ANN401 — the store's own arguments
        """`asyncio.to_thread(call, *args)`, counted until the thread itself returns."""
        with self._lock:
            self._active += 1
            self._idle.clear()

        def counted() -> T:
            try:
                return call(*args)
            finally:
                with self._lock:
                    self._active -= 1
                    if not self._active:
                        self._idle.set()

        return await asyncio.to_thread(counted)

    async def drained(self, wait_s: float = UPLOAD_WAIT_SECONDS) -> bool:
        """Wait until no upload is running; False when the wait ran out first."""
        return await asyncio.to_thread(self._idle.wait, wait_s)


def running_field(recording_id: str, revision: int) -> str:
    """The hash field of a running job."""
    return f"{recording_id}:{revision}"


async def register(redis: Any, recording_id: str, revision: int) -> None:  # noqa: ANN401 — ArqRedis
    """Note the job as running in this process; a Redis failure only goes to the log."""
    try:
        await redis.hset(RUNNING_KEY, mapping={running_field(recording_id, revision): PROCESS_TOKEN})
    except Exception:
        logger.exception("recording %s: the running job was not noted in Redis", recording_id)


async def unregister(redis: Any, recording_id: str, revision: int) -> None:  # noqa: ANN401 — ArqRedis
    """Drop the entry once the job's last message went; one that stays is reaped later, as a no-op if harmless."""
    try:
        await redis.hdel(RUNNING_KEY, running_field(recording_id, revision))
    except Exception:
        logger.exception("recording %s: the running job was not cleared in Redis", recording_id)


async def reap_dead(redis: Any, send: Callable[[Any, str, int | None], Any]) -> list[str]:  # noqa: ANN401 — ArqRedis
    """Refresh this process's `alive` key; send the cancellation for each job a dead process left, once.

    An entry of this process, or of one whose `alive` key exists, is skipped. Returns the recording ids sent.
    """
    await redis.set(ALIVE_PREFIX + PROCESS_TOKEN, "1", ex=ALIVE_TTL_SECONDS)
    sent: list[str] = []
    for field, owner in dict(await redis.hgetall(RUNNING_KEY) or {}).items():
        field, owner = _text(field), _text(owner)  # noqa: PLW2901 — decoded
        if owner == PROCESS_TOKEN or await redis.exists(ALIVE_PREFIX + owner):
            continue
        recording_id = field.rsplit(":", 1)[0]
        if await redis.hdel(RUNNING_KEY, field):
            await send(redis, recording_id, None)
            sent.append(recording_id)
    return sent


async def reap_loop(redis: Any, send: Callable[[Any, str, int | None], Any], every: float = REAP_EVERY_SECONDS) -> None:  # noqa: ANN401 — ArqRedis
    """Reap until cancelled; a failure only goes to the log, and the next round tries again."""
    while True:
        try:
            await reap_dead(redis, send)
        except Exception:
            logger.exception("the reaping of the jobs a dead GPU worker left failed")
        await asyncio.sleep(every)


def _text(value: Any) -> str:  # noqa: ANN401 — bytes or str, by the client's decode setting
    return value.decode() if isinstance(value, bytes) else str(value)
