from __future__ import annotations
from fastapi import (
    Depends,
    HTTPException,
    Query,
)
from sqlalchemy.orm import Session, aliased
from sqlalchemy import func
from ...database.database import get_db
from ...database.models import (
    User,
    Reel,
    ReelRepost,
    UserFollow,
)
from ...services.access_control import (
    can_view_profile_content,
    PRIVATE_CONTENT_MESSAGE,
)
from .s01_configure_cloudinary import (
    MAX_REEL_LIST_LIMIT,
    get_current_user,
    invalidate_feed_cache,
    router,
    serialize_user,
    utc_now,
)
from .s03_update_reel_history import _repost_profile_access
from .s02_serialize_reel_for_viewer import (
    enrich_reels_for_viewer,
    ensure_reel_access,
    serialize_reel_for_viewer,
)


@router.get("/feed/reposts")
def get_following_reposts_feed(
    limit: int = Query(10, ge=1, le=50),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    Reposter = aliased(User)
    OriginalCreator = aliased(User)

    rows = (
        db.query(ReelRepost, Reel, Reposter, OriginalCreator)
        .join(
            Reel,
            Reel.id == ReelRepost.reel_id,
        )
        .join(
            Reposter,
            Reposter.id == ReelRepost.user_id,
        )
        .join(
            OriginalCreator,
            OriginalCreator.id == Reel.user_id,
        )
        .join(
            UserFollow,
            UserFollow.following_id == ReelRepost.user_id,
        )
        .filter(
            UserFollow.follower_id == current_user.id,
            Reel.status == "published",
            Reel.visibility == "public",
            Reel.is_safe.is_(True),
            _repost_profile_access(
                Reposter.id,
                Reposter.is_private,
                current_user.id,
            ),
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

    for repost, reel, reposter, original_creator in rows:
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
        reel_data["reposted_by"] = serialize_user(reposter)

        reposts.append(reel_data)
    return {
        "success": True,
        "reposts": reposts,
        "count": len(reposts),
        "limit": limit,
        "offset": offset,
    }


# =========================================================
# LIST ENDPOINTS
# =========================================================


@router.get("/me/list")
def get_my_reels(
    limit: int = Query(50, ge=1, le=MAX_REEL_LIST_LIMIT),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    reels_db = (
        db.query(Reel)
        .filter(
            Reel.user_id == current_user.id,
            Reel.status.notin_(["deleting", "deleted"]),
            Reel.visibility.notin_(["deleting", "deleted"]),
        )
        .order_by(Reel.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )

    reels = enrich_reels_for_viewer(db, reels_db, current_user.id)
    return {
        "success": True,
        "reels": reels,
        "count": len(reels),
        "owner": serialize_user(current_user),
    }


# =========================================================
# REPOST / UNDO REPOST
# =========================================================


@router.post("/{reel_id}/repost")
async def toggle_reel_repost(
    reel_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    reel = db.query(Reel).filter(Reel.id == reel_id).with_for_update().first()

    if reel is None:
        raise HTTPException(status_code=404, detail="Reel not found")
    ensure_reel_access(db, reel, current_user)

    try:
        existing_repost = (
            db.query(ReelRepost)
            .filter(
                ReelRepost.user_id == current_user.id,
                ReelRepost.reel_id == reel.id,
            )
            .first()
        )

        if existing_repost:
            db.delete(existing_repost)
            is_reposted = False
            message = "Repost removed"
        else:
            db.add(
                ReelRepost(
                    user_id=current_user.id,
                    reel_id=reel.id,
                    created_at=utc_now(),
                )
            )
            is_reposted = True
            message = "Reel reposted successfully"

        db.commit()

    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=409, detail="Repost could not be processed. Please try again."
        )

    repost_count = (
        db.query(func.count(ReelRepost.id))
        .filter(ReelRepost.reel_id == reel.id)
        .scalar()
        or 0
    )

    await invalidate_feed_cache()
    return {
        "success": True,
        "message": message,
        "reel_id": reel.id,
        "is_reposted": is_reposted,
        "repost_count": int(repost_count),
    }


# =========================================================
# USER REELS
# =========================================================


@router.get("/user/{user_id}/list")
def get_user_reels(
    user_id: str,
    limit: int = Query(50, ge=1, le=MAX_REEL_LIST_LIMIT),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    profile_user = db.query(User).filter(User.user_id == user_id).first()
    if profile_user is None:
        raise HTTPException(status_code=404, detail="User not found")
    if not can_view_profile_content(db, current_user, profile_user):
        raise HTTPException(status_code=403, detail=PRIVATE_CONTENT_MESSAGE)

    reels_db = (
        db.query(Reel)
        .filter(
            Reel.user_id == profile_user.id,
            Reel.status == "published",
            Reel.visibility == "public",
            Reel.is_safe.is_(True),
        )
        .order_by(Reel.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )

    reels = enrich_reels_for_viewer(db, reels_db, current_user.id)

    owner_is_following = False
    if profile_user.id != current_user.id:
        owner_is_following = (
            db.query(UserFollow.id)
            .filter(
                UserFollow.follower_id == current_user.id,
                UserFollow.following_id == profile_user.id,
            )
            .first()
            is not None
        )

    return {
        "success": True,
        "reels": reels,
        "count": len(reels),
        "owner": serialize_user(profile_user, is_following=owner_is_following),
    }
