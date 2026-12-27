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

from .s01_get_db import (
    ALLOWED_EXTENSIONS,
    HEARTBEAT_INTERVAL_SECONDS,
    MAX_SIZES,
    MAX_TEXT_LENGTH,
    SESSION_COOKIE_NAME,
    WS_CLOSE_FORBIDDEN,
    WS_CLOSE_NOT_FOUND,
    WS_CLOSE_UNAUTHORIZED,
    find_user,
    get_current_user,
    get_db,
    logger,
    presign_message_media,
    require_connected,
    router,
    safe_chat_media_url,
    serialize_message,
    serialize_user,
    utc_now,
)
from .s02_detect_media_type import (
    _push_if_offline,
    chat_health,
    detect_media_type,
    save_chat_upload,
    upload_chat_attachment,
)
from .s03_get_chat import get_chat
from .s04_send_message import (
    _last_seen_value,
    _presence_heartbeat,
    _update_ws_message_receipt,
    send_message,
)
from .s05_chat_presence_websocket import chat_presence_websocket
from .s06_mark_chat_read import (
    acknowledge_message_delivery,
    delete_message,
    edit_message,
    mark_chat_read,
    pin_message,
    unpin_message,
)
from .s07_home_chat_websocket import home_chat_websocket

__all__ = [
    "ALLOWED_EXTENSIONS",
    "HEARTBEAT_INTERVAL_SECONDS",
    "MAX_SIZES",
    "MAX_TEXT_LENGTH",
    "SESSION_COOKIE_NAME",
    "WS_CLOSE_FORBIDDEN",
    "WS_CLOSE_NOT_FOUND",
    "WS_CLOSE_UNAUTHORIZED",
    "_last_seen_value",
    "_presence_heartbeat",
    "_push_if_offline",
    "_update_ws_message_receipt",
    "acknowledge_message_delivery",
    "chat_health",
    "chat_presence_websocket",
    "delete_message",
    "detect_media_type",
    "edit_message",
    "find_user",
    "get_chat",
    "get_current_user",
    "get_db",
    "home_chat_websocket",
    "logger",
    "mark_chat_read",
    "pin_message",
    "presign_message_media",
    "require_connected",
    "router",
    "safe_chat_media_url",
    "save_chat_upload",
    "send_message",
    "serialize_message",
    "serialize_user",
    "unpin_message",
    "upload_chat_attachment",
    "utc_now",
]
