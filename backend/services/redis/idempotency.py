"""
Two-phase idempotency helpers.

Usage pattern in callers:

    if not await acquire(key):
        cached = await get_result(key)
        if cached:
            return cached
        raise HTTPException(409, "in progress")

    try:
        ... work ...
        await store_result(key, response)
        return response
    finally:
        await release(key)   # only when the result was NOT stored

Fail-open: `acquire()` returns True on Redis errors so a Redis outage
degrades to "no idempotency" rather than "no traffic".
"""

from __future__ import annotations

import json
import logging
from typing import Optional

from backend.core.redis_client import get_redis
from . import keys

logger = logging.getLogger(__name__)

DEFAULT_LOCK_TTL_SECONDS = 300    # 5 minutes
RESULT_TTL_SECONDS = 600          # 10 minutes


async def acquire(key: str, ttl: int = DEFAULT_LOCK_TTL_SECONDS) -> bool:
    """
    Try to acquire the idempotency lock.

    Returns True  -> caller is first to process this key; proceed.
    Returns False -> already processing or already processed;
                     call `get_result()` next.
    """
    try:
        result = await get_redis().set(
            keys.idempotency(f"lock:{key}"),
            "1",
            nx=True,
            ex=ttl,
        )
        return bool(result)

    except Exception as exc:
        logger.warning("idempotency.acquire failed: %s", exc)
        return True  # fail-open


async def get_result(key: str) -> Optional[dict]:
    """Return the previously stored response, or None."""
    try:
        raw = await get_redis().get(keys.idempotency(f"result:{key}"))

        if not raw:
            return None

        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")

        return json.loads(raw)

    except Exception as exc:
        logger.warning("idempotency.get_result failed: %s", exc)
        return None


async def store_result(
    key: str,
    result: dict,
    ttl: int = RESULT_TTL_SECONDS,
) -> None:
    """Persist the successful response for retries."""
    try:
        await get_redis().set(
            keys.idempotency(f"result:{key}"),
            json.dumps(result, default=str),
            ex=ttl,
        )
    except Exception as exc:
        logger.warning("idempotency.store_result failed: %s", exc)


async def release(key: str) -> None:
    """
    Drop the lock so the client can retry after a failure.

    Call this only when `store_result()` was NOT called — otherwise
    retries would bypass the stored result.
    """
    try:
        await get_redis().delete(keys.idempotency(f"lock:{key}"))
    except Exception:
        pass


async def check_and_lock(key: str) -> bool:
    """Legacy alias for `acquire()`. Kept for callers that use it."""
    return await acquire(key)