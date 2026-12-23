"""Resources of the API process, created in the lifespan and read by the routes."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

# At runtime: FastAPI resolves the annotation of `get_ctx` to inject the request.
from fastapi import Request

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

    from eclume_server.config import Settings
    from eclume_server.queue import Queue
    from eclume_server.storage import Storage


# Dictation clips in Redis that the GPU worker has not read yet; the others wait here. One takes up to 10 MiB
# of its memory, twice for a moment; a dozen at once passed its `maxmemory`, and it refused the writes of
# the job queue.
CLIPS_AT_ONCE = 2


@dataclass
class AppContext:
    """Configuration and clients shared by the requests."""

    settings: Settings
    engine: AsyncEngine
    storage: Storage
    queue: Queue
    sending_clips: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(CLIPS_AT_ONCE))
    # Bytes of the dictation clips this process holds now (`dictation.clip_in_memory`).
    clip_bytes: int = 0


def get_ctx(request: Request) -> AppContext:
    """FastAPI dependency: the app context."""
    return request.app.state.ctx
