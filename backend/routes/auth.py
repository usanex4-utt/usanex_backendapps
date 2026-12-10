# =========================================================
# USANEX — AUTHENTICATION ROUTES
# File: backend/routes/auth.py
# =========================================================
"""
User authentication surface.

Session model:
    - login / register / OTP login all mint a `UserSession` row and
      return the token via both an httpOnly cookie and a JSON field.
    - `get_current_user_from_request` accepts either the cookie or a
      `Bearer <token>` header so mobile clients work without cookies.

Every auth endpoint is rate-limited by `(action, identifier)` where the
identifier is normally the mobile / username in the request.
"""

from __future__ import annotations

import asyncio
import logging
import time
import os
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..database.database import get_db
from ..database.models import User, UserSession
from ..services.auth_service import (
    generate_user_id,
    generate_username,
    hash_password,
    verify_password,
)
from ..services.otp_service import create_otp, verify_otp  # noqa: F401
from ..services.redis import otp_service, rate_limit, session_service

router = APIRouter(prefix="/api/auth", tags=["Authentication"])
logger = logging.getLogger("usanex.auth")


# =========================================================
# CONFIGURATION
# =========================================================

SESSION_COOKIE_NAME = "usanex_session"
SESSION_DURATION_DAYS = 30
SESSION_DURATION_SECONDS = SESSION_DURATION_DAYS * 24 * 60 * 60
OTP_LOGIN_DURATION_MINUTES = 10

# Secure cookies only in production; dev serves over http://127.0.0.1.
SESSION_COOKIE_SECURE = (
    os.getenv("ENVIRONMENT", "development").lower() == "production"
)

# Rate-limit tuning — kept together so audits can see every bucket.
RATE_LIMIT_WINDOW_SECONDS = 60
RATE_LIMIT_REGISTER_OTP = 5
RATE_LIMIT_REGISTER_VERIFY = 10
RATE_LIMIT_LOGIN = 10
RATE_LIMIT_OTP_LOGIN = 5
RATE_LIMIT_OTP_LOGIN_VERIFY = 10
RATE_LIMIT_FORGOT = 5
RATE_LIMIT_PASSWORD_RESET = 10

# Timing-log thresholds (ms). Anything below logs at DEBUG.
#
# Notes on the thresholds (cold-start tuned):
#   - REDIS_SESSION_LOOKUP: warm Redis is <10ms. But first-ever lookup
#     after boot pays connection setup (300-500ms). Warn only past
#     600ms so boot noise doesn't drown the logs.
#   - DB_USER_LOOKUP: warm indexed PK lookup is <50ms. First request
#     after a fresh pool / cold serverless DB often costs 500-900ms.
#     Warn only past 1000ms.
#   - AUTH_TOTAL: sum of the above plus overhead. Set to 1200ms so a
#     cold-start request does not trigger a warning, but a genuinely
#     slow auth path still does.
REDIS_SESSION_LOOKUP_WARN_MS = 600.0
DB_SESSION_LOOKUP_WARN_MS = 500.0
DB_USER_LOOKUP_WARN_MS = 1000.0
AUTH_TOTAL_WARN_MS = 1200.0


# =========================================================
# HELPERS
# =========================================================

