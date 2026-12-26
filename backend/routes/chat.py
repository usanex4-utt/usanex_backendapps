# ========================================================
# USANEX — CHAT ROUTES
# File: backend/routes/chat.py
# ========================================================
"""
Private 1:1 chat surface (HTTP + WebSocket).

Design notes:
    - Auth accepts the session cookie OR a Bearer token so mobile
      clients work without cookies.
    - Redis is the cache layer for recent messages and unread counts;
      PostgreSQL is always authoritative on cache miss.
    - `send_message` is idempotent via a Redis lock + stored result.
      Media is cleaned up if the DB write fails, so no orphan objects
      remain in Supabase.
    - WS routes accept the token via cookie OR `?token=` so browsers
      that block cookie sending on WS upgrades still work.
"""

from __future__ import annotations

import asyncio
import logging
import mimetypes
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import (
    APIRouter,
    Body,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from sqlalchemy import and_, or_, text
from sqlalchemy.orm import Session

from ..database.database import SessionLocal
from ..database.models import (
    ChatMessage,
    ChatPinnedMessage,
    User,
    UserConnection,
    UserSession,
)
from ..services.redis import (
    idempotency,
    message_cache,
    presence_service,
    session_service,
)
from ..services.supabase_storage import (
    delete_chat_media,
    chat_storage_path,
    get_chat_media_signed_url,
    presign_chat_media,
    upload_chat_media,
)
from ..websocket.chat_manager import chat_manager

logger = logging.getLogger(__name__)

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
        user = (
            db.query(User)
            .filter(User.id == cached.get("user_id"))
            .first()
        )
        if user is None:
            await session_service.delete_session(
                session_token, cached.get("user_id")
            )
            raise HTTPException(
                status_code=401, detail="User account not found."
            )

        if not getattr(user, "is_active", True):
            raise HTTPException(
                status_code=403, detail="This account is inactive."
            )
        return user

    # ---------------------------------------------
    # DB fallback
    # ---------------------------------------------
    session = (
        db.query(UserSession)
        .filter(UserSession.session_token == session_token)
        .first()
    )

    if session is None or not session.is_active:
        raise HTTPException(
            status_code=401, detail="Invalid or inactive session."
        )

    if session.expires_at is None:
        session.is_active = False
        db.commit()
        raise HTTPException(
            status_code=401, detail="Invalid session expiry."
        )

    expires_at = session.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)

    if datetime.now(timezone.utc) >= expires_at:
        session.is_active = False
        db.commit()
        await session_service.delete_session(
            session_token, session.user_id
        )
        raise HTTPException(
            status_code=401, detail="Session expired. Please log in again."
        )

    user = db.query(User).filter(User.id == session.user_id).first()
    if user is None:
        session.is_active = False
        db.commit()
        raise HTTPException(
            status_code=401, detail="User account not found."
        )

    if not getattr(user, "is_active", True):
        raise HTTPException(
            status_code=403, detail="This account is inactive."
        )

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
        raise HTTPException(
            status_code=400, detail="You cannot chat with yourself."
        )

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
            detail=(
                "You can only chat after your connection "
                "request is accepted."
            ),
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
        "created_at": (
            msg.created_at.isoformat() if msg.created_at else None
        ),
        "updated_at": (
            msg.updated_at.isoformat() if msg.updated_at else None
        ),
    }


# ========================================================
# MEDIA VALIDATION
# ========================================================

