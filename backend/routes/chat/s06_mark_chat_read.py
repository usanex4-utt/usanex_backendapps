from __future__ import annotations
from fastapi import (
    Body,
    Depends,
    HTTPException,
    Request,
)
from sqlalchemy.orm import Session
from ...database.models import (
    ChatMessage,
    ChatPinnedMessage,
)
from ...services.redis import (
    message_cache,
)
from ...websocket.chat_manager import chat_manager
from .s01_get_db import (
    find_user,
    get_current_user,
    get_db,
    logger,
    require_connected,
    router,
    serialize_message,
)


# ========================================================
# MARK CHAT READ
# ========================================================


@router.post("/{user_id}/read")
async def mark_chat_read(
    user_id: str,
    request: Request,
    db: Session = Depends(get_db),
):
    current_user = await get_current_user(request, db)

    chat_user = find_user(db, user_id)
    if chat_user is None or not chat_user.is_active:
        raise HTTPException(status_code=404, detail="Chat user not found.")

    require_connected(db, current_user.id, chat_user.id)

    messages = (
        db.query(ChatMessage)
        .filter(
            ChatMessage.sender_id == chat_user.id,
            ChatMessage.receiver_id == current_user.id,
            ChatMessage.is_read == 0,
            ChatMessage.is_deleted == 0,
        )
        .all()
    )
    for message in messages:
        message.is_read = 1
    db.commit()

    await message_cache.invalidate_chat(current_user.id, chat_user.id)
    await message_cache.clear_unread(current_user.id, chat_user.id)

    for message in messages:
        try:
            await chat_manager.send_to_user(
                chat_user.id,
                {"type": "read", "message_id": message.id},
            )
        except Exception:
            logger.exception("Could not send read receipt")

    return {"success": True, "marked_read": len(messages)}


# ========================================================
# ACK MESSAGE DELIVERY
# ========================================================


