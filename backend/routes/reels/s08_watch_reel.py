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
    ReelLike,
    UserReelHistory,
)
from .s03_update_reel_history import normalize_optional_text, update_reel_history
from .s02_serialize_reel_for_viewer import (
    ReelDownloadPreferenceRequest,
    ReelUpdateRequest,
    WatchEventRequest,
    create_interaction,
    ensure_reel_access,
    get_reel_or_404,
    serialize_reel_for_viewer,
)
from .s01_configure_cloudinary import (
    MAX_CAPTION_LENGTH,
    MAX_HASHTAGS_LENGTH,
    get_current_user,
    invalidate_feed_cache,
    invalidate_user_feed_cache,
    router,
    utc_now,
)


# =========================================================
# WATCH
# =========================================================


@router.post("/{reel_id}/watch")
def watch_reel(
    reel_id: int,
    payload: WatchEventRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    reel = get_reel_or_404(db, reel_id)
    ensure_reel_access(db, reel, current_user)

    history = (
        db.query(UserReelHistory)
        .filter(
            UserReelHistory.user_id == current_user.id,
            UserReelHistory.reel_id == reel_id,
        )
        .first()
    )
    is_unique_view = history is None

    reel.views_count = (reel.views_count or 0) + 1
    if is_unique_view:
        reel.unique_views_count = (reel.unique_views_count or 0) + 1
    if payload.completed:
        reel.completed_views_count = (reel.completed_views_count or 0) + 1

    replay_increment = 0
    if payload.replayed:
        replay_increment = max(1, payload.replay_count)
        reel.replay_count = (reel.replay_count or 0) + replay_increment

    update_reel_history(
        db,
        current_user.id,
        reel,
        payload.watch_time,
        payload.watch_percentage,
        payload.completed,
        replay_increment,
    )

    interaction = create_interaction(
        db,
        user_id=current_user.id,
        reel=reel,
        event_type="replay"
        if payload.replayed
        else ("complete" if payload.completed else "watch"),
        session_id=payload.session_id,
        feed_position=payload.feed_position,
        source=payload.source,
        watch_time=payload.watch_time,
        watch_percentage=payload.watch_percentage,
        completed=payload.completed,
        replayed=payload.replayed,
        replay_count=replay_increment,
    )
    db.commit()

    return {
        "success": True,
        "interaction_id": interaction.id,
        "is_unique_view": is_unique_view,
        "views_count": reel.views_count,
        "unique_views_count": reel.unique_views_count,
        "completed_views_count": reel.completed_views_count,
        "replay_count": reel.replay_count,
    }


# =========================================================
# EDIT REEL METADATA
# =========================================================


@router.patch("/{reel_id}")
async def update_my_reel(
    reel_id: int,
    payload: ReelUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    reel = db.query(Reel).filter(Reel.id == reel_id).with_for_update().first()

    if reel is None:
        raise HTTPException(status_code=404, detail="Reel not found")
    if reel.user_id != current_user.id:
        raise HTTPException(
            status_code=403,
            detail="You can edit only your own Reel",
        )

    if reel.status in {"deleting", "deleted"} or reel.visibility in {
        "deleting",
        "deleted",
    }:
        raise HTTPException(status_code=404, detail="Reel not found")

    updates = payload.dict(exclude_unset=True)

    if not updates:
        raise HTTPException(
            status_code=400,
            detail="No changes provided",
        )

    allowed_fields = {"caption", "hashtags", "category", "language"}
    for field, value in updates.items():
        if field not in allowed_fields:
            continue
        if field == "caption":
            value = normalize_optional_text(value, MAX_CAPTION_LENGTH)
        elif field == "hashtags":
            value = normalize_optional_text(value, MAX_HASHTAGS_LENGTH)
        elif field == "category":
            value = normalize_optional_text(value, 100)
        elif field == "language":
            value = normalize_optional_text(value, 50)

        setattr(reel, field, value)
    reel.updated_at = utc_now()
    try:
        db.commit()
        db.refresh(reel)
    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Could not update Reel",
        )

    await invalidate_feed_cache()
    return {
        "success": True,
        "message": "Reel updated successfully",
        "reel": serialize_reel_for_viewer(db, reel, current_user.id),
    }


# =========================================================
# UPDATE REEL DOWNLOAD PREFERENCE
# =========================================================


@router.patch("/{reel_id}/download-preference")
async def update_reel_download_preference(
    reel_id: int,
    payload: ReelDownloadPreferenceRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    reel = db.query(Reel).filter(Reel.id == reel_id).with_for_update().first()

    if reel is None:
        raise HTTPException(status_code=404, detail="Reel not found")
    if reel.user_id != current_user.id:
        raise HTTPException(
            status_code=403,
            detail="You can change download settings only for your own Reel",
        )

    if reel.status in {"deleting", "deleted"} or reel.visibility in {
        "deleting",
        "deleted",
    }:
        raise HTTPException(status_code=404, detail="Reel not found")

    reel.disable_download = payload.disable_download
    reel.updated_at = utc_now()

    try:
        db.commit()
        db.refresh(reel)
    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Could not update Reel download preference",
        )

    await invalidate_feed_cache()
    return {
        "success": True,
        "reel_id": reel.id,
        "disable_download": reel.disable_download,
    }


# =========================================================
# LIKE / UNLIKE
# =========================================================


@router.post("/{reel_id}/like")
async def like_reel(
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
        return {
            "success": True,
            "liked": True,
            "likes_count": reel.likes_count or 0,
        }

    db.add(
        ReelLike(
            user_id=current_user.id,
            reel_id=reel_id,
            created_at=utc_now(),
        )
    )
    reel.likes_count = (reel.likes_count or 0) + 1

    interaction = create_interaction(
        db,
        user_id=current_user.id,
        reel=reel,
        event_type="like",
    )

    db.commit()
    await invalidate_user_feed_cache(current_user.id)

    return {
        "success": True,
        "liked": True,
        "likes_count": reel.likes_count,
        "interaction_id": interaction.id,
    }
