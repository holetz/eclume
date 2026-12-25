"""Attempt limits on the routes that check a credential, with counters in Redis.

Each route counts per IP in a fixed 1-minute window (`attempts`). Password logins also count
**failures** per account (`check_login`, `login_failed`, `login_succeeded`), shared by the browser and
the device: per (account, IP) pair, plus a global account ceiling that does not block an IP that already
logged into it. So the attempts of an arbitrary IP do not lock out the account owner. The pairing
code exchange also has a global ceiling (`PAIR_GLOBAL_FACTOR`): switching IPs does not multiply the
guesses. Signup has, besides the per-minute ceiling, a daily ceiling of accounts created per IP
(`check_signups`, `counting_signup`). The two public password-reset routes (check and reset) add their attempts to the
same per-IP key. The IP comes from uvicorn, which with `--proxy-headers` trusts Caddy's `X-Forwarded-For`.
"""

from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager, contextmanager, suppress
from typing import TYPE_CHECKING, Annotated
from uuid import uuid4

from fastapi import Depends, Request
from redis.exceptions import RedisError

from eclume_server import quotas
from eclume_server.context import AppContext, get_ctx
from eclume_server.problems import internal_error, rate_limited
from eclume_server.redis_answers import ask

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable, Iterator

log = logging.getLogger(__name__)

WINDOW_SECONDS = 60
PAIR_GLOBAL_FACTOR = 6
FAILURE_WINDOW_SECONDS = 15 * 60
ACCOUNT_WINDOW_SECONDS = 60 * 60
KNOWN_IP_SECONDS = 30 * 24 * 60 * 60
SIGNUP_WINDOW_SECONDS = 24 * 60 * 60


# Counts and dates the attempt in one command, so none is counted without its window. NX: the window starts at the
# first attempt, and a key orphaned of its TTL also gets one.
_COUNT = """
local count = redis.call('INCR', KEYS[1])
redis.call('EXPIRE', KEYS[1], ARGV[1], 'NX')
return {count, redis.call('TTL', KEYS[1])}
"""


async def count_attempt(ctx: AppContext, key: str, limit: int) -> None:
    """Count the attempt in `eclume:rl:<key>` and answer 429 beyond `limit` in the window.

    A counter that fails or is silent for `REDIS_TIMEOUT_S` refuses the attempt with 500 `internal_error`: an
    attempt is never let through uncounted.
    """
    counter = ("EVAL", _COUNT, 1, f"eclume:rl:{key}", WINDOW_SECONDS)
    try:
        count, ttl = await ask(ctx.queue.pool, quotas.REDIS_TIMEOUT_S, *counter)
    except (RedisError, OSError) as exc:
        log.warning("attempt refused: its counter in Redis did not answer: %r", exc)
        raise internal_error() from exc
    if count > limit:
        raise rate_limited("Too many attempts; wait for the one-minute window to reopen.", max(ttl, 1))


@contextmanager
def _counting() -> Iterator[None]:
    """Refuse with 500 `internal_error` when a counter in Redis fails or goes silent (the pool's limit)."""
    try:
        yield
    except (RedisError, OSError) as exc:
        log.warning("refused: its counter in Redis did not answer: %r", exc)
        raise internal_error() from exc


def client_ip(request: Request) -> str:
    """The client IP (with `--proxy-headers`, the one Caddy passed on)."""
    return request.client.host if request.client else "desconhecido"


def _keys(scope: str, email: str, ip: str) -> tuple[str, str, str]:
    base = f"eclume:rl:{scope}_fail:{email.lower()}"
    return f"{base}:{ip}", base, f"eclume:rl:{scope}_known:{email.lower()}"


async def check_login(ctx: AppContext, scope: str, email: str, ip: str) -> None:
    """429 before checking the password, when the (account, IP) pair or the account exceeded the failure ceiling.

    `scope` is `user` (browser and device) or `admin`. The account ceiling does not apply to an IP that
    logged into it successfully in the last 30 days.
    """
    redis = ctx.queue.pool
    pair, account, known = _keys(scope, email, ip)
    with _counting():
        if int(await redis.get(pair) or 0) >= ctx.settings.login_failures_per_pair:
            raise rate_limited(
                "Too many failed attempts on this account; wait for the window to reopen.", await _ttl(ctx, pair)
            )
        if int(await redis.get(account) or 0) >= ctx.settings.login_failures_per_account:
            last_ok = await redis.zscore(known, ip)
            if last_ok is None or last_ok < time.time() - KNOWN_IP_SECONDS:
                raise rate_limited(
                    "Too many failed attempts on this account; wait for the window to reopen.", await _ttl(ctx, account)
                )


