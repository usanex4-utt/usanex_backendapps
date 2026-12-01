
# =========================================================
# USANEX — COUPLE CHAT ROUTES
# WebSocket + Firebase FCM + AI Mood + Redis Idempotency
# =========================================================

import logging

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    UploadFile,
    File,
)

from fastapi.concurrency import run_in_threadpool

from sqlalchemy.orm import Session

# =========================================================
# DATABASE
# =========================================================

from backend.database.database import get_db

from backend.database.models import User

from backend.database.couple_models import (
    CoupleRoom,
    CoupleMessageReceipt,
)

# =========================================================
# AUTH
# =========================================================

from backend.routes.auth import (
    get_current_user_from_request,
)

# =========================================================
# ACCESS CONTROL
# =========================================================

from backend.services.access_control import (
    can_chat,
    CHAT_BLOCKED_MESSAGE,
)

# =========================================================
# REDIS IDEMPOTENCY
# =========================================================

from backend.services.redis import idempotency

# =========================================================
# COUPLE MESSAGE SERVICE
# =========================================================

from backend.services.couple_message_service import (
    get_or_create_couple_room,
    get_couple_messages,
    create_couple_message,
    serialize_message,
)

# =========================================================
# FIREBASE PUSH NOTIFICATION
# =========================================================

from backend.services.fcm_service import (
    send_push_to_user,
)

# =========================================================
# WEBSOCKET
# =========================================================

from backend.websocket.couple_manager import (
    couple_manager as manager,
)

# =========================================================
# AI MOOD DETECTION
# =========================================================

from backend.ml.mood_model import MoodClassifier

# =========================================================
# SCHEMAS
# =========================================================

from backend.schemas import (
    CoupleMessageCreate,
    CoupleMessageResponse,
)


# =========================================================
# ROUTER
# =========================================================

router = APIRouter(
    prefix="/api/couple",
    tags=["Couple Chat"],
)

logger = logging.getLogger(__name__)

mood_ai = MoodClassifier()


# =========================================================
# COMMON AUTH VALIDATION
# =========================================================

def validate_current_user(current_user: User):

    if current_user is None:

        raise HTTPException(
            status_code=401,
            detail="Authentication required",
        )

    return current_user


# =========================================================
# COMMON CHAT VALIDATION
# =========================================================

def validate_chat_access(
    db: Session,
    sender_id: int,
    receiver_id: int,
):

    if sender_id == receiver_id:

        raise HTTPException(
            status_code=400,
            detail="You cannot chat with yourself.",
        )

    receiver = (
        db.query(User)
        .filter(User.id == receiver_id)
        .first()
    )

    if receiver is None:

        raise HTTPException(
            status_code=404,
            detail="Receiver not found",
        )

    if not can_chat(
        db,
        sender_id,
        receiver_id,
    ):

        raise HTTPException(
            status_code=403,
            detail=CHAT_BLOCKED_MESSAGE,
        )

    return receiver


# =========================================================
# FIREBASE PUSH NOTIFICATION
# =========================================================

async def send_couple_message_notification(
    db: Session,
    sender: User,
    receiver_id: int,
    message,
    room_id: int,
):

    """
    Send Firebase push notification after message creation.

    Notification failure must not affect saved messages.
    """

    try:

        sender_name = (
            sender.name
            or sender.username
            or "Someone"
        )

        content = getattr(
            message,
            "content",
            None,
        )

        media_url = getattr(
            message,
            "media_url",
            None,
        )

        media_type = getattr(
            message,
            "media_type",
            None,
        )

        # ---------------------------------------------
        # NOTIFICATION BODY
        # ---------------------------------------------

        if content and content.strip():

            body = content.strip()[:150]

        elif media_url:

            body = "Sent you a photo"

            if (
                media_type
                and "video" in media_type.lower()
            ):

                body = "Sent you a video"

        else:

            body = "You have a new message"

        # ---------------------------------------------
        # SEND FCM
        # ---------------------------------------------

        await send_push_to_user(
            db=db,
            user_id=receiver_id,
            title=sender_name,
            body=body,
            data={
                "type": "couple_message",
                "sender_id": str(sender.id),
                "receiver_id": str(receiver_id),
                "room_id": str(room_id),
                "message_id": str(message.id),
            },
        )

        logger.info(
            "Couple chat notification sent: "
            "sender=%s receiver=%s message=%s",
            sender.id,
            receiver_id,
            message.id,
        )

    except Exception:

        logger.exception(
            "Couple chat FCM notification failed: "
            "receiver=%s",
            receiver_id,
        )


# =========================================================
# WEBSOCKET MESSAGE PUSH
# =========================================================

async def broadcast_couple_message(
    sender_id: int,
    receiver_id: int,
    ws_payload: dict,
):

    """
    Send message to both sender and receiver.

    WebSocket failure must not undo saved messages.
    """

    for user_id in {sender_id, receiver_id}:

        try:

            await manager.send_personal_message(
                user_id,
                ws_payload,
            )

        except Exception:

            logger.exception(
                "WebSocket delivery failed for user %s",
                user_id,
            )


