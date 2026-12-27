from __future__ import annotations
from fastapi import (
    Depends,
)
from sqlalchemy.orm import Session
from ...database.database import get_db
from ...database.models import (
    User,
    ReelSave,
    ReelLike,
    ReelInteraction,
    ReelAIFeature,
)
from .s02_serialize_reel_for_viewer import ensure_reel_access, get_reel_or_404
from .s01_configure_cloudinary import get_current_user, router


# =========================================================
# STATUS / AI STATUS
# =========================================================


@router.get("/{reel_id}/status")
def reel_status(
    reel_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    reel = get_reel_or_404(db, reel_id)
    ensure_reel_access(db, reel, current_user)

    saved = (
        db.query(ReelSave)
        .filter(
            ReelSave.user_id == current_user.id,
            ReelSave.reel_id == reel_id,
        )
        .first()
        is not None
    )
    liked = (
        db.query(ReelLike.id)
        .filter(
            ReelLike.user_id == current_user.id,
            ReelLike.reel_id == reel_id,
        )
        .first()
        is not None
    )

    interested = (
        db.query(ReelInteraction)
        .filter(
            ReelInteraction.user_id == current_user.id,
            ReelInteraction.reel_id == reel_id,
            ReelInteraction.interested.is_(True),
        )
        .first()
        is not None
    )

    not_interested = (
        db.query(ReelInteraction)
        .filter(
            ReelInteraction.user_id == current_user.id,
            ReelInteraction.reel_id == reel_id,
            ReelInteraction.not_interested.is_(True),
        )
        .first()
        is not None
    )

    return {
        "success": True,
        "reel_id": reel_id,
        "saved": saved,
        "liked": liked,
        "likes_count": int(reel.likes_count or 0),
        "interested": interested,
        "not_interested": not_interested,
    }


@router.get("/{reel_id}/ai-status")
def reel_ai_status(
    reel_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    reel = get_reel_or_404(db, reel_id)
    ensure_reel_access(db, reel, current_user)

    ai_feature = (
        db.query(ReelAIFeature)
        .filter(ReelAIFeature.reel_id == reel_id)
        .order_by(ReelAIFeature.id.desc())
        .first()
    )

    return {
        "success": True,
        "reel_id": reel_id,
        "ai_processed": bool(reel.ai_processed),
        "ai_processing_status": reel.ai_processing_status,
        "ai_category": reel.ai_category,
        "ai_confidence": reel.ai_confidence,
        "is_safe": bool(reel.is_safe),
        "ai_feature": (
            {
                "id": ai_feature.id,
                "feature_type": getattr(ai_feature, "feature_type", None),
                "feature_value": getattr(ai_feature, "feature_value", None),
            }
            if ai_feature
            else None
        ),
    }
