from __future__ import annotations
import asyncio
import logging
import os
import secrets
from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Response
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session
from ...database.models import User, UserSession
from ...services.redis import session_service


router = APIRouter(prefix="/api/auth", tags=["Authentication"])


logger = logging.getLogger("usanex.auth")


# =========================================================
# CONFIGURATION
# =========================================================

SESSION_COOKIE_NAME = "usanex_session"


SESSION_DURATION_DAYS = 30


SESSION_DURATION_SECONDS = SESSION_DURATION_DAYS * 24 * 60 * 60


RATE_LIMIT_WINDOW_SECONDS = 60


RATE_LIMIT_REGISTER_OTP = 5


RATE_LIMIT_REGISTER_VERIFY = 10


RATE_LIMIT_LOGIN = 10


RATE_LIMIT_OTP_LOGIN = 5


RATE_LIMIT_OTP_LOGIN_VERIFY = 10


RATE_LIMIT_FORGOT = 5


RATE_LIMIT_PASSWORD_RESET = 10


SESSION_COOKIE_SECURE = os.getenv("ENVIRONMENT", "development").lower() == "production"


REDIS_SESSION_LOOKUP_WARN_MS = 600.0


DB_SESSION_LOOKUP_WARN_MS = 500.0


DB_USER_LOOKUP_WARN_MS = 1000.0


AUTH_TOTAL_WARN_MS = 1200.0


# =========================================================
# HELPERS
# =========================================================


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _log_timing(
    label: str,
    value_ms: float,
    threshold_ms: float,
    *,
    extra: str = "",
) -> None:
    message = f"{label} {value_ms:.1f}ms{(' ' + extra) if extra else ''}"

    if value_ms >= threshold_ms:
        logger.warning(message)
    else:
        logger.debug(message)


def serialize_user(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "user_id": user.user_id,
        "name": user.name,
        "mobile": user.mobile,
        "profile_photo": user.profile_photo,
    }


def _snapshot_user(user: User) -> dict:
    """
    Copy required user fields while the ORM object is loaded.
    The returned dictionary remains safe after transaction rollback.
    """
    return serialize_user(user)


def _delete_old_session_rows(
    db: Session,
    user_id: int,
) -> list[str]:
    """
    Capture old session tokens, delete DB rows and commit.
    Redis invalidation is intentionally performed by the caller
    after this function succeeds.
    """
    try:
        old_tokens = [
            row[0]
            for row in (
                db.query(UserSession.session_token)
                .filter(UserSession.user_id == user_id)
                .all()
            )
        ]

        db.query(UserSession).filter(UserSession.user_id == user_id).delete(
            synchronize_session=False
        )

        db.commit()
        return old_tokens

    except Exception:
        db.rollback()
        raise


async def _invalidate_redis_sessions(tokens: list[str]) -> None:
    if not tokens:
        return

    results = await asyncio.gather(
        *(session_service.delete_session(token) for token in tokens),
        return_exceptions=True,
    )

    for result in results:
        if isinstance(result, Exception):
            logger.warning(
                "Failed to invalidate old Redis session: %s",
                result,
            )


def create_user_session(
    db: Session,
    user_id: int,
) -> tuple[str, datetime]:
    session_token = secrets.token_urlsafe(48)

    now = utc_now()
    expires_at = now + timedelta(days=SESSION_DURATION_DAYS)

    new_session = UserSession(
        session_token=session_token,
        user_id=user_id,
        expires_at=expires_at,
        created_at=now,
    )

    try:
        db.add(new_session)
        db.commit()
    except Exception:
        db.rollback()
        raise

    return session_token, expires_at


async def create_authenticated_session(
    db: Session,
    user_id: int,
    response: Response,
) -> str:
    """
    Run synchronous SQLAlchemy session creation in a worker thread.
    Redis is called only after the DB commit has completed.
    """
    session_token, expires_at = await run_in_threadpool(
        create_user_session,
        db,
        user_id,
    )

    try:
        await session_service.cache_session(
            session_token,
            user_id,
            expires_at,
        )
    except Exception:
        logger.warning(
            "Failed to cache newly created session in Redis",
            exc_info=True,
        )

    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=session_token,
        max_age=SESSION_DURATION_SECONDS,
        httponly=True,
        secure=SESSION_COOKIE_SECURE,
        samesite="lax",
        path="/",
    )

    return session_token


# =========================================================
# DATABASE LOOKUPS
# =========================================================


def _lookup_session_in_db(
    db: Session,
    session_token: str,
) -> tuple[int | None, datetime | None]:

    try:
        session = (
            db.query(UserSession)
            .filter(UserSession.session_token == session_token)
            .first()
        )

        if session is None:
            db.rollback()
            return None, None

        if not getattr(session, "is_active", True):
            db.rollback()
            return None, None

        user_id = session.user_id
        expires_at = session.expires_at

        if expires_at is None:
            db.rollback()
            return None, None

        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)

        if datetime.now(timezone.utc) >= expires_at:
            db.delete(session)
            db.commit()
            return None, None

        # Release read transaction before returning.
        db.rollback()

        return user_id, expires_at

    except Exception:
        db.rollback()
        raise


def _lookup_user_in_db(
    db: Session,
    user_id: int,
):
    try:
        return db.query(User).filter(User.id == user_id).first()
    except Exception:
        db.rollback()
        raise
