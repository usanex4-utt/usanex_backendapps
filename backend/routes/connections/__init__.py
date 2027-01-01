# ============================================================
# USANEX — CONNECTIONS ROUTES
# File: backend/routes/connections.py
# ============================================================
"""
Follow + connection-request graph.

Two independent graphs live here on purpose:

    Follow       -- one-way, no permissions needed, no code exchange.
    Connection   -- two-way, requires the receiver to accept.

Connection requests are tracked as `ConnectionRequest` rows with a
`ConnectionNotification` for each side. Personal categories (friend /
family) are stored per (viewer, target) pair.
"""

from .s01_connection_request_body import (
    ActionBody,
    CATEGORY_ALIASES,
    ConnectionRequestBody,
    FollowBody,
    LegacyFollowBody,
    NOTIFICATIONS_PAGE_LIMIT,
    NotificationReadBody,
    PersonalCategoryBody,
    VALID_PERSONAL_CATEGORIES,
    follow_user,
    get_authenticated_user,
    get_follow,
    get_follow_counts,
    get_follow_status,
    get_latest_notification_for_request,
    get_latest_request,
    get_pair_connection,
    get_personal_category,
    logger,
    normalize_personal_category,
    router,
    unfollow_user,
)
from .s02_send_connection_request import (
    accept_compatibility,
    accept_connection_request,
    follow_request_compatibility,
    reject_connection_request,
    send_connection_request,
)
from .s03_reject_compatibility import (
    get_all_notifications,
    get_connection_notifications,
    get_connection_requests,
    mark_notification_read,
    mark_read_compatibility,
    reject_compatibility,
    remove_personal_category,
    set_personal_category,
)
from .s04_get_connections import (
    archive_connection,
    unarchive_connection,
    cancel_connection_request,
    get_connection_request_status,
    get_connections,
)

__all__ = [
    "ActionBody",
    "CATEGORY_ALIASES",
    "ConnectionRequestBody",
    "FollowBody",
    "LegacyFollowBody",
    "NOTIFICATIONS_PAGE_LIMIT",
    "NotificationReadBody",
    "PersonalCategoryBody",
    "VALID_PERSONAL_CATEGORIES",
    "accept_compatibility",
    "accept_connection_request",
    "archive_connection",
    "unarchive_connection",
    "cancel_connection_request",
    "follow_request_compatibility",
    "follow_user",
    "get_all_notifications",
    "get_authenticated_user",
    "get_connection_notifications",
    "get_connection_request_status",
    "get_connection_requests",
    "get_connections",
    "get_follow",
    "get_follow_counts",
    "get_follow_status",
    "get_latest_notification_for_request",
    "get_latest_request",
    "get_pair_connection",
    "get_personal_category",
    "logger",
    "mark_notification_read",
    "mark_read_compatibility",
    "normalize_personal_category",
    "reject_compatibility",
    "reject_connection_request",
    "remove_personal_category",
    "router",
    "send_connection_request",
    "set_personal_category",
    "unfollow_user",
]
