"""Resumable upload in parts (S3 multipart orchestrated by the API), with dedup and resume by hash.

Each part's URL is the API's own `PUT /api/v1/uploads/{id}/parts/{n}`, signed like an S3
presigned URL (`?expires=&sig=`): the URL authorizes itself and needs no credential or CSRF.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import PurePath
from typing import TYPE_CHECKING, Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Path, Request, Response
from pydantic import BaseModel, Field, ValidationError
from redis.exceptions import RedisError
from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from eclume_server import quotas
from eclume_server.agenda_types import apply_type
from eclume_server.auth import Principal, requires
from eclume_server.collection_ids import existing, settled
from eclume_server.context import AppContext, get_ctx
from eclume_server.db import tables as t
from eclume_server.db.session import system_tx, user_tx
from eclume_server.db.violations import refusing
from eclume_server.dispatch import dispatch_after_commit
from eclume_server.fields import mark_edited
from eclume_server.input_limits import IN_RANGE, MAX_CONTENT_TYPE, RecordingTag, StoredBigInt, StoredText
from eclume_server.markers import MAX_BATCH, MarkerInput, upsert_markers
from eclume_server.meeting_tracks import settle_recording
from eclume_server.pagination import iso
from eclume_server.pipeline import lock_account
from eclume_server.problems import (
    HASH_MISMATCH,
    ApiProblemError,
    conflict,
    forbidden,
    internal_error,
    invalid_field,
    not_found,
    payload_too_large,
    unauthorized,
    validation_failed,
)
from eclume_server.queue import resume_chains
from eclume_server.quotas import check_upload, lock_owner_uploads
from eclume_server.recordings import get_visible, insert_job, render
from eclume_server.redis_answers import ask
from eclume_server.security import sign, signature_matches
from eclume_server.serialize import Row
from eclume_server.storage import MultipartGoneError, ObjectGoneError, audio_key
from eclume_server.tags import adopt

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Sequence

log = logging.getLogger(__name__)

COMPLETING_TTL_S = 120
COMPLETING_RENEW_S = 30
COMPLETING_RETRY_S = 5
# ETag of the parts of an assembled object: the storage no longer has theirs, and `complete` compares none.
ASSEMBLED_ETAG = '"assembled"'
# Releases the lock only if it is still this request's.
_UNLOCK = "if redis.call('GET', KEYS[1]) == ARGV[1] then redis.call('DEL', KEYS[1]) end"

router = APIRouter()
Ctx = Annotated[AppContext, Depends(get_ctx)]
Writer = Annotated[Principal, Depends(requires("recordings:write"))]
PartNumber = Annotated[int, Path(ge=1, le=10000)]

MAX_PARTS = 10_000
FIRST_PART_URLS = 100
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


class PartUrlsRequest(BaseModel):
    """Schema `PartUrlsRequest`."""

    part_numbers: list[Annotated[int, Field(ge=1, le=MAX_PARTS)]] = Field(min_length=1, max_length=1000)


class CompletedPart(BaseModel):
    """Item of `UploadComplete.parts`."""

    part_number: int = Field(ge=1, le=MAX_PARTS)
    etag: str


class UploadComplete(BaseModel):
    """Schema `UploadComplete`."""

    parts: list[CompletedPart] = Field(min_length=1)


def _now() -> datetime:
    return datetime.now(UTC)


def _status(row: Row) -> str:
    if row["status"] == "in_progress" and row["expires_at"] <= _now():
        return "expired"
    return row["status"]


def _part_size(row: Row, part_number: int) -> int:
    """Expected part size: `part_size`, except the last one, which carries the remainder."""
    if part_number < row["part_count"]:
        return row["part_size"]
    return row["size_bytes"] - row["part_size"] * (row["part_count"] - 1)


def _part_url(ctx: AppContext, request: Request, row: Row, part_number: int) -> dict[str, Any]:
    expires_at = min(_now() + timedelta(seconds=ctx.settings.part_url_ttl_seconds), row["expires_at"])
    expires = int(expires_at.timestamp())
    base = (ctx.settings.public_url or str(request.base_url)).rstrip("/")
    sig = sign(ctx.settings.secret_key, "part", row["id"], part_number, expires)
    return {
        "part_number": part_number,
        "method": "PUT",
        "url": f"{base}/api/v1/uploads/{row['id']}/parts/{part_number}?expires={expires}&sig={sig}",
        "headers": {"Content-Type": "application/octet-stream"},
        "expires_at": iso(datetime.fromtimestamp(expires, UTC)),
    }


async def _assembled(ctx: AppContext, row: Row) -> bool:
    """Whether a `complete` that failed later left the whole object: only `complete` is missing, at any time."""
    return row["status"] == "in_progress" and await ctx.storage.object_size(row["audio_key"]) == row["size_bytes"]


async def _progress(ctx: AppContext, row: Row) -> tuple[str, list[dict[str, Any]]]:
    """The status and the parts the storage has; an assembled object has them all, so the client only completes."""
    status = _status(row)
    if status == "in_progress":
        try:
            parts = await ctx.storage.list_parts(row["audio_key"], row["s3_upload_id"])
        except MultipartGoneError:
            status = "expired"
        else:
            return status, [{"part_number": p.part_number, "etag": p.etag, "size_bytes": p.size_bytes} for p in parts]
    if status == "expired" and await _assembled(ctx, row):
        numbers = range(1, row["part_count"] + 1)
        return "in_progress", [
            {"part_number": n, "etag": ASSEMBLED_ETAG, "size_bytes": _part_size(row, n)} for n in numbers
        ]
    return status, []


def upload_json(row: Row, status: str, received: list[dict[str, Any]], parts: list[dict[str, Any]]) -> dict[str, Any]:
    """Schema `Upload`."""
    return {
        "id": str(row["id"]),
        "status": status,
        "filename": row["filename"],
        "content_type": row["content_type"],
        "size_bytes": row["size_bytes"],
        "sha256": row["sha256"],
        "part_size": row["part_size"],
        "part_count": row["part_count"],
        "parts_received": received,
        "parts": parts,
        "recording_id": str(row["recording_id"]) if row["recording_id"] else None,
        "expires_at": iso(row["expires_at"]),
        "created_at": iso(row["created_at"]),
    }


def _resumed(ctx: AppContext, request: Request, row: Row, received: list[dict[str, Any]]) -> dict[str, Any]:
    done = {part["part_number"] for part in received}
    pending = [n for n in range(1, row["part_count"] + 1) if n not in done][:FIRST_PART_URLS]
    return upload_json(row, "in_progress", received, [_part_url(ctx, request, row, n) for n in pending])


async def _get_upload(conn: AsyncConnection, upload_id: UUID, *, lock: bool = False) -> Any:  # noqa: ANN401
    query = select(t.uploads).where(t.uploads.c.id == upload_id)
    if lock:
        query = query.with_for_update()
    row = (await conn.execute(query)).mappings().first()
    if row is None:
        raise not_found("Upload does not exist or is not accessible.")
    return row


def _closed(status: str) -> Exception:
    if status == "expired":
        return conflict("The upload expired; start another one.", code="upload_expired")
    return conflict(f"The upload is {status}.")


async def _expire(ctx: AppContext, upload_id: UUID) -> Row:
    """The upload has neither multipart nor object: it is `expired`, unless what removed them closed it; the row."""
    async with system_tx(ctx.engine) as conn:
        await conn.execute(
            update(t.uploads)
            .where(t.uploads.c.id == upload_id, t.uploads.c.status == "in_progress")
            .values(status="expired")
        )
        return await _get_upload(conn, upload_id)


def _require_open(row: Row, *, assembled: bool = False) -> None:
    status = row["status"] if assembled else _status(row)
    if status != "in_progress":
        raise _closed(status)


@router.post("/uploads", status_code=201)
async def create_upload(
    body: UploadCreate, request: Request, response: Response, principal: Writer, ctx: Ctx
) -> dict[str, Any]:
    """Starts an upload; the hash of a user's recording deduplicates (200), that of an open upload resumes."""
    part_size = ctx.settings.upload_part_size
    part_count = math.ceil(body.size_bytes / part_size)
    if part_count > MAX_PARTS:
        raise invalid_field("size_bytes", f"file larger than {MAX_PARTS} parts of {part_size} bytes")
    if body.recorded_at is None and body.recorded_at_source not in {None, "upload"}:
        raise invalid_field("recorded_at_source", "without recorded_at, the date is the upload's")
    now = _now()
    expires_at = now + timedelta(days=ctx.settings.upload_ttl_days)
    request_fields = body.model_dump(mode="json", exclude={"filename", "content_type", "size_bytes", "sha256"})
    base = {
        "owner_id": principal.user_id,
        "filename": body.filename,
        "content_type": body.content_type,
        "size_bytes": body.size_bytes,
        "sha256": body.sha256,
        "part_size": part_size,
        "request": request_fields,
        "expires_at": expires_at,
    }
    taken = conflict("Another upload of this file started at the same time; try again.")
    with refusing("uploads_in_progress_idx", taken):
        async with user_tx(ctx.engine, principal.user_id) as conn:
            await settled(conn, body.collection_ids)
            if body.agenda_type_id is not None and await _agenda_type(conn, body.agenda_type_id) is None:
                raise invalid_field("agenda_type_id", "agenda type does not exist or is not accessible")
            duplicate = (
                await conn.execute(
                    # Held until the commit: a duplicate being deleted is none.
                    select(t.recordings.c.id)
                    .where(
                        t.recordings.c.owner_id == principal.user_id,
                        t.recordings.c.content_hash == f"sha256:{body.sha256}",
                    )
                    .with_for_update(key_share=True)
                )
            ).scalar()
            if duplicate is not None:
                row = (
                    (
                        await conn.execute(
                            insert(t.uploads)
                            .values(
                                **base,
                                status="deduplicated",
                                part_count=0,
                                new_recording_id=duplicate,
                                recording_id=duplicate,
                                completed_at=now,
                            )
                            .returning(t.uploads)
                        )
                    )
                    .mappings()
                    .one()
                )
                # The app may have crashed after uploading the audio: the markers go into the existing recording.
                await _add_markers(conn, duplicate, request_fields, principal)
                response.status_code = 200
                return upload_json(row, row["status"], [], [])

            open_upload = (
                (
                    await conn.execute(
                        select(t.uploads)
                        .where(
                            t.uploads.c.owner_id == principal.user_id,
                            t.uploads.c.sha256 == body.sha256,
                            t.uploads.c.status == "in_progress",
                        )
                        .with_for_update()
                    )
                )
                .mappings()
                .first()
            )
            if open_upload is not None:
                same_file = open_upload["size_bytes"] == body.size_bytes
                closed = "expired" if same_file and _status(open_upload) == "in_progress" else "aborted"
                if closed == "aborted":
                    # Before looking for the object: with no multipart, no `complete` assembles it afterwards.
                    await ctx.storage.abort_multipart(open_upload["audio_key"], open_upload["s3_upload_id"])
                if same_file:
                    status, received = await _progress(ctx, open_upload)
                    if status == "in_progress":
                        return _resumed(ctx, request, open_upload, received)
                # Without the whole object, this upload is closed and another starts.
                await conn.execute(update(t.uploads).where(t.uploads.c.id == open_upload["id"]).values(status=closed))

            await check_upload(conn, principal.user_id, body.size_bytes)
            recording_id = uuid4()
            key = audio_key(principal.user_id, recording_id)
            s3_upload_id = await ctx.storage.create_multipart(key, body.content_type)
            row = (
                (
                    await conn.execute(
                        insert(t.uploads)
                        .values(
                            **base,
                            status="in_progress",
                            part_count=part_count,
                            new_recording_id=recording_id,
                            audio_key=key,
                            s3_upload_id=s3_upload_id,
                        )
                        .returning(t.uploads)
                    )
                )
                .mappings()
                .one()
            )
    pending = range(1, min(part_count, FIRST_PART_URLS) + 1)
    return upload_json(row, row["status"], [], [_part_url(ctx, request, row, n) for n in pending])


