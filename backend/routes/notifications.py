
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from sqlalchemy.exc import SQLAlchemyError

from ..database.database import get_db
from ..database.models import UserDeviceToken
from .auth import get_current_user_from_request

router = APIRouter(
    prefix="/api/notifications",
    tags=["Notifications"]
)


class TokenRegistration(BaseModel):
    fcm_token: str = Field(..., min_length=10)
    device_type: str = Field(default="android")


@router.post("/register-token")
async def register_token(
    payload: TokenRegistration,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user_from_request)
):
    try:
        existing = (
            db.query(UserDeviceToken)
            .filter(
                UserDeviceToken.fcm_token == payload.fcm_token
            )
            .first()
        )

        if existing:
            existing.user_id = current_user.id
            existing.device_type = payload.device_type
        else:
            new_token = UserDeviceToken(
                user_id=current_user.id,
                fcm_token=payload.fcm_token,
                device_type=payload.device_type
            )

            db.add(new_token)

        db.commit()

        return {
            "success": True,
            "message": "Push notification token registered successfully"
        }

    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Unable to register notification token"
        )


@router.delete("/remove-token")
async def remove_token(
    payload: TokenRegistration,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user_from_request)
):
    try:
        token = (
            db.query(UserDeviceToken)
            .filter(
                UserDeviceToken.fcm_token == payload.fcm_token,
                UserDeviceToken.user_id == current_user.id
            )
            .first()
        )

        if token:
            db.delete(token)
            db.commit()

        return {
            "success": True,
            "message": "Token removed successfully"
        }

    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Unable to remove notification token"
        )
