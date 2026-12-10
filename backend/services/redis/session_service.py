# backend/services/redis/session_service.py
import json
import logging
import time
from datetime import datetime, timezone
from typing import Optional

from backend.core.redis_client import get_redis
from . import keys

logger = logging.getLogger(__name__)

SESSION_TTL = 30 * 24 * 3600  # 30 days — matches auth.py

# =========================================================
# CIRCUIT BREAKER
# =========================================================
# Agar Redis ek baar fail ho, toh agle 30 second tak
# Redis ko skip karo aur direct DB use karo.
# Isse requests 5-6 second latakna band ho jayengi.
# =========================================================

_REDIS_FAILURE_COOLDOWN_SECONDS = 30
_redis_failed_until: float = 0.0


def _redis_is_available() -> bool:
    """Circuit breaker: Redis skip karo agar recently fail hua tha."""
    return time.monotonic() >= _redis_failed_until


def _mark_redis_failure() -> None:
    """Redis fail hone par circuit open karo (30 second ke liye)."""
    global _redis_failed_until
    _redis_failed_until = time.monotonic() + _REDIS_FAILURE_COOLDOWN_SECONDS
    logger.warning(
        "Redis circuit breaker OPEN for %ss — falling back to DB",
        _REDIS_FAILURE_COOLDOWN_SECONDS,
    )


def _mark_redis_success() -> None:
    """Redis success par circuit close karo."""
    global _redis_failed_until
    _redis_failed_until = 0.0


# =========================================================
# HELPERS
# =========================================================

def _now_ts() -> int:
    return int(datetime.now(timezone.utc).timestamp())


# =========================================================
# CACHE SESSION
# =========================================================

async def cache_session(token: str, user_id: int, expires_at: datetime) -> None:
    """Store session in Redis after login/session creation."""
    if not _redis_is_available():
        return  # circuit open — skip Redis

    try:
        r = get_redis()

        # FIX: naive datetime -> treat as UTC (auth.py creates naive UTC)
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)

        expiry_timestamp = int(expires_at.timestamp())
        ttl = max(60, expiry_timestamp - _now_ts())

        payload = json.dumps({"user_id": user_id, "exp": expiry_timestamp})

        pipe = r.pipeline()
        pipe.set(keys.session(token), payload, ex=ttl)
        pipe.sadd(keys.user_sessions(user_id), token)
        pipe.expire(keys.user_sessions(user_id), SESSION_TTL)
        await pipe.execute()

        _mark_redis_success()

    except Exception as e:
        logger.warning("Redis session cache write failed: %s", e)
        _mark_redis_failure()


# =========================================================
# GET SESSION
# =========================================================

async def get_session(token: str) -> Optional[dict]:
    """Return the full session payload, or None."""
    if not _redis_is_available():
        return None  # circuit open — DB fallback hoga

    try:
        r = get_redis()
        raw = await r.get(keys.session(token))

        _mark_redis_success()

        if not raw:
            return None

        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")

        data = json.loads(raw)

        if data.get("exp", 0) <= _now_ts():
            await invalidate_session(token, data.get("user_id"))
            return None

        return data

    except Exception as e:
        logger.warning("Redis session read failed: %s", e)
        _mark_redis_failure()
        return None


async def get_session_user(token: str) -> Optional[int]:
    """Return just the user_id for a token, or None."""
    data = await get_session(token)
    if data is None:
        return None
    try:
        return int(data["user_id"])
    except (KeyError, TypeError, ValueError):
        return None


# =========================================================
# INVALIDATE / DELETE
# =========================================================

async def invalidate_session(token: str, user_id: Optional[int] = None) -> None:
    """Remove a single session from the cache."""
    if not _redis_is_available():
        return

    try:
        r = get_redis()
        pipe = r.pipeline()
        pipe.delete(keys.session(token))
        if user_id is not None:
            pipe.srem(keys.user_sessions(user_id), token)
        await pipe.execute()

        _mark_redis_success()

    except Exception as e:
        logger.warning("Redis session invalidate failed: %s", e)
        _mark_redis_failure()


async def delete_session(token: str, user_id: Optional[int] = None) -> None:
    """Alias of invalidate_session()."""
    await invalidate_session(token, user_id)


async def invalidate_all_user_sessions(user_id: int) -> None:
    """Remove every cached session belonging to a user."""
    if not _redis_is_available():
        return

    try:
        r = get_redis()
        session_key = keys.user_sessions(user_id)
        tokens = await r.smembers(session_key)

        if not tokens:
            await r.delete(session_key)
            _mark_redis_success()
            return

        pipe = r.pipeline()
        for token in tokens:
            if isinstance(token, bytes):
                token = token.decode("utf-8")
            pipe.delete(keys.session(token))
        pipe.delete(session_key)
        await pipe.execute()

        _mark_redis_success()

    except Exception as e:
        logger.warning("Redis invalidate-all failed: %s", e)
        _mark_redis_failure()