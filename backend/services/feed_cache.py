"""
Redis cache for reel feeds.

Surfaces (each with its own TTL):

    home      -- personalised feed for one user
    profile   -- a user's published reels
    search    -- search results for one query
    reposts   -- a user's reposted reels

The cache stores the full response payload, not just the reel rows, so
`?cached=true` and `count` travel with the data. Old list-only entries
are converted on read for backward compatibility.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

from backend.core.redis_client import get_redis

logger = logging.getLogger(__name__)

TTL = {
    "home": 300,      # 5 minutes
    "profile": 600,   # 10 minutes
    "search": 120,    # 2 minutes
    "reposts": 300,   # 5 minutes
}

DEFAULT_TTL = 300


# ---------------------------------------------------------------------------
# Key + JSON helpers
# ---------------------------------------------------------------------------

def feed_key(surface: str, ident: Any) -> str:
    return f"usanex:feed:{surface}:{ident}"


def serialize_payload(payload: dict) -> str:
    return json.dumps(payload, default=str)


def deserialize_payload(raw: Any) -> Optional[dict]:
    """
    Decode a cached payload.

    Accepts both current dict-shaped payloads and legacy list-only
    entries (which are wrapped in a minimal response envelope).
    """
    if raw is None:
        return None

    try:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")

        data = json.loads(raw)

        if isinstance(data, dict):
            return data

        if isinstance(data, list):
            return {"reels": data, "cached": True, "count": len(data)}

        return None

    except (ValueError, TypeError, UnicodeDecodeError) as exc:
        logger.warning("[feed_cache] invalid cached JSON: %s", exc)
        return None


# ---------------------------------------------------------------------------
# Generic reel feed
# ---------------------------------------------------------------------------

async def set_feed(surface: str, ident: Any, items: list) -> None:
    """Write `{reels, cached, count}` for the given surface."""
    try:
        ttl = TTL.get(surface, DEFAULT_TTL)
        payload = {
            "reels": items,
            "cached": True,
            "count": len(items),
        }
        await get_redis().set(
            feed_key(surface, ident),
            serialize_payload(payload),
            ex=ttl,
        )
        logger.debug(
            "[feed_cache] wrote %s:%s (%d items)", surface, ident, len(items)
        )
    except Exception:
        logger.exception(
            "[feed_cache] set failed for %s:%s", surface, ident
        )


async def get_feed(surface: str, ident: Any) -> Optional[dict]:
    """Return the cached feed payload, or None on miss."""
    try:
        raw = await get_redis().get(feed_key(surface, ident))
        payload = deserialize_payload(raw)
        if payload is None:
            return None
        if "reels" not in payload:
            return None
        return payload
    except Exception:
        logger.exception(
            "[feed_cache] get failed for %s:%s", surface, ident
        )
        return None


# ---------------------------------------------------------------------------
# Reposts (different payload shape)
# ---------------------------------------------------------------------------

async def set_reposts(uid: Any, items: list) -> None:
    """Write `{reposts, cached, count}` for a user."""
    try:
        payload = {
            "reposts": items,
            "cached": True,
            "count": len(items),
        }
        await get_redis().set(
            feed_key("reposts", uid),
            serialize_payload(payload),
            ex=TTL["reposts"],
        )
        logger.debug(
            "[feed_cache] wrote reposts:%s (%d items)", uid, len(items)
        )
    except Exception:
        logger.exception("[feed_cache] set reposts failed for %s", uid)


async def get_reposts(uid: Any) -> Optional[dict]:
    try:
        raw = await get_redis().get(feed_key("reposts", uid))
        payload = deserialize_payload(raw)
        if payload is None:
            return None
        if "reposts" not in payload:
            return None
        return payload
    except Exception:
        logger.exception("[feed_cache] get reposts failed for %s", uid)
        return None


# ---------------------------------------------------------------------------
# Invalidation
# ---------------------------------------------------------------------------

async def invalidate_profile_feeds(uid: Any) -> None:
    """
    Called after a user uploads or deletes a reel.

    Clears the user's profile cache and every home feed (which may
    already contain their reels).
    """
    try:
        r = get_redis()
        await r.delete(feed_key("profile", uid))

        async for key in r.scan_iter(
            match="usanex:feed:home:*", count=200
        ):
            await r.delete(key)

        logger.info(
            "[feed_cache] invalidated profile and home feeds for user %s", uid
        )
    except Exception:
        logger.exception(
            "[feed_cache] profile invalidation failed for %s", uid
        )


async def invalidate_search_feeds() -> None:
    """Clear every cached search result."""
    try:
        r = get_redis()
        async for key in r.scan_iter(
            match="usanex:feed:search:*", count=200
        ):
            await r.delete(key)
        logger.info("[feed_cache] search feeds invalidated")
    except Exception:
        logger.exception("[feed_cache] search invalidation failed")


async def invalidate_reposts(uid: Any) -> None:
    """Clear one user's repost cache."""
    try:
        await get_redis().delete(feed_key("reposts", uid))
        logger.debug("[feed_cache] invalidated reposts for %s", uid)
    except Exception:
        logger.exception(
            "[feed_cache] repost invalidation failed for %s", uid
        )


async def invalidate_user_feeds(uid: Any) -> None:
    """Clear profile, home, and repost caches for a user."""
    await invalidate_profile_feeds(uid)
    await invalidate_reposts(uid)