
from typing import Literal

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


# =========================================================
# TOKEN REGISTRATION SCHEMA
# =========================================================

class TokenRegistration(BaseModel):
    fcm_token: str = Field(
        ...,
        min_length=10,
        max_length=512
    )

    device_type: Literal["web", "android", "ios"] = "android"


# =========================================================
# REGISTER FCM TOKEN
# =========================================================

@router.post("/register-token")
async def register_token(
    payload: TokenRegistration,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user_from_request)
):
    try:
        token_value = payload.fcm_token.strip()

        if not token_value:
            raise HTTPException(
                status_code=400,
                detail="FCM token cannot be empty"
            )

        existing = (
            db.query(UserDeviceToken)
            .filter(
                UserDeviceToken.fcm_token == token_value
            )
            .first()
        )

        if existing:
            # Update existing token instead of inserting duplicate.
            existing.user_id = current_user.id
            existing.device_type = payload.device_type

        else:
            new_token = UserDeviceToken(
                user_id=current_user.id,
                fcm_token=token_value,
                device_type=payload.device_type
            )

            db.add(new_token)

        db.commit()

        return {
            "success": True,
            "message": "Push notification token registered successfully",
            "device_type": payload.device_type
        }

    except HTTPException:
        db.rollback()
        raise

    except SQLAlchemyError:
        db.rollback()

        raise HTTPException(
            status_code=500,
            detail="Unable to register notification token"
        )

    except Exception:
        db.rollback()

        raise HTTPException(
            status_code=500,
            detail="Unexpected error while registering notification token"
        )


# =========================================================
# REMOVE FCM TOKEN
# =========================================================

@router.delete("/remove-token")
async def remove_token(
    payload: TokenRegistration,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user_from_request)
):
    try:
        token_value = payload.fcm_token.strip()

        token = (
            db.query(UserDeviceToken)
            .filter(
                UserDeviceToken.fcm_token == token_value,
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

        return {
            "success": True,
            "message": "Token not found or already removed"
        }

    except SQLAlchemyError:
        db.rollback()

        raise HTTPException(
            status_code=500,
            detail="Unable to remove notification token"
        )

    except Exception:
        db.rollback()

        raise HTTPException(
            status_code=500,
            detail="Unexpected error while removing notification token"
        )
