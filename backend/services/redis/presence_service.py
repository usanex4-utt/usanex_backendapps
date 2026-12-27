"""
Online-presence flags in Redis.

Presence is a short-lived boolean: a WS heartbeat refreshes the key,
and it expires on its own if the client disappears without a clean
disconnect. The in-process reference counter lives in
`services/presence.py`; this module is the shared state.
"""

from __future__ import annotations

import logging

from backend.core.redis_client import get_redis
from . import keys

logger = logging.getLogger(__name__)

# Shorter than the WS heartbeat interval (30s) so a single missed
# heartbeat does not flip the user offline, but longer than the
# smallest realistic reconnect blip.
PRESENCE_TTL_SECONDS = 60


async def set_online(user_id: int) -> None:
    """Mark the user online and refresh the TTL."""
    try:
        await get_redis().set(
            keys.presence(user_id),
            "1",
            ex=PRESENCE_TTL_SECONDS,
        )
    except Exception as exc:
        logger.warning("presence.set_online failed: %s", exc)


async def set_offline(user_id: int) -> None:
    """Clear the presence flag immediately."""
    try:
        await get_redis().delete(keys.presence(user_id))
    except Exception as exc:
        logger.warning("presence.set_offline failed: %s", exc)


async def is_online(user_id: int) -> bool:
    """True if the presence key exists. False on any Redis error."""
    try:
        return bool(await get_redis().exists(keys.presence(user_id)))
    except Exception:
        return False
