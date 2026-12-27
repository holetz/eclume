"""The shared write operations (MCP, API and Agent), under the owner's RLS."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine

from eclume_server.db import tables as t
from eclume_server.db.session import user_tx
from eclume_server.operations import (
    change_agenda_type,
    create_regeneration,
    edit_collections,
    edit_tags,
    prepare_regeneration,
)
from eclume_server.problems import ApiProblemError
from eclume_server_testing.api import agenda_types
from eclume_server_testing.fakes import transcribed
from eclume_server_testing.harness import run

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services

CLAUDE = {"name": "Claude (servidor)", "kind": "claude-cli", "model": "sonnet"}


def _as(services: Services, user_id: UUID, fn: Callable[[Any], Awaitable[Any]]) -> Any:  # noqa: ANN401
    async def go() -> Any:  # noqa: ANN401
        engine = create_async_engine(services.settings.database_url)
        try:
            async with user_tx(engine, user_id) as conn:
                return await fn(conn)
        finally:
            await engine.dispose()

    return run(go())


@pytest.fixture
def owner(admin: Api, make_user: Callable[..., Account]) -> Account:
    assert admin.post("/api/v1/admin/agent-providers", json=CLAUDE).status_code == 201
    return make_user()


def test_tags_added_and_removed_without_duplicates(
    owner: Account, as_user: Callable[[Account], Api], services: Services
):
    api = as_user(owner)
    rid = UUID(transcribed(api, services.settings, tags=["cliente-aurora", "rascunho"])["id"])

    def tags(add: list[str], remove: list[str]) -> Any:  # noqa: ANN401
        return _as(services, owner.user_id, lambda conn: edit_tags(conn, owner.user_id, rid, add=add, remove=remove))

    assert tags(["auditoria"], ["RASCUNHO"]) is True
    assert api.get(f"/api/v1/recordings/{rid}").json()["tags"] == ["cliente-aurora", "auditoria"]
    assert tags(["auditoria"], []) is False
    # One tag or two, as the registry says: "οδος" and "ΟΔΟΣ" are two, "Auditória" is "auditoria".
    assert tags(["οδος", "ΟΔΟΣ"], ["Auditória"]) is True
    assert api.get(f"/api/v1/recordings/{rid}").json()["tags"] == ["cliente-aurora", "οδος", "ΟΔΟΣ"]


def test_collections_and_agenda_type(owner: Account, as_user: Callable[[Account], Api], services: Services):
    api = as_user(owner)
    rid = UUID(transcribed(api, services.settings)["id"])
    collection = UUID(api.post("/api/v1/collections", json={"name": "Diretoria"}).json()["id"])

    def collect(add: list[UUID], remove: list[UUID]) -> bool:
        return _as(
            services, owner.user_id, lambda conn: edit_collections(conn, owner.user_id, rid, add=add, remove=remove)
        )

    assert collect([collection], []) is True
    body = api.get(f"/api/v1/recordings/{rid}").json()
    assert body["collection_ids"] == [str(collection)]
    assert collect([collection], []) is False
    assert collect([], [collection]) is True

    agenda = agenda_types(services, owner.user_id)[0]
    summary_id = _as(services, owner.user_id, lambda conn: change_agenda_type(conn, rid, agenda["id"], deferred=[]))
    assert summary_id is not None
    assert api.get(f"/api/v1/recordings/{rid}").json()["agenda_type"]["id"] == str(agenda["id"])


def test_recording_from_another_account_is_404(
    owner: Account, as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    rid = UUID(transcribed(as_user(owner), services.settings)["id"])
    stranger = make_user()
    with pytest.raises(ApiProblemError) as tags:
        _as(services, stranger.user_id, lambda conn: edit_tags(conn, stranger.user_id, rid, add=["x"], remove=[]))
    assert tags.value.status_code == 404
    with pytest.raises(ApiProblemError) as collections:
        _as(services, stranger.user_id, lambda conn: edit_collections(conn, stranger.user_id, rid, add=[], remove=[]))
    assert collections.value.status_code == 404


def test_a_regeneration_opens_a_queued_version(owner: Account, as_user: Callable[[Account], Api], services: Services):
    rid = UUID(transcribed(as_user(owner), services.settings)["id"])

    async def regenerate(conn: Any) -> Any:  # noqa: ANN401
        plan = await prepare_regeneration(conn, owner.user_id, rid)
        summary_id = await create_regeneration(conn, owner.user_id, rid, plan)
        row = (await conn.execute(select(t.summaries).where(t.summaries.c.id == summary_id))).mappings().one()
        return row["status"], row["trigger"]

    assert _as(services, owner.user_id, regenerate) == ("queued", "manual")
