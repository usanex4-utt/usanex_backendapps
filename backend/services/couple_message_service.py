"""
Couple-chat message persistence and serialization.

Two responsibilities live here on purpose:

    write path  -- create a message, cache it, bump the receiver's
                   unread counter
    read path   -- return cached history when available, otherwise
                   hit the DB and warm the cache

Media URLs are signed at read time so the DB stores only the storage
path. If signing fails the raw path is returned (callers tolerate that).
"""

from __future__ import annotations

import logging
from typing import Optional, Union

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ..database.couple_models import (
    CoupleMessage,
    CoupleMessageReceipt,
    CoupleRoom,
    utcnow,
)
from ..schemas.couple import (
    CoupleMessageReceiptResponse,
    CoupleMessageResponse,  # noqa: F401  (re-exported for callers)
)
from ..storage.supabase import get_chat_media_signed_url
from .redis import message_cache

logger = logging.getLogger(__name__)

MessageLike = Union[CoupleMessage, dict]


# ---------------------------------------------------------------------------
# Media helper
# ---------------------------------------------------------------------------

def _signed_media_url(media_url: Optional[str]) -> Optional[str]:
    """
    Turn a stored Supabase path into a signed URL.

    Already-signed / external HTTP(S) URLs pass through untouched. If
    signing fails we return the raw path rather than None so the client
    at least sees *something* rather than a broken cell.
    """
    if not media_url:
        return None

    value = str(media_url)

    if value.startswith(("http://", "https://")):
        return value

    try:
        return get_chat_media_signed_url(value)
    except Exception as exc:
        logger.warning("Supabase signed URL failed: %s", exc)
        return value


# ---------------------------------------------------------------------------
# Room
# ---------------------------------------------------------------------------

def get_or_create_couple_room(
    db: Session,
    user_one_id: int,
    user_two_id: int,
) -> CoupleRoom:
    """
    Return the couple room for a user pair, creating it if missing.

    Race-safe: on IntegrityError we re-query — another request may have
    won the insert. Raises a generic Exception only when the room still
    cannot be found (usually a DB trigger or permission issue).
    """
    a, b = sorted([user_one_id, user_two_id])

    room = (
        db.query(CoupleRoom)
        .filter(
            CoupleRoom.user_one_id == a,
            CoupleRoom.user_two_id == b,
        )
        .first()
    )
    if room is not None:
        return room

    room = CoupleRoom(user_one_id=a, user_two_id=b, is_active=True)
    db.add(room)

    try:
        db.commit()
        db.refresh(room)
        return room

    except SQLAlchemyError as exc:
        db.rollback()

        # Another request may have created the row concurrently.
        room = (
            db.query(CoupleRoom)
            .filter(
                CoupleRoom.user_one_id == a,
                CoupleRoom.user_two_id == b,
            )
            .first()
        )
        if room is not None:
            return room

        raise Exception(
            f"Database Trigger Blocked Room Creation: {exc}"
        ) from exc


# ---------------------------------------------------------------------------
# Write path
# ---------------------------------------------------------------------------

async def create_couple_message(
    db: Session,
    room_id: int,
    sender_id: int,
    receiver_id: int,
    content: Optional[str],
    media_url: Optional[str],
    media_type: Optional[str],
    message_type: str = "text",
    reply_to_message_id: Optional[int] = None,
) -> CoupleMessage:
    """
    Persist a new couple message and warm the Redis cache.

    Cache failures never abort the write — the DB is the source of truth.
    """
    msg = CoupleMessage(
        room_id=room_id,
        sender_id=sender_id,
        receiver_id=receiver_id,
        content=content,
        media_url=media_url,
        media_type=media_type,
        message_type=message_type,
        reply_to_message_id=reply_to_message_id,
        is_deleted=False,
        is_edited=False,
        created_at=utcnow(),
        updated_at=utcnow(),
    )

    db.add(msg)
    db.commit()
    db.refresh(msg)

    try:
        await message_cache.push_message(msg)
        await message_cache.incr_unread(receiver_id, room_id)
    except Exception as exc:
        logger.warning("Redis cache failed (message saved to DB): %s", exc)

    return msg


# ---------------------------------------------------------------------------
# Read path
# ---------------------------------------------------------------------------

async def get_couple_messages(
    db: Session,
    room_id: int,
    limit: int = 50,
) -> list[MessageLike]:
    """
    Return the most recent `limit` messages in chronological order.

    Cache-first: if Redis has the recent list we serve it directly. On a
    miss we read the DB, then warm the cache with the freshly-loaded
    rows so the next read is fast.
    """
    try:
        cached = await message_cache.get_recent(room_id)
        if cached is not None:
            return list(reversed(cached[:limit]))
    except Exception as exc:
        logger.warning("Redis read failed: %s", exc)

    rows = (
        db.query(CoupleMessage)
        .filter(
            CoupleMessage.room_id == room_id,
            CoupleMessage.is_deleted.is_(False),
        )
        .order_by(
            CoupleMessage.created_at.desc(),
            CoupleMessage.id.desc(),
        )
        .limit(limit)
        .all()
    )

    chronological = list(reversed(rows))

    try:
        for message in chronological:
            await message_cache.push_message(message)
    except Exception as exc:
        logger.warning("Redis cache warm-up failed: %s", exc)

    return chronological


