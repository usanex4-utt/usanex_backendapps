from __future__ import annotations
from fastapi import (
    Depends,
    HTTPException,
    Query,
    Request,
)
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session
from ...database.models import (
    ChatMessage,
    ChatPinnedMessage,
)
from ...services.redis import (
    message_cache,
)
from .s01_get_db import (
    find_user,
    get_current_user,
    get_db,
    presign_message_media,
    require_connected,
    router,
    safe_chat_media_url,
    serialize_message,
    serialize_user,
)


# ========================================================
# GET CHAT HISTORY
# ========================================================


@router.get("/{user_id}")
async def get_chat(
    user_id: str,
    request: Request,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    current_user = await get_current_user(request, db)

    chat_user = find_user(db, user_id)
    if chat_user is None or not chat_user.is_active:
        raise HTTPException(status_code=404, detail="Chat user not found.")

    require_connected(db, current_user.id, chat_user.id)

    pinned_ids = {
        row.message_id
        for row in (
            db.query(ChatPinnedMessage.message_id)
            .join(ChatMessage, ChatMessage.id == ChatPinnedMessage.message_id)
            .filter(
                ChatMessage.is_deleted == 0,
                or_(
                    and_(
                        ChatMessage.sender_id == current_user.id,
                        ChatMessage.receiver_id == chat_user.id,
                    ),
                    and_(
                        ChatMessage.sender_id == chat_user.id,
                        ChatMessage.receiver_id == current_user.id,
                    ),
                ),
            )
            .all()
        )
    }

    # ---------------------------------------------
    # Cache fast path (only for the most-recent page)
    # ---------------------------------------------
    if offset == 0 and limit <= 50:
        cached = await message_cache.get_recent_chat(
            current_user.id, chat_user.id, limit
        )
        if cached is not None:
            unread = (
                db.query(ChatMessage)
                .filter(
                    ChatMessage.sender_id == chat_user.id,
                    ChatMessage.receiver_id == current_user.id,
                    ChatMessage.is_read == 0,
                    ChatMessage.is_deleted == 0,
                )
                .all()
            )

            if unread:
                for message in unread:
                    message.is_read = 1
                db.commit()
                await message_cache.invalidate_chat(current_user.id, chat_user.id)

            await message_cache.clear_unread(current_user.id, chat_user.id)

            # LPUSH puts newest first; flip to chronological.
            cached_messages = list(reversed(cached[:limit]))

            for message in cached_messages:
                message["is_pinned"] = int(
                    str(message.get("id")) in {str(value) for value in pinned_ids}
                )

            # Raw storage paths -> signed URLs.
            presign_message_media(
                (message.get("media_url"), message.get("sender_id"))
                for message in cached_messages
            )
            for message in cached_messages:
                media_path = message.get("media_url")
                if media_path:
                    message["media_url"] = safe_chat_media_url(
                        media_path, message.get("sender_id")
                    )

            # Reflect the just-marked read state on incoming messages.
            for message in cached_messages:
                if (
                    message.get("sender_id") == chat_user.id
                    and message.get("receiver_id") == current_user.id
                ):
                    message["is_read"] = True
                    message["read"] = True

            return {
                "success": True,
                "current_user": serialize_user(current_user),
                "user": serialize_user(chat_user),
                "messages": cached_messages,
                "cached": True,
            }

    # ---------------------------------------------
    # DB history
    # ---------------------------------------------
    messages = (
        db.query(ChatMessage)
        .filter(
            ChatMessage.is_deleted == 0,
            or_(
                and_(
                    ChatMessage.sender_id == current_user.id,
                    ChatMessage.receiver_id == chat_user.id,
                ),
                and_(
                    ChatMessage.sender_id == chat_user.id,
                    ChatMessage.receiver_id == current_user.id,
                ),
            ),
        )
        .order_by(
            ChatMessage.created_at.asc(),
            ChatMessage.id.asc(),
        )
        .offset(offset)
        .limit(limit)
        .all()
    )

    unread = (
        db.query(ChatMessage)
        .filter(
            ChatMessage.sender_id == chat_user.id,
            ChatMessage.receiver_id == current_user.id,
            ChatMessage.is_read == 0,
            ChatMessage.is_deleted == 0,
        )
        .all()
    )
    for message in unread:
        message.is_read = 1

    if unread:
        db.commit()
        await message_cache.invalidate_chat(current_user.id, chat_user.id)

    await message_cache.clear_unread(current_user.id, chat_user.id)

    presign_message_media(
        (message.media_url, message.sender_id) for message in messages
    )

    serialized_messages = []
    for message in messages:
        message.is_pinned = message.id in pinned_ids
        serialized_messages.append(serialize_message(message))

    return {
        "success": True,
        "current_user": serialize_user(current_user),
        "user": serialize_user(chat_user),
        "messages": serialized_messages,
        "cached": False,
    }
