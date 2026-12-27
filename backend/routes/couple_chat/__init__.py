# =========================================================
# USANEX — COUPLE CHAT ROUTES
# backend/routes/couple_chat.py
# =========================================================
"""
Couple-chat HTTP surface.

Three endpoints, two different senders:

    POST /upload-media               -- upload an attachment, get path
    GET  /messages/{partner_user_id} -- read history for a partner
    POST /rooms/{room_id}/messages   -- send by room id
    POST /messages                   -- send with Redis idempotency

Delivery pipeline on send:
    1. validate receiver + connection (`access_control.can_chat`)
    2. persist the message (or reuse a DB session already in `db`)
    3. broadcast via couple WebSocket manager
    4. fire FCM push (best-effort)
    5. run AI mood detection (best-effort, non-blocking per user)

Every post-persist step is wrapped so a downstream failure never undoes
a saved message.
"""

from .s01_validate_current_user import (
    PUSH_BODY_MAX_CHARS,
    PUSH_DEFAULT_LABEL,
    PUSH_MEDIA_PHOTO_LABEL,
    PUSH_MEDIA_VIDEO_LABEL,
    broadcast_couple_message,
    build_message_payload,
    create_message_receipt,
    detect_and_broadcast_mood,
    logger,
    mood_ai,
    router,
    send_couple_message_notification,
    upload_couple_media,
    validate_chat_access,
    validate_current_user,
)
from .s02_get_couple_messages_with_partner import (
    get_couple_messages_with_partner,
    send_message,
    send_message_by_room,
)

__all__ = [
    "PUSH_BODY_MAX_CHARS",
    "PUSH_DEFAULT_LABEL",
    "PUSH_MEDIA_PHOTO_LABEL",
    "PUSH_MEDIA_VIDEO_LABEL",
    "broadcast_couple_message",
    "build_message_payload",
    "create_message_receipt",
    "detect_and_broadcast_mood",
    "get_couple_messages_with_partner",
    "logger",
    "mood_ai",
    "router",
    "send_couple_message_notification",
    "send_message",
    "send_message_by_room",
    "upload_couple_media",
    "validate_chat_access",
    "validate_current_user",
]
