
# =========================================================
# USANEX — AUTHENTICATION ROUTES
# File: backend/routes/auth.py
# =========================================================

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import time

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
from ..services.redis import otp_service, rate_limit, session_service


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

SESSION_COOKIE_SECURE = (
    os.getenv("ENVIRONMENT", "development").lower() == "production"
)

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
    message = (
        f"{label} {value_ms:.1f}ms"
        f"{(' ' + extra) if extra else ''}"
    )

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

        db.query(UserSession).filter(
            UserSession.user_id == user_id
        ).delete(synchronize_session=False)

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
            .filter(
                UserSession.session_token == session_token
            )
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
            expires_at = expires_at.replace(
                tzinfo=timezone.utc
            )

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
        return (
            db.query(User)
            .filter(User.id == user_id)
            .first()
        )
    except Exception:
        db.rollback()
        raise


# =========================================================
# SESSION VALIDATION
# =========================================================

async def get_valid_session(
    db: Session,
    session_token: str | None,
):
    if not session_token:
        return None

    redis_started = time.perf_counter()

    try:
        cached_user_id = await asyncio.wait_for(
            session_service.get_session_user(session_token),
            timeout=1.5,
        )

    except asyncio.TimeoutError:
        cached_user_id = None

    except Exception:
        logger.warning(
            "Redis session lookup failed",
            exc_info=True,
        )
        cached_user_id = None

    finally:
        elapsed = (
            time.perf_counter() - redis_started
        ) * 1000

        _log_timing(
            "REDIS_SESSION_LOOKUP",
            elapsed,
            REDIS_SESSION_LOOKUP_WARN_MS,
        )

    if cached_user_id is not None:
        return {"user_id": cached_user_id}

    db_started = time.perf_counter()

    user_id, expires_at = await run_in_threadpool(
        _lookup_session_in_db,
        db,
        session_token,
    )

    elapsed = (
        time.perf_counter() - db_started
    ) * 1000

    _log_timing(
        "AUTH_TIMING db_session_lookup",
        elapsed,
        DB_SESSION_LOOKUP_WARN_MS,
    )

    if user_id is None or expires_at is None:
        try:
            await session_service.delete_session(session_token)
        except Exception:
            logger.warning(
                "Failed to delete stale Redis session",
                exc_info=True,
            )

        return None

    try:
        await session_service.cache_session(
            session_token,
            user_id,
            expires_at,
        )
    except Exception:
        logger.warning(
            "Failed to warm Redis session cache",
            exc_info=True,
        )

    return {"user_id": user_id}


# =========================================================
# CURRENT USER DEPENDENCY
# =========================================================

