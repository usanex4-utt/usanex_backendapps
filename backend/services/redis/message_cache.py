"""
Recent-message cache and unread counters.

Two list formats are kept:

    push_message(room_id)           -> couple-room history
    push_chat_message(sender,
                      receiver)     -> 1:1 chat history

The two lists are stored under different key shapes so a message
cannot leak between a couple conversation and a private chat.

Cache failures are logged and swallowed — DB is the source of truth.
"""

from __future__ import annotations

import json
import logging

from backend.core.redis_client import get_redis
from . import keys

logger = logging.getLogger(__name__)

RECENT_LIMIT = 50
RECENT_TTL_SECONDS = 3600   # 1 hour


def _serialize(msg) -> dict:
    """
    Flatten a ChatMessage / CoupleMessage ORM row into the shape
    expected by both chat and couple response schemas.
    """
    return {
        "id": msg.id,
        "room_id": getattr(msg, "room_id", None),
        "sender_id": msg.sender_id,
        "receiver_id": msg.receiver_id,
        "content": msg.content,
        "media_url": getattr(msg, "media_url", None),
        "media_type": getattr(msg, "media_type", None),
        "message_type": getattr(msg, "message_type", "text"),
        "reply_to_message_id": getattr(msg, "reply_to_message_id", None),
        "is_read": bool(getattr(msg, "is_read", 0)),
        "is_deleted": bool(getattr(msg, "is_deleted", 0)),
        "is_edited": bool(getattr(msg, "is_edited", 0)),
        "ai_mode": getattr(msg, "ai_mode", None),
        "ai_emotion": getattr(msg, "ai_emotion", None),
        "ai_intent": getattr(msg, "ai_intent", None),
        "ai_intensity": getattr(msg, "ai_intensity", None),
        "ai_theme": getattr(msg, "ai_theme", None),
        "created_at": msg.created_at.isoformat() if msg.created_at else None,
        "updated_at": (
            msg.updated_at.isoformat()
            if getattr(msg, "updated_at", None)
            else None
        ),
    }


# ---------------------------------------------------------------------------
# Couple-room cache (keyed by room_id)
# ---------------------------------------------------------------------------

async def push_message(msg) -> None:
    """Prepend a couple-room message to its recent list."""
    try:
        r = get_redis()
        key = keys.recent_messages(msg.room_id)

        await r.lpush(key, json.dumps(_serialize(msg)))
        await r.ltrim(key, 0, RECENT_LIMIT - 1)
        await r.expire(key, RECENT_TTL_SECONDS)

    except Exception as exc:
        logger.warning("push_message failed: %s", exc)


async def get_recent(room_id: int) -> list[dict] | None:
    """Return the cached couple-room messages (newest first)."""
    try:
        rows = await get_redis().lrange(
            keys.recent_messages(room_id), 0, RECENT_LIMIT - 1
        )
        return [json.loads(x) for x in rows] if rows else None

    except Exception as exc:
        logger.warning("get_recent failed: %s", exc)
        return None


async def invalidate_room(room_id: int) -> None:
    """Drop the couple-room cache."""
    try:
        await get_redis().delete(keys.recent_messages(room_id))
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 1:1 chat cache (keyed by sorted user pair)
# ---------------------------------------------------------------------------

async def push_chat_message(msg) -> None:
    """Prepend a chat message to its pair cache."""
    try:
        r = get_redis()
        key = keys.room_pair(msg.sender_id, msg.receiver_id)

        await r.lpush(key, json.dumps(_serialize(msg)))
        await r.ltrim(key, 0, RECENT_LIMIT - 1)
        await r.expire(key, RECENT_TTL_SECONDS)

    except Exception as exc:
        logger.warning("push_chat_message failed: %s", exc)


async def get_recent_chat(
    user_a: int,
    user_b: int,
    limit: int = 50,
) -> list[dict] | None:
    """Return cached chat messages between two users (newest first)."""
    try:
        key = keys.room_pair(user_a, user_b)
        rows = await get_redis().lrange(
            key, 0, min(limit, RECENT_LIMIT) - 1
        )
        return [json.loads(x) for x in rows] if rows else None

    except Exception as exc:
        logger.warning("get_recent_chat failed: %s", exc)
        return None


async def invalidate_chat(user_a: int, user_b: int) -> None:
    """Drop the pair cache for one conversation."""
    try:
        await get_redis().delete(keys.room_pair(user_a, user_b))
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Unread counters (hash: user_id -> {room_id: count})
# ---------------------------------------------------------------------------

async def incr_unread(user_id: int, room_id: int) -> None:
    """Increment a receiver's unread count for one sender / room."""
    try:
        await get_redis().hincrby(keys.unread(user_id), str(room_id), 1)
    except Exception as exc:
        logger.warning("incr_unread failed: %s", exc)


async def clear_unread(user_id: int, room_id: int) -> None:
    """Reset a receiver's unread count for one sender / room."""
    try:
        await get_redis().hdel(keys.unread(user_id), str(room_id))
    except Exception as exc:
        logger.warning("clear_unread failed: %s", exc)


async def get_unread_counts(user_id: int) -> dict[int, int]:
    """Return `{room_id: count}` for every unread sender."""
    try:
        raw = await get_redis().hgetall(keys.unread(user_id))
        return {int(k): int(v) for k, v in raw.items()}
    except Exception:
        return {}