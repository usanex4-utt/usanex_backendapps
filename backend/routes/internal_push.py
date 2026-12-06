# POST /api/internal/push — only reachable with secret header
from fastapi import APIRouter, Header, HTTPException, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session
from backend.database.database import get_db
from backend.services.fcm_service import send_push_to_user
import os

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
    if not _SECRET or x_internal_secret != _SECRET:
        raise HTTPException(403, "forbidden")
    return await send_push_to_user(
        db=db, user_id=body.user_id,
        title=body.title, body=body.body, data=body.data,
    )