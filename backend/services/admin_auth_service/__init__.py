"""
Admin authentication service (mobile_number based).

Isolated from the user domain on purpose:
    - separate AdminUser / AdminSession / AdminOTP tables
    - Argon2 passwords (same hasher as users)
    - opaque session tokens, sha256 hashed at rest
    - 6-digit OTPs, sha256 hashed, 10-min TTL, 5 attempts

A Redis cache sits in front of the session lookup as a fast path; any
Redis failure falls through to the database, so the cache is optional
for correctness.
"""

from .s01_sha256 import (
    OTP_DIGITS,
    OTP_MAX_ATTEMPTS,
    OTP_PURPOSE_RESET,
    OTP_PURPOSE_VERIFY,
    OTP_TTL_MINUTES,
    REDIS_SESSION_KEY,
    SESSION_TTL_DAYS,
    _admin_session_key,
    _is_duplicate_mobile_error,
    _purge_existing_otp,
    _sha256,
    authenticate_admin,
    create_admin,
    create_admin_otp,
    create_admin_session,
    get_admin_by_id,
    get_admin_by_mobile,
    logger,
    mark_admin_verified,
    set_admin_password,
    verify_admin_otp,
    warm_admin_session_cache,
)
from .s02_get_admin_by_token import (
    get_admin_by_token,
    invalidate_admin_session_cache,
    revoke_admin_session,
    revoke_all_admin_sessions,
)

__all__ = [
    "OTP_DIGITS",
    "OTP_MAX_ATTEMPTS",
    "OTP_PURPOSE_RESET",
    "OTP_PURPOSE_VERIFY",
    "OTP_TTL_MINUTES",
    "REDIS_SESSION_KEY",
    "SESSION_TTL_DAYS",
    "_admin_session_key",
    "_is_duplicate_mobile_error",
    "_purge_existing_otp",
    "_sha256",
    "authenticate_admin",
    "create_admin",
    "create_admin_otp",
    "create_admin_session",
    "get_admin_by_id",
    "get_admin_by_mobile",
    "get_admin_by_token",
    "invalidate_admin_session_cache",
    "logger",
    "mark_admin_verified",
    "revoke_admin_session",
    "revoke_all_admin_sessions",
    "set_admin_password",
    "verify_admin_otp",
    "warm_admin_session_cache",
]
