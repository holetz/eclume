"""The end of an upload whose object is assembled: hash, recording, job and dispatch.

The `complete` route and the worker share it, so nothing here loads the web framework. Rules in
docs/standards/code/server-nucleo.md `§Upload and audio`.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import PurePath
from typing import TYPE_CHECKING, Annotated, Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, ValidationError
from redis.exceptions import RedisError
from sqlalchemy import insert, select, update

from eclume_server import quotas
from eclume_server.agenda_types import apply_type
from eclume_server.collection_ids import existing
from eclume_server.db import tables as t
from eclume_server.db.session import system_tx, user_tx
from eclume_server.db.violations import refusing
from eclume_server.dispatch import dispatch_after_commit
from eclume_server.fields import mark_edited
from eclume_server.input_limits import IN_RANGE, MAX_CONTENT_TYPE, RecordingTag, StoredBigInt, StoredText
from eclume_server.markers import MAX_BATCH, MarkerInput, upsert_markers
from eclume_server.meeting_tracks import settle_recording
from eclume_server.pipeline import lock_account
from eclume_server.problems import HASH_MISMATCH, ApiProblemError, conflict, internal_error, not_found
from eclume_server.queue import resume_chains
from eclume_server.quotas import lock_owner_uploads
from eclume_server.recordings import get_visible, insert_job
from eclume_server.redis_answers import ask
from eclume_server.storage import MultipartGoneError, ObjectGoneError
from eclume_server.tags import adopt

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable, Sequence

    from arq.connections import ArqRedis
    from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

    from eclume_server.serialize import Row
    from eclume_server.storage import Storage

log = logging.getLogger(__name__)

COMPLETING_TTL_S = 120
COMPLETING_RENEW_S = 30
COMPLETING_RETRY_S = 5
# Statuses of an upload that has its recording.
COMPLETED = ("completed", "deduplicated")
# Releases the lock only if it is still this request's.
_UNLOCK = "if redis.call('GET', KEYS[1]) == ARGV[1] then redis.call('DEL', KEYS[1]) end"

# A language (`pt`, `pt-BR`) or `auto`: the engine detects it and the recording stores the detected one.
LANGUAGE = r"^(auto|[a-z]{2,3}(-[A-Z]{2})?)$"
Kind = Literal["meeting", "note"]
RecordedAtSource = Literal["capture", "file_metadata", "user", "upload"]


class Capture(BaseModel):
    """Schema `Capture`."""

    meeting_app: Literal["teams", "meet", "zoom", "other"] | None = None
    device_name: StoredText | None = None
    client_version: StoredText | None = None


class UploadCreate(BaseModel):
    """Schema `UploadCreate`."""

    filename: StoredText = Field(min_length=1, max_length=255)
    # It becomes a header of the storage, which refuses control characters (all but tab) and about 8 KB of headers.
    content_type: str = Field(
        max_length=MAX_CONTENT_TYPE,
        pattern=r"^(audio|video)/[A-Za-z0-9.+-]+([ \t]*;[^\x00-\x08\x0A-\x1F\x7F]*)?$",
    )
    size_bytes: StoredBigInt = Field(ge=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    title: StoredText | None = Field(default=None, min_length=1)
    recorded_at: Annotated[datetime, IN_RANGE] | None = None
    recorded_at_source: RecordedAtSource | None = None
    kind: Kind | None = None
    agenda_type_id: UUID | None = None
    markers: list[MarkerInput] = Field(default_factory=list, max_length=MAX_BATCH)
    duration_ms: StoredBigInt | None = Field(default=None, ge=0)
    language: str | None = Field(default=None, pattern=LANGUAGE)
    source: Literal["desktop", "mobile", "upload", "api"] | None = None
    capture: Capture | None = None
    tags: list[RecordingTag] = Field(default_factory=list)
    collection_ids: list[UUID] = Field(default_factory=list)
    metadata: dict[StoredText, StoredText] = Field(default_factory=dict)


async def upload_row(conn: AsyncConnection, upload_id: UUID, *, lock: bool = False) -> Any:  # noqa: ANN401
    """The upload, 404 when the transaction does not see it."""
    query = select(t.uploads).where(t.uploads.c.id == upload_id)
    if lock:
        query = query.with_for_update()
    row = (await conn.execute(query)).mappings().first()
    if row is None:
        raise not_found("Upload does not exist or is not accessible.")
    return row


def closed(status: str) -> Exception:
    """409 of an upload that is no longer open."""
    if status == "expired":
        return conflict("The upload expired; start another one.", code="upload_expired")
    return conflict(f"The upload is {status}.")


async def expire(engine: AsyncEngine, upload_id: UUID) -> Row:
    """The upload has neither multipart nor object: it is `expired`, unless what removed them closed it; the row."""
    async with system_tx(engine) as conn:
        await conn.execute(
            update(t.uploads)
            .where(t.uploads.c.id == upload_id, t.uploads.c.status == "in_progress")
            .values(status="expired")
        )
        return await upload_row(conn, upload_id)


@asynccontextmanager
async def _completing(redis: ArqRedis, upload_id: UUID) -> AsyncIterator[None]:
    """Lock of an in-progress `complete`, renewed while S3 works.

    Another `complete` while the lock is held gets 409 `upload_completing`; a dead process's lock
    expires after `COMPLETING_TTL_S` and the next `complete` resumes (the S3 step is idempotent).
    A Redis silent for `REDIS_TIMEOUT_S` is not waited for: without the lock the request is refused with nothing
    done, and a release that fails is left to the expiry, because the upload may already be committed.
    """
    key = f"eclume:upload:completing:{upload_id}"
    token = uuid4().hex
    try:
        locked = await ask(redis, quotas.REDIS_TIMEOUT_S, "SET", key, token, "NX", "EX", COMPLETING_TTL_S)
    except (RedisError, OSError) as exc:
        log.warning("complete refused: its lock in Redis did not answer: %r", exc)
        raise internal_error() from exc
    if not locked:
        raise ApiProblemError(
            409,
            "upload_completing",
            "Another request is completing this upload; try again in a moment.",
            headers={"Retry-After": str(COMPLETING_RETRY_S)},
        )

    async def renew() -> None:
        while True:
            await asyncio.sleep(COMPLETING_RENEW_S)
            try:
                await redis.expire(key, COMPLETING_TTL_S)
            except (RedisError, OSError) as exc:  # the next round tries again, within the lock's life
                log.warning("the lock of a complete was not renewed, Redis did not answer: %r", exc)

    renewal = asyncio.create_task(renew())
    try:
        yield
    finally:
        renewal.cancel()
        try:
            await ask(redis, quotas.REDIS_TIMEOUT_S, "EVAL", _UNLOCK, 1, key, token)
        except (RedisError, OSError) as exc:
            log.warning("the lock of a complete is left to expire, Redis did not answer: %r", exc)


async def complete(  # noqa: PLR0913
    engine: AsyncEngine,
    storage: Storage,
    redis: ArqRedis,
    row: Row,
    digest: Callable[[], Awaitable[str]],
    *,
    source: str,
) -> Row:
    """Ends an open upload under its lock and returns the recording.

    `digest` leaves the object assembled and returns its SHA-256, outside any transaction; a short `FOR UPDATE` one,
    as the owner, then writes recording and job. `source` is the one of an upload that declared none.
    """
    upload_id, owner_id = row["id"], row["owner_id"]
    async with _completing(redis, upload_id):
        try:
            actual = await digest()
        except (MultipartGoneError, ObjectGoneError):
            gone = await expire(engine, upload_id)
            raise closed(gone["status"]) from None
        taken = conflict("Another upload of this content completed at the same time; try again.")
        with refusing("recordings_owner_id_content_hash_key", taken):
            async with user_tx(engine, owner_id) as conn:
                row = await upload_row(conn, upload_id, lock=True)
                if row["status"] in COMPLETED:
                    finished = _Finished(row["recording_id"])
                elif row["status"] == "in_progress":
                    finished = await _finish(conn, row, actual, source)
                else:
                    raise closed(row["status"])
                recording = await get_visible(conn, finished.recording_id)
    if finished.discard:
        await storage.delete_recording(row["audio_key"], row["new_recording_id"])
    await resume_chains(redis, finished.released)
    if finished.dispatch:
        await dispatch_after_commit(engine, redis, owner_id)
    return recording


async def agenda_type_row(conn: AsyncConnection, agenda_type_id: UUID) -> Row | None:
    """The agenda type, if the transaction sees it."""
    return (await conn.execute(select(t.agenda_types).where(t.agenda_types.c.id == agenda_type_id))).mappings().first()


async def add_markers(conn: AsyncConnection, recording_id: UUID, requested: dict[str, Any], owner_id: UUID) -> None:
    """The markers requested in the upload, with the capture device."""
    await upsert_markers(
        conn,
        owner_id=owner_id,
        recording_id=recording_id,
        markers=requested.get("markers") or [],
        device_name=(requested.get("capture") or {}).get("device_name"),
        created_by=owner_id,
    )


def recorded_at_source(requested: dict[str, Any], source: str) -> str:
    """The requested source, or the rule: the recording app's clock, the given date, or the upload time."""
    if requested.get("recorded_at_source"):
        return requested["recorded_at_source"]
    if not requested.get("recorded_at"):
        return "upload"
    return "capture" if source in {"desktop", "mobile"} else "user"


