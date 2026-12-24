"""The names a person refused in a recording: neither suggested nor linked there again."""

from __future__ import annotations

import unicodedata
from typing import TYPE_CHECKING

from sqlalchemy import func, update

from eclume_server.db import tables as t

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncConnection

    from eclume_server.serialize import Row


def name_key(name: str) -> str:
    """The form two spellings of one name share: no case, accents or extra spacing."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", name) if not unicodedata.combining(c))
    return " ".join(plain.casefold().split())


def is_refused(recording: Row, name: str) -> bool:
    """A person refused this name in the recording."""
    return name_key(name) in {name_key(refused) for refused in recording["refused_meeting_names"]}


async def refuse_name(conn: AsyncConnection, recording_id: UUID, name: str) -> None:
    """Keep the name out of the recording's suggestions and automatic links."""
    r = t.recordings.c
    await conn.execute(
        update(t.recordings)
        .where(r.id == recording_id, ~r.refused_meeting_names.contains([name]))
        .values(refused_meeting_names=func.array_append(r.refused_meeting_names, name))
    )
