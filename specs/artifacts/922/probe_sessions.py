"""Spec 922: each periodic sweep against the deletion of the account, on the test Postgres, plans as the server gets them.

Run inside with_test_services.py, PYTHONPATH=server/tests. Prints plans and which meetings deadlock.
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
import secrets
import time
from sqlalchemy import make_url, text
from sqlalchemy.dialects.postgresql.asyncpg import AsyncAdapt_asyncpg_connection
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from eclume_server.accounts import purge_user
from eclume_server.db import migrate as migrations
from eclume_server.db.session import system_tx
from eclume_server.summary_chat import reap_stalled_chats
from eclume_server.worker import purge_pairing_codes
from eclume_server_testing.harness import DATABASE_URL, RUNTIME_PASSWORD, _admin

NAME = f"probe922_{secrets.token_hex(4)}"
OWNER = DATABASE_URL.rsplit("/", 1)[0] + f"/{NAME}"
RUNTIME = (
    make_url(OWNER)
    .set(username=migrations.RUNTIME_ROLE, password=RUNTIME_PASSWORD)
    .render_as_string(hide_password=False)
)
COMMIT = AsyncAdapt_asyncpg_connection.commit

# Accounts, then per account: used codes (kept for ever), stale codes; recordings, finished exchanges, open replies.
SCENES = {
    "5 accounts, 2 used codes each": (5, 2, 2, 4, 1, 2),
    "300 accounts, 1 used code each": (300, 1, 2, 10, 1, 2),
    "300 accounts, 4 used codes each": (300, 4, 2, 10, 1, 2),
    "1000 accounts, 8 used codes each": (1000, 8, 2, 5, 1, 2),
}


async def seed(engine, accounts, used, stale, recordings, exchanges, still_open, *, share=1.0, before_stale=None):
    """Rows interleaved among the accounts, as time writes them; `share` of the accounts has the stale ones."""
    async with engine.begin() as conn:
        for table in ("users", "storage_deletions"):
            await conn.execute(text(f"TRUNCATE {table} CASCADE"))
        await conn.execute(
            text(
                "INSERT INTO users (email, name, password_hash) SELECT 'u' || i || '@example.org', 'u', 'x' "
                "FROM generate_series(1, :n) i"
            ),
            {"n": accounts},
        )
        code = (
            "INSERT INTO pairing_codes (user_id, code_hmac, expires_at, used_at, created_at) "
            "SELECT id, gen_random_uuid()::text, now() - make_interval(days => :d), {used}, "
            "now() - make_interval(days => :d) - interval '10 min' FROM users WHERE {who} ORDER BY random()"
        )
        for day in range(used):
            await conn.execute(text(code.format(used="now()", who="true")), {"d": 40 - day})
        some = f"abs(hashtext(id::text)) % 1000 < {int(share * 1000)}"
        await conn.execute(
            text(
                "INSERT INTO recordings (id, owner_id, title, status, source, recorded_at, duration_ms, size_bytes, "
                "content_type, content_hash, audio_key, created_at) "
                "SELECT gen_random_uuid(), u.id, 't', 'transcribed', 'desktop', now() - make_interval(hours => r), 1, 1,"
                " 'audio/ogg', gen_random_uuid()::text, gen_random_uuid()::text, now() - make_interval(hours => r) "
                "FROM generate_series(1, :r) r, users u ORDER BY r DESC, random()"
            ),
            {"r": recordings},
        )
        await conn.execute(
            text(
                "INSERT INTO transcripts (owner_id, recording_id, revision, language, duration_ms) "
                "SELECT owner_id, id, 1, 'pt', 1 FROM recordings ORDER BY created_at"
            )
        )
        chat = (
            "INSERT INTO summary_chat_messages (owner_id, recording_id, transcript_id, role, content, status, "
            "created_by, created_at) SELECT r.owner_id, r.recording_id, r.id, :role, 'some words of a message', :status, "
            "r.owner_id, now() - make_interval(mins => :m) FROM (SELECT t.*, row_number() OVER (PARTITION BY owner_id "
            "ORDER BY random()) AS n FROM transcripts t) r JOIN users u ON u.id = r.owner_id "
            "WHERE {who} ORDER BY random()"
        )
        for number in range(exchanges):
            for role in ("user", "assistant"):
                sql = text(chat.format(who="true"))
                await conn.execute(sql, {"role": role, "status": "done", "m": 9000 - number})
    if before_stale:
        await before_stale()
    async with engine.begin() as conn:
        for day in range(stale):
            await conn.execute(text(code.format(used="NULL", who=some)), {"d": 2 + stale - day})
        who = some.replace("id::text", "u.id::text") + f" AND n <= {still_open}"
        await conn.execute(text(chat.format(who=who)), {"role": "assistant", "status": "running", "m": 60})


async def analyze(engine):
    async with engine.execution_options(isolation_level="AUTOCOMMIT").connect() as conn:
        await conn.execute(text("VACUUM ANALYZE"))


async def codes_sweep(engine):
    async with system_tx(engine) as conn:
        return await purge_pairing_codes(conn)


SIDES = {
    "pairing_codes": (codes_sweep, "SELECT id FROM pairing_codes WHERE user_id = :u AND used_at IS NULL"),
    "summary_chat_messages": (
        reap_stalled_chats,
        "SELECT id FROM summary_chat_messages WHERE owner_id = :u AND status = 'running'",
    ),
}


async def plans(account):
    """What Postgres runs on each side, cascades included, from auto_explain."""
    engine = create_async_engine(OWNER)
    seen = []
    try:
        for mode in ("auto", "force_generic_plan"):
            async with engine.connect() as conn:
                raw = (await conn.get_raw_connection()).driver_connection
                raw.add_log_listener(lambda _c, message, mode=mode: seen.append((mode, message.message)))
                for sql in (
                    "LOAD 'auto_explain'",
                    "SET auto_explain.log_min_duration = 0",
                    "SET auto_explain.log_nested_statements = on",
                    "SET client_min_messages = log",
                    f"SET plan_cache_mode = {mode}",
                ):
                    await conn.execute(text(sql))
                await conn.commit()
                await purge_pairing_codes(conn)
                await conn.rollback()
                await purge_user(conn, account)
                await conn.rollback()
            if mode == "auto":
                AsyncAdapt_asyncpg_connection.commit = AsyncAdapt_asyncpg_connection.rollback
                one = create_async_engine(OWNER)

                async with one.connect() as conn:
                    raw = (await conn.get_raw_connection()).driver_connection
                    raw.add_log_listener(lambda _c, message: seen.append(("auto", message.message)))
                    for sql in (
                        "LOAD 'auto_explain'",
                        "SET auto_explain.log_min_duration = 0",
                        "SET client_min_messages = log",
                    ):
                        await raw.execute(sql)
                await reap_stalled_chats(one)
                await one.dispose()
                AsyncAdapt_asyncpg_connection.commit = COMMIT
    finally:
        await engine.dispose()
    told = set()
    for mode, message in seen:
        body = message.split("Query Text:", 1)[-1]
        head, _, plan = body.partition("\n")
        head = " ".join(head.split())
        side = next(
            (
                name
                for name, start in {
                    "codes, sweep   ": "DELETE FROM pairing_codes",
                    "codes, deletion": 'DELETE FROM ONLY "public"."pairing_codes"',
                    "chat, sweep    ": "UPDATE summary_chat_messages",
                    "chat, deletion ": 'DELETE FROM ONLY "public"."summary_chat_messages" WHERE $1 OPERATOR(pg_catalog.=) "owner_id"',
                }.items()
                if head.startswith(start)
            ),
            None,
        )
        scan = re.search(r"->\s+((?:Bitmap Heap|Index|Seq) Scan[^(]*)", plan)
        if side and scan and (side, mode, scan[1]) not in told:
            told.add((side, mode, scan[1]))
            print(f"  {side} [{mode}] {scan[1]}")


async def until_waiting(watch, task, count):
    sql = text(
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    while not task.done():
        if (await watch.execute(sql)).scalar_one() >= count:
            return
        await asyncio.sleep(0.005)


def dead(result):
    return isinstance(result, DBAPIError) and getattr(result.orig, "sqlstate", None) == "40P01"


async def meet(engine, table, account, *, sweep_first, row):
    """One of the two waits for `row`, held by somebody else, when the other arrives; then `row` is free."""
    sweep, _ = SIDES[table]

    async def delete_account():
        async with system_tx(engine) as conn:
            await purge_user(conn, account)

    watcher = engine.execution_options(isolation_level="AUTOCOMMIT")
    async with engine.connect() as holder, watcher.connect() as watch:
        await holder.execute(text(f"SELECT 1 FROM {table} WHERE id = :id FOR UPDATE"), {"id": row})
        order = [lambda: sweep(engine), delete_account]
        if not sweep_first:
            order.reverse()
        tasks = []
        for number, side in enumerate(order, 1):
            tasks.append(asyncio.create_task(side()))
            await until_waiting(watch, tasks[-1], number)
        await holder.rollback()
        results = await asyncio.gather(*tasks, return_exceptions=True)
    for result in results:
        if isinstance(result, BaseException) and not dead(result):
            raise result
    victims = [("sweep", "deletion") if sweep_first else ("deletion", "sweep")][0]
    return [who for who, result in zip(victims, results, strict=True) if dead(result)]


async def meetings(engine, sample):
    AsyncAdapt_asyncpg_connection.commit = AsyncAdapt_asyncpg_connection.rollback
    try:
        for table, (_, rows_of) in SIDES.items():
            tried, found, victims = 0, 0, []
            for account in sample:
                async with engine.connect() as conn:
                    rows = list((await conn.execute(text(rows_of), {"u": account})).scalars())
                bad = []
                for row in rows:
                    for sweep_first in (True, False):
                        bad += await meet(engine, table, account, sweep_first=sweep_first, row=row)
                tried += 1
                found += bool(bad)
                victims += bad
            print(f"  {table}: {found} of {tried} accounts deadlock; aborted: {({v: victims.count(v) for v in set(victims)})}")
    finally:
        AsyncAdapt_asyncpg_connection.commit = COMMIT


async def race(engine, owner_engine, table, seconds):
    """No holder and real commits: the sweep runs while four people have their accounts deleted."""
    sweep, _ = SIDES[table]
    rounds = deaths = deleted = 0
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        await seed(owner_engine, 300, 1, 10, 12, 1, 10, share=0.2, before_stale=lambda: analyze(owner_engine))
        async with engine.connect() as conn:
            accounts = list((await conn.execute(text("SELECT user_id FROM pairing_codes WHERE used_at IS NULL GROUP BY 1 ORDER BY random() LIMIT 40"))).scalars())
        done = asyncio.Event()
        results = []

        async def deletions(mine):
            for account in mine:
                try:
                    async with system_tx(engine) as conn:
                        await purge_user(conn, account)
                except DBAPIError as exc:
                    results.append(exc)
                else:
                    results.append(None)

        async def sweeps():
            await asyncio.sleep(random.random() * 0.03)
            while not done.is_set():
                try:
                    await sweep(engine)
                except DBAPIError as exc:
                    results.append(exc)
                await asyncio.sleep(0.001)

        cron = asyncio.create_task(sweeps())
        await asyncio.gather(*(deletions(accounts[i::4]) for i in range(4)))
        done.set()
        await cron
        rounds += 1
        deleted += sum(r is None for r in results)
        for result in results:
            if result is not None and not dead(result):
                raise result
        deaths += sum(map(dead, results))
    print(f"  race {table}: {rounds} rounds, {deleted} accounts deleted, {deaths} deadlocks")


async def main():
    from datetime import UTC, datetime

    from eclume_server import accounts
    from eclume_server.worker import _purge_account

    await _admin(f'CREATE DATABASE "{NAME}"')
    owner_engine = create_async_engine(OWNER)
    engine = create_async_engine(RUNTIME, pool_size=5)
    try:
        await migrations.migrate(owner_engine)
        await migrations.enable_runtime_login(owner_engine, RUNTIME_PASSWORD)
        async with owner_engine.begin() as conn:
            await conn.execute(text("INSERT INTO users (email, name, password_hash) SELECT 'u'||i||'@example.org','u','x' FROM generate_series(1,300) i"))
            await conn.execute(text("INSERT INTO admins (email, name, password_hash) SELECT 'a'||i||'@example.org','a','x' FROM generate_series(1,5) i"))
            for table in ("sessions", "admin_sessions", "users", "admins"):
                await conn.execute(text(f"ALTER TABLE {table} SET (autovacuum_enabled = off)"))

        async def rows(days, each):
            async with owner_engine.begin() as conn:
                for table, owners, column in (("sessions", "users", "user_id"), ("admin_sessions", "admins", "admin_id")):
                    await conn.execute(text(
                        f"INSERT INTO {table} (token_hash, csrf_token, {column}, expires_at) SELECT gen_random_uuid()::text, 'x', o.id, "
                        f"now() - make_interval(days => :d) FROM {owners} o, generate_series(1, :n) ORDER BY random()"), {"d": days, "n": each})

        async def purge_one(owner):
            async with system_tx(engine) as conn:
                await _purge_account(conn, owner, datetime.now(UTC))

        async def set_password(owner):
            async with system_tx(engine) as conn:
                await accounts._set_password(conn, owner, "x", keep_session=None, revoke_tokens=False)

        async def purge_admins(_):
            async with system_tx(engine) as conn:
                await conn.execute(text("DELETE FROM admin_sessions WHERE expires_at < now() - interval '1 day'"))

        async def end_admin(owner):
            async with system_tx(engine) as conn:
                await conn.execute(text("DELETE FROM admin_sessions WHERE admin_id = :a"), {"a": owner})

        async def both(table, column, one, two, owners):
            watcher = engine.execution_options(isolation_level="AUTOCOMMIT")
            bad = tried = 0
            for owner in owners:
                async with engine.connect() as conn:
                    ids = list((await conn.execute(text(f"SELECT id FROM {table} WHERE {column} = :o AND expires_at < now() - interval '1 day'"), {"o": owner})).scalars())
                for row in ids[:4]:
                    for sides in ((one, two), (two, one)):
                        async with engine.connect() as holder, watcher.connect() as watch:
                            await holder.execute(text(f"SELECT 1 FROM {table} WHERE id = :id FOR UPDATE"), {"id": row})
                            tasks = []
                            for number, side in enumerate(sides, 1):
                                tasks.append(asyncio.create_task(side(owner)))
                                await until_waiting(watch, tasks[-1], number)
                            await holder.rollback()
                            results = await asyncio.gather(*tasks, return_exceptions=True)
                        tried += 1
                        bad += any(map(dead, results))
            async with engine.connect() as conn:
                plans = []
                for where in (f"{column} = '{owners[0]}' AND expires_at < now()", f"{column} = '{owners[0]}'", "expires_at < now()"):
                    plan = (await conn.execute(text(f"EXPLAIN (COSTS OFF) DELETE FROM {table} WHERE {where}"))).scalars().all()
                    plans.append(next(re.search(r"(Bitmap Heap|Index|Seq) Scan", x)[0] for x in plan if "Scan" in x))
            print(f"  {table}: {bad} of {tried} meetings deadlock; plans (owner and expired, owner, expired): {plans}", flush=True)

        AsyncAdapt_asyncpg_connection.commit = COMMIT
        for name, live, stale, before in (("no statistics", 2, 3, False), ("statistics before", 2, 3, True), ("statistics with them", 2, 3, None), ("many rows", 60, 6, None)):
            async with owner_engine.begin() as conn:
                await conn.execute(text("TRUNCATE sessions, admin_sessions"))
                await conn.execute(text("DELETE FROM pg_statistic WHERE starelid IN ('sessions'::regclass, 'admin_sessions'::regclass)"))
            await rows(-5, live)
            if before:
                await analyze(owner_engine)
            await rows(3, stale)
            if before is None:
                await analyze(owner_engine)
            print(name)
            async with engine.connect() as conn:
                users = list((await conn.execute(text("SELECT id FROM users ORDER BY id LIMIT 5"))).scalars())
                admins = list((await conn.execute(text("SELECT id FROM admins"))).scalars())
            AsyncAdapt_asyncpg_connection.commit = AsyncAdapt_asyncpg_connection.rollback
            await both("sessions", "user_id", purge_one, set_password, users)
            await both("admin_sessions", "admin_id", purge_admins, end_admin, admins)
            AsyncAdapt_asyncpg_connection.commit = COMMIT
    finally:
        await engine.dispose()
        await owner_engine.dispose()
        await _admin(f'DROP DATABASE IF EXISTS "{NAME}" WITH (FORCE)')


logging.disable(logging.CRITICAL)
asyncio.run(main())