def _still_taken(row: Row) -> dict[str, Any]:
    """The stored request without what the create refuses today: a limit newer than the upload never costs its audio."""
    requested = row["request"]
    file = {key: row[key] for key in ("filename", "content_type", "size_bytes", "sha256")}
    refused: set[tuple[int | str, ...]] = set()
    try:
        UploadCreate.model_validate({**requested, **file})
    except ValidationError as exc:
        refused = {error["loc"][:2] for error in exc.errors() if error["loc"][0] not in file}
    if not refused:
        return requested
    taken: dict[str, Any] = {}
    for name, value in requested.items():
        if (name,) in refused:
            continue
        if isinstance(value, list):
            taken[name] = [item for index, item in enumerate(value) if (name, index) not in refused]
        elif isinstance(value, dict):
            taken[name] = {key: item for key, item in value.items() if (name, key) not in refused}
        else:
            taken[name] = value
    if "recorded_at" not in taken:
        # The upload time takes its place, and its source with it.
        taken.pop("recorded_at_source", None)
    log.warning("upload %s: left out what is refused today in %s", row["id"], sorted({str(loc[0]) for loc in refused}))
    return taken


@dataclass(frozen=True)
class _Finished:
    """What a completed upload left to do after the commit."""

    recording_id: UUID
    # There is a job to dispatch.
    dispatch: bool = False
    # The object is a duplicate, to be deleted.
    discard: bool = False
    # Chains of other recordings, released by a meeting track that names their speakers.
    released: Sequence[tuple[UUID, int]] = ()


