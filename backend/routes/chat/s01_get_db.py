from __future__ import annotations
import logging
from datetime import datetime, timezone
from fastapi import (
    APIRouter,
    HTTPException,
    Request,
)
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session
from ...database.database import SessionLocal
from ...database.models import (
    ChatMessage,
    User,
    UserConnection,
    UserSession,
)
from ...services.redis import (
    session_service,
)
from ...services.supabase_storage import (
    chat_storage_path,
    get_chat_media_signed_url,
    presign_chat_media,
)


logger = logging.getLogger(__package__)


router = APIRouter(prefix="/api/chat", tags=["Chat"])


SESSION_COOKIE_NAME = "usanex_session"


# ========================================================
# FILE LIMITS
# ========================================================

MAX_SIZES = {
    "image": 25 * 1024 * 1024,
    "video": 50 * 1024 * 1024,
    "audio": 25 * 1024 * 1024,
    "document": 25 * 1024 * 1024,
}


ALLOWED_EXTENSIONS = {
    ".jpg": "image",
    ".jpeg": "image",
    ".png": "image",
    ".webp": "image",
    ".gif": "image",
    ".mp4": "video",
    ".mov": "video",
    ".webm": "video",
    ".mp3": "audio",
    ".wav": "audio",
    ".ogg": "audio",
    ".m4a": "audio",
    ".aac": "audio",
    ".opus": "audio",
    ".pdf": "document",
    ".txt": "document",
    ".csv": "document",
    ".docx": "document",
    ".xlsx": "document",
    ".pptx": "document",
}


MAX_TEXT_LENGTH = 10000


HEARTBEAT_INTERVAL_SECONDS = 30


# WS close codes used by the endpoints below.
WS_CLOSE_UNAUTHORIZED = 4401


WS_CLOSE_FORBIDDEN = 4403


WS_CLOSE_NOT_FOUND = 4404


# ========================================================
# DATABASE / TIME
# ========================================================


def get_db():
    """Local session factory — kept distinct from `database.get_db`."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def utc_now() -> datetime:
    """Naive UTC, matching how the models store datetimes."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ========================================================
# AUTHENTICATION
# ========================================================


async def get_current_user(request: Request, db: Session):
    """
    Resolve the caller from cookie or Bearer token.

    Redis-first, DB fallback. On the DB path we warm the Redis cache and
    bump `last_used_at`. Raises 401/403 on failure.
    """
    session_token = request.cookies.get(SESSION_COOKIE_NAME)

    if not session_token:
        authorization = request.headers.get("authorization", "")
        if authorization.lower().startswith("bearer "):
            session_token = authorization[7:].strip()

    if not session_token:
        raise HTTPException(status_code=401, detail="Not authenticated.")

    # ---------------------------------------------
    # Redis fast path
    # ---------------------------------------------
    cached = await session_service.get_session(session_token)

    if cached:
        user = db.query(User).filter(User.id == cached.get("user_id")).first()
        if user is None:
            await session_service.delete_session(session_token, cached.get("user_id"))
            raise HTTPException(status_code=401, detail="User account not found.")

        if not getattr(user, "is_active", True):
            raise HTTPException(status_code=403, detail="This account is inactive.")
        return user

    # ---------------------------------------------
    # DB fallback
    # ---------------------------------------------
    session = (
        db.query(UserSession).filter(UserSession.session_token == session_token).first()
    )

    if session is None or not session.is_active:
        raise HTTPException(status_code=401, detail="Invalid or inactive session.")

    if session.expires_at is None:
        session.is_active = False
        db.commit()
        raise HTTPException(status_code=401, detail="Invalid session expiry.")

    expires_at = session.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)

    if datetime.now(timezone.utc) >= expires_at:
        session.is_active = False
        db.commit()
        await session_service.delete_session(session_token, session.user_id)
        raise HTTPException(
            status_code=401, detail="Session expired. Please log in again."
        )

    user = db.query(User).filter(User.id == session.user_id).first()
    if user is None:
        session.is_active = False
        db.commit()
        raise HTTPException(status_code=401, detail="User account not found.")

    if not getattr(user, "is_active", True):
        raise HTTPException(status_code=403, detail="This account is inactive.")

    await session_service.cache_session(session_token, user.id, expires_at)
    session.last_used_at = utc_now()
    db.commit()

    return user


