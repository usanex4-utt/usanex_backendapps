from __future__ import annotations
from fastapi import Depends, HTTPException
from sqlalchemy.orm import Session
from ...database.database import get_db
from ...database.models import User, UserSession
from ...services.auth_service import (
    hash_password,
)
from ...services.redis import otp_service, rate_limit
from .s04_login_with_otp import ForgotPasswordResetRequest
from .s01_utc_now import (
    RATE_LIMIT_PASSWORD_RESET,
    RATE_LIMIT_WINDOW_SECONDS,
    _invalidate_redis_sessions,
    router,
)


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
        .filter((User.username == identifier) | (User.mobile == identifier))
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
        user = db.query(User).filter(User.id == user_id).first()

        if user is None:
            db.rollback()
            raise HTTPException(
                404,
                "Account not found",
            )

        user.password_hash = hash_password(request.new_password)

        old_session_tokens = [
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