def utc_now() -> datetime:
    """Naive UTC — matches how the models store datetimes."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _log_timing(
    label: str,
    value_ms: float,
    threshold_ms: float,
    *,
    extra: str = "",
) -> None:
    """
    Log a timing measurement.

    WARNING when `value_ms >= threshold_ms`, DEBUG otherwise. This keeps
    the log readable while still flagging slow paths.
    """
    message = f"{label} {value_ms:.1f}ms{(' ' + extra) if extra else ''}"
    if value_ms >= threshold_ms:
        logger.warning(message)
    else:
        logger.debug(message)


def create_user_session(db: Session, user_id: int) -> tuple[str, datetime]:
    """
    Persist a new session row and return `(token, expires_at)`.

    The token is a 48-byte URL-safe random string; only its hash is
    stored by `UserSession` (via the model's own `session_token` column).
    """
    session_token = secrets.token_urlsafe(48)
    now = utc_now()
    expires_at = now + timedelta(days=SESSION_DURATION_DAYS)

    new_session = UserSession(
        session_token=session_token,
        user_id=user_id,
        expires_at=expires_at,
        created_at=now,
    )

    db.add(new_session)
    db.commit()
    db.refresh(new_session)

    return session_token, expires_at


async def create_authenticated_session(
    db: Session,
    user_id: int,
    response: Response,
) -> str:
    """
    Create a DB session, warm the Redis cache, and set the cookie.

    Returns the raw token (also usable as a Bearer token).
    """
    session_token, expires_at = create_user_session(db=db, user_id=user_id)

    await session_service.cache_session(session_token, user_id, expires_at)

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


def _lookup_session_in_db(db: Session, session_token: str):
    """Run the complete synchronous session lookup without blocking the event loop."""
    session = (
        db.query(UserSession)
        .filter(UserSession.session_token == session_token)
        .first()
    )

    if session is None:
        db.rollback()
        return None, None

    user_id = session.user_id
    if not getattr(session, "is_active", True):
        db.rollback()
        return None, user_id

    expires_at = session.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)

    if datetime.now(timezone.utc) >= expires_at:
        db.delete(session)
        db.commit()
        return None, user_id

    # Return only scalar values; do not pass an ORM session row across threads.
    db.rollback()
    return user_id, expires_at


async def get_valid_session(
    db: Session,
    session_token: str | None,
):
    """
    Resolve a session using Redis first and PostgreSQL as the source-of-truth
    fallback. Synchronous SQLAlchemy work runs in a worker thread.
    """
    if not session_token:
        return None

    # Fast path: Redis already validates the cached expiry timestamp.
    redis_started = time.perf_counter()
    try:
        cached_user_id = await asyncio.wait_for(
            session_service.get_session_user(session_token),
            timeout=1.5,
        )
    except asyncio.TimeoutError:
        cached_user_id = None
    finally:
        redis_elapsed_ms = (time.perf_counter() - redis_started) * 1000
        _log_timing(
            "REDIS_SESSION_LOOKUP",
            redis_elapsed_ms,
            REDIS_SESSION_LOOKUP_WARN_MS,
        )

    if cached_user_id is not None:
        return {"user_id": cached_user_id, "is_active": True}

    # Cache miss / Redis outage: keep blocking SQLAlchemy work off the event loop.
    db_started = time.perf_counter()
    user_id, expires_at = await run_in_threadpool(
        _lookup_session_in_db, db, session_token
    )
    db_elapsed_ms = (time.perf_counter() - db_started) * 1000
    _log_timing(
        "AUTH_TIMING db_session_lookup",
        db_elapsed_ms,
        DB_SESSION_LOOKUP_WARN_MS,
    )

    if user_id is None:
        await session_service.delete_session(session_token)
        return None

    if expires_at is None:
        await session_service.delete_session(session_token, user_id)
        return None

    await session_service.cache_session(session_token, user_id, expires_at)
    return {"user_id": user_id, "is_active": True}


async def get_current_user_from_request(
    request: Request,
    db: Session = Depends(get_db),
):
    """
    FastAPI dependency: resolve the caller from cookie or Bearer token.

    Returns the User row (or None if no session). Raises 403 if the
    account has been deactivated since the session was issued.
    """
    auth_total_started = time.perf_counter()
    session_token = request.cookies.get(SESSION_COOKIE_NAME)

    if not session_token:
        authorization = request.headers.get("authorization", "")
        if authorization.lower().startswith("bearer "):
            session_token = authorization[7:].strip()

    session = await get_valid_session(db=db, session_token=session_token)
    if session is None:
        auth_total_ms = (time.perf_counter() - auth_total_started) * 1000
        _log_timing(
            "AUTH_TOTAL",
            auth_total_ms,
            AUTH_TOTAL_WARN_MS,
            extra="result=unauthenticated",
        )
        return None

    if isinstance(session, dict):
        user_id = session.get("user_id")
    else:
        user_id = session.user_id

    user_lookup_started = time.perf_counter()
    user = await run_in_threadpool(
        lambda: db.query(User).filter(User.id == user_id).first()
    )
    user_lookup_elapsed_ms = (time.perf_counter() - user_lookup_started) * 1000
    _log_timing(
        "DB_USER_LOOKUP",
        user_lookup_elapsed_ms,
        DB_USER_LOOKUP_WARN_MS,
    )

    if user is not None and not getattr(user, "is_active", True):
        raise HTTPException(
            status_code=403,
            detail="This account is inactive.",
        )

    auth_total_ms = (time.perf_counter() - auth_total_started) * 1000
    _log_timing(
        "AUTH_TOTAL",
        auth_total_ms,
        AUTH_TOTAL_WARN_MS,
        extra=f"result={'ok' if user is not None else 'missing_user'}",
    )
    return user


def serialize_user(user: User) -> dict:
    """Public-safe view of a User row for auth responses."""
    return {
        "id": user.id,
        "username": user.username,
        "user_id": user.user_id,
        "name": user.name,
        "mobile": user.mobile,
        "profile_photo": user.profile_photo,
    }


# =========================================================
# REGISTER — SEND OTP
# =========================================================

class RegisterOTPRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    mobile: str = Field(min_length=5, max_length=20)
    password: str = Field(min_length=6, max_length=128)


@router.post("/register/send-otp")
async def register_send_otp(
    request: RegisterOTPRequest,
    db: Session = Depends(get_db),
):
    name = request.name.strip()
    mobile = request.mobile.strip()

    if not name or not mobile:
        raise HTTPException(400, "Name and mobile are required")

    allowed, _ = await rate_limit.hit(
        "otp_register", mobile,
        limit=RATE_LIMIT_REGISTER_OTP,
        window_seconds=RATE_LIMIT_WINDOW_SECONDS,
    )
    if not allowed:
        ttl = await rate_limit.retry_after("otp_register", mobile)
        raise HTTPException(429, f"Too many OTP requests. Retry in {ttl}s.")

    existing_user = db.query(User).filter(User.mobile == mobile).first()
    if existing_user:
        raise HTTPException(409, "Mobile number is already registered")

    otp = await otp_service.generate_otp("register", mobile)

    return {
        "success": True,
        "message": "Registration OTP generated",
        "development_otp": otp,
    }


# =========================================================
# REGISTER — VERIFY OTP
# =========================================================

class RegisterVerifyRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    mobile: str = Field(min_length=5, max_length=20)
    password: str = Field(min_length=6, max_length=128)
    otp: str = Field(min_length=6, max_length=6)


@router.post("/register/verify")
async def register_verify(
    request: RegisterVerifyRequest,
    response: Response,
    db: Session = Depends(get_db),
):
    name = request.name.strip()
    mobile = request.mobile.strip()

    allowed, _ = await rate_limit.hit(
        "otp_register_verify", mobile,
        limit=RATE_LIMIT_REGISTER_VERIFY,
        window_seconds=RATE_LIMIT_WINDOW_SECONDS,
    )
    if not allowed:
        ttl = await rate_limit.retry_after("otp_register_verify", mobile)
        raise HTTPException(429, f"Too many verification attempts. Retry in {ttl}s.")

    existing_user = db.query(User).filter(User.mobile == mobile).first()
    if existing_user:
        raise HTTPException(409, "Mobile number is already registered")

    verified = await otp_service.verify_otp("register", mobile, request.otp.strip())
    if not verified:
        raise HTTPException(400, "Invalid or expired OTP")

    username = generate_username(name=name, db=db)

    while True:
        user_id = generate_user_id()
        existing_user_id = db.query(User).filter(User.user_id == user_id).first()
        if existing_user_id is None:
            break

    new_user = User(
        username=username,
        user_id=user_id,
        name=name,
        mobile=mobile,
        password_hash=hash_password(request.password),
        profile_photo=None,
    )

    db.add(new_user)
    db.commit()
    db.refresh(new_user)

    session_token = await create_authenticated_session(db, new_user.id, response)

    return {
        "success": True,
        "message": "Account created successfully",
        "user": serialize_user(new_user),
        "session_token": session_token,
    }


# =========================================================
# PASSWORD LOGIN
# =========================================================

class LoginRequest(BaseModel):
    identifier: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=128)


@router.post("/login")
async def login(
    request: LoginRequest,
    response: Response,
    db: Session = Depends(get_db),
):
    identifier = request.identifier.strip()

    allowed, _ = await rate_limit.hit(
        "login", identifier,
        limit=RATE_LIMIT_LOGIN,
        window_seconds=RATE_LIMIT_WINDOW_SECONDS,
    )
    if not allowed:
        ttl = await rate_limit.retry_after("login", identifier)
        raise HTTPException(429, f"Too many login attempts. Retry in {ttl}s.")

    user = (
        db.query(User)
        .filter((User.username == identifier) | (User.mobile == identifier))
        .first()
    )

    if user is None or not verify_password(
        password=request.password,
        password_hash=user.password_hash,
    ):
        raise HTTPException(401, "Invalid username/mobile or password")

    if not getattr(user, "is_active", True):
        raise HTTPException(403, "This account is inactive.")

    old_sessions = (
        db.query(UserSession).filter(UserSession.user_id == user.id).all()
    )
    for old_session in old_sessions:
        await session_service.delete_session(old_session.session_token)

    db.query(UserSession).filter(UserSession.user_id == user.id).delete(
        synchronize_session=False
    )
    db.commit()

    session_token = await create_authenticated_session(db, user.id, response)

    return {
        "success": True,
        "message": "Login successful",
        "user": serialize_user(user),
        "session_token": session_token,
    }


# =========================================================
# MOBILE OTP LOGIN
# =========================================================

class MobileOTPRequest(BaseModel):
    mobile: str = Field(min_length=5, max_length=20)


@router.post("/send-otp")
async def send_otp(
    request: MobileOTPRequest,
    db: Session = Depends(get_db),
):
    mobile = request.mobile.strip()

    allowed, _ = await rate_limit.hit(
        "otp_login", mobile,
        limit=RATE_LIMIT_OTP_LOGIN,
        window_seconds=RATE_LIMIT_WINDOW_SECONDS,
    )
    if not allowed:
        ttl = await rate_limit.retry_after("otp_login", mobile)
        raise HTTPException(429, f"Too many OTP requests. Retry in {ttl}s.")

    user = db.query(User).filter(User.mobile == mobile).first()
    if user is None:
        raise HTTPException(404, "Account not found")

    otp = await otp_service.generate_otp("login", mobile)

    return {
        "success": True,
        "message": "OTP sent successfully",
        "development_otp": otp,
    }


class MobileOTPVerifyRequest(BaseModel):
    mobile: str = Field(min_length=5, max_length=20)
    otp: str = Field(min_length=6, max_length=6)


@router.post("/login/otp")
async def login_with_otp(
    request: MobileOTPVerifyRequest,
    response: Response,
    db: Session = Depends(get_db),
):
    mobile = request.mobile.strip()

    allowed, _ = await rate_limit.hit(
        "otp_login_verify", mobile,
        limit=RATE_LIMIT_OTP_LOGIN_VERIFY,
        window_seconds=RATE_LIMIT_WINDOW_SECONDS,
    )
    if not allowed:
        ttl = await rate_limit.retry_after("otp_login_verify", mobile)
        raise HTTPException(429, f"Too many verification attempts. Retry in {ttl}s.")

    verified = await otp_service.verify_otp("login", mobile, request.otp.strip())
    if not verified:
        raise HTTPException(400, "Invalid or expired OTP")

    user = db.query(User).filter(User.mobile == mobile).first()
    if user is None:
        raise HTTPException(404, "Account not found")

    if not getattr(user, "is_active", True):
        raise HTTPException(403, "This account is inactive.")

    session_token = await create_authenticated_session(db, user.id, response)

    return {
        "success": True,
        "message": "OTP login successful",
        "user": serialize_user(user),
        "session_token": session_token,
    }


# =========================================================
# CURRENT USER
# =========================================================

@router.get("/me")
async def get_current_user(
    request: Request,
    db: Session = Depends(get_db),
):
    user = await get_current_user_from_request(request, db)
    if user is None:
        raise HTTPException(401, "Not authenticated")

    return {"success": True, "user": serialize_user(user)}


# =========================================================
# LOGOUT
# =========================================================

@router.post("/logout")
async def logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    session_token = request.cookies.get(SESSION_COOKIE_NAME)

    if not session_token:
        authorization = request.headers.get("authorization", "")
        if authorization.lower().startswith("bearer "):
            session_token = authorization[7:].strip()

    if session_token:
        session = (
            db.query(UserSession)
            .filter(UserSession.session_token == session_token)
            .first()
        )
        if session:
            db.delete(session)
            db.commit()

        await session_service.delete_session(session_token)

    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        secure=SESSION_COOKIE_SECURE,
        httponly=True,
        samesite="lax",
    )

    return {"success": True, "message": "Logged out successfully"}


# =========================================================
# FORGOT PASSWORD
# =========================================================

class ForgotPasswordOTPRequest(BaseModel):
    identifier: str = Field(min_length=1, max_length=100)


@router.post("/forgot-password/send-otp")
async def forgot_password_send_otp(
    request: ForgotPasswordOTPRequest,
    db: Session = Depends(get_db),
):
    identifier = request.identifier.strip()

    allowed, _ = await rate_limit.hit(
        "otp_forgot", identifier,
        limit=RATE_LIMIT_FORGOT,
        window_seconds=RATE_LIMIT_WINDOW_SECONDS,
    )
    if not allowed:
        ttl = await rate_limit.retry_after("otp_forgot", identifier)
        raise HTTPException(429, f"Too many OTP requests. Retry in {ttl}s.")

    user = (
        db.query(User)
        .filter((User.username == identifier) | (User.mobile == identifier))
        .first()
    )
    if user is None:
        raise HTTPException(404, "Account not found")

    otp = await otp_service.generate_otp("forgot_password", user.mobile)

    return {
        "success": True,
        "message": "Password reset OTP generated",
        "development_otp": otp,
    }


class ForgotPasswordResetRequest(BaseModel):
    identifier: str = Field(min_length=1, max_length=100)
    otp: str = Field(min_length=6, max_length=6)
    new_password: str = Field(min_length=6, max_length=128)
    confirm_password: str = Field(min_length=6, max_length=128)


@router.post("/forgot-password/reset")
async def forgot_password_reset(
    request: ForgotPasswordResetRequest,
    db: Session = Depends(get_db),
):
    identifier = request.identifier.strip()

    allowed, _ = await rate_limit.hit(
        "pwd_reset", identifier,
        limit=RATE_LIMIT_PASSWORD_RESET,
        window_seconds=RATE_LIMIT_WINDOW_SECONDS,
    )
    if not allowed:
        ttl = await rate_limit.retry_after("pwd_reset", identifier)
        raise HTTPException(429, f"Too many reset attempts. Retry in {ttl}s.")

    if request.new_password != request.confirm_password:
        raise HTTPException(400, "Passwords do not match")

    user = (
        db.query(User)
        .filter((User.username == identifier) | (User.mobile == identifier))
        .first()
    )
    if user is None:
        raise HTTPException(404, "Account not found")

    verified = await otp_service.verify_otp(
        "forgot_password", user.mobile, request.otp.strip()
    )
    if not verified:
        raise HTTPException(400, "Invalid or expired OTP")

    user.password_hash = hash_password(request.new_password)

    old_sessions = (
        db.query(UserSession).filter(UserSession.user_id == user.id).all()
    )
    for old_session in old_sessions:
        await session_service.delete_session(old_session.session_token)

    db.query(UserSession).filter(UserSession.user_id == user.id).delete(
        synchronize_session=False
    )
    db.commit()

    return {"success": True, "message": "Password reset successfully"}