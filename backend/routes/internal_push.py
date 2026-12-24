
from __future__ import annotations

import logging
import os
import time
import hmac
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.database.database import get_db
from backend.services.fcm_service import send_push_to_user

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/internal", tags=["Internal"])

_SECRET = os.getenv("INTERNAL_PUSH_SECRET", "").strip()


class PushBody(BaseModel):
    user_id: int = Field(gt=0)
    title: str = Field(default="USANEX", max_length=200)
    body: str = Field(default="", max_length=2000)
    data: dict[str, Any] = Field(default_factory=dict)


@router.post("/push")
async def internal_push(
    body: PushBody,
    x_internal_secret: str = Header(default=""),
    db: Session = Depends(get_db),
):
    started = time.monotonic()

    logger.info("[PUSH API] Request received user=%s", body.user_id)

    # 1. Verify internal secret
    if not _SECRET or not hmac.compare_digest(
        x_internal_secret, _SECRET
    ):
        logger.warning(
            "[PUSH API] Unauthorized request user=%s",
            body.user_id,
        )
        raise HTTPException(status_code=403, detail="Forbidden")

    logger.info("[PUSH API] Secret verified user=%s", body.user_id)

    # 2. Send push to all registered devices
    try:
        result = await send_push_to_user(
            db=db,
            user_id=body.user_id,
            title=body.title,
            body=body.body,
            data=body.data,
        )

    except Exception:
        logger.exception(
            "[PUSH API] FCM service exception user=%s",
            body.user_id,
        )
        raise HTTPException(
            status_code=502,
            detail="Push service failed",
        )

    duration = time.monotonic() - started

    success_count = int(result.get("success_count", 0) or 0)
    failure_count = int(result.get("failure_count", 0) or 0)
    removed_tokens = int(result.get("removed_tokens", 0) or 0)

    logger.info(
        "[PUSH API] Completed user=%s duration=%.2fs "
        "success=%s failure=%s removed=%s",
        body.user_id,
        duration,
        success_count,
        failure_count,
        removed_tokens,
    )

    # 3. Handle missing tokens
    if result.get("message") == "No registered device tokens":
        raise HTTPException(
            status_code=404,
            detail="No registered device tokens",
        )

    # 4. Handle Firebase initialization failure
    if result.get("message") == "Firebase not initialized":
        raise HTTPException(
            status_code=503,
            detail="Firebase not initialized",
        )

    # 5. Handle complete FCM delivery failure
    if success_count == 0:
        logger.error(
            "[PUSH API] FCM delivery failed user=%s",
            body.user_id,
        )
        raise HTTPException(
            status_code=502,
            detail={
                "message": result.get(
                    "message", "FCM delivery failed"
                ),
                "success_count": success_count,
                "failure_count": failure_count,
                "removed_tokens": removed_tokens,
            },
        )

    # 6. At least one device accepted the message
    return {
        "success": True,
        "message": "FCM accepted push notification",
        "user_id": body.user_id,
        "success_count": success_count,
        "failure_count": failure_count,
        "removed_tokens": removed_tokens,
        "duration_seconds": round(duration, 3),
    }
