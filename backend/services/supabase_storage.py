"""Compatibility shim — implementation moved to backend.storage.supabase."""

from backend.storage.supabase import (  # noqa: F401
    BUCKET,
    CHAT_BUCKET,
    LOCAL_UPLOAD_ROOT,
    LOCAL_URL_PREFIX,
    SUPABASE_AVAILABLE,
    _supabase_configured,
    chat_storage_path,
    presign_chat_media,
    delete_chat_media,
    delete_moment_media,
    get_chat_media_signed_url,
    get_supabase_client,
    upload_chat_media,
    upload_moment_media,
)
