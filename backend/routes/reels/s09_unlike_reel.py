from __future__ import annotations
from fastapi import (
    Depends,
    HTTPException,
)
from sqlalchemy.orm import Session
from ...database.database import get_db
from ...database.models import (
    User,
    Reel,
    ReelSave,
    ReelLike,
)
from .s02_serialize_reel_for_viewer import (
    create_interaction,
    ensure_reel_access,
    get_reel_or_404,
)
from .s01_configure_cloudinary import (
    get_current_user,
    invalidate_user_feed_cache,
    router,
    utc_now,
)


@router.delete("/{reel_id}/like")
async def unlike_reel(
    reel_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    reel = db.query(Reel).filter(Reel.id == reel_id).with_for_update().first()
    if reel is None:
        raise HTTPException(status_code=404, detail="Reel not found")
    ensure_reel_access(db, reel, current_user)

    existing = (
        db.query(ReelLike)
        .filter(
            ReelLike.user_id == current_user.id,
            ReelLike.reel_id == reel_id,
        )
        .first()
    )

    if existing:
        db.delete(existing)
        reel.likes_count = max(0, (reel.likes_count or 0) - 1)

        create_interaction(
            db,
            user_id=current_user.id,
            reel=reel,
            event_type="unlike",
        )

        db.commit()
        await invalidate_user_feed_cache(current_user.id)
    return {
        "success": True,
        "liked": False,
        "likes_count": reel.likes_count or 0,
    }


@router.get("/{reel_id}/liked")
def reel_like_status(
    reel_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    reel = get_reel_or_404(db, reel_id)
    ensure_reel_access(db, reel, current_user)

    liked = (
        db.query(ReelLike.id)
        .filter(
            ReelLike.user_id == current_user.id,
            ReelLike.reel_id == reel_id,
        )
        .first()
        is not None
    )
    return {
        "success": True,
        "liked": liked,
        "likes_count": reel.likes_count or 0,
    }


# =========================================================
# SAVE
# =========================================================


@router.post("/{reel_id}/save")
async def save_reel(
    reel_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    reel = get_reel_or_404(db, reel_id)
    ensure_reel_access(db, reel, current_user)

    existing = (
        db.query(ReelSave)
        .filter(
            ReelSave.user_id == current_user.id,
            ReelSave.reel_id == reel_id,
        )
        .first()
    )
    if existing:
        return {"success": True, "saved": True, "save_count": reel.save_count or 0}

    db.add(ReelSave(user_id=current_user.id, reel_id=reel_id, created_at=utc_now()))
    reel.save_count = (reel.save_count or 0) + 1
    interaction = create_interaction(
        db,
        user_id=current_user.id,
        reel=reel,
        event_type="save",
        saved=True,
    )
    db.commit()

    await invalidate_user_feed_cache(current_user.id)
    return {
        "success": True,
        "saved": True,
        "save_count": reel.save_count,
        "interaction_id": interaction.id,
    }


@router.delete("/{reel_id}/save")
async def unsave_reel(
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
    )
    if saved is None:
        return {"success": True, "saved": False, "save_count": reel.save_count or 0}

    db.delete(saved)
    reel.save_count = max(0, (reel.save_count or 0) - 1)
    interaction = create_interaction(
        db,
        user_id=current_user.id,
        reel=reel,
        event_type="unsave",
    )
    db.commit()

    await invalidate_user_feed_cache(current_user.id)
    return {
        "success": True,
        "saved": False,
        "save_count": reel.save_count,
        "interaction_id": interaction.id,
    }


@router.get("/{reel_id}/saved")
def saved_status(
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
    )
    return {"success": True, "saved": saved is not None}
