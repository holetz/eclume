"""Migration 042 (people hotwords): the platform's ASR settings gain `people_hotwords: auto`."""

from __future__ import annotations

import secrets
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from eclume_server.db.migrate import MIGRATIONS, migrate
from eclume_server_testing.harness import DATABASE_URL, run

if TYPE_CHECKING:
    from collections.abc import Iterator

    from eclume_server_testing.harness import Services

# The version just before this one; `until` compares versions as text.
PREVIOUS = "041_asr_decoding"
VERSION = "042_people_hotwords"


@pytest.fixture(scope="module")
def url(services: Services) -> Iterator[str]:
    del services  # only for the test services check
    database = f"eclume_mig042_{secrets.token_hex(4)}"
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
            # An admin had already tuned the ASR: the migration keeps every existing key as it was.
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


def _rows(url: str, sql: str) -> list[tuple[Any, ...]]:
    async def go() -> list[Any]:
        engine = create_async_engine(url)
        try:
            async with engine.begin() as conn:
                result = await conn.execute(text(sql))
                return [tuple(row) for row in result.all()] if result.returns_rows else []
        finally:
            await engine.dispose()

    return run(go())


def test_existing_asr_settings_gain_auto_and_keep_the_other_keys(url: str):
    [(asr,)] = _rows(url, "SELECT asr FROM platform_settings")
    assert asr == {
        "engine": "whisperx-local",
        "model": "large-v3-turbo",
        "compute_type": "int8",
        "batch_size": 4,
        "default_language": "pt",
        "fallback_model": "medium",
        "endpoint_url": None,
        "decoding": "batched",
        "people_hotwords": "auto",
    }


def test_the_backfill_is_idempotent_and_keeps_a_chosen_mode(url: str):
    _rows(url, 'UPDATE platform_settings SET asr = asr || \'{"people_hotwords": "on"}\'::jsonb')
    # Running the migration's statement again changes nothing: the key is already there.
    _rows(url, (MIGRATIONS / f"{VERSION}.sql").read_text(encoding="utf-8"))
    [(asr,)] = _rows(url, "SELECT asr FROM platform_settings")
    assert asr["people_hotwords"] == "on"
