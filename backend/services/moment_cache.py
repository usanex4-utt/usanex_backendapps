"""
Redis cache for the Moments feature.

Four surfaces, each with its own TTL. Story-row and feed entries carry
per-viewer `has_unviewed` state, so they are invalidated on every view
(the shortest TTL covers us if a view misses invalidation).
"""

from __future__ import annotations

import asyncio
import json
import logging

from backend.core.redis_client import get_redis

logger = logging.getLogger(__name__)

TTL = {
    "storyrow": 60,
    "feed": 60,
    "mine": 120,
    "archive": 300,
}

DEFAULT_TTL = 120


def cache_key(surface: str, ident: str) -> str:
    return f"usanex:cache:moments:{surface}:{ident}"


async def get_cache(surface: str, ident: str):
    """Return the cached payload, or None on miss / decode error."""
    try:
        value = await asyncio.wait_for(
            get_redis().get(cache_key(surface, ident)),
            timeout=1.0,
        )
        if value is None:
            return None
        return json.loads(value)
    except Exception as exc:
        logger.warning("moment_cache.get failed: %s", exc)
        return None


async def set_cache(surface: str, ident: str, payload: dict) -> None:
    """Store `payload` under the surface's TTL."""
    try:
        await asyncio.wait_for(
            get_redis().set(
                cache_key(surface, ident),
                json.dumps(payload, default=str),
                ex=TTL.get(surface, DEFAULT_TTL),
            ),
            timeout=1.0,
        )
    except Exception as exc:
        logger.warning("moment_cache.set failed: %s", exc)


async def invalidate_viewer_storyrow(viewer_uid: str) -> None:
    """Called after POST /{id}/view — clear viewer's story row and feed."""
    try:
        await get_redis().delete(cache_key("storyrow", viewer_uid))
        await get_redis().delete(cache_key("feed", viewer_uid))
    except Exception:
        pass


async def invalidate_author_moments(author_uid: str) -> None:
    """
    Called after create/delete/archive — clear the author's own views
    and every follower's story row + feed.

    The scan-everything approach is intentionally simple: moment volume
    is low and correctness matters more than a few extra Redis ops.
    """
    try:
        r = get_redis()
        await r.delete(cache_key("mine", author_uid))
        await r.delete(cache_key("archive", author_uid))

        async for k in r.scan_iter("usanex:cache:moments:storyrow:*"):
            await r.delete(k)

        async for k in r.scan_iter("usanex:cache:moments:feed:*"):
            await r.delete(k)
    except Exception as exc:
        logger.warning("moment invalidate failed: %s", exc)
