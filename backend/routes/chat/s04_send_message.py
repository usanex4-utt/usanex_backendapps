from __future__ import annotations
import asyncio
from fastapi import (
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
)
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session
from ...database.database import SessionLocal
from ...database.models import (
    ChatMessage,
)
from ...services.redis import (
    idempotency,
    message_cache,
    presence_service,
)
from ...services.supabase_storage import (
    delete_chat_media,
)
from ...websocket.chat_manager import chat_manager
from .s01_get_db import (
    HEARTBEAT_INTERVAL_SECONDS,
    MAX_TEXT_LENGTH,
    find_user,
    get_current_user,
    get_db,
    logger,
    require_connected,
    router,
    serialize_message,
    utc_now,
)
from .s02_detect_media_type import _push_if_offline, save_chat_upload


# ========================================================
# SEND MESSAGE / MEDIA
# ========================================================


@router.post("/send")
async def send_message(
    request: Request,
    receiver_id: str = Form(...),
    content: str = Form(default=""),
    client_message_id: str = Form(default=""),
    file: UploadFile | None = File(default=None),
    reply_to_message_id: int | None = Form(default=None),
    db: Session = Depends(get_db),
):
    """
    Send a chat message (optionally with an attachment).

    Idempotency: when `client_message_id` is supplied we lock a Redis
    key, and either replay a previously stored result or hold the lock
    while we do the work. The lock is released in `finally` unless a
    result was stored (so the client can retry safely).
    """
    current_user = await get_current_user(request, db)

    receiver = find_user(db, receiver_id)
    if receiver is None or not getattr(receiver, "is_active", True):
        raise HTTPException(status_code=404, detail="Receiver not found.")

    require_connected(db, current_user.id, receiver.id)

    clean_content = (content or "").strip()
    client_message_id = (client_message_id or "").strip()

    if len(clean_content) > MAX_TEXT_LENGTH:
        raise HTTPException(
            status_code=400,
            detail=(f"Message is too long (maximum {MAX_TEXT_LENGTH:,} characters)."),
        )

    # ---------------------------------------------
    # Reply validation
    # ---------------------------------------------
    if reply_to_message_id is not None:
        reply_message = (
            db.query(ChatMessage)
            .filter(
                ChatMessage.id == reply_to_message_id,
                ChatMessage.is_deleted == 0,
                or_(
                    and_(
                        ChatMessage.sender_id == current_user.id,
                        ChatMessage.receiver_id == receiver.id,
                    ),
                    and_(
                        ChatMessage.sender_id == receiver.id,
                        ChatMessage.receiver_id == current_user.id,
                    ),
                ),
            )
            .first()
        )
        if reply_message is None:
            raise HTTPException(status_code=400, detail="Invalid reply message.")

    # ---------------------------------------------
    # Idempotency
    # ---------------------------------------------
    idem_key: str | None = None
    lock_acquired = False
    idem_result_stored = False

    if client_message_id:
        idem_key = f"chat:{current_user.id}:{receiver.id}:{client_message_id}"
        lock_acquired = await idempotency.acquire(idem_key)

        if not lock_acquired:
            cached_result = await idempotency.get_result(idem_key)
            if cached_result:
                cached_message = cached_result.get("message") or {}
                cached_id = cached_message.get("id")
                if cached_id:
                    existing_message = (
                        db.query(ChatMessage)
                        .filter(
                            ChatMessage.id == cached_id,
                            ChatMessage.sender_id == current_user.id,
                            ChatMessage.receiver_id == receiver.id,
                        )
                        .first()
                    )
                    if existing_message is not None:
                        return {
                            "success": True,
                            "message": serialize_message(existing_message),
                            "duplicate": True,
                        }

            raise HTTPException(
                status_code=409,
                detail=("Message is already being processed. Please retry shortly."),
            )

    # ---------------------------------------------
    # Save message
    # ---------------------------------------------
    media_url = None
    media_type = None
    message_saved = False

    try:
        if file is not None:
            if not file.filename:
                raise HTTPException(status_code=400, detail="File name is missing.")
            media_url, media_type = await save_chat_upload(file, current_user.id)

        if not clean_content and not media_url:
            raise HTTPException(status_code=400, detail="Message cannot be empty.")

        message = ChatMessage(
            sender_id=current_user.id,
            receiver_id=receiver.id,
            content=clean_content or None,
            media_url=media_url,
            media_type=media_type,
            reply_to_message_id=reply_to_message_id,
            is_read=0,
            is_delivered=0,
            is_deleted=0,
            created_at=utc_now(),
        )

        try:
            db.add(message)
            db.commit()
            db.refresh(message)
            message_saved = True
        except Exception:
            db.rollback()
            logger.exception("Database error while saving chat message")
            raise HTTPException(status_code=500, detail="Message could not be saved.")

        serialized = serialize_message(message)
        response_body = {"success": True, "message": serialized}

        # --- Idempotency result
        if idem_key:
            try:
                await idempotency.store_result(idem_key, response_body)
                idem_result_stored = True
            except Exception:
                logger.exception("Could not store chat idempotency result")

        # --- Redis cache
        try:
            await message_cache.push_chat_message(message)
        except Exception:
            logger.exception("Could not update recent chat message cache")

        # --- Unread counter
        try:
            await message_cache.incr_unread(receiver.id, room_id=current_user.id)
        except Exception:
            logger.exception("Could not increment chat unread counter")

        # --- Realtime delivery
        try:
            await chat_manager.send_to_user(
                receiver.id,
                {"type": "message", "message": serialized},
            )
        except Exception:
            logger.exception("Realtime chat message delivery failed")

        # --- Push
        try:
            await _push_if_offline(
                db=db,
                receiver=receiver,
                sender=current_user,
                content=clean_content,
                media_type=media_type,
                message_id=message.id,
            )
        except Exception:
            logger.exception("Chat push notification failed")

        # DB save succeeded even if every follow-up failed above.
        return response_body

    except HTTPException:
        if not message_saved and media_url:
            try:
                delete_chat_media(media_url)
            except Exception:
                logger.exception("Could not delete unused chat media: %s", media_url)
        raise

    except Exception:
        logger.exception("Unexpected error in send_message")
        if not message_saved and media_url:
            try:
                delete_chat_media(media_url)
            except Exception:
                logger.exception("Could not delete unused chat media: %s", media_url)
        raise HTTPException(
            status_code=500,
            detail=(
                "Message could not be processed."
                if not message_saved
                else "Message was saved, but a follow-up operation failed."
            ),
        )

    finally:
        # Only release when we held the lock and did *not* store a result.
        if lock_acquired and idem_key and not idem_result_stored:
            try:
                await idempotency.release(idem_key)
            except Exception:
                logger.exception("Could not release chat idempotency lock")