@router.get("/uploads/{upload_id}")
async def get_upload(upload_id: UUID, principal: Writer, ctx: Ctx) -> dict[str, Any]:
    """Upload state, with the parts storage has already confirmed."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        row = await _get_upload(conn, upload_id)
    status, received = await _progress(ctx, row)
    if status == "expired" and _status(row) == "in_progress":
        row = await _expire(ctx, upload_id)
        status = row["status"]
    return upload_json(row, status, received, [])


@router.delete("/uploads/{upload_id}", status_code=204)
async def abort_upload(upload_id: UUID, principal: Writer, ctx: Ctx) -> Response:
    """Aborts an in-progress upload and discards its parts or its object; in any other state, nothing changes."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        row = await _get_upload(conn, upload_id, lock=True)
        if row["status"] == "in_progress":
            await ctx.storage.abort_multipart(row["audio_key"], row["s3_upload_id"])
            await ctx.storage.delete_keys([row["audio_key"]])
            await conn.execute(update(t.uploads).where(t.uploads.c.id == upload_id).values(status="aborted"))
    return Response(status_code=204)


@router.post("/uploads/{upload_id}/part-urls")
async def create_part_urls(
    upload_id: UUID, body: PartUrlsRequest, request: Request, principal: Writer, ctx: Ctx
) -> dict[str, Any]:
    """Fresh URLs for the requested parts (including to replace expired URLs)."""
    if len(set(body.part_numbers)) != len(body.part_numbers):
        raise invalid_field("part_numbers", "repeated numbers")
    async with user_tx(ctx.engine, principal.user_id) as conn:
        row = await _get_upload(conn, upload_id)
    _require_open(row)
    beyond = [n for n in body.part_numbers if n > row["part_count"]]
    if beyond:
        raise invalid_field("part_numbers", f"the upload has {row['part_count']} parts")
    return {"parts": [_part_url(ctx, request, row, n) for n in body.part_numbers]}


