"""
Redis key builders.

Every key the application writes into Redis is minted here so the
namespace stays auditable in one place. All keys are prefixed with
`usanex` to avoid collisions when a shared Redis instance is reused.
"""

from __future__ import annotations

PREFIX = "usanex"


def session(token: str) -> str:
    """Session lookup by opaque token."""
    return f"{PREFIX}:session:{token}"


def user_sessions(user_id: int) -> str:
    """Set of tokens belonging to one user (for mass revoke)."""
    return f"{PREFIX}:user_sessions:{user_id}"


def presence(user_id: int) -> str:
    """Presence flag; expires unless refreshed by heartbeat."""
    return f"{PREFIX}:presence:{user_id}"


def room_pair(u1: int, u2: int) -> str:
    """Per-pair recent-message list, order-independent."""
    a, b = sorted((u1, u2))
    return f"{PREFIX}:room:pair:{a}:{b}"


def recent_messages(room_id: int) -> str:
    """Couple-room recent-message list."""
    return f"{PREFIX}:msg:recent:{room_id}"


def unread(user_id: int) -> str:
    """Hash of unread counts keyed by room_id."""
    return f"{PREFIX}:unread:{user_id}"


def typing(room_id: int, user_id: int) -> str:
    """Typing indicator (currently unused, kept for future)."""
    return f"{PREFIX}:typing:{room_id}:{user_id}"


def otp(purpose: str, identifier: str) -> str:
    """Hashed OTP value."""
    return f"{PREFIX}:otp:{purpose}:{identifier}"


def otp_attempts(purpose: str, identifier: str) -> str:
    """Attempt counter paired with an OTP."""
    return f"{PREFIX}:otp:attempts:{purpose}:{identifier}"


def rate_limit(action: str, identifier: str) -> str:
    """Fixed-window rate-limit counter."""
    return f"{PREFIX}:rl:{action}:{identifier}"


def idempotency(key: str) -> str:
    """Idempotency lock/result pair."""
    return f"{PREFIX}:idem:{key}"
