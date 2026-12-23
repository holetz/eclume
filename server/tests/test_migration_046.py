"""Migration 046: sequential decoding with the people-name hints off becomes the platform default."""

from __future__ import annotations

import json
import secrets
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from eclume_server.db.migrate import MIGRATIONS
from eclume_server_testing.harness import DATABASE_URL, migrate, run

if TYPE_CHECKING:
    from collections.abc import Iterator

    from eclume_server_testing.harness import Services

# The version just before this one; `until` compares versions as text.
PREVIOUS = "045_listening_rendition"
VERSION = "046_sequential_decoding_default"


@pytest.fixture(scope="module")
def url(services: Services) -> Iterator[str]:
    del services  # only for the test services check
    database = f"eclume_mig046_{secrets.token_hex(4)}"
    target = DATABASE_URL.rsplit("/", 1)[0] + f"/{database}"

    async def admin(statement: str) -> None:
        engine = create_async_engine(DATABASE_URL, isolation_level="AUTOCOMMIT")
        try:
            async with engine.connect() as conn:
                await conn.execute(text(statement))
        finally:
            await engine.dispose()

    async def prepare() -> None:
        await admin(f'CREATE DATABASE "{database}"')
        engine = create_async_engine(target)
        try:
            await migrate(engine, until=PREVIOUS)
            # An admin had tuned the ASR but never chose a decoding: the migration keeps every other key as it was.
            async with engine.begin() as conn:
                await conn.execute(
                    text("UPDATE platform_settings SET asr = asr || CAST(:tuned AS jsonb)"),
                    {"tuned": '{"batch_size": 4, "compute_type": "int8"}'},
                )
            assert await migrate(engine, until=VERSION) == [VERSION]
        finally:
            await engine.dispose()

    run(prepare())
    yield target
    run(admin(f'DROP DATABASE IF EXISTS "{database}" WITH (FORCE)'))


def _rows(url: str, sql: str, params: dict[str, Any] | None = None) -> list[tuple[Any, ...]]:
    async def go() -> list[Any]:
        engine = create_async_engine(url)
        try:
            async with engine.begin() as conn:
                result = await conn.execute(text(sql), params or {})
                return [tuple(row) for row in result.all()] if result.returns_rows else []
        finally:
            await engine.dispose()

    return run(go())


def test_the_shipped_pair_moves_to_sequential_without_hints_and_keeps_the_other_keys(url: str):
    [(asr,)] = _rows(url, "SELECT asr FROM platform_settings")
    assert asr == {
        "engine": "whisperx-local",
        "model": "large-v3-turbo",
        "compute_type": "int8",
        "batch_size": 4,
        "default_language": "pt",
        "fallback_model": "medium",
        "endpoint_url": None,
        "decoding": "sequential",
        "people_hotwords": "off",
    }


def _rerun_over(url: str, pair: dict[str, str], *, drop: tuple[str, ...] = ()) -> dict[str, Any]:
    """Put the ASR in `pair` (minus the `drop` keys), run the migration's statement again, read the ASR."""
    _rows(
        url,
        "UPDATE platform_settings SET asr = (asr || CAST(:pair AS jsonb)) - CAST(:drop AS text[])",
        {"pair": json.dumps(pair), "drop": list(drop)},
    )
    _rows(url, (MIGRATIONS / f"{VERSION}.sql").read_text(encoding="utf-8"))
    [(asr,)] = _rows(url, "SELECT asr FROM platform_settings")
    return asr


@pytest.mark.parametrize(
    "pair",
    [
        {"decoding": "sequential", "people_hotwords": "auto"},
        {"decoding": "batched", "people_hotwords": "on"},
        {"decoding": "batched", "people_hotwords": "off"},
        {"decoding": "sequential", "people_hotwords": "on"},
        {"decoding": "sequential", "people_hotwords": "off"},
    ],
    ids=["sequential-auto", "batched-on", "batched-off", "sequential-on", "sequential-off"],
)
def test_a_pair_the_admin_chose_is_kept(url: str, pair: dict[str, str]):
    asr = _rerun_over(url, pair)
    assert {key: asr[key] for key in pair} == pair
    assert asr["batch_size"] == 4


def test_absent_keys_read_as_the_shipped_pair(url: str):
    asr = _rerun_over(url, {"decoding": "batched"}, drop=("people_hotwords",))
    assert (asr["decoding"], asr["people_hotwords"]) == ("sequential", "off")
    asr = _rerun_over(url, {"people_hotwords": "auto"}, drop=("decoding",))
    assert (asr["decoding"], asr["people_hotwords"]) == ("sequential", "off")


def test_the_statement_is_idempotent(url: str):
    asr = _rerun_over(url, {"decoding": "batched", "people_hotwords": "auto"})
    assert _rerun_over(url, {}) == asr