# ========================================================
# PRESENCE HEARTBEAT (used by WS routes)
# ========================================================


async def _presence_heartbeat(user_id: int):
    """Refresh the Redis presence TTL every HEARTBEAT_INTERVAL_SECONDS."""
    try:
        while True:
            await asyncio.sleep(HEARTBEAT_INTERVAL_SECONDS)
            try:
                await presence_service.set_online(user_id)
            except Exception:
                logger.exception("Presence heartbeat refresh failed")
    except asyncio.CancelledError:
        raise


def _last_seen_value(user) -> str | None:
    """ISO-formatted last-seen timestamp, or None."""
    value = getattr(user, "last_seen_at", None)
    return value.isoformat() if value else None


def _update_ws_message_receipt(
    message_id: int,
    receiver_id: int,
    receipt_type: str,
    sender_id: int | None = None,
):
    """Update one WebSocket receipt using a short-lived DB session."""
    event_db = SessionLocal()
    try:
        query = event_db.query(ChatMessage).filter(
            ChatMessage.id == message_id,
            ChatMessage.receiver_id == receiver_id,
            ChatMessage.is_deleted == 0,
        )
        if sender_id is not None:
            query = query.filter(ChatMessage.sender_id == sender_id)

        message = query.first()
        if message is None:
            return None

        if receipt_type == "delivered":
            if message.is_delivered:
                return None
            message.is_delivered = 1
        elif receipt_type == "read":
            if message.is_read:
                return None
            message.is_read = 1
        else:
            return None

        event = (message.sender_id, message.id)
        event_db.commit()
        return event
    except Exception:
        event_db.rollback()
        raise
    finally:
        event_db.close()