async def _finish(conn: AsyncConnection, row: Row, actual: str, source: str) -> _Finished:
    """Writes the recording and job of the assembled object with hash `actual`; `source` if the request has none."""
    owner_id = row["owner_id"]
    key = row["audio_key"]
    matches = actual == row["sha256"]
    requested = _still_taken(row)
    recording_id = row["new_recording_id"]
    now = datetime.now(UTC)
    capture = requested.get("capture")
    source = requested.get("source") or source
    values = {
        "id": recording_id,
        "owner_id": owner_id,
        "title": requested.get("title") or PurePath(row["filename"]).stem or row["filename"],
        "status": "queued" if matches else "failed",
        "kind": requested.get("kind") or "meeting",
        "source": source,
        "recorded_at": datetime.fromisoformat(requested["recorded_at"]) if requested.get("recorded_at") else now,
        "recorded_at_source": recorded_at_source(requested, source),
        "duration_ms": requested.get("duration_ms"),
        "language": requested.get("language"),
        "size_bytes": row["size_bytes"],
        "content_type": row["content_type"],
        # With a mismatched hash, the recording stores the real hash: the declared one stays free for a new upload.
        "content_hash": f"sha256:{actual}",
        "audio_key": key,
        "tags": requested.get("tags") or [],
        "metadata": requested.get("metadata") or {},
        "capture": capture,
    }
    # Same lock as the quota check: a concurrent completion of the same content sees this recording, not a unique violation.
    await lock_owner_uploads(conn, owner_id)
    duplicate = (
        await conn.execute(
            # Held until the commit: a duplicate being deleted is none.
            select(t.recordings.c.id)
            .where(t.recordings.c.owner_id == owner_id, t.recordings.c.content_hash == values["content_hash"])
            .with_for_update(key_share=True)
        )
    ).scalar()
    if duplicate is not None:
        # The real content already belongs to another of the user's recordings: the upload becomes deduplicated.
        await conn.execute(
            update(t.uploads)
            .where(t.uploads.c.id == row["id"])
            .values(status="deduplicated", recording_id=duplicate, completed_at=now)
        )
        await add_markers(conn, duplicate, requested, owner_id)
        return _Finished(duplicate, discard=True)
    # Before the new row is written: every path takes the account, then recording rows.
    await lock_account(conn, owner_id)
    values["tags"] = await adopt(conn, owner_id, values["tags"])
    # Collections requested at creation that the user deleted while the upload ran are left out.
    values["collection_ids"] = await existing(conn, [UUID(c) for c in requested.get("collection_ids") or []])
    await conn.execute(insert(t.recordings).values(**values))
    await add_markers(conn, recording_id, requested, owner_id)
    # Title and tags requested in the upload are the user's; with no title (the file name), the automatic one replaces it.
    await mark_edited(
        conn, recording_id, owner_id, {key: values[key] for key in ("title", "tags") if requested.get(key)}
    )
    # The type chosen when stopping the recording is the user's (source `edited`): no detection needed.
    # After the user's values: the title pattern does not replace a title the user wrote.
    agenda_type = (
        await agenda_type_row(conn, UUID(requested["agenda_type_id"])) if requested.get("agenda_type_id") else None
    )
    if agenda_type is not None:
        inserted = (await conn.execute(select(t.recordings).where(t.recordings.c.id == recording_id))).mappings().one()
        await apply_type(conn, inserted, agenda_type, "edited")
    recording = {"id": recording_id, "owner_id": owner_id, "language": values["language"]}
    error = None if matches else (HASH_MISMATCH, "O SHA-256 do arquivo recebido difere do declarado no upload.")
    await insert_job(conn, recording, 1, error=error)
    # After the job: a track does not match an upload that failed its hash check.
    released = await settle_recording(conn, owner_id, recording_id)
    await conn.execute(
        update(t.uploads)
        .where(t.uploads.c.id == row["id"])
        .values(status="completed", recording_id=recording_id, completed_at=now)
    )
    return _Finished(recording_id, dispatch=matches, released=released)
