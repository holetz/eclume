"""Splitting a recording after the fact: the request (API) and the cut (CPU worker, `split_recording`).

The API checks the limits under the recording's lock and records the split with the parts' ids
already chosen; the CPU worker cuts the audio, uploads the parts and, in one transaction, creates
them, moves the markers, opens their jobs and deletes the original. Until that commit the original is
untouched. Rules in docs/standards/code/server-nucleo.md.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from sqlalchemy import delete, insert, select, update

from eclume_server.audio_cut import AUDIO_CUT_FAILED, cut
from eclume_server.collection_ids import existing
from eclume_server.db import tables as t
from eclume_server.db.session import system_tx, user_tx
from eclume_server.dispatch import next_for
from eclume_server.fields import LOCKED, builtin_fields, set_value
from eclume_server.input_limits import LATEST
from eclume_server.meeting_tracks import MIN_PART_MS, recording_period, release_tracks, settle
from eclume_server.pagination import iso
from eclume_server.pipeline import lock_account
from eclume_server.problems import conflict, invalid_field, not_found
from eclume_server.queue import resume_chains
from eclume_server.recordings import insert_job, lock_recording
from eclume_server.storage import audio_key

if TYPE_CHECKING:
    from collections.abc import Callable
    from uuid import UUID

    from arq import ArqRedis
    from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

    from eclume_server.context import AppContext
    from eclume_server.serialize import Row
    from eclume_server.storage import Storage

log = logging.getLogger("eclume_server.splits")

# An open split silent for longer than this belongs to a dead worker: the next request, at the same cut
# point or another, fails it and starts over. The clock starts when the worker claims it (`started_at`);
# a split still queued counts from `created_at`.
STALE_AFTER = timedelta(minutes=30)
OPEN_STATES = ("queued", "running")
SPLITTABLE = ("transcribed", "failed")
STORAGE_FAILED = "storage_failed"


def split_json(row: Row) -> dict[str, Any]:
    """Schema `RecordingSplit`."""
    error = None
    if row["error_code"]:
        error = {"code": row["error_code"], "message": row["error_message"] or ""}
    return {
        "id": str(row["id"]),
        "recording_id": str(row["recording_id"]),
        "at_ms": row["at_ms"],
        "discard_after": row["discard_after"],
        "state": row["state"],
        "recording_ids": [str(part) for part in row["part_ids"]] if row["state"] == "done" else [],
        "error": error,
        "created_at": iso(row["created_at"]),
        "finished_at": iso(row["finished_at"]),
    }


async def _open_split(conn: AsyncConnection, recording_id: UUID) -> Row | None:
    s = t.recording_splits.c
    query = select(t.recording_splits).where(s.recording_id == recording_id, s.state.in_(OPEN_STATES)).with_for_update()
    return (await conn.execute(query)).mappings().first()


async def fail_split(conn: AsyncConnection, split_id: UUID | str, code: str, message: str) -> None:
    """Mark the split `failed`; the original recording stays as it was."""
    await conn.execute(
        update(t.recording_splits)
        .where(t.recording_splits.c.id == split_id)
        .values(state="failed", error_code=code, error_message=message, finished_at=datetime.now(UTC))
    )


def _check_limits(recording: Row, at_ms: int) -> None:
    if recording["status"] not in SPLITTABLE or recording["job_state"] in OPEN_STATES:
        raise conflict("The recording is being transcribed; split it when the job ends.", "recording_busy")
    if recording["audio_deleted_at"] is not None:
        raise conflict("The audio of this recording was deleted by the retention policy.", "audio_deleted")
    duration = recording["duration_ms"]
    if duration is None:
        raise invalid_field("at_ms", "the recording's duration is unknown")
    if at_ms < MIN_PART_MS or duration - at_ms < MIN_PART_MS:
        raise invalid_field("at_ms", f"each part must keep at least {MIN_PART_MS // 1000} s of the {duration} ms")


async def request_split(
    ctx: AppContext, user_id: UUID, recording_id: UUID, at_ms: int, *, discard_after: bool
) -> tuple[dict[str, Any], bool]:
    """`POST /recordings/{id}/split`: the split (an open one at the same point, or a new one) and whether it is new."""
    async with user_tx(ctx.engine, user_id) as conn:
        recording = await lock_recording(conn, recording_id)
        current = await _open_split(conn, recording_id)
        if current is not None:
            fresh = (current["started_at"] or current["created_at"]) > datetime.now(UTC) - STALE_AFTER
            if fresh and (current["at_ms"], current["discard_after"]) == (at_ms, discard_after):
                return split_json(current), False
            if fresh:
                raise conflict("Another split of this recording is in progress.", "split_in_progress")
            await fail_split(conn, current["id"], STORAGE_FAILED, "The split stalled and was abandoned.")
        _check_limits(recording, at_ms)
        parts = [uuid4()] if discard_after else [uuid4(), uuid4()]
        row = (
            (
                await conn.execute(
                    insert(t.recording_splits)
                    .values(
                        owner_id=user_id,
                        recording_id=recording_id,
                        at_ms=at_ms,
                        discard_after=discard_after,
                        part_ids=parts,
                    )
                    .returning(t.recording_splits)
                )
            )
            .mappings()
            .one()
        )
    await ctx.queue.enqueue_split(row["id"])
    return split_json(row), True


async def get_split(ctx: AppContext, user_id: UUID, split_id: UUID) -> dict[str, Any]:
    """`GET /recording-splits/{id}` (RLS shows only the account's), or 404."""
    async with user_tx(ctx.engine, user_id) as conn:
        query = select(t.recording_splits).where(t.recording_splits.c.id == split_id)
        row = (await conn.execute(query)).mappings().first()
    if row is None:
        raise not_found("Split does not exist or is not accessible.")
    return split_json(row)


# --- the cut (CPU worker) ---------------------------------------------------------------------------

RECORDING_CHANGED = "recording_changed"
RECORDING_GONE = "recording_gone"
PART_CONTENT_TYPE = "audio/ogg"
# Copied from the original to each part as they are.
_COPIED = ("owner_id", "kind", "source", "recorded_at_source", "language", "tags", "collection_ids")
_COPIED_TOO = (
    "collections_origin",
    "auto_collection_ids",
    "metadata",
    "capture",
    "speakers_edited",
    "refused_meeting_names",
)

type Cutter = Callable[..., list[Path]]


class SplitReplacedError(Exception):
    """The split is no longer `running`: a request replaced it while its worker was still cutting."""


class SplitAbortedError(Exception):
    """The split cannot go on; `code` is the split's error."""

    def __init__(self, code: str, message: str) -> None:
        """The split's error `code` and its message."""
        super().__init__(message)
        self.code = code


async def _claim(conn: AsyncConnection, split_id: str) -> Row | None:
    """Lock the open split and mark it `running`; `None` when it is already finished."""
    s = t.recording_splits.c
    row = (await conn.execute(select(t.recording_splits).where(s.id == split_id).with_for_update())).mappings().first()
    if row is None or row["state"] not in OPEN_STATES:
        return None
    await conn.execute(
        update(t.recording_splits).where(s.id == split_id).values(state="running", started_at=datetime.now(UTC))
    )
    return row


async def _original(conn: AsyncConnection, split: Row, *, lock: bool) -> Row:
    """The original recording, still splittable as when the split was asked, or `SplitAbortedError`."""
    query = select(t.recordings).where(t.recordings.c.id == split["recording_id"])
    recording = (await conn.execute(query.with_for_update() if lock else query)).mappings().first()
    if recording is None:
        raise SplitAbortedError(RECORDING_GONE, "The recording was deleted before the split ended.")
    jobs = t.transcription_jobs.c
    open_job = (
        await conn.execute(
            select(jobs.id).where(jobs.recording_id == recording["id"], jobs.state.in_(OPEN_STATES)).limit(1)
        )
    ).first()
    if recording["status"] not in SPLITTABLE or open_job is not None or recording["audio_key"] is None:
        raise SplitAbortedError(RECORDING_CHANGED, "A transcription started or the audio was deleted meanwhile.")
    return recording


def _digest(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open("rb") as audio:
        for chunk in iter(lambda: audio.read(1 << 20), b""):
            sha.update(chunk)
    return f"sha256:{sha.hexdigest()}"


def _later(moment: datetime, ms: int) -> datetime:
    """`moment` plus `ms`, no later than the last date the API takes."""
    return moment + min(timedelta(milliseconds=ms), max(LATEST - moment, timedelta(0)))


def _part_values(original: Row, split: Row, index: int, path: Path) -> dict[str, Any]:
    at_ms = split["at_ms"]
    first = index == 0
    alone = len(split["part_ids"]) == 1
    part_id = split["part_ids"][index]
    return {
        "id": part_id,
        **{column: original[column] for column in (*_COPIED, *_COPIED_TOO)},
        "title": original["title"] if alone else f"{original['title']} ({index + 1}/2)",
        "status": "queued",
        "recorded_at": original["recorded_at"] if first else _later(original["recorded_at"], at_ms),
        "duration_ms": at_ms if first else original["duration_ms"] - at_ms,
        "size_bytes": path.stat().st_size,
        "content_type": PART_CONTENT_TYPE,
        "content_hash": _digest(path),
        "audio_key": audio_key(original["owner_id"], part_id),
    }


async def _move_markers(conn: AsyncConnection, original: Row, split: Row) -> None:
    """The markers before the cut go to the first part; the rest, rebased, to the second (or away)."""
    m = t.markers.c
    rows = (await conn.execute(select(t.markers).where(m.recording_id == original["id"]))).mappings().all()
    at_ms = split["at_ms"]
    for row in rows:
        before = row["at_ms"] < at_ms
        if not before and split["discard_after"]:
            continue
        values = {
            column: row[column]
            for column in ("owner_id", "client_id", "note", "device_name", "created_by", "created_at")
        }
        await conn.execute(
            insert(t.markers).values(
                **values,
                recording_id=split["part_ids"][0 if before else 1],
                at_ms=row["at_ms"] if before else row["at_ms"] - at_ms,
            )
        )


async def _keep_written_title(conn: AsyncConnection, original: Row, split: Row) -> None:
    """A title the user wrote or accepted keeps that origin on the parts, so nothing automatic replaces it."""
    field = (await builtin_fields(conn, original["owner_id"])).get("title")
    if field is None:
        return
    fv = t.field_values.c
    query = select(fv.origin).where(fv.recording_id == original["id"], fv.field_id == field["id"])
    origin = (await conn.execute(query)).scalar_one_or_none()
    if origin not in LOCKED:
        return
    for part_id in split["part_ids"]:
        title = await conn.execute(select(t.recordings.c.title).where(t.recordings.c.id == part_id))
        await set_value(conn, part_id, field, title.scalar_one(), origin)


async def _commit_parts(conn: AsyncConnection, split: Row, parts: list[Path]) -> list[tuple[UUID, int]]:
    """Re-check the original, insert the parts, their markers and jobs, delete it and close the split.

    Returns the chains of other recordings that a meeting track released (`settle`).
    """
    await lock_account(conn, split["owner_id"])
    original = await _original(conn, split, lock=True)
    state = (
        await conn.execute(
            select(t.recording_splits.c.state).where(t.recording_splits.c.id == split["id"]).with_for_update()
        )
    ).scalar_one()
    if state != "running":
        raise SplitReplacedError(str(split["id"]))
    period = await recording_period(conn, original["owner_id"], original["id"])
    original = {**original, "collection_ids": await existing(conn, original["collection_ids"])}
    for index, path in enumerate(parts):
        await conn.execute(insert(t.recordings).values(**_part_values(original, split, index, path)))
    await _move_markers(conn, original, split)
    # With or without tracks: one may still arrive for a part.
    await _keep_written_title(conn, original, split)
    await release_tracks(conn, original["owner_id"], original["id"])
    for part_id in split["part_ids"]:
        await insert_job(conn, {"id": part_id, "owner_id": original["owner_id"], "language": original["language"]}, 1)
    # The trigger queues the original's audio and artifacts for deletion in this transaction.
    await conn.execute(delete(t.recordings).where(t.recordings.c.id == original["id"]))
    # Each part finds its own call, and a track the original left ambiguous may find its recording.
    released = await settle(conn, original["owner_id"], *period)
    await conn.execute(
        update(t.recording_splits)
        .where(t.recording_splits.c.id == split["id"])
        .values(state="done", finished_at=datetime.now(UTC))
    )
    return released


async def _abandon(engine: AsyncEngine, storage: Storage, split_id: str, keys: list[str]) -> None:
    """Fail a cancelled split still `running` and delete its parts; a split the commit already closed keeps them.

    A split whose row is gone (the account was deleted) has no owner left: its parts are deleted too.
    """
    s = t.recording_splits.c
    async with system_tx(engine) as conn:
        failed = (
            await conn.execute(
                update(t.recording_splits)
                .where(s.id == split_id, s.state == "running")
                .values(
                    state="failed",
                    error_code=STORAGE_FAILED,
                    error_message="The split was cancelled (timeout or worker shutdown).",
                    finished_at=datetime.now(UTC),
                )
                .returning(s.id)
            )
        ).first()
        state = None
        if failed is None:
            state = (await conn.execute(select(s.state).where(s.id == split_id))).scalar_one_or_none()
    if failed is not None or state is None:
        await storage.delete_keys(keys)


async def _settle_failure(engine: AsyncEngine, split_id: str, code: str, message: str) -> bool:
    """Fail the split if it is still `running`; `False` when it is `done`, so its parts must not be deleted.

    A failure whose commit outcome is unknown (the reply was lost) is settled against the stored state.
    """
    s = t.recording_splits.c
    async with system_tx(engine) as conn:
        failed = (
            await conn.execute(
                update(t.recording_splits)
                .where(s.id == split_id, s.state == "running")
                .values(state="failed", error_code=code, error_message=message, finished_at=datetime.now(UTC))
                .returning(s.id)
            )
        ).first()
        if failed is not None:
            return True
        state = (await conn.execute(select(s.state).where(s.id == split_id))).scalar_one_or_none()
    # No row: the account was deleted (the split cascades with it), so nothing can own the parts.
    return state != "done"


async def _after_failure(  # noqa: PLR0913, PLR0917
    engine: AsyncEngine,
    storage: Storage,
    redis: ArqRedis,
    split_id: str,
    owner_id: UUID,
    keys: list[str],
    code: str,
    exc: Exception,
) -> str:
    """Fail the split and delete its parts, unless the commit landed or its outcome cannot be read."""
    # An unexpected failure may be of the database, and its text quotes what was being stored.
    message = type(exc).__name__ if code == STORAGE_FAILED else str(exc)[:500]
    try:
        failed = await _settle_failure(engine, split_id, code, message or code)
    except Exception:
        # The outcome of the commit is unknown and cannot be read: the parts stay for the storage reconciliation.
        log.exception("split %s: the stored state could not be read; the parts are kept", split_id)
        return code
    if not failed:
        # The commit landed and only its reply was lost: the parts are the recordings now.
        log.warning("split %s: the commit landed before the failure; the parts are kept", split_id)
        await next_for(engine, redis, owner_id)
        return "done"
    with contextlib.suppress(Exception):
        await storage.delete_keys(keys)
    return code


async def run_split(engine: AsyncEngine, storage: Storage, redis: ArqRedis, split_id: str, cutter: Cutter = cut) -> str:
    """The `split_recording` job: cut, upload, then swap the original for its parts in one transaction."""
    async with system_tx(engine) as conn:
        split = await _claim(conn, split_id)
        if split is None:
            return "finished"
        try:
            original = await _original(conn, split, lock=False)
        except SplitAbortedError as exc:
            await fail_split(conn, split_id, exc.code, str(exc))
            return exc.code
    keys = [audio_key(original["owner_id"], part_id) for part_id in split["part_ids"]]
    try:
        with tempfile.TemporaryDirectory(prefix="eclume-split-") as work:
            workdir = Path(work)
            source = workdir / "source"
            await storage.download_to(original["audio_key"], source)
            parts = await asyncio.to_thread(
                cutter, source, split["at_ms"], original["duration_ms"], workdir, keep_after=not split["discard_after"]
            )
            for path, key in zip(parts, keys, strict=True):
                await storage.upload_from(path, key, PART_CONTENT_TYPE)
            async with system_tx(engine) as conn:
                released = await _commit_parts(conn, split, parts)
    except asyncio.CancelledError:
        # arq's timeout or a worker shutdown: not an `Exception`, so it is cleaned up here and re-raised.
        log.warning("split %s cancelled", split_id)
        try:
            await asyncio.shield(_abandon(engine, storage, split_id, keys))
        except Exception:
            log.exception("split %s: the cleanup after the cancellation failed", split_id)
        raise
    except SplitReplacedError:
        # A request replaced this split (and failed it) while it was cutting: its parts are only orphans.
        log.warning("split %s was replaced while running", split_id)
        with contextlib.suppress(Exception):
            await storage.delete_keys(keys)
        return "replaced"
    except Exception as exc:
        # Every failure leaves the original as it was and fails the split.
        code = getattr(exc, "code", None)
        code = code if code in {AUDIO_CUT_FAILED, RECORDING_CHANGED, RECORDING_GONE} else STORAGE_FAILED
        log.warning("split %s failed: %s", split_id, code, exc_info=code == STORAGE_FAILED)
        return await _after_failure(engine, storage, redis, split_id, original["owner_id"], keys, code, exc)
    await resume_chains(redis, released)
    await next_for(engine, redis, original["owner_id"])
    return "done"
