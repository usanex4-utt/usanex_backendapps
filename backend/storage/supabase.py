"""
Supabase storage: moments bucket and chat-media bucket.

Two parallel APIs on purpose:

    moments   -- best-effort delete; upload raises on failure.
    chat      -- strict delete; upload returns the storage path, not a URL.
                 Callers convert paths to signed URLs at read time so the
                 URL can expire without touching the DB.

Local-disk fallback is intentionally disabled. Render instances are
ephemeral; any file written to disk is lost on the next deploy.
"""

from __future__ import annotations

import logging
import os
from functools import lru_cache
from pathlib import Path

try:
    from supabase import Client, create_client
    SUPABASE_AVAILABLE = True
except ImportError:
    create_client = None  # type: ignore[assignment]
    Client = None  # type: ignore[assignment]
    SUPABASE_AVAILABLE = False

logger = logging.getLogger(__name__)

LOCAL_UPLOAD_ROOT = (
    Path(__file__).resolve().parents[1]
    / "static" / "uploads" / "moments"
)
LOCAL_URL_PREFIX = "/static/uploads/moments"

BUCKET = "nex-moments"
CHAT_BUCKET = "chat-media"


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------

def _supabase_configured() -> bool:
    if not SUPABASE_AVAILABLE:
        return False
    url = os.getenv("SUPABASE_URL", "").strip()
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    return bool(url and key)


@lru_cache(maxsize=1)
def get_supabase_client():
    if not SUPABASE_AVAILABLE:
        raise RuntimeError("supabase package is not installed.")

    url = os.getenv("SUPABASE_URL")
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY")
    if not url or not key:
        raise RuntimeError("Supabase keys missing.")

    return create_client(url, key)


# ---------------------------------------------------------------------------
# Moments bucket
# ---------------------------------------------------------------------------

def upload_moment_media(
    file_bytes: bytes,
    file_path: str,
    content_type: str,
) -> str:
    """
    Upload a moment attachment to the moments bucket.

    Returns the storage path (not a public URL) — callers sign at read time.
    """
    if not _supabase_configured():
        raise RuntimeError(
            "Local storage is disabled. Configure SUPABASE_URL and "
            "SUPABASE_SERVICE_ROLE_KEY."
        )

    try:
        supabase = get_supabase_client()
        supabase.storage.from_(BUCKET).upload(
            path=file_path,
            file=file_bytes,
            file_options={
                "content-type": content_type,
                "upsert": False,
            },
        )
        return file_path

    except Exception as exc:
        logger.error("Supabase upload failed: %s", exc)
        raise RuntimeError(f"Cloud storage upload failed: {exc}") from exc


def delete_moment_media(file_path: str) -> None:
    """
    Best-effort delete from the moments bucket.

    Never raises — a failed delete must not break a user flow. Left-over
    objects are cleaned by the moment cleanup job.
    """
    if not file_path:
        return

    relative_path = file_path.lstrip("/")
    if relative_path.startswith("static/uploads/moments/"):
        relative_path = relative_path[len("static/uploads/moments/"):]

    local_path = LOCAL_UPLOAD_ROOT / relative_path
    try:
        if local_path.exists():
            local_path.unlink()
    except Exception:
        pass

    if _supabase_configured():
        try:
            get_supabase_client().storage.from_(BUCKET).remove([file_path])
        except Exception:
            logger.warning("Supabase delete failed for %s", file_path)


# ---------------------------------------------------------------------------
# Chat bucket
# ---------------------------------------------------------------------------

def upload_chat_media(
    file_bytes: bytes,
    file_path: str,
    content_type: str,
) -> str:
    """Upload a chat attachment; return the storage path."""
    if not _supabase_configured():
        raise RuntimeError("Supabase storage is not configured.")

    try:
        get_supabase_client().storage.from_(CHAT_BUCKET).upload(
            path=file_path,
            file=file_bytes,
            file_options={
                "content-type": content_type,
                "upsert": False,
            },
        )
        return file_path

    except Exception as exc:
        logger.error("Chat media upload failed: %s", exc)
        raise RuntimeError("Chat media upload failed.") from exc


def delete_chat_media(file_path: str) -> None:
    """
    Strict delete from the chat-media bucket.

    Raises on any failure — callers rely on this during send_message
    rollback (if the DB write fails, media must be removed or it leaks).
    """
    if not _supabase_configured():
        raise RuntimeError("Supabase storage is not configured.")

    if not file_path:
        raise ValueError("Chat media path is required.")

    try:
        get_supabase_client().storage.from_(CHAT_BUCKET).remove([file_path])
    except Exception as exc:
        logger.error("Chat media delete failed for %s: %s", file_path, exc)
        raise RuntimeError("Chat media delete failed.") from exc


def get_chat_media_signed_url(
    file_path: str,
    expires_in: int = 3600,
) -> str:
    """
    Build a short-lived signed URL for a chat attachment.

    Supabase has used both `signedURL` and `signedUrl` across versions; we
    accept whichever the installed SDK returns.
    """
    if not _supabase_configured():
        raise RuntimeError("Supabase storage is not configured.")

    if not file_path:
        raise ValueError("Chat media path is required.")

    try:
        result = get_supabase_client().storage.from_(CHAT_BUCKET).create_signed_url(
            path=file_path,
            expires_in=expires_in,
        )

        signed_url = result.get("signedURL") or result.get("signedUrl")
        if not signed_url:
            raise RuntimeError("Signed URL was not returned.")

        return signed_url

    except Exception as exc:
        logger.error("Chat media signed URL failed: %s", exc)
        raise RuntimeError("Could not generate chat media URL.") from exc