@router.put("/uploads/{upload_id}/parts/{part_number}")
async def put_part(
    upload_id: UUID,
    part_number: PartNumber,
    request: Request,
    ctx: Ctx,
    expires: int | None = None,
    sig: str | None = None,
) -> Response:
    """Stores one part; the URL signature is the authorization."""
    if (
        expires is None
        or not sig
        or not signature_matches(ctx.settings.secret_key, sig, "part", upload_id, part_number, expires)
    ):
        raise unauthorized("Invalid part URL: use the `url` received from the upload.")
    if expires < time.time():
        raise forbidden("Expired part URL: ask for another one at part-urls.")
    async with system_tx(ctx.engine) as conn:
        row = await _get_upload(conn, upload_id)
    _require_open(row)
    if part_number > row["part_count"]:
        raise conflict(f"The upload has {row['part_count']} parts.")
    expected = _part_size(row, part_number)
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) != expected:
        raise conflict(f"Part {part_number} must have {expected} bytes.")
    data = await _read_part(request, expected)
    if len(data) != expected:
        raise conflict(f"Part {part_number} must have {expected} bytes.")
    try:
        etag = await ctx.storage.upload_part(row["audio_key"], row["s3_upload_id"], part_number, data)
    except MultipartGoneError:
        if not await _assembled(ctx, row):
            closed = await _expire(ctx, upload_id)
            raise _closed(closed["status"]) from None
        etag = ASSEMBLED_ETAG
    return Response(status_code=200, headers={"ETag": etag})


