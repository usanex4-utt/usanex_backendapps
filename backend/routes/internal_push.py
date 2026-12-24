
import logging
import os
import time

from fastapi import APIRouter, Header, HTTPException, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.database.database import get_db
from backend.services.fcm_service import send_push_to_user

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/internal", tags=["Internal"])
_SECRET = os.getenv("INTERNAL_PUSH_SECRET", "")


class PushBody(BaseModel):
    user_id: int
    title: str
    body: str
    data: dict


@router.post("/push")
async def internal_push(
    body: PushBody,
    x_internal_secret: str = Header(default=""),
    db: Session = Depends(get_db),
):
    started = time.monotonic()

    logger.info("[PUSH API] Request received user=%s", body.user_id)

    if not _SECRET or x_internal_secret != _SECRET:
        logger.warning("[PUSH API] Unauthorized request")
        raise HTTPException(403, "forbidden")

    logger.info("[PUSH API] Secret verified user=%s", body.user_id)

    try:
        result = await send_push_to_user(
            db=db,
            user_id=body.user_id,
            title=body.title,
            body=body.body,
            data=body.data,
        )

        logger.info(
            "[PUSH API] Completed user=%s duration=%.2fs result=%s",
            body.user_id,
            time.monotonic() - started,
            result,
        )
        return result

    except Exception:
        logger.exception("[PUSH API] Failed user=%s", body.user_id)
        raise
