"""The user's tag registry: the fixed list the agent chooses from and what keeps it in order.

`recordings.tags` is still the recordings' value (search, the library and export read it); the
registry sits beside it. Every tag the user writes enters the registry in their spelling (`adopt`),
and renaming, merging and deleting change the recordings and the types' default tags. The agent
matches variations (`canonical`) before proposing a new tag. Contract in
docs/standards/code/processamento-automatico.md.
"""

from __future__ import annotations

import re
import unicodedata
from typing import TYPE_CHECKING, Literal

from sqlalchemy import func, select, text

from eclume_server.db import tables as t
from eclume_server.pipeline import lock_account, lock_recording_rows, recording_exists
from eclume_server.problems import not_found

if TYPE_CHECKING:
    from collections.abc import Iterable
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncConnection

    from eclume_server.serialize import Row

Mode = Literal["fixed", "auto"]
# The registry ceiling for the agent: above it, the self-managed mode creates no more tags.
MAX_CATALOG = 200
MAX_NEW_LIMIT = 5

# Portuguese plural endings, replaced by the singular one before comparing.
_PLURALS = (("oes", "ao"), ("aes", "ao"), ("ais", "al"), ("eis", "el"), ("ns", "m"))
# Short words ending in "s" ("gas", "mes") are not treated as plural.
_MIN_PLURAL = 3


_KEYS = text("SELECT n, lower(eclume_unaccent(normalize(n, NFC))) FROM unnest(CAST(:names AS text[])) AS n")


def written(name: str) -> str:
    """The name as the registry keeps it: without surrounding spaces, and composed (NFC).

    The unique index drops the loose accents of a decomposed name, which turns some letters into others ("й" into "и").
    The few names that composing makes longer stay as typed: the column has a ceiling.
    """
    name = name.strip()
    composed = unicodedata.normalize("NFC", name)
    return composed if len(composed) <= len(name) else name


async def keys(conn: AsyncConnection, names: Iterable[str]) -> dict[str, str]:
    """The form to compare each name by, asked of Postgres: two names are one tag when it is the same.

    It is the expression of the registry's unique index, over the composed name. A name it leaves empty (only accents)
    cannot be told from another such one by the index: it is compared by itself.
    """
    rows = await conn.execute(_KEYS, {"names": list(names)})
    return {name: key if key.strip() else name for name, key in rows}


def _singular(word: str) -> str:
    for plural, single in _PLURALS:
        if word.endswith(plural) and len(word) > len(plural) + 1:
            return word[: -len(plural)] + single
    return word[:-1] if word.endswith("s") and len(word) > _MIN_PLURAL else word


def canonical(key: str) -> str:
    """The form that joins the variations of a tag, from its key (`keys`): hyphens and spaces unified, in the singular."""
    return " ".join(_singular(word) for word in re.split(r"[\s_\-]+", key) if word)


async def catalog(conn: AsyncConnection, owner_id: UUID) -> list[Row]:
    """The account's registered tags, in alphabetical order."""
    c = t.tags.c
    query = select(t.tags).where(c.owner_id == owner_id).order_by(func.lower(c.name), c.id)
    return list((await conn.execute(query)).mappings().all())


async def adopt(
    conn: AsyncConnection, owner_id: UUID, names: list[str], origin: str = "user", *, recording_id: UUID | None = None
) -> list[str]:
    """The tags in the registry's spelling, registering the missing ones; without repeats, in the given order.

    Compares ignoring accents and case, as the unique index does: "Cliente" becomes the already registered "cliente".
    A tag the index would take for one it is not (`keys`) stays as written, and is not registered.
    Called once per request, before any recording is locked: with a tag to look for, it takes the account lock. Until
    the commit nobody deletes, renames or merges these tags, and whoever does it next finds them in what was written.
    With `recording_id`, the recording that gets the tags, a 404 when it was deleted before that lock: the account may
    have gone with it, and takes no tag.
    """
    wanted = [clean for name in names if (clean := written(name))]
    if not wanted:
        return []
    await lock_account(conn, owner_id)
    if recording_id is not None and not await recording_exists(conn, recording_id):
        raise not_found("Recording does not exist or is not accessible.")
    registered = [row["name"] for row in await catalog(conn, owner_id)]
    key_of = await keys(conn, [*registered, *wanted])
    known = {key_of[name]: name for name in registered}
    result: list[str] = []
    missing: list[str] = []
    for clean in wanted:
        key = key_of[clean]
        if key not in known:
            known[key] = clean
            missing.append(clean)
        result.append(known[key])
    if missing:
        # Sorted, as the unique index compares them: two requests that register the same tags do not deadlock.
        missing.sort(key=key_of.__getitem__)
        await conn.execute(
            text(
                "INSERT INTO tags (owner_id, name, origin) "
                "SELECT :owner, n, :origin FROM unnest(CAST(:names AS text[])) AS n ON CONFLICT DO NOTHING"
            ),
            {"owner": owner_id, "origin": origin, "names": missing},
        )
    return list(dict.fromkeys(result))