async def get_current_user_from_request(
    request: Request,
    db: Session = Depends(get_db),
):
    auth_started = time.perf_counter()

    session_token = request.cookies.get(
        SESSION_COOKIE_NAME
    )

    if not session_token:
        authorization = request.headers.get(
            "authorization",
            "",
        )

        if authorization.lower().startswith("bearer "):
            session_token = authorization[7:].strip()

    session = await get_valid_session(
        db=db,
        session_token=session_token,
    )

    if session is None:
        elapsed = (
            time.perf_counter() - auth_started
        ) * 1000

        _log_timing(
            "AUTH_TOTAL",
            elapsed,
            AUTH_TOTAL_WARN_MS,
            extra="result=unauthenticated",
        )

        return None

    user_lookup_started = time.perf_counter()

    user = await run_in_threadpool(
        _lookup_user_in_db,
        db,
        session["user_id"],
    )

    elapsed = (
        time.perf_counter() - user_lookup_started
    ) * 1000

    _log_timing(
        "DB_USER_LOOKUP",
        elapsed,
        DB_USER_LOOKUP_WARN_MS,
    )

    if user is not None and not getattr(
        user,
        "is_active",
        True,
    ):
        raise HTTPException(
            status_code=403,
            detail="This account is inactive.",
        )

    total_elapsed = (
        time.perf_counter() - auth_started
    ) * 1000

    _log_timing(
        "AUTH_TOTAL",
        total_elapsed,
        AUTH_TOTAL_WARN_MS,
        extra=(
            f"result={'ok' if user is not None else 'missing_user'}"
        ),
    )

    return user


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
        raise HTTPException(
            400,
            "Name and mobile are required",
        )

    allowed, _ = await rate_limit.hit(
        "otp_register",
        mobile,
        limit=RATE_LIMIT_REGISTER_OTP,
        window_seconds=RATE_LIMIT_WINDOW_SECONDS,
    )

    if not allowed:
        ttl = await rate_limit.retry_after(
            "otp_register",
            mobile,
        )

        raise HTTPException(
            429,
            f"Too many OTP requests. Retry in {ttl}s.",
        )

    existing_user = (
        db.query(User)
        .filter(User.mobile == mobile)
        .first()
    )

    user_exists = existing_user is not None

    db.rollback()

    if user_exists:
        raise HTTPException(
            409,
            "Mobile number is already registered",
        )

    otp = await otp_service.generate_otp(
        "register",
        mobile,
    )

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
        "otp_register_verify",
        mobile,
        limit=RATE_LIMIT_REGISTER_VERIFY,
        window_seconds=RATE_LIMIT_WINDOW_SECONDS,
    )

    if not allowed:
        ttl = await rate_limit.retry_after(
            "otp_register_verify",
            mobile,
        )

        raise HTTPException(
            429,
            f"Too many verification attempts. Retry in {ttl}s.",
        )

    existing_user = (
        db.query(User)
        .filter(User.mobile == mobile)
        .first()
    )

    user_exists = existing_user is not None

    db.rollback()

    if user_exists:
        raise HTTPException(
            409,
            "Mobile number is already registered",
        )

    verified = await otp_service.verify_otp(
        "register",
        mobile,
        request.otp.strip(),
    )

    if not verified:
        raise HTTPException(
            400,
            "Invalid or expired OTP",
        )

    username = generate_username(
        name=name,
        db=db,
    )

    # Release any read transaction created by username generation.
    db.rollback()

    while True:
        user_id = generate_user_id()

        existing_user_id = (
            db.query(User)
            .filter(User.user_id == user_id)
            .first()
        )

        id_exists = existing_user_id is not None

        db.rollback()

        if not id_exists:
            break

    new_user = User(
        username=username,
        user_id=user_id,
        name=name,
        mobile=mobile,
        password_hash=hash_password(request.password),
        profile_photo=None,
    )

    try:
        db.add(new_user)
        db.commit()
        db.refresh(new_user)

        new_user_id = new_user.id
        user_data = _snapshot_user(new_user)

    except Exception:
        db.rollback()
        raise

    session_token = await create_authenticated_session(
        db,
        new_user_id,
        response,
    )

    return {
        "success": True,
        "message": "Account created successfully",
        "user": user_data,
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
        "login",
        identifier,
        limit=RATE_LIMIT_LOGIN,
        window_seconds=RATE_LIMIT_WINDOW_SECONDS,
    )

    if not allowed:
        ttl = await rate_limit.retry_after(
            "login",
            identifier,
        )

        raise HTTPException(
            429,
            f"Too many login attempts. Retry in {ttl}s.",
        )

    user = (
        db.query(User)
        .filter(
            (User.username == identifier)
            | (User.mobile == identifier)
        )
        .first()
    )

    if user is None:
        db.rollback()
        raise HTTPException(
            401,
            "Invalid username/mobile or password",
        )

    password_valid = verify_password(
        password=request.password,
        password_hash=user.password_hash,
    )

    if not password_valid:
        db.rollback()
        raise HTTPException(
            401,
            "Invalid username/mobile or password",
        )

    if not getattr(user, "is_active", True):
        db.rollback()
        raise HTTPException(
            403,
            "This account is inactive.",
        )

    user_id = user.id
    user_data = _snapshot_user(user)

    db.rollback()

    old_session_tokens = await run_in_threadpool(
        _delete_old_session_rows,
        db,
        user_id,
    )

    await _invalidate_redis_sessions(old_session_tokens)

    session_token = await create_authenticated_session(
        db,
        user_id,
        response,
    )

    return {
        "success": True,
        "message": "Login successful",
        "user": user_data,
        "session_token": session_token,
    }


# =========================================================
# MOBILE OTP LOGIN — SEND OTP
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
        "otp_login",
        mobile,
        limit=RATE_LIMIT_OTP_LOGIN,
        window_seconds=RATE_LIMIT_WINDOW_SECONDS,
    )

    if not allowed:
        ttl = await rate_limit.retry_after(
            "otp_login",
            mobile,
        )

        raise HTTPException(
            429,
            f"Too many OTP requests. Retry in {ttl}s.",
        )

    user = (
        db.query(User)
        .filter(User.mobile == mobile)
        .first()
    )

    user_exists = user is not None

    db.rollback()

    if not user_exists:
        raise HTTPException(
            404,
            "Account not found",
        )

    otp = await otp_service.generate_otp(
        "login",
        mobile,
    )

    return {
        "success": True,
        "message": "OTP sent successfully",
        "development_otp": otp,
    }


