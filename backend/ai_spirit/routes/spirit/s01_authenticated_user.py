from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session
from backend.database.database import get_db
from backend.database.models import UserConnection
from backend.routes.auth import get_current_user_from_request
from backend.ai_spirit.models import (
    AiSpirit,
    AiSpiritConsent,
    AiSpiritProfile,
)
from backend.ai_spirit.schemas.spirit import (
    ConsentRequest,
    SpiritSettingsUpdate,
)
import logging


logger = logging.getLogger(__package__)


router = APIRouter(prefix="/api/ai-spirit", tags=["AI Spirit"])


# --------------------------------------------------
# AUTHENTICATION
# --------------------------------------------------


async def authenticated_user(
    request: Request,
    db: Session = Depends(get_db),
):
    user = await get_current_user_from_request(request, db)

    if user is None:
        raise HTTPException(
            status_code=401,
            detail="Not authenticated.",
        )

    return user


# --------------------------------------------------
# CONNECTION CHECK
# --------------------------------------------------


def require_connection(db: Session, a: int, b: int):
    if a == b:
        raise HTTPException(
            status_code=400,
            detail="You cannot chat with your own AI Spirit.",
        )

    connection = (
        db.query(UserConnection)
        .filter(
            UserConnection.status == "connected",
            or_(
                and_(
                    UserConnection.user_one_id == a,
                    UserConnection.user_two_id == b,
                ),
                and_(
                    UserConnection.user_one_id == b,
                    UserConnection.user_two_id == a,
                ),
            ),
        )
        .first()
    )

    if not connection:
        raise HTTPException(
            status_code=403,
            detail="An accepted USANEX connection is required.",
        )

    return connection


# --------------------------------------------------
# CONSENT / REVOKE CONSENT
# --------------------------------------------------


@router.post("/consent")
async def set_consent(
    body: ConsentRequest,
    user=Depends(authenticated_user),
    db: Session = Depends(get_db),
):
    row = db.query(AiSpiritConsent).filter(AiSpiritConsent.owner_id == user.id).first()

    if not row:
        row = AiSpiritConsent(owner_id=user.id)
        db.add(row)

    row.learning_enabled = body.learning_enabled
    row.allow_connected_users = (
        body.allow_connected_users if body.learning_enabled else False
    )

    if body.learning_enabled:
        row.accepted_at = datetime.utcnow()
        row.revoked_at = None
    else:
        row.revoked_at = datetime.utcnow()

        # Immediately disable access to connected users.
        spirit = db.query(AiSpirit).filter(AiSpirit.owner_id == user.id).first()

        if spirit:
            spirit.enabled = False
            spirit.manually_available = False

    db.commit()

    return {
        "success": True,
        "learning_enabled": row.learning_enabled,
        "allow_connected_users": row.allow_connected_users,
        "revoked_at": row.revoked_at,
    }


# --------------------------------------------------
# ENABLE AI SPIRIT
# --------------------------------------------------


@router.post("/enable")
async def enable_spirit(
    user=Depends(authenticated_user),
    db: Session = Depends(get_db),
):
    consent = (
        db.query(AiSpiritConsent)
        .filter(
            AiSpiritConsent.owner_id == user.id,
            AiSpiritConsent.learning_enabled.is_(True),
            AiSpiritConsent.revoked_at.is_(None),
        )
        .first()
    )

    if not consent:
        raise HTTPException(
            status_code=400,
            detail="Give AI Spirit learning consent first.",
        )

    spirit = db.query(AiSpirit).filter(AiSpirit.owner_id == user.id).first()

    if not spirit:
        spirit = AiSpirit(owner_id=user.id)
        db.add(spirit)

    spirit.enabled = True

    db.commit()

    return {
        "success": True,
        "enabled": True,
        "availability_mode": spirit.availability_mode,
    }


# --------------------------------------------------
# DISABLE AI SPIRIT
# --------------------------------------------------


@router.post("/disable")
async def disable_spirit(
    user=Depends(authenticated_user),
    db: Session = Depends(get_db),
):
    spirit = db.query(AiSpirit).filter(AiSpirit.owner_id == user.id).first()

    if spirit:
        spirit.enabled = False
        spirit.manually_available = False
        db.commit()

    return {
        "success": True,
        "enabled": False,
    }


# --------------------------------------------------
# GET SETTINGS
# --------------------------------------------------


@router.get("/settings")
async def get_settings(
    user=Depends(authenticated_user),
    db: Session = Depends(get_db),
):
    spirit = db.query(AiSpirit).filter(AiSpirit.owner_id == user.id).first()

    consent = (
        db.query(AiSpiritConsent).filter(AiSpiritConsent.owner_id == user.id).first()
    )

    return {
        "enabled": bool(spirit and spirit.enabled),
        "availability_mode": (spirit.availability_mode if spirit else "offline_only"),
        "manually_available": bool(spirit and spirit.manually_available),
        "learning_enabled": bool(
            consent and consent.learning_enabled and not consent.revoked_at
        ),
        "allow_connected_users": bool(
            consent
            and consent.learning_enabled
            and not consent.revoked_at
            and consent.allow_connected_users
        ),
    }


# --------------------------------------------------
# UPDATE SETTINGS
# --------------------------------------------------


@router.put("/settings")
async def update_settings(
    body: SpiritSettingsUpdate,
    user=Depends(authenticated_user),
    db: Session = Depends(get_db),
):
    spirit = db.query(AiSpirit).filter(AiSpirit.owner_id == user.id).first()

    if not spirit:
        spirit = AiSpirit(owner_id=user.id)
        db.add(spirit)

    if body.enabled is True:
        consent = (
            db.query(AiSpiritConsent)
            .filter(
                AiSpiritConsent.owner_id == user.id,
                AiSpiritConsent.learning_enabled.is_(True),
                AiSpiritConsent.revoked_at.is_(None),
            )
            .first()
        )

        if not consent:
            raise HTTPException(
                status_code=400,
                detail="Learning consent is required.",
            )

    if body.enabled is not None:
        spirit.enabled = body.enabled

        if not body.enabled:
            spirit.manually_available = False

    if body.availability_mode is not None:
        spirit.availability_mode = body.availability_mode

    if body.manually_available is not None:
        if body.manually_available and not spirit.enabled:
            raise HTTPException(
                status_code=400,
                detail="Enable AI Spirit before making it manually available.",
            )

        if body.manually_available:
            consent = (
                db.query(AiSpiritConsent)
                .filter(
                    AiSpiritConsent.owner_id == user.id,
                    AiSpiritConsent.learning_enabled.is_(True),
                    AiSpiritConsent.revoked_at.is_(None),
                )
                .first()
            )

            if not consent:
                raise HTTPException(
                    status_code=400,
                    detail="Learning consent is required.",
                )

        spirit.manually_available = body.manually_available

    db.commit()

    return {
        "success": True,
        "enabled": spirit.enabled,
        "availability_mode": spirit.availability_mode,
        "manually_available": spirit.manually_available,
    }


# --------------------------------------------------
# GET OWNER PROFILE
# --------------------------------------------------


@router.get("/profile")
async def get_profile(
    user=Depends(authenticated_user),
    db: Session = Depends(get_db),
):
    profile = (
        db.query(AiSpiritProfile).filter(AiSpiritProfile.owner_id == user.id).first()
    )

    return {
        "language": profile.language if profile else None,
        "tone": profile.tone if profile else None,
        "style_summary": profile.style_summary if profile else None,
        "profile_data": profile.profile_data if profile else {},
        "source_message_count": (profile.source_message_count if profile else 0),
    }
