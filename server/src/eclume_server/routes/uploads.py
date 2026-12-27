"""Resumable upload in parts (S3 multipart orchestrated by the API), with dedup and resume by hash.

Each part's URL is the API's own `PUT /api/v1/uploads/{id}/parts/{n}`, signed like an S3
presigned URL (`?expires=&sig=`): the URL authorizes itself and needs no credential or CSRF.
"""

from __future__ import annotations

import math
import time
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Path, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import insert, select, update

from eclume_server.auth import Principal, requires
from eclume_server.collection_ids import settled
from eclume_server.context import AppContext, get_ctx
from eclume_server.db import tables as t
from eclume_server.db.session import system_tx, user_tx
from eclume_server.db.violations import refusing
from eclume_server.pagination import iso
from eclume_server.problems import (
    conflict,
    forbidden,
    invalid_field,
    payload_too_large,
    unauthorized,
    validation_failed,
)
from eclume_server.quotas import check_upload
from eclume_server.recordings import get_visible, render
from eclume_server.security import sign, signature_matches
from eclume_server.serialize import Row
from eclume_server.storage import MultipartGoneError, audio_key
from eclume_server.upload_completion import (
    COMPLETED,
    UploadCreate,
    add_markers,
    agenda_type_row,
    closed,
    complete,
    expire,
    upload_row,
)

# ETag of the parts of an assembled object: the storage no longer has theirs, and `complete` compares none.
ASSEMBLED_ETAG = '"assembled"'

router = APIRouter()
Ctx = Annotated[AppContext, Depends(get_ctx)]
Writer = Annotated[Principal, Depends(requires("recordings:write"))]
PartNumber = Annotated[int, Path(ge=1, le=10000)]

MAX_PARTS = 10_000
FIRST_PART_URLS = 100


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


def _require_open(row: Row, *, assembled: bool = False) -> None:
    status = row["status"] if assembled else _status(row)
    if status != "in_progress":
        raise closed(status)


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
    # For the server to end the upload by itself (`upload_completion._end`), with no credential at hand.
    request_fields["opened_with"] = principal.method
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
            if body.agenda_type_id is not None and await agenda_type_row(conn, body.agenda_type_id) is None:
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
                await add_markers(conn, duplicate, request_fields, principal.user_id)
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
                ending = "expired" if same_file and _status(open_upload) == "in_progress" else "aborted"
                if ending == "aborted":
                    # Before looking for the object: with no multipart, no `complete` assembles it afterwards.
                    await ctx.storage.abort_multipart(open_upload["audio_key"], open_upload["s3_upload_id"])
                if same_file:
                    status, received = await _progress(ctx, open_upload)
                    if status == "in_progress":
                        return _resumed(ctx, request, open_upload, received)
                # Without the whole object, this upload is closed and another starts.
                await conn.execute(update(t.uploads).where(t.uploads.c.id == open_upload["id"]).values(status=ending))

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
        row = await upload_row(conn, upload_id)
    status, received = await _progress(ctx, row)
    if status == "expired" and _status(row) == "in_progress":
        row = await expire(ctx.engine, upload_id)
        status = row["status"]
    return upload_json(row, status, received, [])


@router.delete("/uploads/{upload_id}", status_code=204)
async def abort_upload(upload_id: UUID, principal: Writer, ctx: Ctx) -> Response:
    """Aborts an in-progress upload and discards its parts or its object; in any other state, nothing changes."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        row = await upload_row(conn, upload_id, lock=True)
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
        row = await upload_row(conn, upload_id)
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
        row = await upload_row(conn, upload_id)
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
            gone = await expire(ctx.engine, upload_id)
            raise closed(gone["status"]) from None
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


@router.post("/uploads/{upload_id}/complete", status_code=201)
async def complete_upload(upload_id: UUID, body: UploadComplete, principal: Writer, ctx: Ctx) -> dict[str, Any]:
    """Assembles the object, checks the SHA-256, creates the recording and enqueues the transcription.

    In three steps, with no S3 inside a transaction: reads the upload; under the lock, assembles the
    multipart and computes the hash; in a short `FOR UPDATE` transaction, writes recording and job.
    """
    async with user_tx(ctx.engine, principal.user_id) as conn:
        row = await upload_row(conn, upload_id)
        done = row["status"] in COMPLETED
        recording = await get_visible(conn, row["recording_id"]) if done else None
    if recording is not None:
        return (await render(ctx, principal.user_id, [recording]))[0]
    _require_open(row, assembled=_status(row) == "expired" and await _assembled(ctx, row))
    recording = await complete(
        ctx.engine,
        ctx.storage,
        ctx.queue.pool,
        row,
        lambda: _assemble(ctx, row, body),
        source="api" if principal.method == "pat" else "upload",
    )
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
