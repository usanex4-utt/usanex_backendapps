"""
Session storage in Redis.

The database remains the source of truth for sessions — this module is
a cache layer that lets `get_current_user` skip the DB on every request.
Writes are best-effort: a Redis outage must not break login or logout.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Optional

from backend.core.redis_client import get_redis
from . import keys

logger = logging.getLogger(__name__)

# Matches auth.py's 30-day session duration.
SESSION_TTL_SECONDS = 30 * 24 * 3600


def _now_ts() -> int:
    return int(datetime.now(timezone.utc).timestamp())


async def cache_session(
    token: str,
    user_id: int,
    expires_at: datetime,
) -> None:
    """
    Store a session payload in Redis after login or first DB lookup.

    Naive `expires_at` values are treated as UTC (auth.py produces
    naive UTC).
    """
    try:
        r = get_redis()

        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)

        expiry_ts = int(expires_at.timestamp())
        ttl = max(60, expiry_ts - _now_ts())

        payload = json.dumps({"user_id": user_id, "exp": expiry_ts})

        pipe = r.pipeline()
        pipe.set(keys.session(token), payload, ex=ttl)
        pipe.sadd(keys.user_sessions(user_id), token)
        pipe.expire(keys.user_sessions(user_id), SESSION_TTL_SECONDS)
        await pipe.execute()

    except Exception as exc:
        logger.warning("Redis session cache write failed: %s", exc)


async def get_session_user(token: str) -> Optional[int]:
    """Return just the user_id for a token, or None."""
    try:
        r = get_redis()
        raw = await r.get(keys.session(token))

        if not raw:
            return None

        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")

        data = json.loads(raw)

        if data.get("exp", 0) <= _now_ts():
            await invalidate_session(token, data.get("user_id"))
            return None

        return int(data["user_id"])

    except Exception as exc:
        logger.warning("Redis session read failed: %s", exc)
        return None


async def get_session(token: str) -> Optional[dict]:
    """Return the full session payload, or None."""
    try:
        r = get_redis()
        raw = await r.get(keys.session(token))

        if not raw:
            return None

        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")

        data = json.loads(raw)

        if data.get("exp", 0) <= _now_ts():
            await invalidate_session(token, data.get("user_id"))
            return None

        return data

    except Exception as exc:
        logger.warning("Redis session read failed: %s", exc)
        return None


async def invalidate_session(
    token: str,
    user_id: Optional[int] = None,
) -> None:
    """Remove a single session from the cache."""
    try:
        r = get_redis()
        pipe = r.pipeline()
        pipe.delete(keys.session(token))

        if user_id is not None:
            pipe.srem(keys.user_sessions(user_id), token)

        await pipe.execute()

    except Exception as exc:
        logger.warning("Redis session invalidate failed: %s", exc)


async def delete_session(
    token: str,
    user_id: Optional[int] = None,
) -> None:
    """Alias of `invalidate_session()` — matches existing call sites."""
    await invalidate_session(token, user_id)


async def invalidate_all_user_sessions(user_id: int) -> None:
    """Remove every cached session belonging to a user."""
    try:
        r = get_redis()
        session_key = keys.user_sessions(user_id)
        tokens = await r.smembers(session_key)

        if not tokens:
            await r.delete(session_key)
            return

        pipe = r.pipeline()
        for token in tokens:
            if isinstance(token, bytes):
                token = token.decode("utf-8")
            pipe.delete(keys.session(token))
        pipe.delete(session_key)
        await pipe.execute()

    except Exception as exc:
        logger.warning("Redis invalidate-all failed: %s", exc)
