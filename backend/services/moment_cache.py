# backend/services/moment_cache.py
import json
import logging
from backend.core.redis_client import get_redis

logger = logging.getLogger(__name__)

TTL = {
    "storyrow": 60,   # ← chhota, has_unviewed changes on view
    "feed": 60,
    "mine": 120,
    "archive": 300,
}

def cache_key(surface: str, ident: str) -> str:
    return f"usanex:cache:moments:{surface}:{ident}"



async def get_cache(surface: str, ident: str):
    try:
        value = await get_redis().get(
            cache_key(surface, ident)
        )

        if value is None:
            return None

        return json.loads(value)

    except Exception as e:
        logger.warning("moment_cache get failed: %s", e)
        return None





async def set_cache(surface: str, ident: str, payload: dict):
    try:
        await get_redis().set(
            cache_key(surface, ident),
            json.dumps(payload, default=str),
            ex=TTL.get(surface, 120),
        )
    except Exception as e:
        logger.warning("moment_cache set failed: %s", e)

async def invalidate_viewer_storyrow(viewer_uid: str):
    """Call this on POST /{id}/view"""
    try:
        await get_redis().delete(cache_key("storyrow", viewer_uid))
        await get_redis().delete(cache_key("feed", viewer_uid))
    except Exception:
        pass

async def invalidate_author_moments(author_uid: str):
    """Call on create/delete/archive"""
    try:
        r = get_redis()
        await r.delete(cache_key("mine", author_uid))
        await r.delete(cache_key("archive", author_uid))
        # Story-row aur feed invalidate karo — followers ke liye
        # Simple approach: SCAN sab delete karo (production me finer)
        async for k in r.scan_iter("usanex:cache:moments:storyrow:*"):
            await r.delete(k)
        async for k in r.scan_iter("usanex:cache:moments:feed:*"):
            await r.delete(k)
    except Exception as e:
        logger.warning("moment invalidate failed: %s", e)


