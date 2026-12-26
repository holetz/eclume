"""Engine and transactions: system (connection role) or user (`eclume_app` + RLS)."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, NoResultFound
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from eclume_server.db.violations import breaks_foreign_key, broken_constraint
from eclume_server.problems import ApiProblemError, not_found, unauthorized

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from uuid import UUID

    from eclume_server.config import Settings

logger = logging.getLogger(__name__)

# Fixed and overflow connections per process: the API serves requests in parallel, the worker runs
# short transactions per job.
API_POOL = (5, 5)
WORKER_POOL = (3, 2)

_SET_CONTEXT = text("SELECT set_config('app.user_id', :user, true)")
_ACCOUNT = text("SELECT 1 FROM users WHERE id = :user")
# What a transaction says of a thing it did not find: it may be the account that is gone.
_ABSENCES = (404, 422)


def make_engine(database_url: str) -> AsyncEngine:
    """Async engine (asyncpg) with a pool."""
    return create_async_engine(database_url, pool_pre_ping=True)


def make_runtime_engine(settings: Settings, *, worker: bool = False) -> AsyncEngine:
    """Engine of the API or the worker, with the pool of `ECLUME_DB_POOL_SIZE`/`ECLUME_DB_MAX_OVERFLOW` (or the default)."""
    size, overflow = WORKER_POOL if worker else API_POOL
    return create_async_engine(
        settings.database_url,
        pool_pre_ping=True,
        pool_size=size if settings.db_pool_size is None else settings.db_pool_size,
        max_overflow=overflow if settings.db_max_overflow is None else settings.db_max_overflow,
    )


@asynccontextmanager
async def system_tx(engine: AsyncEngine) -> AsyncIterator[AsyncConnection]:
    """Transaction with the connection role, outside RLS: credentials, admin panel, worker."""
    async with engine.begin() as conn:
        yield conn


async def enter_user_context(conn: AsyncConnection, user_id: UUID) -> None:
    """Drop the current transaction to `eclume_app` and pin the RLS user (the only context)."""
    await conn.execute(text("SET LOCAL ROLE eclume_app"))
    await conn.execute(_SET_CONTEXT, {"user": str(user_id)})


def account_gone() -> ApiProblemError:
    """401 — the account was deleted after the request was authenticated."""
    return unauthorized("The account of this credential no longer exists.")


@asynccontextmanager
async def account_first(engine: AsyncEngine, user_id: UUID) -> AsyncIterator[None]:
    """A block that fails because something was deleted while it ran answers as if the deletion had come first.

    It wraps the transaction, never sits inside it: after the rollback another connection looks again. A gone
    account is 401, whatever the absence looked like. Otherwise a broken foreign key is 404 (the row it refers to was
    there when the request read it), and the rest stays as it was. A 409 speaks of a row that is there: a route that
    refuses for a missing one checks what it depends on before saying so.
    """
    try:
        yield
    except (IntegrityError, NoResultFound, ApiProblemError) as failure:
        orphan = isinstance(failure, IntegrityError) and breaks_foreign_key(failure)
        absence = isinstance(failure, ApiProblemError) and failure.status_code in _ABSENCES
        if not (orphan or absence or isinstance(failure, NoResultFound)):
            raise
        async with engine.connect() as conn:
            if (await conn.execute(_ACCOUNT, {"user": user_id})).first() is None:
                raise account_gone() from failure
        if orphan:
            logger.warning("refused, what it refers to is gone: %s", broken_constraint(failure))
            raise not_found("Something this request refers to was deleted meanwhile.") from failure
        raise


@asynccontextmanager
async def user_tx(engine: AsyncEngine, user_id: UUID) -> AsyncIterator[AsyncConnection]:
    """Transaction under RLS, as the user: sees only what is theirs. What is deleted meanwhile: `account_first`."""
    async with account_first(engine, user_id), engine.begin() as conn:
        await enter_user_context(conn, user_id)
        yield conn
