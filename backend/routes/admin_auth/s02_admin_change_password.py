from __future__ import annotations
from typing import Optional
from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session
from backend.core.redis_client import get_redis
from backend.database.admin_models import AdminUser
from backend.database.database import get_db
from backend.schemas.admin_dash import (
    AdminChangePasswordRequest,
    AdminForgotPasswordRequest,
    AdminMessageResponse,
    AdminOTPMessageResponse,
    AdminResetPasswordRequest,
)
from backend.services import admin_auth_service as svc
from .s01_client_ip import (
    _IS_PROD,
    _client_ip,
    _rate_limit,
    get_current_admin,
    logger,
    router,
)


# =========================================================
# CHANGE PASSWORD
# =========================================================


@router.post("/change-password", response_model=AdminMessageResponse)
async def admin_change_password(
    payload: AdminChangePasswordRequest,
    request: Request,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    await _rate_limit(request, "admin_change_pw", limit=10, window=3600)

    if not svc.authenticate_admin(db, admin.mobile_number, payload.current_password):
        raise HTTPException(status_code=400, detail="Current password is incorrect")

    svc.set_admin_password(db, admin, payload.new_password)
    svc.revoke_all_admin_sessions(db, admin.id)

    return AdminMessageResponse(detail="Password changed. Please log in again.")


# =========================================================
# FORGOT PASSWORD
# =========================================================


@router.post("/forgot-password", response_model=AdminOTPMessageResponse)
async def admin_forgot_password(
    payload: AdminForgotPasswordRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    await _rate_limit(request, "admin_forgot_pw", limit=20, window=3600)

    admin = svc.get_admin_by_mobile(db, payload.mobile_number)

    otp: Optional[str] = None
    if admin is not None and admin.is_active:
        otp = svc.create_admin_otp(db, admin.mobile_number, svc.OTP_PURPOSE_RESET)
        logger.info("[ADMIN FORGOT PW] %s: %s", admin.mobile_number, otp)

    return AdminOTPMessageResponse(
        detail=(
            "Reset code generated. Enter the code shown to continue."
            if otp
            else "If the mobile number exists, a reset code has been sent."
        ),
        otp=otp,  # DEV ONLY
    )


# =========================================================
# RESET PASSWORD
# =========================================================


@router.post("/reset-password", response_model=AdminMessageResponse)
async def admin_reset_password(
    payload: AdminResetPasswordRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    await _rate_limit(request, "admin_reset_pw", limit=20, window=3600)

    admin = svc.get_admin_by_mobile(db, payload.mobile_number)
    if admin is None or not admin.is_active:
        raise HTTPException(status_code=400, detail="Invalid or expired OTP")

    ok = svc.verify_admin_otp(
        db, admin.mobile_number, payload.otp, svc.OTP_PURPOSE_RESET
    )
    if not ok:
        raise HTTPException(status_code=400, detail="Invalid or expired OTP")

    svc.set_admin_password(db, admin, payload.new_password)
    svc.revoke_all_admin_sessions(db, admin.id)

    return AdminMessageResponse(detail="Password reset successful. Please log in.")


# =========================================================
# DEV-ONLY: CLEAR RATE LIMIT COUNTERS FOR CALLING IP
# =========================================================


@router.post(
    "/__dev__/clear-ratelimit",
    include_in_schema=False,
    response_model=AdminMessageResponse,
)
async def dev_clear_ratelimit(request: Request):
    """
    Nuke every rate-limit key for this client's IP.

    Only available when ENVIRONMENT != production; returns 404 otherwise
    so it does not exist in prod.
    """
    if _IS_PROD:
        raise HTTPException(status_code=404, detail="Not found")

    actions = (
        "admin_register",
        "admin_login",
        "admin_verify_otp",
        "admin_resend_otp",
        "admin_forgot_pw",
        "admin_reset_pw",
        "admin_change_pw",
    )
    ip = _client_ip(request)
    cleared = 0

    try:
        r = get_redis()
        for action in actions:
            for pattern in (
                f"usanex:rate:*{action}*{ip}*",
                f"usanex:rate:{action}:{ip}",
                f"usanex:rate:{action}:*",
            ):
                keys = await r.keys(pattern)
                if keys:
                    await r.delete(*keys)
                    cleared += len(keys)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Redis error: {exc}")

    return AdminMessageResponse(detail=f"Cleared {cleared} rate-limit key(s) for {ip}.")
