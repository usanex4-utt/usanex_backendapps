
import json
import logging
from typing import Any, Optional

from backend.core.redis_client import get_redis


logger = logging.getLogger(__name__)


# =========================================================
# CACHE TTL CONFIGURATION
# =========================================================

TTL = {
    "home": 300,       # 5 minutes
    "profile": 600,    # 10 minutes
    "search": 120,     # 2 minutes
    "reposts": 300,    # 5 minutes
}


# =========================================================
# REDIS KEY HELPERS
# =========================================================

def feed_key(surface: str, ident: Any) -> str:
    return f"usanex:feed:{surface}:{ident}"


# =========================================================
# JSON HELPERS
# =========================================================

def serialize_payload(payload: dict) -> str:
    return json.dumps(payload, default=str)


def deserialize_payload(raw: Any) -> Optional[dict]:
    if raw is None:
        return None

    try:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")

        data = json.loads(raw)

        if isinstance(data, dict):
            return data

        # Backward compatibility with old cache entries
        if isinstance(data, list):
            return {
                "reels": data,
                "cached": True,
                "count": len(data),
            }

        return None

    except (ValueError, TypeError, UnicodeDecodeError) as e:
        logger.warning("[feed_cache] invalid cached JSON: %s", e)
        return None


# =========================================================
# SET REELS FEED
# =========================================================

async def set_feed(
    surface: str,
    ident: Any,
    items: list,
) -> None:
    """
    Store reels feed in Redis.

    Standard response:
    {
        "reels": [...],
        "cached": true,
        "count": 10
    }
    """

    try:
        ttl = TTL.get(surface, 300)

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
            "[feed_cache] wrote %s:%s (%d items)",
            surface,
            ident,
            len(items),
        )

    except Exception:
        logger.exception(
            "[feed_cache] set failed for %s:%s",
            surface,
            ident,
        )


# =========================================================
# GET REELS FEED
# =========================================================

async def get_feed(
    surface: str,
    ident: Any,
) -> Optional[dict]:
    """
    Retrieve cached reels feed.

    Returns:
        {
            "reels": [...],
            "cached": true,
            "count": 10
        }

    Returns None on cache miss.
    """

    try:
        raw = await get_redis().get(
            feed_key(surface, ident)
        )

        payload = deserialize_payload(raw)

        if payload is None:
            return None

        if "reels" not in payload:
            return None

        return payload

    except Exception:
        logger.exception(
            "[feed_cache] get failed for %s:%s",
            surface,
            ident,
        )
        return None


# =========================================================
# SET REPOSTS
# =========================================================

async def set_reposts(
    uid: Any,
    items: list,
) -> None:
    """
    Store reposts in Redis.

    Standard response:
    {
        "reposts": [...],
        "cached": true,
        "count": 10
    }
    """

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
            "[feed_cache] wrote reposts:%s (%d items)",
            uid,
            len(items),
        )

    except Exception:
        logger.exception(
            "[feed_cache] set reposts failed for %s",
            uid,
        )


# =========================================================
# GET REPOSTS
# =========================================================

async def get_reposts(
    uid: Any,
) -> Optional[dict]:

    try:
        raw = await get_redis().get(
            feed_key("reposts", uid)
        )

        payload = deserialize_payload(raw)

        if payload is None:
            return None

        if "reposts" not in payload:
            return None

        return payload

    except Exception:
        logger.exception(
            "[feed_cache] get reposts failed for %s",
            uid,
        )
        return None


# =========================================================
# INVALIDATE PROFILE + HOME FEEDS
# =========================================================

async def invalidate_profile_feeds(uid: Any) -> None:
    """
    Called when a user uploads or deletes a reel.

    Invalidates:
      1. User's profile feed
      2. All home feeds

    Home feeds are cleared because they may contain
    reels uploaded by this user.
    """

    try:
        r = get_redis()

        # Invalidate user's profile feed
        await r.delete(
            feed_key("profile", uid)
        )

        # Invalidate home feeds
        async for key in r.scan_iter(
            match="usanex:feed:home:*",
            count=200,
        ):
            await r.delete(key)

        logger.info(
            "[feed_cache] invalidated profile and home feeds for user %s",
            uid,
        )

    except Exception:
        logger.exception(
            "[feed_cache] profile invalidation failed for %s",
            uid,
        )


# =========================================================
# INVALIDATE SEARCH FEEDS
# =========================================================

async def invalidate_search_feeds() -> None:
    """
    Clear all cached search feeds.
    """

    try:
        r = get_redis()

        async for key in r.scan_iter(
            match="usanex:feed:search:*",
            count=200,
        ):
            await r.delete(key)

        logger.info(
            "[feed_cache] search feeds invalidated"
        )

    except Exception:
        logger.exception(
            "[feed_cache] search invalidation failed"
        )


# =========================================================
# INVALIDATE REPOST CACHE
# =========================================================

async def invalidate_reposts(uid: Any) -> None:
    """
    Clear a user's repost cache.
    """

    try:
        await get_redis().delete(
            feed_key("reposts", uid)
        )

        logger.debug(
            "[feed_cache] invalidated reposts for %s",
            uid,
        )

    except Exception:
        logger.exception(
            "[feed_cache] repost invalidation failed for %s",
            uid,
        )


# =========================================================
# INVALIDATE ALL FEED CACHE FOR A USER
# =========================================================

async def invalidate_user_feeds(uid: Any) -> None:
    """
    Invalidate profile and repost caches for a user.
    Also invalidates all home feeds.
    """

    await invalidate_profile_feeds(uid)
    await invalidate_reposts(uid)