async def _read_part(request: Request, expected: int) -> bytearray:
    """The part body, read in chunks; exceeding `expected` is a 413 without reading the rest."""
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > expected:
            raise payload_too_large(expected)
    return data  # boto3 accepts a bytearray: no `bytes(data)` copy (up to 8 MiB per part)


@asynccontextmanager
async def _completing(ctx: AppContext, upload_id: UUID) -> AsyncIterator[None]:
    """Lock of an in-progress `complete`, renewed while S3 works.

    Another `complete` while the lock is held gets 409 `upload_completing`; a dead process's lock
    expires after `COMPLETING_TTL_S` and the next `complete` resumes (the S3 step is idempotent).
    A Redis silent for `REDIS_TIMEOUT_S` is not waited for: without the lock the request is refused with nothing
    done, and a release that fails is left to the expiry, because the upload may already be committed.
    """
    redis = ctx.queue.pool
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


@router.post("/uploads/{upload_id}/complete", status_code=201)
async def complete_upload(upload_id: UUID, body: UploadComplete, principal: Writer, ctx: Ctx) -> dict[str, Any]:
    """Assembles the object, checks the SHA-256, creates the recording and enqueues the transcription.

    In three steps, with no S3 inside a transaction: reads the upload; under the lock, assembles the
    multipart and computes the hash; in a short `FOR UPDATE` transaction, writes recording and job.
    """
    async with user_tx(ctx.engine, principal.user_id) as conn:
        row = await _get_upload(conn, upload_id)
        done = row["status"] in {"completed", "deduplicated"}
        recording = await get_visible(conn, row["recording_id"]) if done else None
    if recording is not None:
        return (await render(ctx, principal.user_id, [recording]))[0]
    _require_open(row, assembled=_status(row) == "expired" and await _assembled(ctx, row))
    async with _completing(ctx, upload_id):
        try:
            actual = await _assemble(ctx, row, body)
        except (MultipartGoneError, ObjectGoneError):
            closed = await _expire(ctx, upload_id)
            raise _closed(closed["status"]) from None
        taken = conflict("Another upload of this content completed at the same time; try again.")
        with refusing("recordings_owner_id_content_hash_key", taken):
            async with user_tx(ctx.engine, principal.user_id) as conn:
                row = await _get_upload(conn, upload_id, lock=True)
                if row["status"] in {"completed", "deduplicated"}:
                    finished = _Finished(row["recording_id"])
                else:
                    _require_open(row, assembled=True)
                    finished = await _finish(conn, row, principal, actual)
                recording = await get_visible(conn, finished.recording_id)
    if finished.discard:
        await ctx.storage.delete_recording(row["audio_key"], row["new_recording_id"])
    await resume_chains(ctx.queue.pool, finished.released)
    if finished.dispatch:
        await dispatch_after_commit(ctx.engine, ctx.queue.pool, principal.user_id)
    return (await render(ctx, principal.user_id, [recording]))[0]


