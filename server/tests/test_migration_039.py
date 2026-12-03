"""Migration 039 (compact silence): the platform's preprocessing gains the enabled `compact_silence` step."""

from __future__ import annotations

import json
import secrets
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from eclume_server.db.migrate import migrate
from eclume_server_testing.harness import DATABASE_URL, run

if TYPE_CHECKING:
    from collections.abc import Iterator

    from eclume_server_testing.harness import Services

# The version just before this one (holetz/eclume#438); `until` compares versions as text, so this
# also holds on a tree that does not carry it yet.
PREVIOUS = "038_transcription_job_charge"
VERSION = "039_compact_silence"
COMPACT = {"enabled": True, "threshold_db": -40, "min_silence_s": 3, "keep_s": 0.5}
# An admin had already tuned the trim: the migration keeps every existing step as it was.
TUNED_TRIM = {"enabled": False, "min_silence_s": 5, "threshold_db": -45}


@pytest.fixture(scope="module")
def url(services: Services) -> Iterator[str]:
    del services  # only for the test services check
    database = f"eclume_mig039_{secrets.token_hex(4)}"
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
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "UPDATE platform_settings SET preprocessing = jsonb_set(preprocessing, '{trim_silence}', "
                        "CAST(:trim AS jsonb))"
                    ),
                    {"trim": '{"enabled": false, "min_silence_s": 5, "threshold_db": -45}'},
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
                return [tuple(row) for row in (await conn.execute(text(sql))).all()]
        finally:
            await engine.dispose()

    return run(go())


def test_existing_settings_gain_the_enabled_step_and_keep_the_others(url: str):
    [(preprocessing,)] = _rows(url, "SELECT preprocessing FROM platform_settings")
    assert preprocessing["compact_silence"] == COMPACT
    assert preprocessing["trim_silence"] == TUNED_TRIM
    assert set(preprocessing) == {"denoise", "loudnorm", "trim_silence", "compact_silence", "split_channels"}


def test_the_column_default_carries_the_step(url: str):
    [(default,)] = _rows(
        url,
        "SELECT column_default FROM information_schema.columns "
        "WHERE table_name = 'platform_settings' AND column_name = 'preprocessing'",
    )
    # `'{...}'::jsonb`: the literal between the quotes.
    assert json.loads(default[default.index("'") + 1 : default.rindex("'")])["compact_silence"] == COMPACT