def detect_media_type(extension: str, data: bytes):
    """
    Verify the file's magic bytes match its extension.

    Returns "image" / "video" / "audio" / "document", or None when the
    bytes don't match. Used as a hard gate before upload.
    """
    if not data:
        return None

    # -------- Images
    if extension in {".jpg", ".jpeg"}:
        if data.startswith(b"\xff\xd8\xff"):
            return "image"

    if extension == ".png":
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            return "image"

    if extension == ".gif":
        if data.startswith((b"GIF87a", b"GIF89a")):
            return "image"

    if extension == ".webp":
        if (
            len(data) >= 12
            and data[:4] == b"RIFF"
            and data[8:12] == b"WEBP"
        ):
            return "image"

    # -------- Videos
    if extension in {".mp4", ".mov"}:
        if len(data) >= 12 and data[4:8] == b"ftyp":
            return "video"

    if extension == ".webm":
        if data.startswith(b"\x1a\x45\xdf\xa3"):
            return "video"

    # -------- Audio
    if extension == ".wav":
        if (
            len(data) >= 12
            and data[:4] == b"RIFF"
            and data[8:12] == b"WAVE"
        ):
            return "audio"

    if extension in {".ogg", ".opus"}:
        if data.startswith(b"OggS"):
            return "audio"

    if extension == ".mp3":
        if (
            data.startswith(b"ID3")
            or (
                len(data) > 1
                and data[0] == 0xFF
                and (data[1] & 0xE0) == 0xE0
            )
        ):
            return "audio"

    if extension == ".m4a":
        if len(data) >= 8 and data[4:8] == b"ftyp":
            return "audio"

    if extension == ".aac":
        if (
            len(data) > 1
            and data[0] == 0xFF
            and (data[1] & 0xF6) == 0xF0
        ):
            return "audio"

    # -------- Documents
    if extension == ".pdf":
        if data.startswith(b"%PDF-"):
            return "document"

    if extension in {".txt", ".csv"}:
        if b"\x00" not in data[:4096]:
            return "document"

    if extension in {".docx", ".xlsx", ".pptx"}:
        if data.startswith(b"PK\x03\x04"):
            return "document"

    return None


# ========================================================
# SUPABASE UPLOAD
# ========================================================

async def save_chat_upload(file: UploadFile, sender_id: int):
    """
    Validate and upload a chat attachment.

    Returns `(storage_path, media_type)` — the path, not a signed URL.
    Signed URLs are minted at read time so they can expire without
    touching the DB.
    """
    original_name = (
        (file.filename or "").replace("\\", "/").split("/")[-1]
    )
    extension = Path(original_name).suffix.lower()

    expected_type = ALLOWED_EXTENSIONS.get(extension)
    if expected_type is None:
        raise HTTPException(
            status_code=400, detail="Unsupported file type."
        )

    max_size = MAX_SIZES[expected_type]
    file_bytes = await file.read(max_size + 1)

    if not file_bytes:
        raise HTTPException(status_code=400, detail="File is empty.")

    if len(file_bytes) > max_size:
        raise HTTPException(
            status_code=413,
            detail=(
                f"File size limit exceeded. "
                f"Maximum {max_size // (1024 * 1024)} MB."
            ),
        )

    detected_type = detect_media_type(extension, file_bytes)
    if detected_type != expected_type:
        raise HTTPException(
            status_code=400, detail="Invalid file content."
        )

    filename = f"{uuid.uuid4().hex}{extension}"
    storage_path = f"chats/{sender_id}/{filename}"
    content_type = (
        mimetypes.guess_type(original_name)[0]
        or "application/octet-stream"
    )

    try:
        upload_chat_media(file_bytes, storage_path, content_type)
    except Exception:
        logger.exception("Normal Chat media upload failed")
        raise HTTPException(
            status_code=500, detail="Could not upload chat media."
        )

    return storage_path, expected_type


# ========================================================
# FCM PUSH
# ========================================================

async def _push_if_offline(
    db,
    receiver,
    sender,
    content,
    media_type,
    message_id,
):
    """
    Send a push notification only when the receiver is offline.

    Failures are swallowed — chat delivery is not gated on FCM.
    """
    try:
        if await presence_service.is_online(receiver.id):
            return

        from ..services.fcm_service import send_push_to_user

        if content:
            body = content[:100]
        elif media_type:
            body = f"Sent a {media_type}"
        else:
            body = "New message"

        await send_push_to_user(
            db=db,
            user_id=receiver.id,
            title=f"New message from {sender.name}",
            body=body,
            data={
                "type": "chat_message",
                "message_id": str(message_id),
                "sender_id": str(sender.id),
                "sender_user_id": str(sender.user_id),
                "url": (
                    f"https://uxanexapps.vercel.app/chat/"
                    f"{sender.user_id or sender.id}"
                ),
            },
        )

    except ImportError:
        pass
    except Exception:
        logger.exception("FCM push failed (chat)")


# ========================================================
# HEALTH
# ========================================================

@router.get("/health/status")
def chat_health():
    return {
        "success": True,
        "app": "UtaNexa",
        "service": "chat",
        "status": "online",
    }


