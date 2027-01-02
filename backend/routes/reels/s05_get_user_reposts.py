from __future__ import annotations
from fastapi import (
    Depends,
    HTTPException,
    Query,
)
from sqlalchemy.orm import Session, aliased
from sqlalchemy import or_
from ...database.database import get_db
from ...database.models import (
    User,
    Reel,
    ReelSave,
    ReelRepost,
    ReelLike,
)
from ...services.access_control import (
    can_view_profile_content,
    PRIVATE_CONTENT_MESSAGE,
)
from ...services.job_producer import (
    enqueue_thumbnail_batch,
)
from .s01_configure_cloudinary import (
    MAX_REEL_LIST_LIMIT,
    get_current_user,
    router,
    serialize_user,
)
from .s03_update_reel_history import _repost_profile_access
from .s02_serialize_reel_for_viewer import (
    enrich_reels_for_viewer,
    serialize_reel_for_viewer,
)


# =========================================================
# USER REPOSTS / PROFILE REPOSTS
# =========================================================


@router.get("/user/{user_id}/reposts")
def get_user_reposts(
    user_id: str,
    limit: int = Query(50, ge=1, le=MAX_REEL_LIST_LIMIT),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    profile_user = db.query(User).filter(User.user_id == user_id).first()

    if profile_user is None:
        raise HTTPException(
            status_code=404,
            detail="User not found",
        )

    if not can_view_profile_content(db, current_user, profile_user):
        raise HTTPException(
            status_code=403,
            detail=PRIVATE_CONTENT_MESSAGE,
        )

    OriginalCreator = aliased(User)
    rows = (
        db.query(ReelRepost, Reel, OriginalCreator)
        .join(
            Reel,
            Reel.id == ReelRepost.reel_id,
        )
        .join(
            OriginalCreator,
            OriginalCreator.id == Reel.user_id,
        )
        .filter(
            ReelRepost.user_id == profile_user.id,
            Reel.status == "published",
            Reel.visibility == "public",
            Reel.is_safe.is_(True),
            _repost_profile_access(
                OriginalCreator.id,
                OriginalCreator.is_private,
                current_user.id,
            ),
        )
        .order_by(
            ReelRepost.created_at.desc(),
            ReelRepost.id.desc(),
        )
        .offset(offset)
        .limit(limit)
        .all()
    )

    reposts = []
    for repost, reel, original_creator in rows:
        reel_data = serialize_reel_for_viewer(
            db,
            reel,
            current_user.id,
            original_creator,
        )

        reel_data["is_repost"] = True
        reel_data["reposted_at"] = (
            repost.created_at.isoformat() if repost.created_at else None
        )
        reel_data["reposted_by"] = serialize_user(profile_user)

        reposts.append(reel_data)
    return {
        "success": True,
        "reposts": reposts,
        "count": len(reposts),
        "limit": limit,
        "offset": offset,
        "owner": serialize_user(profile_user),
    }


@router.get("/me/saved")
def get_saved_reels(
    limit: int = Query(50, ge=1, le=MAX_REEL_LIST_LIMIT),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    rows = (
        db.query(ReelSave)
        .join(Reel, Reel.id == ReelSave.reel_id)
        .filter(
            ReelSave.user_id == current_user.id,
            Reel.status.notin_(["deleting", "deleted"]),
            Reel.visibility.notin_(["deleting", "deleted"]),
        )
        .order_by(ReelSave.created_at.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )

    reel_ids = [row.reel_id for row in rows]
    reels_db: list[Reel] = []
    if reel_ids:
        reels_map = {
            r.id: r for r in db.query(Reel).filter(Reel.id.in_(reel_ids)).all()
        }
        reels_db = [reels_map[rid] for rid in reel_ids if rid in reels_map]

    reels = enrich_reels_for_viewer(db, reels_db, current_user.id)
    return {"success": True, "reels": reels, "count": len(reels)}


# =========================================================
# THUMBNAIL BACKFILL
# =========================================================


@router.get("/me/liked")
def get_liked_reels(
    limit: int = Query(50, ge=1, le=MAX_REEL_LIST_LIMIT),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    rows = (
        db.query(Reel)
        .join(ReelLike, ReelLike.reel_id == Reel.id)
        .filter(
            ReelLike.user_id == current_user.id,
            Reel.status == "published",
            Reel.visibility.notin_(["deleting", "deleted"]),
        )
        .order_by(ReelLike.created_at.desc(), ReelLike.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    reels = enrich_reels_for_viewer(db, rows, current_user.id)
    return {"success": True, "reels": reels, "count": len(reels)}


@router.post("/me/thumbnails/backfill")
async def backfill_my_reel_thumbnails(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Queue one thumbnail job for each of the signed-in user's reels missing one."""
    reels = (
        db.query(Reel)
        .filter(
            Reel.user_id == current_user.id,
            or_(Reel.thumbnail_url.is_(None), Reel.thumbnail_url == ""),
            Reel.video_url.isnot(None),
            Reel.video_url != "",
            ~Reel.status.in_(["deleting", "deleted"]),
        )
        .order_by(Reel.id.asc())
        .limit(100)
        .all()
    )

    queued = 0
    skipped = []
    for reel in reels:
        if await enqueue_thumbnail_batch(reel.id, reel.video_url):
            queued += 1
        else:
            skipped.append(reel.id)

    return {
        "success": True,
        "found": len(reels),
        "queued": queued,
        "skipped_ids": skipped,
        "message": "Thumbnail jobs queued; thumbnails will save automatically when processing completes.",
    }
