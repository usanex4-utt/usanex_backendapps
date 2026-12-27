# =========================================================
# USANEX — ADMIN AUTH ROUTES
# backend/routes/admin_auth.py
# =========================================================
"""
Admin-only auth surface mounted at `/api/admin/auth/*`.

Endpoints:
    register / verify-otp / resend-otp / login / logout
    /me / sessions / change-password / forgot-password / reset-password

DEV behaviour:
    - Requests from localhost skip rate limiting when ENVIRONMENT is
      not "production".
    - OTPs are returned in JSON responses for on-screen display. Remove
      the `otp=otp` fields and the `__dev__` endpoint before shipping.

PROD behaviour:
    - Set ENVIRONMENT=production to enforce rate limits on all hosts.
"""

from .s01_client_ip import (
    _ENV,
    _IS_DEV,
    _IS_PROD,
    _LOCAL_HOSTS,
    _bearer,
    _client_ip,
    _is_local,
    _issue_session,
    _rate_limit,
    admin_login,
    admin_logout,
    admin_me,
    admin_register,
    admin_resend_otp,
    admin_sessions,
    admin_verify_otp,
    get_current_admin,
    logger,
    require_super_admin,
    router,
)
from .s02_admin_change_password import (
    admin_change_password,
    admin_forgot_password,
    admin_reset_password,
    dev_clear_ratelimit,
)

__all__ = [
    "_ENV",
    "_IS_DEV",
    "_IS_PROD",
    "_LOCAL_HOSTS",
    "_bearer",
    "_client_ip",
    "_is_local",
    "_issue_session",
    "_rate_limit",
    "admin_change_password",
    "admin_forgot_password",
    "admin_login",
    "admin_logout",
    "admin_me",
    "admin_register",
    "admin_resend_otp",
    "admin_reset_password",
    "admin_sessions",
    "admin_verify_otp",
    "dev_clear_ratelimit",
    "get_current_admin",
    "logger",
    "require_super_admin",
    "router",
]
