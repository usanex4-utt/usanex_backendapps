from __future__ import annotations
from fastapi import Depends, HTTPException, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from ...database.database import get_db
from ...database.models import User
from ...services.auth_service import (
    generate_user_id,
    generate_username,
    hash_password,
    verify_password,
)
from ...services.redis import otp_service, rate_limit
from .s01_utc_now import (
    RATE_LIMIT_LOGIN,
    RATE_LIMIT_OTP_LOGIN,
    RATE_LIMIT_REGISTER_VERIFY,
    RATE_LIMIT_WINDOW_SECONDS,
    _delete_old_session_rows,
    _invalidate_redis_sessions,
    _snapshot_user,
    create_authenticated_session,
    router,
)
from .s02_get_valid_session import RegisterVerifyRequest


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

    existing_user = db.query(User).filter(User.mobile == mobile).first()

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

        existing_user_id = db.query(User).filter(User.user_id == user_id).first()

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
        .filter((User.username == identifier) | (User.mobile == identifier))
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

    user = db.query(User).filter(User.mobile == mobile).first()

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