# =========================================================
# AI MOOD DETECTION
# =========================================================

async def detect_and_broadcast_mood(
    content: str,
    sender_id: int,
    receiver_id: int,
):

    if not content or not content.strip():
        return

    try:

        detected_mood = await run_in_threadpool(
            mood_ai.predict,
            content,
        )

        if not detected_mood:
            return

        mood_payload = {
            "type": "mood",
            "mood": detected_mood,
        }

        for user_id in {sender_id, receiver_id}:

            try:

                await manager.send_personal_message(
                    user_id,
                    mood_payload,
                )

            except Exception:

                logger.exception(
                    "Mood WebSocket failed for user %s",
                    user_id,
                )

        logger.info(
            "AI detected mood: %s",
            detected_mood,
        )

    except Exception:

        logger.exception(
            "Mood classifier failed",
        )


# =========================================================
# CREATE MESSAGE RECEIPT
# =========================================================

def create_message_receipt(
    db: Session,
    message_id: int,
    receiver_id: int,
):

    receipt = CoupleMessageReceipt(
        message_id=message_id,
        receiver_id=receiver_id,
    )

    db.add(receipt)

    db.commit()

    db.refresh(receipt)

    return receipt


# =========================================================
# COMMON MESSAGE RESPONSE PAYLOAD
# =========================================================

def build_message_payload(
    message,
    room_id: int,
    sender_id: int,
    receiver_id: int,
    content: str = None,
):

    return {
        "type": "message",

        "id": message.id,

        "room_id": room_id,

        "sender_id": sender_id,

        "receiver_id": receiver_id,

        "content": getattr(
            message,
            "content",
            content,
        ),

        "media_url": getattr(
            message,
            "media_url",
            None,
        ),

        "media_type": getattr(
            message,
            "media_type",
            None,
        ),

        "message_type": message.message_type,

        "created_at": (
            message.created_at.isoformat()
            if message.created_at
            else None
        ),
    }


# =========================================================
# ENDPOINT 1: UPLOAD COUPLE MEDIA
#
# POST /api/couple/upload-media
#
# FIXED:
# save_chat_upload(file, current_user.id)
# =========================================================

@router.post("/upload-media")
async def upload_couple_media(
    file: UploadFile = File(...),

    current_user: User = Depends(
        get_current_user_from_request
    ),
):

    validate_current_user(current_user)

    try:

        # ---------------------------------------------
        # FIXED CHAT UPLOAD FUNCTION
        # ---------------------------------------------

        from backend.routes.chat import save_chat_upload

        media_url, media_type = await save_chat_upload(
            file,
            current_user.id,
        )

        return {
            "success": True,

            "media_url": media_url,

            "media_type": media_type,
        }

    except HTTPException:

        raise

    except Exception:

        logger.exception(
            "Couple media upload failed"
        )

        raise HTTPException(
            status_code=500,
            detail="Failed to upload media",
        )

    finally:

        await file.close()


# =========================================================
# ENDPOINT 2: GET COUPLE CHAT HISTORY
#
# GET /api/couple/messages/{partner_user_id}
#
# Returns latest 50 messages.
# =========================================================

@router.get(
    "/messages/{partner_user_id}",
    summary="Get couple chat history with partner",
)
async def get_couple_messages_with_partner(
    partner_user_id: str,

    db: Session = Depends(get_db),

    current_user: User = Depends(
        get_current_user_from_request
    ),
):

    validate_current_user(current_user)

    sender_id = current_user.id

    # ---------------------------------------------
    # 1. FIND PARTNER
    # ---------------------------------------------

    receiver = (
        db.query(User)
        .filter(
            User.user_id == partner_user_id
        )
        .first()
    )

    if receiver is None:

        raise HTTPException(
            status_code=404,
            detail="Partner not found",
        )

    receiver_id = receiver.id

    # ---------------------------------------------
    # 2. VALIDATE CHAT ACCESS
    # ---------------------------------------------

    validate_chat_access(
        db=db,
        sender_id=sender_id,
        receiver_id=receiver_id,
    )

    # ---------------------------------------------
    # 3. GET OR CREATE COUPLE ROOM
    # ---------------------------------------------

    room = await run_in_threadpool(
        get_or_create_couple_room,
        db,
        sender_id,
        receiver_id,
    )

    # ---------------------------------------------
    # 4. GET CHAT HISTORY
    # ---------------------------------------------

    rows = await get_couple_messages(
        db,
        room.id,
        limit=50,
    )

    # ---------------------------------------------
    # 5. SERIALIZE MESSAGES
    # ---------------------------------------------

    messages = [
        serialize_message(message)
        for message in rows
    ]

    # ---------------------------------------------
    # 6. RESPONSE
    # ---------------------------------------------

    return {
        "success": True,

        "room_id": room.id,

        "messages": messages,
    }