# ---------------------------------------------------------------------------
# Receipts
# ---------------------------------------------------------------------------

def _get_or_create_receipt(
    db: Session,
    message_id: int,
    receiver_id: int,
) -> CoupleMessageReceipt:
    """
    Fetch or create the (message, receiver) receipt row.

    On race, IntegrityError triggers a re-query so the caller always
    gets a row.
    """
    row = (
        db.query(CoupleMessageReceipt)
        .filter(
            CoupleMessageReceipt.message_id == message_id,
            CoupleMessageReceipt.receiver_id == receiver_id,
        )
        .first()
    )
    if row is not None:
        return row

    row = CoupleMessageReceipt(
        message_id=message_id,
        receiver_id=receiver_id,
        delivered=False,
        seen=False,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    db.add(row)

    try:
        db.commit()
        db.refresh(row)
        return row
    except SQLAlchemyError:
        db.rollback()
        return (
            db.query(CoupleMessageReceipt)
            .filter(
                CoupleMessageReceipt.message_id == message_id,
                CoupleMessageReceipt.receiver_id == receiver_id,
            )
            .first()
        )


def mark_message_delivered(
    db: Session,
    message_id: int,
    receiver_id: int,
) -> CoupleMessageReceipt:
    """Set `delivered` on the receipt; no-op when already delivered."""
    row = _get_or_create_receipt(db, message_id, receiver_id)

    if row and not row.delivered:
        row.delivered = True
        row.delivered_at = utcnow()
        row.updated_at = utcnow()
        db.commit()
        db.refresh(row)

    return row


def mark_message_seen(
    db: Session,
    message_id: int,
    receiver_id: int,
) -> CoupleMessageReceipt:
    """
    Set `seen` on the receipt (also marks `delivered` if not yet set).

    Idempotent — no writes when already seen.
    """
    row = _get_or_create_receipt(db, message_id, receiver_id)

    changed = False

    if row and not row.delivered:
        row.delivered = True
        row.delivered_at = utcnow()
        changed = True

    if row and not row.seen:
        row.seen = True
        row.seen_at = utcnow()
        changed = True

    if changed:
        row.updated_at = utcnow()
        db.commit()
        db.refresh(row)

    return row


# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------

def serialize_message(m: MessageLike) -> dict:
    """
    Return a plain dict regardless of input type.

    Two branches are kept on purpose:
        - dict: came from Redis; tolerate missing keys, media may be a
          raw path (signed in this function).
        - ORM:  fresh from the DB; attribute access is safe.
    """
    if isinstance(m, dict):
        return {
            "id": m.get("id"),
            "room_id": m.get("room_id"),
            "sender_id": m.get("sender_id"),
            "receiver_id": m.get("receiver_id"),
            "content": m.get("content"),
            "media_url": _signed_media_url(m.get("media_url")),
            "media_type": m.get("media_type"),
            "message_type": m.get("message_type") or "text",
            "reply_to_message_id": m.get("reply_to_message_id"),
            "is_deleted": bool(m.get("is_deleted", False)),
            "is_edited": bool(m.get("is_edited", False)),
            "ai_mode": m.get("ai_mode"),
            "ai_emotion": m.get("ai_emotion"),
            "ai_intent": m.get("ai_intent"),
            "ai_intensity": m.get("ai_intensity"),
            "ai_theme": m.get("ai_theme"),
            "created_at": m.get("created_at"),
            "updated_at": m.get("updated_at"),
        }

    return {
        "id": m.id,
        "room_id": m.room_id,
        "sender_id": m.sender_id,
        "receiver_id": m.receiver_id,
        "content": m.content,
        "media_url": _signed_media_url(m.media_url),
        "media_type": m.media_type,
        "message_type": m.message_type or "text",
        "reply_to_message_id": m.reply_to_message_id,
        "is_deleted": bool(m.is_deleted),
        "is_edited": bool(m.is_edited),
        "ai_mode": m.ai_mode,
        "ai_emotion": m.ai_emotion,
        "ai_intent": m.ai_intent,
        "ai_intensity": m.ai_intensity,
        "ai_theme": m.ai_theme,
        "created_at": m.created_at.isoformat() if m.created_at else None,
        "updated_at": m.updated_at.isoformat() if m.updated_at else None,
    }


def serialize_receipt(
    r: CoupleMessageReceipt,
) -> CoupleMessageReceiptResponse:
    """Pydantic-validate a receipt row for the wire."""
    return CoupleMessageReceiptResponse.model_validate(r)