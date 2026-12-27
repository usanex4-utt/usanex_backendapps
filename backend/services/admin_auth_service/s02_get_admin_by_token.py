from __future__ import annotations
from typing import Optional
from sqlalchemy.orm import Session
from backend.core.redis_client import get_redis
from backend.database.admin_models import (
    AdminSession,
    AdminUser,
    utcnow,
)
from .s01_sha256 import _admin_session_key, _sha256, get_admin_by_id


def get_admin_by_token(db: Session, raw_token: str) -> Optional[AdminUser]:
    """
    Resolve an opaque admin token to an admin row.

    Runs entirely against the database; the Redis cache from
    `warm_admin_session_cache` is write-only from this function's view.
    """
    if not raw_token:
        return None

    token_hash = _sha256(raw_token)

    row = db.query(AdminSession).filter(AdminSession.token_hash == token_hash).first()
    if row is None or not row.is_active:
        return None

    if row.expires_at and row.expires_at <= utcnow():
        row.is_active = False
        db.commit()
        return None

    row.last_used_at = utcnow()
    db.commit()

    admin = get_admin_by_id(db, row.admin_id)
    if admin is None or not admin.is_active:
        return None

    return admin


def revoke_admin_session(db: Session, raw_token: str) -> None:
    """Mark a single session inactive."""
    token_hash = _sha256(raw_token)

    row = db.query(AdminSession).filter(AdminSession.token_hash == token_hash).first()
    if row is not None:
        row.is_active = False
        db.commit()


def revoke_all_admin_sessions(db: Session, admin_id: int) -> int:
    """Mark every active session for an admin inactive. Returns the count."""
    count = (
        db.query(AdminSession)
        .filter(
            AdminSession.admin_id == admin_id,
            AdminSession.is_active.is_(True),
        )
        .update(
            {AdminSession.is_active: False},
            synchronize_session=False,
        )
    )
    db.commit()
    return int(count or 0)


async def invalidate_admin_session_cache(raw_token: str) -> None:
    """Best-effort delete of the Redis fast-path key."""
    try:
        token_hash = _sha256(raw_token)
        await get_redis().delete(_admin_session_key(token_hash))
    except Exception:
        pass
