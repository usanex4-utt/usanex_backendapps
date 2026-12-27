from __future__ import annotations
from fastapi import Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from ...database.database import get_db
from ...database.models import User, UserSession
from ...services.redis import otp_service, rate_limit, session_service
from .s01_utc_now import (
    RATE_LIMIT_FORGOT,
    RATE_LIMIT_OTP_LOGIN_VERIFY,
    RATE_LIMIT_WINDOW_SECONDS,
    SESSION_COOKIE_NAME,
    SESSION_COOKIE_SECURE,
    _snapshot_user,
    create_authenticated_session,
    logger,
    router,
    serialize_user,
)
from .s03_register_verify import MobileOTPVerifyRequest
from .s02_get_valid_session import get_current_user_from_request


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

    user = db.query(User).filter(User.mobile == mobile).first()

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
    session_token = request.cookies.get(SESSION_COOKIE_NAME)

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
            await session_service.delete_session(session_token)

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
        .filter((User.username == identifier) | (User.mobile == identifier))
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