async def resolve(
    conn: AsyncConnection, proposed: list[str] | None, names: list[str], *, allow_new: int, room: int
) -> tuple[list[str], list[str]]:
    """The tags the agent proposed, matched against the registry: the ones that stay and, among them, the new ones.

    A variation of a registered tag (case, accent, then plural) becomes the registered one. The others only
    stay in the self-managed mode (`allow_new`, the per-recording limit) and while the registry has
    room (`room`); in the fixed mode, they are dropped.
    """
    wanted = [clean for item in proposed or [] if (clean := written(item))]
    if not wanted:
        return [], []
    key_of = await keys(conn, [*names, *wanted])
    by_key: dict[str, str] = {}
    by_canonical: dict[str, str] = {}
    for name in names:
        by_key.setdefault(key_of[name], name)
        by_canonical.setdefault(canonical(key_of[name]), name)
    kept: list[str] = []
    new: list[str] = []
    for item in wanted:
        key = key_of[item]
        form = canonical(key)
        if key in by_key:
            kept.append(by_key[key])
        elif not form:
            continue
        elif form in by_canonical:
            kept.append(by_canonical[form])
        elif len(new) < min(allow_new, room):
            by_canonical[form] = item
            new.append(item)
            kept.append(item)
    return list(dict.fromkeys(kept)), new


async def prefs(conn: AsyncConnection, owner_id: UUID) -> tuple[Mode, int]:
    """The account's tag mode and the limit of new tags per recording (0 in the fixed mode)."""
    mode, limit = (
        await conn.execute(select(t.users.c.tag_mode, t.users.c.tag_new_limit).where(t.users.c.id == owner_id))
    ).one()
    return mode, limit if mode == "auto" else 0


# Replaces `:old` with `:new` (or removes it, with a null `:new`) in the recordings, keeping the order and without repeats.
_REPLACE_IN_RECORDINGS = text(
    """
    UPDATE recordings SET
        tags = coalesce(
            (
                SELECT array_agg(x.tag ORDER BY x.pos)
                FROM (
                    SELECT CASE WHEN u.tag = :old THEN CAST(:new AS text) ELSE u.tag END AS tag, min(u.i) AS pos
                    FROM unnest(recordings.tags) WITH ORDINALITY AS u(tag, i)
                    GROUP BY 1
                ) x
                WHERE x.tag IS NOT NULL
            ),
            '{}'
        ),
        updated_at = now()
    WHERE :old = ANY(tags)
    RETURNING id
    """
)
_REPLACE_IN_TYPES = text(
    """
    UPDATE agenda_types SET
        default_tags = coalesce(
            (
                SELECT array_agg(x.tag ORDER BY x.pos)
                FROM (
                    SELECT CASE WHEN u.tag = :old THEN CAST(:new AS text) ELSE u.tag END AS tag, min(u.i) AS pos
                    FROM unnest(agenda_types.default_tags) WITH ORDINALITY AS u(tag, i)
                    GROUP BY 1
                ) x
                WHERE x.tag IS NOT NULL
            ),
            '{}'
        ),
        updated_at = now()
    WHERE :old = ANY(default_tags)
    """
)


async def replace_everywhere(conn: AsyncConnection, old: str, new: str | None) -> int:
    """Replace the tag `old` with `new` (or remove it) in the recordings and in the account's types' default tags.

    Runs under the owner's RLS, with the account lock (`lock_account`) taken by the caller: it holds several
    recordings. The transcripts of the touched recordings bump their `updated_at`:
    title and tags show in them, and the clients' `?since=` must see the change. Return how many
    recordings changed.
    """
    await lock_recording_rows(conn, t.recordings.c.tags.contains([old]))
    moved = list((await conn.execute(_REPLACE_IN_RECORDINGS, {"old": old, "new": new})).scalars())
    await conn.execute(_REPLACE_IN_TYPES, {"old": old, "new": new})
    if moved:
        await conn.execute(
            t.transcripts.update().where(t.transcripts.c.recording_id.in_(moved)).values(updated_at=func.now())
        )
    return len(moved)