@router.post("/message/{message_id}/delivered")
async def acknowledge_message_delivery(
    message_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    current_user = await get_current_user(request, db)

    message = (
        db.query(ChatMessage)
        .filter(
            ChatMessage.id == message_id,
            ChatMessage.receiver_id == current_user.id,
            ChatMessage.is_deleted == 0,
        )
        .first()
    )
    if message is None:
        raise HTTPException(status_code=404, detail="Message not found.")

    if not message.is_delivered:
        message.is_delivered = 1
        db.commit()
        await chat_manager.send_to_user(
            message.sender_id,
            {"type": "delivered", "message_id": message.id},
        )

    return {
        "success": True,
        "message_id": message.id,
        "is_delivered": True,
    }


# ========================================================
# DELETE OWN MESSAGE
# ========================================================


@router.post("/message/{message_id}/delete")
async def delete_message(
    message_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    current_user = await get_current_user(request, db)

    message = db.query(ChatMessage).filter(ChatMessage.id == message_id).first()
    if message is None:
        raise HTTPException(status_code=404, detail="Message not found.")

    if message.sender_id != current_user.id:
        raise HTTPException(
            status_code=403,
            detail="You can delete only your own message.",
        )

    sender_id = message.sender_id
    receiver_id = message.receiver_id

    message.is_deleted = 1
    pinned = (
        db.query(ChatPinnedMessage)
        .filter(ChatPinnedMessage.message_id == message_id)
        .first()
    )
    if pinned:
        db.delete(pinned)
    db.commit()

    await message_cache.invalidate_chat(sender_id, receiver_id)

    try:
        await chat_manager.send_to_user(
            receiver_id,
            {"type": "message_deleted", "message_id": message_id},
        )
    except Exception:
        logger.exception("Could not send message deletion event")

    return {"success": True, "message": "Message deleted."}


# ========================================================
# PIN / UNPIN CHAT MESSAGE (SHARED WITH BOTH PARTICIPANTS)
# ========================================================


@router.post("/message/{message_id}/pin")
async def pin_message(
    message_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    current_user = await get_current_user(request, db)
    message = db.query(ChatMessage).filter(ChatMessage.id == message_id).first()
    if message is None or message.is_deleted:
        raise HTTPException(status_code=404, detail="Message not found.")
    partner_id = (
        message.receiver_id
        if message.sender_id == current_user.id
        else message.sender_id
    )
    if current_user.id not in (message.sender_id, message.receiver_id):
        raise HTTPException(
            status_code=403, detail="You are not part of this conversation."
        )
    require_connected(db, current_user.id, partner_id)

    pinned = (
        db.query(ChatPinnedMessage)
        .filter(ChatPinnedMessage.message_id == message_id)
        .first()
    )
    if pinned is None:
        pinned = ChatPinnedMessage(message_id=message_id, pinned_by=current_user.id)
        db.add(pinned)
        try:
            db.commit()
            db.refresh(pinned)
        except Exception:
            db.rollback()
            raise

    await message_cache.invalidate_chat(message.sender_id, message.receiver_id)
    event = {
        "type": "message_pinned",
        "message_id": message_id,
        "pinned_by": pinned.pinned_by,
        "pinned_at": pinned.pinned_at.isoformat() if pinned.pinned_at else None,
    }
    for participant_id in (message.sender_id, message.receiver_id):
        try:
            await chat_manager.send_to_user(participant_id, event)
        except Exception:
            logger.exception("Could not broadcast pinned message")
    return {"success": True, "is_pinned": True, **event}


@router.delete("/message/{message_id}/pin")
async def unpin_message(
    message_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    current_user = await get_current_user(request, db)
    message = db.query(ChatMessage).filter(ChatMessage.id == message_id).first()
    if message is None:
        raise HTTPException(status_code=404, detail="Message not found.")
    partner_id = (
        message.receiver_id
        if message.sender_id == current_user.id
        else message.sender_id
    )
    if current_user.id not in (message.sender_id, message.receiver_id):
        raise HTTPException(
            status_code=403, detail="You are not part of this conversation."
        )
    require_connected(db, current_user.id, partner_id)

    pinned = (
        db.query(ChatPinnedMessage)
        .filter(ChatPinnedMessage.message_id == message_id)
        .first()
    )
    if pinned:
        db.delete(pinned)
        db.commit()
    await message_cache.invalidate_chat(message.sender_id, message.receiver_id)
    event = {"type": "message_unpinned", "message_id": message_id}
    for participant_id in (message.sender_id, message.receiver_id):
        try:
            await chat_manager.send_to_user(participant_id, event)
        except Exception:
            logger.exception("Could not broadcast unpinned message")
    return {"success": True, "is_pinned": False, **event}


# ========================================================
# EDIT OWN TEXT MESSAGE
# ========================================================


@router.patch("/message/{message_id}/edit")
async def edit_message(
    message_id: int,
    request: Request,
    content: str = Body(..., embed=True),
    db: Session = Depends(get_db),
):
    current_user = await get_current_user(request, db)

    message = db.query(ChatMessage).filter(ChatMessage.id == message_id).first()
    if message is None:
        raise HTTPException(status_code=404, detail="Message not found.")

    if message.sender_id != current_user.id:
        raise HTTPException(
            status_code=403,
            detail="You can edit only your own message.",
        )

    if message.is_deleted:
        raise HTTPException(
            status_code=400,
            detail="Deleted messages cannot be edited.",
        )

    if message.media_url or message.media_type not in (None, "", "text"):
        raise HTTPException(
            status_code=400,
            detail="Only text messages can be edited.",
        )

    clean_content = content.strip()
    if not clean_content:
        raise HTTPException(status_code=400, detail="Message cannot be empty.")

    message.content = clean_content
    message.is_edited = 1

    try:
        db.commit()
        db.refresh(message)
    except Exception:
        db.rollback()
        raise

    sender_id = message.sender_id
    receiver_id = message.receiver_id

    await message_cache.invalidate_chat(sender_id, receiver_id)

    serialized = serialize_message(message)
    event = {"type": "message_updated", "message": serialized}

    for participant_id in (sender_id, receiver_id):
        try:
            await chat_manager.send_to_user(participant_id, event)
        except Exception:
            logger.exception(
                "Could not send edited message event to user %s",
                participant_id,
            )

    return {"success": True, "message": serialized}
