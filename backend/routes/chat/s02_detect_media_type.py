from __future__ import annotations
import mimetypes
import uuid
from pathlib import Path
from fastapi import (
    Depends,
    File,
    HTTPException,
    Request,
    UploadFile,
)
from sqlalchemy.orm import Session
from ...services.redis import (
    presence_service,
)
from ...services.supabase_storage import (
    delete_chat_media,
    upload_chat_media,
)
from .s01_get_db import (
    ALLOWED_EXTENSIONS,
    MAX_SIZES,
    get_current_user,
    get_db,
    logger,
    router,
    safe_chat_media_url,
)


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
        if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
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
        if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE":
            return "audio"

    if extension in {".ogg", ".opus"}:
        if data.startswith(b"OggS"):
            return "audio"

    if extension == ".mp3":
        if data.startswith(b"ID3") or (
            len(data) > 1 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0
        ):
            return "audio"

    if extension == ".m4a":
        if len(data) >= 8 and data[4:8] == b"ftyp":
            return "audio"

    if extension == ".aac":
        if len(data) > 1 and data[0] == 0xFF and (data[1] & 0xF6) == 0xF0:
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
    original_name = (file.filename or "").replace("\\", "/").split("/")[-1]
    extension = Path(original_name).suffix.lower()

    expected_type = ALLOWED_EXTENSIONS.get(extension)
    if expected_type is None:
        raise HTTPException(status_code=400, detail="Unsupported file type.")

    max_size = MAX_SIZES[expected_type]
    file_bytes = await file.read(max_size + 1)

    if not file_bytes:
        raise HTTPException(status_code=400, detail="File is empty.")

    if len(file_bytes) > max_size:
        raise HTTPException(
            status_code=413,
            detail=(
                f"File size limit exceeded. Maximum {max_size // (1024 * 1024)} MB."
            ),
        )

    detected_type = detect_media_type(extension, file_bytes)
    if detected_type != expected_type:
        raise HTTPException(status_code=400, detail="Invalid file content.")

    filename = f"{uuid.uuid4().hex}{extension}"
    storage_path = f"chats/{sender_id}/{filename}"
    content_type = mimetypes.guess_type(original_name)[0] or "application/octet-stream"

    try:
        upload_chat_media(file_bytes, storage_path, content_type)
    except Exception:
        logger.exception("Normal Chat media upload failed")
        raise HTTPException(status_code=500, detail="Could not upload chat media.")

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

        from ...services.fcm_service import send_push_to_user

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
                    f"https://uxanexapps.vercel.app/chat/{sender.user_id or sender.id}"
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