# =========================================================
# MOBILE OTP LOGIN — VERIFY OTP
# =========================================================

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
        "otp_login_verify",
        mobile,
        limit=RATE_LIMIT_OTP_LOGIN_VERIFY,
        window_seconds=RATE_LIMIT_WINDOW_SECONDS,
    )

    if not allowed:
        ttl = await rate_limit.retry_after(
            "otp_login_verify",
            mobile,
        )

        raise HTTPException(
            429,
            f"Too many verification attempts. Retry in {ttl}s.",
        )

    verified = await otp_service.verify_otp(
        "login",
        mobile,
        request.otp.strip(),
    )

    if not verified:
        raise HTTPException(
            400,
            "Invalid or expired OTP",
        )

    user = (
        db.query(User)
        .filter(User.mobile == mobile)
        .first()
    )

    if user is None:
        db.rollback()
        raise HTTPException(
            404,
            "Account not found",
        )

    if not getattr(user, "is_active", True):
        db.rollback()
        raise HTTPException(
            403,
            "This account is inactive.",
        )

    user_id = user.id
    user_data = _snapshot_user(user)

    db.rollback()

    session_token = await create_authenticated_session(
        db,
        user_id,
        response,
    )

    return {
        "success": True,
        "message": "OTP login successful",
        "user": user_data,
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
    user = await get_current_user_from_request(
        request,
        db,
    )

    if user is None:
        raise HTTPException(
            401,
            "Not authenticated",
        )

    return {
        "success": True,
        "user": serialize_user(user),
    }


# =========================================================
# LOGOUT
# =========================================================

@router.post("/logout")
async def logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    session_token = request.cookies.get(
        SESSION_COOKIE_NAME
    )

    if not session_token:
        authorization = request.headers.get(
            "authorization",
            "",
        )

        if authorization.lower().startswith("bearer "):
            session_token = authorization[7:].strip()

    if session_token:
        try:
            db.query(UserSession).filter(
                UserSession.session_token == session_token
            ).delete(synchronize_session=False)

            db.commit()

        except Exception:
            db.rollback()

            logger.warning(
                "Failed to delete session row on logout",
                exc_info=True,
            )

        try:
            await session_service.delete_session(
                session_token
            )

        except Exception:
            logger.warning(
                "Failed to delete session from Redis on logout",
                exc_info=True,
            )

    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        secure=SESSION_COOKIE_SECURE,
        httponly=True,
        samesite="lax",
    )

    return {
        "success": True,
        "message": "Logged out successfully",
    }


# =========================================================
# FORGOT PASSWORD — SEND OTP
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
        "otp_forgot",
        identifier,
        limit=RATE_LIMIT_FORGOT,
        window_seconds=RATE_LIMIT_WINDOW_SECONDS,
    )

    if not allowed:
        ttl = await rate_limit.retry_after(
            "otp_forgot",
            identifier,
        )

        raise HTTPException(
            429,
            f"Too many OTP requests. Retry in {ttl}s.",
        )

    user = (
        db.query(User)
        .filter(
            (User.username == identifier)
            | (User.mobile == identifier)
        )
        .first()
    )

    mobile = user.mobile if user is not None else None

    db.rollback()

    if mobile is None:
        raise HTTPException(
            404,
            "Account not found",
        )

    otp = await otp_service.generate_otp(
        "forgot_password",
        mobile,
    )

    return {
        "success": True,
        "message": "Password reset OTP generated",
        "development_otp": otp,
    }


# =========================================================
# FORGOT PASSWORD — RESET
# =========================================================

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
        "pwd_reset",
        identifier,
        limit=RATE_LIMIT_PASSWORD_RESET,
        window_seconds=RATE_LIMIT_WINDOW_SECONDS,
    )

    if not allowed:
        ttl = await rate_limit.retry_after(
            "pwd_reset",
            identifier,
        )

        raise HTTPException(
            429,
            f"Too many reset attempts. Retry in {ttl}s.",
        )

    if request.new_password != request.confirm_password:
        raise HTTPException(
            400,
            "Passwords do not match",
        )

    user = (
        db.query(User)
        .filter(
            (User.username == identifier)
            | (User.mobile == identifier)
        )
        .first()
    )

    mobile = user.mobile if user is not None else None
    user_id = user.id if user is not None else None

    db.rollback()

    if user_id is None or mobile is None:
        raise HTTPException(
            404,
            "Account not found",
        )

    verified = await otp_service.verify_otp(
        "forgot_password",
        mobile,
        request.otp.strip(),
    )

    if not verified:
        raise HTTPException(
            400,
            "Invalid or expired OTP",
        )

    try:
        user = (
            db.query(User)
            .filter(User.id == user_id)
            .first()
        )

        if user is None:
            db.rollback()
            raise HTTPException(
                404,
                "Account not found",
            )

        user.password_hash = hash_password(
            request.new_password
        )

        old_session_tokens = [
            row[0]
            for row in (
                db.query(UserSession.session_token)
                .filter(UserSession.user_id == user_id)
                .all()
            )
        ]

        db.query(UserSession).filter(
            UserSession.user_id == user_id
        ).delete(synchronize_session=False)

        db.commit()

    except HTTPException:
        raise

    except Exception:
        db.rollback()
        raise

    # DB commit is complete. Redis invalidation happens afterward.
    await _invalidate_redis_sessions(old_session_tokens)

    return {
        "success": True,
        "message": "Password reset successfully",
    }
