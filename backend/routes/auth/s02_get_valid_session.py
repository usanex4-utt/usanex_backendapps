from __future__ import annotations
import asyncio
import time
from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from ...database.database import get_db
from ...database.models import User
from ...services.redis import otp_service, rate_limit, session_service
from .s01_utc_now import (
    AUTH_TOTAL_WARN_MS,
    DB_SESSION_LOOKUP_WARN_MS,
    DB_USER_LOOKUP_WARN_MS,
    RATE_LIMIT_REGISTER_OTP,
    RATE_LIMIT_WINDOW_SECONDS,
    REDIS_SESSION_LOOKUP_WARN_MS,
    SESSION_COOKIE_NAME,
    _log_timing,
    _lookup_session_in_db,
    _lookup_user_in_db,
    logger,
    router,
)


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
        elapsed = (time.perf_counter() - redis_started) * 1000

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

    elapsed = (time.perf_counter() - db_started) * 1000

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

    session_token = request.cookies.get(SESSION_COOKIE_NAME)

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
        elapsed = (time.perf_counter() - auth_started) * 1000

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

    elapsed = (time.perf_counter() - user_lookup_started) * 1000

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

    total_elapsed = (time.perf_counter() - auth_started) * 1000

    _log_timing(
        "AUTH_TOTAL",
        total_elapsed,
        AUTH_TOTAL_WARN_MS,
        extra=(f"result={'ok' if user is not None else 'missing_user'}"),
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

    existing_user = db.query(User).filter(User.mobile == mobile).first()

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
