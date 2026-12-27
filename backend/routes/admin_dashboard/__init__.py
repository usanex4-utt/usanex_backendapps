# =========================================================
# USANEX — ADMIN DASHBOARD
# backend/routes/admin_dashboard.py
# =========================================================
"""
Admin dashboard data endpoints.

Every route here is guarded by `get_current_admin` at the router level,
so callers must present an `AdminUser` bearer token.

Overview / graph data is computed from the live DB. Health probes the
DB, Redis, Supabase, and (when `psutil` is installed) CPU + RAM.
"""

from .s01_get_overview import (
    CONTENT_PREVIEW_CHARS,
    RECENT_ACTIVITY_LIMIT,
    REPORTS_PAGE_LIMIT,
    START_TIME,
    USERS_GRAPH_DAYS,
    get_all_posts,
    get_all_reels,
    get_content_activity,
    get_overview,
    get_reports_list,
    get_users_graph,
    get_users_list,
    router,
)
from .s02_get_all_moments import get_all_moments, get_recent_activity, get_server_health

__all__ = [
    "CONTENT_PREVIEW_CHARS",
    "RECENT_ACTIVITY_LIMIT",
    "REPORTS_PAGE_LIMIT",
    "START_TIME",
    "USERS_GRAPH_DAYS",
    "get_all_moments",
    "get_all_posts",
    "get_all_reels",
    "get_content_activity",
    "get_overview",
    "get_recent_activity",
    "get_reports_list",
    "get_server_health",
    "get_users_graph",
    "get_users_list",
    "router",
]