async def _assemble(ctx: AppContext, row: Row, body: UploadComplete) -> str:
    """Closes the multipart (if not yet assembled) and returns the object's SHA-256.

    A missing multipart with the object present was already assembled, by a `complete` whose commit failed or by a call
    whose answer was lost: it goes on without reassembling. Missing with no object is `MultipartGoneError`, and an
    object removed before its hash is known, `ObjectGoneError`.
    """
    key = row["audio_key"]
    try:
        await _check_parts(ctx, row, body)
        parts = await ctx.storage.list_parts(key, row["s3_upload_id"])
        await ctx.storage.complete_multipart(key, row["s3_upload_id"], [(p.part_number, p.etag) for p in parts])
    except MultipartGoneError:
        if not await ctx.storage.head_object(key):
            raise
    return await ctx.storage.sha256(key)


async def _check_parts(ctx: AppContext, row: Row, body: UploadComplete) -> None:
    numbers = [part.part_number for part in body.parts]
    if sorted(numbers) != list(range(1, row["part_count"] + 1)):
        raise invalid_field("parts", f"send each of the {row['part_count']} parts once")
    stored = {
        part.part_number: part.etag for part in await ctx.storage.list_parts(row["audio_key"], row["s3_upload_id"])
    }
    errors = [
        {"field": f"parts[{i}].etag", "message": "parte ausente ou com ETag diferente do armazenado"}
        for i, part in enumerate(body.parts)
        if stored.get(part.part_number, "").strip('"') != part.etag.strip('"')
    ]
    if errors:
        raise validation_failed(errors)


