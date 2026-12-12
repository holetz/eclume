"""Migration 043 (agenda type glossary): both agenda type tables gain `glossary`, and new accounts copy it."""

from __future__ import annotations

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

# The version just before this one; `until` compares versions as text.
PREVIOUS = "042_people_hotwords"
VERSION = "043_agenda_type_glossary"
BEFORE = "00000000-0000-4000-8000-0000000000b1"
AFTER = "00000000-0000-4000-8000-0000000000a2"


@pytest.fixture(scope="module")
def url(services: Services) -> Iterator[str]:
    del services  # only for the test services check
    database = f"eclume_mig043_{secrets.token_hex(4)}"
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
            # An account that already existed: its types gain an empty glossary.
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO users (id, email, name, password_hash) VALUES (:id, 'b@exemplo.com.br', 'B', 'h')"
                    ),
                    {"id": BEFORE},
                )
                await conn.execute(text("SELECT eclume_seed_user_defaults(:id)"), {"id": BEFORE})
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


def test_existing_types_gain_an_empty_glossary(url: str):
    assert _rows(url, "SELECT DISTINCT glossary FROM agenda_types WHERE owner_id = :id", {"id": BEFORE}) == [([],)]
    assert _rows(url, "SELECT DISTINCT glossary FROM default_agenda_types") == [([],)]


def test_a_new_account_copies_the_default_glossary(url: str):
    # Invented terms on one default type.
    _rows(
        url,
        "UPDATE default_agenda_types SET glossary = ARRAY['Zorvanta', 'Instituto Varnelo'] "
        "WHERE name = 'Reunião de equipe'",
    )
    _rows(
        url,
        "INSERT INTO users (id, email, name, password_hash) VALUES (:id, 'a@exemplo.com.br', 'A', 'h')",
        {"id": AFTER},
    )
    _rows(url, "SELECT eclume_seed_user_defaults(:id)", {"id": AFTER})
    rows = dict(_rows(url, "SELECT name, glossary FROM agenda_types WHERE owner_id = :id", {"id": AFTER}))
    assert rows["Reunião de equipe"] == ["Zorvanta", "Instituto Varnelo"]
    assert rows["Geral"] == []
    # The account created before keeps its own copies.
    assert _rows(url, "SELECT DISTINCT glossary FROM agenda_types WHERE owner_id = :id", {"id": BEFORE}) == [([],)]