# ========================================================
# UPLOAD CHAT MEDIA (used by Node Socket.IO chat)
# ========================================================

@router.post("/upload")
async def upload_chat_attachment(
    request: Request,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    current_user = await get_current_user(request, db)
    storage_path, media_type = await save_chat_upload(file, current_user.id)
    signed_url = safe_chat_media_url(storage_path)

    if not signed_url:
        try:
            delete_chat_media(storage_path)
        except Exception:
            logger.exception("Could not clean up chat media after signing failure")
        raise HTTPException(
            status_code=500,
            detail="Could not prepare uploaded chat media.",
        )

    return {
        "success": True,
        "media_url": signed_url,
        "media_path": storage_path,
        "media_type": media_type,
    }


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
        raise HTTPException(
            status_code=404, detail="Chat user not found."
        )

    require_connected(db, current_user.id, chat_user.id)

    pinned_ids = {
        row.message_id
        for row in (
            db.query(ChatPinnedMessage.message_id)
            .join(ChatMessage, ChatMessage.id == ChatPinnedMessage.message_id)
            .filter(
                ChatMessage.is_deleted == 0,
                or_(
                    and_(ChatMessage.sender_id == current_user.id, ChatMessage.receiver_id == chat_user.id),
                    and_(ChatMessage.sender_id == chat_user.id, ChatMessage.receiver_id == current_user.id),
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
                await message_cache.invalidate_chat(
                    current_user.id, chat_user.id
                )

            await message_cache.clear_unread(
                current_user.id, chat_user.id
            )

            # LPUSH puts newest first; flip to chronological.
            cached_messages = list(reversed(cached[:limit]))

            for message in cached_messages:
                message["is_pinned"] = int(str(message.get("id")) in {str(value) for value in pinned_ids})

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
        await message_cache.invalidate_chat(
            current_user.id, chat_user.id
        )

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
        raise HTTPException(
            status_code=404, detail="Receiver not found."
        )

    require_connected(db, current_user.id, receiver.id)

    clean_content = (content or "").strip()
    client_message_id = (client_message_id or "").strip()

    if len(clean_content) > MAX_TEXT_LENGTH:
        raise HTTPException(
            status_code=400,
            detail=(
                "Message is too long "
                f"(maximum {MAX_TEXT_LENGTH:,} characters)."
            ),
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
            raise HTTPException(
                status_code=400, detail="Invalid reply message."
            )

    # ---------------------------------------------
    # Idempotency
    # ---------------------------------------------
    idem_key: str | None = None
    lock_acquired = False
    idem_result_stored = False

    if client_message_id:
        idem_key = (
            f"chat:{current_user.id}:{receiver.id}:{client_message_id}"
        )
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
                detail=(
                    "Message is already being processed. "
                    "Please retry shortly."
                ),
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
                raise HTTPException(
                    status_code=400, detail="File name is missing."
                )
            media_url, media_type = await save_chat_upload(
                file, current_user.id
            )

        if not clean_content and not media_url:
            raise HTTPException(
                status_code=400, detail="Message cannot be empty."
            )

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
            logger.exception(
                "Database error while saving chat message"
            )
            raise HTTPException(
                status_code=500, detail="Message could not be saved."
            )

        serialized = serialize_message(message)
        response_body = {"success": True, "message": serialized}

        # --- Idempotency result
        if idem_key:
            try:
                await idempotency.store_result(idem_key, response_body)
                idem_result_stored = True
            except Exception:
                logger.exception(
                    "Could not store chat idempotency result"
                )

        # --- Redis cache
        try:
            await message_cache.push_chat_message(message)
        except Exception:
            logger.exception(
                "Could not update recent chat message cache"
            )

        # --- Unread counter
        try:
            await message_cache.incr_unread(
                receiver.id, room_id=current_user.id
            )
        except Exception:
            logger.exception(
                "Could not increment chat unread counter"
            )

        # --- Realtime delivery
        try:
            await chat_manager.send_to_user(
                receiver.id,
                {"type": "message", "message": serialized},
            )
        except Exception:
            logger.exception(
                "Realtime chat message delivery failed"
            )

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
                logger.exception(
                    "Could not delete unused chat media: %s", media_url
                )
        raise

    except Exception:
        logger.exception("Unexpected error in send_message")
        if not message_saved and media_url:
            try:
                delete_chat_media(media_url)
            except Exception:
                logger.exception(
                    "Could not delete unused chat media: %s", media_url
                )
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
                logger.exception(
                    "Could not release chat idempotency lock"
                )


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
                logger.exception(
                    "Presence heartbeat refresh failed"
                )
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


# ========================================================
# CHAT PRESENCE / TYPING WEBSOCKET
# ========================================================

@router.websocket("/ws/{partner_user_id}")
async def chat_presence_websocket(
    websocket: WebSocket,
    partner_user_id: str,
):
    """
    Per-conversation WS: presence, typing, delivered, read.

    Auth via cookie or `?token=`. Close codes:
        4401 missing/invalid session
        4403 not connected (chat not permitted)
        4404 partner missing/inactive
    """
    db = SessionLocal()
    current_user = None
    partner = None
    registered = False
    heartbeat_task = None

    try:
        # ---------------------------------------------
        # Auth
        # ---------------------------------------------
        session_token = websocket.cookies.get(SESSION_COOKIE_NAME)
        if not session_token:
            session_token = websocket.query_params.get("token")

        if not session_token:
            logger.warning(
                "Chat WS auth failed: missing session token"
            )
            await websocket.close(code=WS_CLOSE_UNAUTHORIZED)
            return

        # Redis is only a session cache. If it is unavailable, continue
        # with the authoritative UserSession database lookup below.
        try:
            cached = await session_service.get_session(session_token)
        except Exception:
            logger.exception(
                "Chat WS Redis session lookup failed; falling back to database"
            )
            cached = None

        if cached:
            current_user = (
                db.query(User)
                .filter(User.id == cached.get("user_id"))
                .first()
            )
            if current_user is not None and not getattr(
                current_user, "is_active", True
            ):
                current_user = None

        if current_user is None:
            session = (
                db.query(UserSession)
                .filter(UserSession.session_token == session_token)
                .first()
            )
            if session is None or not session.is_active:
                logger.warning("Chat WS auth rejected: session missing or inactive")
                await websocket.close(code=WS_CLOSE_UNAUTHORIZED)
                return

            if session.expires_at is None:
                logger.warning("Chat WS auth rejected: session expiry missing")
                await websocket.close(code=WS_CLOSE_UNAUTHORIZED)
                return

            expires_at = session.expires_at
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)

            if datetime.now(timezone.utc) >= expires_at:
                logger.warning("Chat WS auth rejected: session expired")
                await websocket.close(code=WS_CLOSE_UNAUTHORIZED)
                return

            current_user = (
                db.query(User)
                .filter(User.id == session.user_id)
                .first()
            )
            if current_user is None or not getattr(
                current_user, "is_active", True
            ):
                await websocket.close(code=WS_CLOSE_UNAUTHORIZED)
                return

            # Redis cache warming is optional; the database session above
            # has already been validated. Do not fail the WebSocket handshake
            # if Redis is temporarily unavailable.
            try:
                await session_service.cache_session(
                    session_token, current_user.id, expires_at
                )
            except Exception:
                logger.exception(
                    "Chat WS Redis cache write failed; continuing with database auth"
                )

        # ---------------------------------------------
        # Partner + connection
        # ---------------------------------------------
        partner = find_user(db, partner_user_id)
        if partner is None or not partner.is_active:
            logger.warning(
                "Chat WS rejected: partner missing/inactive (partner_user_id=%s)",
                partner_user_id,
            )
            await websocket.close(code=WS_CLOSE_NOT_FOUND)
            return

        try:
            require_connected(db, current_user.id, partner.id)
        except HTTPException:
            logger.warning(
                "Chat WS rejected: users are not connected (user_id=%s, partner_id=%s)",
                current_user.id,
                partner.id,
            )
            await websocket.close(code=WS_CLOSE_FORBIDDEN)
            return

        partner_id = partner.id
        partner_last_seen = _last_seen_value(partner)

        # Release the authentication DB connection before the long-lived socket loop.
        db.close()

        # ---------------------------------------------
        # Connect
        # ---------------------------------------------
        await websocket.accept()
        await chat_manager.connect(current_user.id, websocket)
        registered = True

        await presence_service.set_online(current_user.id)
        heartbeat_task = asyncio.create_task(
            _presence_heartbeat(current_user.id),
            name=f"chat-presence-{current_user.id}",
        )

        partner_online = await presence_service.is_online(partner_id)

        await websocket.send_json({
            "type": "presence",
            "user_id": partner_id,
            "online": partner_online,
            "last_seen": None if partner_online else partner_last_seen,
        })

        await chat_manager.send_presence(
            receiver_id=partner_id,
            user_id=current_user.id,
            is_online=True,
            last_seen=None,
        )

        # ---------------------------------------------
        # Event loop
        # ---------------------------------------------
        while True:
            payload = await websocket.receive_json()
            if not isinstance(payload, dict):
                continue

            event_type = payload.get("type")

            if event_type == "typing":
                await chat_manager.send_typing(
                    sender_id=current_user.id,
                    receiver_id=partner_id,
                    is_typing=(payload.get("typing") is True),
                )

            elif event_type == "ping":
                await presence_service.set_online(current_user.id)
                try:
                    await websocket.send_json({"type": "pong"})
                except Exception:
                    pass

            elif event_type == "delivered":
                message_id = payload.get("message_id")
                if not isinstance(message_id, int) or isinstance(
                    message_id, bool
                ):
                    continue

                receipt = _update_ws_message_receipt(
                    message_id,
                    current_user.id,
                    "delivered",
                    sender_id=partner_id,
                )
                if receipt:
                    sender_id, updated_message_id = receipt
                    await chat_manager.send_to_user(
                        sender_id,
                        {"type": "delivered", "message_id": updated_message_id},
                    )

            elif event_type == "read":
                message_id = payload.get("message_id")
                if not isinstance(message_id, int) or isinstance(
                    message_id, bool
                ):
                    continue

                receipt = _update_ws_message_receipt(
                    message_id,
                    current_user.id,
                    "read",
                    sender_id=partner_id,
                )
                if receipt:
                    sender_id, updated_message_id = receipt
                    await chat_manager.send_to_user(
                        sender_id,
                        {"type": "read", "message_id": updated_message_id},
                    )

    except WebSocketDisconnect:
        pass

    except Exception:
        logger.exception("Chat WS error")

    finally:
        if heartbeat_task is not None:
            heartbeat_task.cancel()
            try:
                await heartbeat_task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception(
                    "Presence heartbeat shutdown error"
                )

        if registered and current_user is not None:
            try:
                went_offline = await chat_manager.disconnect(
                    current_user.id, websocket
                )
                if went_offline:
                    last_seen = None
                    try:
                        # Use a fresh session — the outer one may be
                        # mid-failure when we reach here.
                        last_seen_db = SessionLocal()
                        try:
                            user = (
                                last_seen_db.query(User)
                                .filter(User.id == current_user.id)
                                .first()
                            )
                            if user is not None:
                                user.last_seen_at = utc_now()
                                last_seen_db.commit()
                                last_seen = _last_seen_value(user)
                        finally:
                            last_seen_db.close()
                    except Exception:
                        logger.exception(
                            "Could not update last seen"
                        )

                    if partner is not None:
                        await chat_manager.send_presence(
                            receiver_id=partner.id,
                            user_id=current_user.id,
                            is_online=False,
                            last_seen=last_seen,
                        )
            except Exception:
                logger.exception(
                    "Chat WebSocket disconnect cleanup failed"
                )

        db.close()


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
        raise HTTPException(
            status_code=404, detail="Chat user not found."
        )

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
        raise HTTPException(
            status_code=404, detail="Message not found."
        )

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

    message = (
        db.query(ChatMessage)
        .filter(ChatMessage.id == message_id)
        .first()
    )
    if message is None:
        raise HTTPException(
            status_code=404, detail="Message not found."
        )

    if message.sender_id != current_user.id:
        raise HTTPException(
            status_code=403,
            detail="You can delete only your own message.",
        )

    sender_id = message.sender_id
    receiver_id = message.receiver_id

    message.is_deleted = 1
    pinned = db.query(ChatPinnedMessage).filter(
        ChatPinnedMessage.message_id == message_id
    ).first()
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
    partner_id = message.receiver_id if message.sender_id == current_user.id else message.sender_id
    if current_user.id not in (message.sender_id, message.receiver_id):
        raise HTTPException(status_code=403, detail="You are not part of this conversation.")
    require_connected(db, current_user.id, partner_id)

    pinned = db.query(ChatPinnedMessage).filter(
        ChatPinnedMessage.message_id == message_id
    ).first()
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
    partner_id = message.receiver_id if message.sender_id == current_user.id else message.sender_id
    if current_user.id not in (message.sender_id, message.receiver_id):
        raise HTTPException(status_code=403, detail="You are not part of this conversation.")
    require_connected(db, current_user.id, partner_id)

    pinned = db.query(ChatPinnedMessage).filter(
        ChatPinnedMessage.message_id == message_id
    ).first()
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

    message = (
        db.query(ChatMessage)
        .filter(ChatMessage.id == message_id)
        .first()
    )
    if message is None:
        raise HTTPException(
            status_code=404, detail="Message not found."
        )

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
        raise HTTPException(
            status_code=400, detail="Message cannot be empty."
        )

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


# ========================================================
# HOME CHAT ACTIVITY WEBSOCKET
# ========================================================

@router.websocket("/home/ws")
async def home_chat_websocket(websocket: WebSocket):
    """
    Home-screen WS: receives chat events for the logged-in user and
    acknowledges delivered messages. Auth via cookie or `?token=`.
    """
    db = SessionLocal()
    current_user = None
    registered = False
    heartbeat_task = None

    try:
        session_token = websocket.cookies.get(SESSION_COOKIE_NAME)
        if not session_token:
            session_token = websocket.query_params.get("token")

        if not session_token:
            await websocket.close(code=WS_CLOSE_UNAUTHORIZED)
            return

        cached = await session_service.get_session(session_token)
        if cached:
            current_user = (
                db.query(User)
                .filter(User.id == cached.get("user_id"))
                .first()
            )
            if current_user is not None and not getattr(
                current_user, "is_active", True
            ):
                current_user = None

        if current_user is None:
            session = (
                db.query(UserSession)
                .filter(UserSession.session_token == session_token)
                .first()
            )
            if (
                session is None
                or not session.is_active
                or not session.expires_at
            ):
                await websocket.close(code=WS_CLOSE_UNAUTHORIZED)
                return

            expires_at = session.expires_at
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)

            if datetime.now(timezone.utc) >= expires_at:
                await websocket.close(code=WS_CLOSE_UNAUTHORIZED)
                return

            current_user = (
                db.query(User)
                .filter(User.id == session.user_id)
                .first()
            )
            if current_user is None or not getattr(
                current_user, "is_active", True
            ):
                await websocket.close(code=WS_CLOSE_UNAUTHORIZED)
                return

            await session_service.cache_session(
                session_token, current_user.id, expires_at
            )

        # Release the authentication DB connection before the long-lived
        # home chat WebSocket loop. The socket does not need this DB session.
        db.close()

        await websocket.accept()
        await chat_manager.connect(current_user.id, websocket)
        registered = True

        await presence_service.set_online(current_user.id)
        heartbeat_task = asyncio.create_task(
            _presence_heartbeat(current_user.id),
            name=f"home-chat-presence-{current_user.id}",
        )

        while True:
            payload = await websocket.receive_json()
            if not isinstance(payload, dict):
                continue

            event_type = payload.get("type")

            if event_type == "ping":
                await websocket.send_json({"type": "pong"})

            elif event_type == "delivered":
                message_id = payload.get("message_id")
                if not isinstance(message_id, int) or isinstance(
                    message_id, bool
                ):
                    continue

                receipt = _update_ws_message_receipt(
                    message_id,
                    current_user.id,
                    "delivered",
                )
                if receipt:
                    sender_id, updated_message_id = receipt
                    await chat_manager.send_to_user(
                        sender_id,
                        {"type": "delivered", "message_id": updated_message_id},
                    )

    except WebSocketDisconnect:
        pass

    except Exception:
        logger.exception("Home Chat WebSocket error")

    finally:
        if heartbeat_task is not None:
            heartbeat_task.cancel()
            try:
                await heartbeat_task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception("Home heartbeat shutdown error")

        if registered and current_user is not None:
            try:
                await chat_manager.disconnect(
                    current_user.id, websocket
                )
            except Exception:
                logger.exception(
                    "Home Chat WebSocket disconnect error"
                )

        db.close()