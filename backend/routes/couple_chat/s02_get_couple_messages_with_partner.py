from __future__ import annotations
from fastapi import (
    Depends,
    Header,
    HTTPException,
)
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session
from backend.database.couple_models import CoupleRoom
from backend.database.database import get_db
from backend.database.models import User
from backend.routes.auth import get_current_user_from_request
from backend.schemas import CoupleMessageCreate, CoupleMessageResponse
from backend.services.couple_message_service import (
    create_couple_message,
    get_couple_messages,
    get_or_create_couple_room,
    serialize_message,
)
from backend.services.redis import idempotency
from .s01_validate_current_user import (
    broadcast_couple_message,
    build_message_payload,
    create_message_receipt,
    detect_and_broadcast_mood,
    logger,
    router,
    send_couple_message_notification,
    validate_chat_access,
    validate_current_user,
)


# =========================================================
# ENDPOINT 2: GET CHAT HISTORY
# =========================================================


@router.get(
    "/messages/{partner_user_id}",
    summary="Get couple chat history with partner",
)
async def get_couple_messages_with_partner(
    partner_user_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user_from_request),
):
    """
    Return up to the latest 50 messages between the caller and `partner`.

    Returns `room_id` alongside the messages so the caller can target
    `POST /rooms/{room_id}/messages` next.
    """
    validate_current_user(current_user)
    sender_id = current_user.id

    receiver = db.query(User).filter(User.user_id == partner_user_id).first()
    if receiver is None:
        raise HTTPException(status_code=404, detail="Partner not found")

    receiver_id = receiver.id

    validate_chat_access(db, sender_id, receiver_id)

    room = await run_in_threadpool(
        get_or_create_couple_room, db, sender_id, receiver_id
    )

    rows = await get_couple_messages(db, room.id, limit=50)
    messages = [serialize_message(message) for message in rows]

    return {
        "success": True,
        "room_id": room.id,
        "messages": messages,
    }


# =========================================================
# ENDPOINT 3: SEND BY ROOM ID
# =========================================================


@router.post(
    "/rooms/{room_id}/messages",
    response_model=CoupleMessageResponse,
    summary="Send message to a specific couple room",
)
async def send_message_by_room(
    room_id: int,
    payload: CoupleMessageCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user_from_request),
):
    """
    Send a message into an existing room.

    Validates receiver, chat access, and room membership before
    persisting. No idempotency — the caller is expected to have a room
    id and to accept duplicates if the request is retried.
    """
    validate_current_user(current_user)

    sender_id = current_user.id
    receiver_id = payload.receiver_id

    validate_chat_access(db, sender_id, receiver_id)

    room = db.query(CoupleRoom).filter(CoupleRoom.id == room_id).first()
    if room is None:
        raise HTTPException(status_code=404, detail="Room not found")

    room_members = {room.user_one_id, room.user_two_id}
    if sender_id not in room_members:
        raise HTTPException(status_code=403, detail="Not authorized for this room")
    if receiver_id not in room_members:
        raise HTTPException(status_code=403, detail="Receiver not in this room")

    try:
        msg = await create_couple_message(
            db=db,
            room_id=room_id,
            sender_id=sender_id,
            receiver_id=receiver_id,
            content=payload.content,
            media_url=payload.media_url,
            media_type=payload.media_type,
            message_type=payload.message_type,
            reply_to_message_id=payload.reply_to_message_id,
        )
    except Exception:
        db.rollback()
        logger.exception("Failed to create room message")
        raise HTTPException(status_code=500, detail="Failed to send message")

    ws_payload = build_message_payload(
        message=msg,
        room_id=room_id,
        sender_id=sender_id,
        receiver_id=receiver_id,
        content=payload.content,
    )
    await broadcast_couple_message(
        sender_id=sender_id,
        receiver_id=receiver_id,
        ws_payload=ws_payload,
    )

    await send_couple_message_notification(
        db=db,
        sender=current_user,
        receiver_id=receiver_id,
        message=msg,
        room_id=room_id,
    )

    await detect_and_broadcast_mood(
        content=payload.content,
        sender_id=sender_id,
        receiver_id=receiver_id,
    )

    return serialize_message(msg)


# =========================================================
# ENDPOINT 4: SEND (IDEMPOTENT)
# =========================================================


@router.post(
    "/messages",
    response_model=dict,
    summary="Send couple message with connection validation",
)
async def send_message(
    payload: CoupleMessageCreate,
    idem_key: str = Header(..., alias="Idempotency-Key"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user_from_request),
):
    """
    Send a couple message with Redis idempotency.

    Flow:
        1. validate access
        2. `idempotency.check_and_lock(idem_key)` — return
           `{"status": "duplicate"}` immediately if the lock is already
           held (or the key was recently used and its result stored)
        3. resolve / create the room
        4. persist the message
        5. create the delivery receipt (best-effort)
        6. WebSocket broadcast
        7. FCM push
        8. AI mood detection
        9. return `{"status": "success", "msg_id", "room_id", "reply"}`

    If any step *after* step 4 fails, the message remains saved; the
    caller may not receive a success response but a retry with the same
    `Idempotency-Key` will find the stored duplicate.
    """
    validate_current_user(current_user)

    sender_id = current_user.id
    receiver_id = payload.receiver_id

    validate_chat_access(db, sender_id, receiver_id)

    if not await idempotency.check_and_lock(idem_key):
        return {"status": "duplicate"}

    try:
        room = await run_in_threadpool(
            get_or_create_couple_room, db, sender_id, receiver_id
        )

        new_msg = await create_couple_message(
            db=db,
            room_id=room.id,
            sender_id=sender_id,
            receiver_id=receiver_id,
            content=payload.content,
            media_url=payload.media_url,
            media_type=payload.media_type,
            message_type=payload.message_type,
            reply_to_message_id=payload.reply_to_message_id,
        )

        # Receipt creation is best-effort; a failure here does not undo
        # the saved message.
        try:
            await run_in_threadpool(create_message_receipt, db, new_msg.id, receiver_id)
        except Exception:
            db.rollback()
            logger.exception("Receipt creation failed for message %s", new_msg.id)

        ws_payload = build_message_payload(
            message=new_msg,
            room_id=room.id,
            sender_id=sender_id,
            receiver_id=receiver_id,
            content=payload.content,
        )
        await broadcast_couple_message(
            sender_id=sender_id,
            receiver_id=receiver_id,
            ws_payload=ws_payload,
        )

        await send_couple_message_notification(
            db=db,
            sender=current_user,
            receiver_id=receiver_id,
            message=new_msg,
            room_id=room.id,
        )

        await detect_and_broadcast_mood(
            content=payload.content,
            sender_id=sender_id,
            receiver_id=receiver_id,
        )

        return {
            "status": "success",
            "msg_id": new_msg.id,
            "room_id": room.id,
            "reply": serialize_message(new_msg),
        }

    except HTTPException:
        raise

    except Exception:
        db.rollback()
        logger.exception("Couple message error")
        raise HTTPException(
            status_code=500,
            detail="Failed to send couple message.",
        )
