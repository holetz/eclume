"""The collections of a recording (`recordings.collection_ids`, an array: no foreign key keeps it right).

Whoever adds one holds `lock_account` from before the recording is locked until the commit: a collection is deleted
or merged under that lock, so its deletion finds the recording written, or the write finds the collection gone
(docs/standards/code/server-nucleo.md `§Meeting tracks`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from eclume_server.db import tables as t
from eclume_server.problems import invalid_field

if TYPE_CHECKING:
    from collections.abc import Collection
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncConnection


async def existing(conn: AsyncConnection, ids: Collection[UUID]) -> list[UUID]:
    """The ids whose collection still exists, without repeats, in the given order."""
    if not ids:
        return []
    c = t.collections.c.id
    found = set((await conn.execute(select(c).where(c.in_(set(ids))))).scalars())
    return [item for item in dict.fromkeys(ids) if item in found]


async def settled(conn: AsyncConnection, wanted: Collection[UUID], current: Collection[UUID] = ()) -> list[UUID]:
    """The list to write: 422 if some id is not a collection of the transaction's user.

    One the recording already has (`current`, read under its lock) is left out instead: its collection was deleted,
    and the client only sent back what it was given.
    """
    kept = await existing(conn, wanted)
    if set(wanted) - set(kept) - set(current):
        raise invalid_field("collection_ids", "collection does not exist")
    return kept