async def _agenda_type(conn: AsyncConnection, agenda_type_id: UUID) -> Row | None:
    return (await conn.execute(select(t.agenda_types).where(t.agenda_types.c.id == agenda_type_id))).mappings().first()


async def _add_markers(
    conn: AsyncConnection, recording_id: UUID, requested: dict[str, Any], principal: Principal
) -> None:
    """The markers requested in the upload, with the capture device."""
    await upsert_markers(
        conn,
        owner_id=principal.user_id,
        recording_id=recording_id,
        markers=requested.get("markers") or [],
        device_name=(requested.get("capture") or {}).get("device_name"),
        created_by=principal.user_id,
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


async def _finish(conn: AsyncConnection, row: Row, principal: Principal, actual: str) -> _Finished:
    """Writes the recording and job of the assembled object with hash `actual`."""
    key = row["audio_key"]
    matches = actual == row["sha256"]
    requested = _still_taken(row)
    recording_id = row["new_recording_id"]
    now = _now()
    capture = requested.get("capture")
    source = requested.get("source") or ("api" if principal.method == "pat" else "upload")
    values = {
        "id": recording_id,
        "owner_id": principal.user_id,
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
    await lock_owner_uploads(conn, principal.user_id)
    duplicate = (
        await conn.execute(
            # Held until the commit: a duplicate being deleted is none.
            select(t.recordings.c.id)
            .where(t.recordings.c.owner_id == principal.user_id, t.recordings.c.content_hash == values["content_hash"])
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
        await _add_markers(conn, duplicate, requested, principal)
        return _Finished(duplicate, discard=True)
    # Before the new row is written: every path takes the account, then recording rows.
    await lock_account(conn, principal.user_id)
    values["tags"] = await adopt(conn, principal.user_id, values["tags"])
    # Collections requested at creation that the user deleted while the upload ran are left out.
    values["collection_ids"] = await existing(conn, [UUID(c) for c in requested.get("collection_ids") or []])
    await conn.execute(insert(t.recordings).values(**values))
    await _add_markers(conn, recording_id, requested, principal)
    # Title and tags requested in the upload are the user's; with no title (the file name), the automatic one replaces it.
    await mark_edited(
        conn, recording_id, principal.user_id, {key: values[key] for key in ("title", "tags") if requested.get(key)}
    )
    # The type chosen when stopping the recording is the user's (source `edited`): no detection needed.
    # After the user's values: the title pattern does not replace a title the user wrote.
    agenda_type = (
        await _agenda_type(conn, UUID(requested["agenda_type_id"])) if requested.get("agenda_type_id") else None
    )
    if agenda_type is not None:
        inserted = (await conn.execute(select(t.recordings).where(t.recordings.c.id == recording_id))).mappings().one()
        await apply_type(conn, inserted, agenda_type, "edited")
    recording = {"id": recording_id, "owner_id": principal.user_id, "language": values["language"]}
    error = None if matches else (HASH_MISMATCH, "O SHA-256 do arquivo recebido difere do declarado no upload.")
    await insert_job(conn, recording, 1, error=error)
    # After the job: a track does not match an upload that failed its hash check.
    released = await settle_recording(conn, principal.user_id, recording_id)
    await conn.execute(
        update(t.uploads)
        .where(t.uploads.c.id == row["id"])
        .values(status="completed", recording_id=recording_id, completed_at=now)
    )
    return _Finished(recording_id, dispatch=matches, released=released)
