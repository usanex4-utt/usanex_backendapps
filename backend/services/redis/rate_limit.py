"""
Fixed-window rate limiter backed by Redis.

Each `(action, identifier)` pair maps to a single counter key with a TTL
equal to the window size. The counter is incremented atomically on every
call; only the first call in a fresh window sets the expiry.

Design contract (unchanged):
    - `hit()` returns `(allowed, remaining)` and never raises.
    - Redis failure is fail-open — a Redis outage degrades to
      "no rate limiting" rather than "reject everyone".
    - `retry_after()` returns 0 when the key is missing or Redis is down.
"""

from __future__ import annotations

import logging

from backend.core.redis_client import get_redis
from . import keys

logger = logging.getLogger(__name__)


async def hit(
    action: str,
    identifier: str,
    limit: int,
    window_seconds: int,
) -> tuple[bool, int]:
    """
    Record one hit and report whether the caller is still under `limit`.

    Args:
        action:         Logical bucket name (e.g. "login", "otp_register").
        identifier:     Per-caller key — usually an IP, mobile, or user id.
        limit:          Maximum allowed hits within the window.
        window_seconds: Fixed window length in seconds.

    Returns:
        (allowed, remaining)
            allowed   -- True if this call is within the limit.
            remaining -- Best-effort count of calls left in the window,
                         clamped at 0.

    Fail-open: on any Redis error returns (True, limit).
    """
    try:
        r = get_redis()
        key = keys.rate_limit(action, identifier)

        count = await r.incr(key)

        # Only the first request in a fresh window needs to set the TTL.
        ttl = await r.ttl(key)
        if ttl == -1:
            await r.expire(key, window_seconds)

        allowed = count <= limit
        remaining = max(0, limit - count)
        return allowed, remaining

    except Exception as exc:
        logger.warning("rate_limit.hit failed (action=%s): %s", action, exc)
        return True, limit


async def retry_after(action: str, identifier: str) -> int:
    """
    Seconds until the current window resets.

    Returns 0 when the key is missing, has no expiry, or Redis is
    unreachable.
    """
    try:
        ttl = await get_redis().ttl(keys.rate_limit(action, identifier))
        return max(0, int(ttl or 0))
    except Exception:
        return 0


async def reset(action: str, identifier: str) -> None:
    """Clear the counter for a single `(action, identifier)` pair."""
    try:
        await get_redis().delete(keys.rate_limit(action, identifier))
    except Exception:
        pass
