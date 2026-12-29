from __future__ import annotations
import logging
from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    UploadFile,
)
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session
from backend.database.couple_models import CoupleMessageReceipt
from backend.database.models import User
from backend.ml.mood_model import MoodClassifier
from backend.routes.auth import get_current_user_from_request
from backend.services.access_control import (
    CHAT_BLOCKED_MESSAGE,
    can_chat,
)
from backend.services.fcm_service import send_push_to_user
from backend.websocket.couple_manager import couple_manager as manager


logger = logging.getLogger(__package__)


router = APIRouter(prefix="/api/couple", tags=["Couple Chat"])


# Module-scoped classifier — training artifacts are cached in its loader.
mood_ai = MoodClassifier()


PUSH_BODY_MAX_CHARS = 150


PUSH_MEDIA_PHOTO_LABEL = "Sent you a photo"


PUSH_MEDIA_VIDEO_LABEL = "Sent you a video"


PUSH_DEFAULT_LABEL = "You have a new message"


# =========================================================
# VALIDATION
# =========================================================


def validate_current_user(current_user: User) -> User:
    """Guard: reject unauthenticated callers."""
    if current_user is None:
        raise HTTPException(
            status_code=401,
            detail="Authentication required",
        )
    return current_user


def validate_chat_access(
    db: Session,
    sender_id: int,
    receiver_id: int,
) -> User:
    """
    Ensure `sender_id` may message `receiver_id`.

    Checks: not self, receiver exists, and an accepted connection
    exists (`access_control.can_chat`). Returns the receiver row.
    """
    if sender_id == receiver_id:
        raise HTTPException(
            status_code=400,
            detail="You cannot chat with yourself.",
        )

    receiver = db.query(User).filter(User.id == receiver_id).first()
    if receiver is None:
        raise HTTPException(
            status_code=404,
            detail="Receiver not found",
        )

    if not can_chat(db, sender_id, receiver_id):
        raise HTTPException(
            status_code=403,
            detail=CHAT_BLOCKED_MESSAGE,
        )

    return receiver


# =========================================================
# FCM PUSH
# =========================================================


async def send_couple_message_notification(
    db: Session,
    sender: User,
    receiver_id: int,
    message,
    room_id: int,
) -> None:
    """
    Send a Firebase push for a newly saved message.

    Body is derived from content first, then media type, then a generic
    fallback. Never raises — a push failure must not affect the saved
    message.
    """
    try:
        sender_name = sender.name or sender.username or "Someone"

        content = getattr(message, "content", None)
        media_url = getattr(message, "media_url", None)
        media_type = getattr(message, "media_type", None)

        if content and content.strip():
            body = content.strip()[:PUSH_BODY_MAX_CHARS]
        elif media_url:
            body = (
                PUSH_MEDIA_VIDEO_LABEL
                if media_type and "video" in media_type.lower()
                else PUSH_MEDIA_PHOTO_LABEL
            )
        else:
            body = PUSH_DEFAULT_LABEL

        await send_push_to_user(
            db=db,
            user_id=receiver_id,
            title=sender_name,
            body=body,
            data={
                "type": "couple_message",
                "sender_id": str(sender.id),
                "sender_photo": sender.profile_photo or "",
                "receiver_id": str(receiver_id),
                "room_id": str(room_id),
                "message_id": str(message.id),
            },
        )

        logger.info(
            "Couple chat notification sent: sender=%s receiver=%s message=%s",
            sender.id,
            receiver_id,
            message.id,
        )

    except Exception:
        logger.exception(
            "Couple chat FCM notification failed: receiver=%s",
            receiver_id,
        )


# =========================================================
# WEBSOCKET BROADCAST
# =========================================================


async def broadcast_couple_message(
    sender_id: int,
    receiver_id: int,
    ws_payload: dict,
) -> None:
    """
    Deliver `ws_payload` to both participants.

    WebSocket failure never propagates — the message is already saved.
    """
    for user_id in {sender_id, receiver_id}:
        try:
            await manager.send_personal_message(user_id, ws_payload)
        except Exception:
            logger.exception("WebSocket delivery failed for user %s", user_id)


# =========================================================
# AI MOOD
# =========================================================


async def detect_and_broadcast_mood(
    content: str,
    sender_id: int,
    receiver_id: int,
) -> None:
    """
    Classify `content` and broadcast the detected mood to both users.

    Runs the classifier in a threadpool so the event loop stays free.
    Never raises.
    """
    if not content or not content.strip():
        return

    try:
        detected_mood = await run_in_threadpool(mood_ai.predict, content)
        if not detected_mood:
            return

        mood_payload = {"type": "mood", "mood": detected_mood}

        for user_id in {sender_id, receiver_id}:
            try:
                await manager.send_personal_message(user_id, mood_payload)
            except Exception:
                logger.exception("Mood WebSocket failed for user %s", user_id)

        logger.info("AI detected mood: %s", detected_mood)

    except Exception:
        logger.exception("Mood classifier failed")


# =========================================================
# RECEIPT
# =========================================================


def create_message_receipt(
    db: Session,
    message_id: int,
    receiver_id: int,
) -> CoupleMessageReceipt:
    """Create the delivery receipt row for `(message_id, receiver_id)`."""
    receipt = CoupleMessageReceipt(
        message_id=message_id,
        receiver_id=receiver_id,
    )
    db.add(receipt)
    db.commit()
    db.refresh(receipt)
    return receipt


# =========================================================
# PAYLOAD BUILDER
# =========================================================


def build_message_payload(
    message,
    room_id: int,
    sender_id: int,
    receiver_id: int,
    content: str | None = None,
) -> dict:
    """Shape a message ORM row for WebSocket delivery."""
    return {
        "type": "message",
        "id": message.id,
        "room_id": room_id,
        "sender_id": sender_id,
        "receiver_id": receiver_id,
        "content": getattr(message, "content", content),
        "media_url": getattr(message, "media_url", None),
        "media_type": getattr(message, "media_type", None),
        "message_type": message.message_type,
        "created_at": (message.created_at.isoformat() if message.created_at else None),
    }


# =========================================================
# ENDPOINT 1: UPLOAD COUPLE MEDIA
# =========================================================


@router.post("/upload-media")
async def upload_couple_media(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user_from_request),
):
    """
    Upload a couple-chat attachment.

    Delegates to `chat.save_chat_upload` so the same magic-byte
    validation, size limits, and storage bucket apply. Returns the
    storage path (the client signs it on read).
    """
    validate_current_user(current_user)

    try:
        # Local import — avoids a heavy module-level import cycle.
        from backend.routes.chat import save_chat_upload

        media_url, media_type = await save_chat_upload(file, current_user.id)

        return {
            "success": True,
            "media_url": media_url,
            "media_type": media_type,
        }

    except HTTPException:
        raise

    except Exception:
        logger.exception("Couple media upload failed")
        raise HTTPException(
            status_code=500,
            detail="Failed to upload media",
        )

    finally:
        await file.close()