# ========================================================
# LOOKUP / CONNECTION HELPERS
# ========================================================


def find_user(db: Session, identifier: str):
    """
    Resolve a user by public `user_id` first, then by numeric `id`.
    Returns None for empty or unmatched identifiers.
    """
    identifier = (identifier or "").strip()
    if not identifier:
        return None

    user = db.query(User).filter(User.user_id == identifier).first()
    if user:
        return user

    if identifier.isdigit():
        return db.query(User).filter(User.id == int(identifier)).first()

    return None


def require_connected(db: Session, user_a_id: int, user_b_id: int):
    """
    Ensure both users have an accepted connection.

    Raises 400 for self-targeting and 403 when no connection exists.
    Returns the `UserConnection` row on success.
    """
    if user_a_id == user_b_id:
        raise HTTPException(status_code=400, detail="You cannot chat with yourself.")

    connection = (
        db.query(UserConnection)
        .filter(
            UserConnection.status.in_(("connected", "accepted")),
            or_(
                and_(
                    UserConnection.user_one_id == user_a_id,
                    UserConnection.user_two_id == user_b_id,
                ),
                and_(
                    UserConnection.user_one_id == user_b_id,
                    UserConnection.user_two_id == user_a_id,
                ),
            ),
        )
        .first()
    )

    if connection is None:
        raise HTTPException(
            status_code=403,
            detail=("You can only chat after your connection request is accepted."),
        )

    return connection


def serialize_user(user) -> dict:
    """Public-safe view of a User row for chat responses."""
    return {
        "id": user.id,
        "user_id": user.user_id,
        "username": user.username,
        "name": user.name,
        "profile_photo": user.profile_photo,
    }


# ========================================================
# MESSAGE SERIALIZATION
# ========================================================


def safe_chat_media_url(media_path, sender_id=None):
    """Return existing signed URLs or sign a stored Supabase path."""
    if not media_path:
        return None

    # Node chat history may already contain a signed Supabase URL.
    if isinstance(media_path, str) and media_path.startswith(("https://", "http://")):
        # Re-sign our own chat links, which expire one hour after upload.
        storage_path = chat_storage_path(media_path, sender_id)
        if not storage_path:
            return media_path
        media_path = storage_path

    try:
        return get_chat_media_signed_url(media_path)
    except Exception:
        logger.exception("Chat media URL unavailable: %s", media_path)
        return None


def presign_message_media(items) -> None:
    """Sign all media of a history page together; `items` = (media_url, sender_id)."""
    paths = []
    for media_url, sender_id in items:
        if not media_url:
            continue
        if media_url.startswith(("https://", "http://")):
            media_url = chat_storage_path(media_url, sender_id)
        if media_url:
            paths.append(media_url)
    presign_chat_media(paths)


def serialize_message(msg: ChatMessage) -> dict:
    """Flatten a ChatMessage row into the wire shape used by both clients."""
    return {
        "id": msg.id,
        "sender_id": msg.sender_id,
        "receiver_id": msg.receiver_id,
        # Both keys are returned — clients use one or the other.
        "content": msg.content,
        "message": msg.content,
        "media_url": safe_chat_media_url(msg.media_url, msg.sender_id),
        "media_type": msg.media_type,
        "reply_to_message_id": msg.reply_to_message_id,
        # Both read keys — same rationale as content/message.
        "is_read": bool(msg.is_read),
        "read": bool(msg.is_read),
        "is_delivered": bool(msg.is_delivered),
        "is_deleted": bool(msg.is_deleted),
        "is_edited": bool(msg.is_edited),
        "is_pinned": bool(getattr(msg, "is_pinned", False)),
        "created_at": (msg.created_at.isoformat() if msg.created_at else None),
        "updated_at": (msg.updated_at.isoformat() if msg.updated_at else None),
    }