async def login_failed(ctx: AppContext, scope: str, email: str, ip: str) -> None:
    """Add the failure to the (account, IP) pair, 15 min window, and to the account, 1 h window.

    500 `internal_error` if it cannot be counted: a failed attempt is never answered as if it had been.
    """
    redis = ctx.queue.pool
    pair, account, _ = _keys(scope, email, ip)
    with _counting():
        for key, window in ((pair, FAILURE_WINDOW_SECONDS), (account, ACCOUNT_WINDOW_SECONDS)):
            await redis.incr(key)
            await redis.expire(key, window, nx=True)


async def login_succeeded(ctx: AppContext, scope: str, email: str, ip: str) -> None:
    """Reset the pair's failures and keep the IP as known to the account for 30 days; never raises.

    The password was right: a Redis that does not answer leaves the pair's failures to expire and the IP unknown
    until the next sign-in.
    """
    redis = ctx.queue.pool
    pair, _, known = _keys(scope, email, ip)
    now = time.time()
    try:
        await redis.delete(pair)
        await redis.zadd(known, {ip: now})
        await redis.zremrangebyscore(known, "-inf", now - KNOWN_IP_SECONDS)
        await redis.expire(known, KNOWN_IP_SECONDS)
    except (RedisError, OSError) as exc:
        log.warning("a sign-in was not noted, Redis did not answer: %r", exc)


def _signup_key(ip: str) -> str:
    return f"eclume:rl:signup_day:{ip}"


async def check_signups(ctx: AppContext, ip: str) -> None:
    """429 if the IP already created the daily ceiling of accounts (sliding 24 h window)."""
    redis = ctx.queue.pool
    key = _signup_key(ip)
    now = time.time()
    with _counting():
        await redis.zremrangebyscore(key, "-inf", now - SIGNUP_WINDOW_SECONDS)
        if await redis.zcard(key) >= ctx.settings.signups_per_ip_per_day:
            [(_, oldest)] = await redis.zrange(key, 0, 0, withscores=True)
            retry_after = max(int(oldest + SIGNUP_WINDOW_SECONDS - now), 1)
            raise rate_limited("Too many signups from this address today; try tomorrow.", retry_after)


@asynccontextmanager
async def counting_signup(ctx: AppContext, ip: str) -> AsyncIterator[None]:
    """Count the account the block creates against the IP's daily ceiling, before it is created.

    500 `internal_error`, with no account, if it cannot be counted: nothing is left to count after the commit. A
    block that fails gives the count back; if Redis does not answer then, it stays for the 24 h window.
    """
    redis = ctx.queue.pool
    key = _signup_key(ip)
    member = str(uuid4())
    with _counting():
        await redis.zadd(key, {member: time.time()})
        await redis.expire(key, SIGNUP_WINDOW_SECONDS)
    try:
        yield
    except BaseException:
        with suppress(RedisError, OSError):
            await redis.zrem(key, member)
        raise


async def _ttl(ctx: AppContext, key: str) -> int:
    return max(await ctx.queue.pool.ttl(key), 1)


def attempts(route: str, *, global_factor: int | None = None) -> Callable[[Request, AppContext], Awaitable[None]]:
    """Dependency that counts the attempt in `eclume:rl:<route>:<ip>` and answers 429 beyond the limit.

    With `global_factor`, it also counts `eclume:rl:<route>:*`, with a ceiling `global_factor` times the per-IP one.
    """

    async def dependency(request: Request, ctx: Annotated[AppContext, Depends(get_ctx)]) -> None:
        ip = client_ip(request)
        limit = ctx.settings.credential_attempts_per_minute
        await count_attempt(ctx, f"{route}:{ip}", limit)
        if global_factor is not None:
            await count_attempt(ctx, f"{route}:*", limit * global_factor)

    return dependency
