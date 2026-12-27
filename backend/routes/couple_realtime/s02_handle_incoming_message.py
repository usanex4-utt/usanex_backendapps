from __future__ import annotations
import asyncio
from fastapi import (
    WebSocket,
)
from sqlalchemy.orm import Session
from ...database.models import User
from ...services.redis import (
    idempotency,
)
from ...services.couple_message_service import (
    create_couple_message,
    serialize_message,
)
from ...websocket.couple_manager import couple_manager
from .s01_utc_now_iso import (
    ALLOWED_MOODS,
    MAX_MESSAGE_LENGTH,
    _mark_delivered_sync,
    _predict_mood_async,
    _room_moods,
    logger,
)


# =========================================================
# MESSAGE HANDLER (per incoming `{type: "message"}` payload)
# =========================================================


async def _handle_incoming_message(
    websocket: WebSocket,
    db: Session,
    current_user: User,
    partner_id: int,
    room,
    payload: dict,
):
    content = (payload.get("content") or "").strip()
    media_url = payload.get("media_url")
    media_type = payload.get("media_type")
    message_type = payload.get("message_type") or "text"
    client_message_id = payload.get("client_message_id")
    reply_to_id = payload.get("reply_to_message_id")

    if not content and not media_url:
        try:
            await websocket.send_json(
                {
                    "type": "error",
                    "message": "Message cannot be empty",
                    "client_message_id": client_message_id,
                }
            )
        except Exception:
            pass
        return

    if len(content) > MAX_MESSAGE_LENGTH:
        try:
            await websocket.send_json(
                {
                    "type": "error",
                    "message": f"Message too long (max {MAX_MESSAGE_LENGTH})",
                    "client_message_id": client_message_id,
                }
            )
        except Exception:
            pass
        return

    idem_key = None
    if client_message_id:
        idem_key = f"couple:msg:{current_user.id}:{client_message_id}"
        try:
            if not await idempotency.acquire(idem_key, ttl=300):
                cached = await idempotency.get_result(idem_key)
                if cached:
                    try:
                        await websocket.send_json(cached)
                    except Exception:
                        pass
                    return
        except Exception:
            pass

    try:
        new_msg = await create_couple_message(
            db=db,
            room_id=room.id,
            sender_id=current_user.id,
            receiver_id=partner_id,
            content=content or None,
            media_url=media_url,
            media_type=media_type,
            message_type=message_type,
            reply_to_message_id=reply_to_id,
        )
    except Exception:
        logger.exception("create_couple_message failed")
        try:
            await websocket.send_json(
                {
                    "type": "error",
                    "message": "Could not save message",
                    "client_message_id": client_message_id,
                }
            )
        except Exception:
            pass
        return

    serialized = serialize_message(new_msg)

    sender_event = {
        "type": "message",
        "id": new_msg.id,
        "sender_id": current_user.id,
        "client_message_id": client_message_id,
        "content": content,
        "media_url": media_url,
        "media_type": media_type,
        "message_type": message_type,
        "created_at": serialized.get("created_at"),
        "timestamp": serialized.get("created_at"),
        "status": "sent",
    }

    try:
        await websocket.send_json(sender_event)
    except Exception:
        logger.exception("failed to echo message to sender")

    partner_event = {k: v for k, v in sender_event.items() if k != "status"}
    partner_event["receiver_id"] = partner_id
    try:
        await couple_manager.send_to_user(partner_id, partner_event)
    except Exception:
        logger.exception("failed to relay message to partner")

    try:
        await asyncio.to_thread(_mark_delivered_sync, new_msg.id, partner_id)
        await couple_manager.send_to_user(
            current_user.id,
            {
                "type": "message_receipt",
                "message_id": new_msg.id,
                "client_message_id": client_message_id,
                "status": "delivered",
            },
        )
    except Exception:
        pass

    if content:
        mood = await _predict_mood_async(content)
        if mood and mood in ALLOWED_MOODS:
            _room_moods[room.id] = mood
            mood_event = {"type": "mood", "mood": mood}
            try:
                await websocket.send_json(mood_event)
            except Exception:
                pass
            try:
                await couple_manager.send_to_user(partner_id, mood_event)
            except Exception:
                pass

    if idem_key:
        try:
            await idempotency.store_result(idem_key, sender_event, ttl=300)
        except Exception:
            pass