# =========================================================
# ENDPOINT 3: SEND MESSAGE BY ROOM ID
#
# POST /api/couple/rooms/{room_id}/messages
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

    current_user: User = Depends(
        get_current_user_from_request
    ),
):

    validate_current_user(current_user)

    sender_id = current_user.id

    receiver_id = payload.receiver_id

    # ---------------------------------------------
    # 1. VALIDATE RECEIVER AND CHAT ACCESS
    # ---------------------------------------------

    validate_chat_access(
        db=db,
        sender_id=sender_id,
        receiver_id=receiver_id,
    )

    # ---------------------------------------------
    # 2. GET ROOM
    # ---------------------------------------------

    room = (
        db.query(CoupleRoom)
        .filter(
            CoupleRoom.id == room_id
        )
        .first()
    )

    if room is None:

        raise HTTPException(
            status_code=404,
            detail="Room not found",
        )

    # ---------------------------------------------
    # 3. VALIDATE ROOM MEMBERSHIP
    # ---------------------------------------------

    room_members = {
        room.user_one_id,
        room.user_two_id,
    }

    if sender_id not in room_members:

        raise HTTPException(
            status_code=403,
            detail="Not authorized for this room",
        )

    if receiver_id not in room_members:

        raise HTTPException(
            status_code=403,
            detail="Receiver not in this room",
        )

    # ---------------------------------------------
    # 4. CREATE MESSAGE
    # ---------------------------------------------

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

        logger.exception(
            "Failed to create room message"
        )

        raise HTTPException(
            status_code=500,
            detail="Failed to send message",
        )

    # ---------------------------------------------
    # 5. WEBSOCKET PUSH
    # ---------------------------------------------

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

    # ---------------------------------------------
    # 6. FIREBASE PUSH NOTIFICATION
    # ---------------------------------------------

    await send_couple_message_notification(
        db=db,

        sender=current_user,

        receiver_id=receiver_id,

        message=msg,

        room_id=room_id,
    )

    # ---------------------------------------------
    # 7. AI MOOD DETECTION
    # ---------------------------------------------

    await detect_and_broadcast_mood(
        content=payload.content,

        sender_id=sender_id,

        receiver_id=receiver_id,
    )

    # ---------------------------------------------
    # 8. RESPONSE
    # ---------------------------------------------

    return serialize_message(msg)


# =========================================================
# ENDPOINT 4: SEND COUPLE MESSAGE
#
# POST /api/couple/messages
#
# Redis Idempotency + Auto Room + Receipt
# + WebSocket + FCM + AI Mood
#
# FIXED RESPONSE:
# reply = serialize_message(new_msg)
# =========================================================

@router.post(
    "/messages",
    response_model=dict,
    summary="Send couple message with connection validation",
)
async def send_message(
    payload: CoupleMessageCreate,

    idem_key: str = Header(
        ...,
        alias="Idempotency-Key",
    ),

    db: Session = Depends(get_db),

    current_user: User = Depends(
        get_current_user_from_request
    ),
):

    validate_current_user(current_user)

    sender_id = current_user.id

    receiver_id = payload.receiver_id

    # ---------------------------------------------
    # 1. VALIDATE RECEIVER AND CHAT ACCESS
    # ---------------------------------------------

    validate_chat_access(
        db=db,
        sender_id=sender_id,
        receiver_id=receiver_id,
    )

    # ---------------------------------------------
    # 2. REDIS IDEMPOTENCY
    # ---------------------------------------------

    if not await idempotency.check_and_lock(idem_key):

        return {
            "status": "duplicate",
        }

    try:

        # -----------------------------------------
        # 3. GET OR CREATE COUPLE ROOM
        # -----------------------------------------

        room = await run_in_threadpool(
            get_or_create_couple_room,
            db,
            sender_id,
            receiver_id,
        )

        # -----------------------------------------
        # 4. CREATE MESSAGE
        # -----------------------------------------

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

        # -----------------------------------------
        # 5. CREATE DELIVERY RECEIPT
        # -----------------------------------------

        try:

            await run_in_threadpool(
                create_message_receipt,
                db,
                new_msg.id,
                receiver_id,
            )

        except Exception:

            db.rollback()

            logger.exception(
                "Receipt creation failed for message %s",
                new_msg.id,
            )

        # -----------------------------------------
        # 6. WEBSOCKET MESSAGE PUSH
        # -----------------------------------------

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

        # -----------------------------------------
        # 7. FIREBASE PUSH NOTIFICATION
        # -----------------------------------------

        await send_couple_message_notification(
            db=db,

            sender=current_user,

            receiver_id=receiver_id,

            message=new_msg,

            room_id=room.id,
        )

        # -----------------------------------------
        # 8. AI MOOD DETECTION
        # -----------------------------------------

        await detect_and_broadcast_mood(
            content=payload.content,

            sender_id=sender_id,

            receiver_id=receiver_id,
        )

        # -----------------------------------------
        # 9. RESPONSE WITH FULL MESSAGE
        # -----------------------------------------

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

        logger.exception(
            "Couple message error"
        )

        raise HTTPException(
            status_code=500,
            detail="Failed to send couple message.",
        )
