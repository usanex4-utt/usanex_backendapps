from __future__ import annotations
import json
from typing import Optional
import cloudinary
import cloudinary.uploader
import cloudinary.api
import cloudinary.exceptions
import cloudinary.utils
from fastapi import (
    Depends,
    Query,
)
from sqlalchemy.orm import Session
from sqlalchemy import and_, or_, exists
from ...core.redis_client import get_redis
from ...database.database import get_db
from ...database.models import (
    User,
    UserConnection,
    Reel,
    UserReelHistory,
    UserFollow,
)
from ...services.reel_recommendation import get_recommended_reels
from .s01_configure_cloudinary import (
    DEFAULT_FEED_LIMIT,
    FEED_CACHE_TTL,
    MAX_FEED_LIMIT,
    cloudinary_ready,
    get_current_user,
    router,
    utc_now,
)
from .s02_serialize_reel_for_viewer import enrich_reels_for_viewer


def update_reel_history(
    db: Session,
    user_id: int,
    reel: Reel,
    watch_time: float,
    watch_percentage: float,
    completed: bool,
    replay_count: int,
) -> tuple[UserReelHistory, bool]:
    history = (
        db.query(UserReelHistory)
        .filter(
            UserReelHistory.user_id == user_id,
            UserReelHistory.reel_id == reel.id,
        )
        .first()
    )

    now = utc_now()

    if history is None:
        history = UserReelHistory(
            user_id=user_id,
            reel_id=reel.id,
            first_seen_at=now,
            last_seen_at=now,
            times_seen=1,
            total_watch_time=watch_time,
            max_watch_percentage=watch_percentage,
            completed_count=(1 if completed else 0),
            replay_count=replay_count,
        )
        db.add(history)
        return history, True

    history.last_seen_at = now
    history.times_seen = (history.times_seen or 0) + 1
    history.total_watch_time = (history.total_watch_time or 0) + watch_time
    history.max_watch_percentage = max(
        history.max_watch_percentage or 0, watch_percentage
    )
    if completed:
        history.completed_count = (history.completed_count or 0) + 1
    history.replay_count = (history.replay_count or 0) + replay_count
    return history, False


def normalize_optional_text(value: Optional[str], max_length: int) -> Optional[str]:
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    return value[:max_length]


def delete_cloudinary_video(public_id: Optional[str]) -> None:
    if not public_id or not cloudinary_ready():
        return
    try:
        cloudinary.uploader.destroy(public_id, resource_type="video", invalidate=True)
    except Exception:
        pass


# =========================================================
# HEALTH / STATUS
# =========================================================


@router.get("/health")
def reels_health():
    return {
        "success": True,
        "service": "reels",
        "status": "online",
        "storage": "cloudinary",
        "cloudinary_configured": cloudinary_ready(),
    }


@router.get("/service/status")
def service_status():
    return {
        "success": True,
        "service": "Usanex Reels",
        "status": "online",
        "storage": "Cloudinary",
        "cloudinary_configured": cloudinary_ready(),
    }


# =========================================================
# FEED
# =========================================================


@router.get("/feed")
async def get_reels_feed(
    limit: int = Query(DEFAULT_FEED_LIMIT, ge=1, le=MAX_FEED_LIMIT),
    cursor: Optional[int] = Query(default=None, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    offset = cursor or 0
    cache_key = f"usanex:reels:feed:{current_user.id}:{limit}:{offset}"

    try:
        cached = await get_redis().get(cache_key)
        if cached:
            if isinstance(cached, bytes):
                cached = cached.decode("utf-8")

            cached_response = json.loads(cached)
            cached_reels = cached_response.get("reels", [])

            cached_reel_ids = [
                item.get("id")
                for item in cached_reels
                if isinstance(item, dict) and item.get("id") is not None
            ]

            if cached_reels and len(cached_reel_ids) == len(cached_reels):
                valid_reel_ids = {
                    row[0]
                    for row in db.query(Reel.id)
                    .filter(
                        Reel.id.in_(cached_reel_ids),
                        Reel.status == "published",
                        Reel.visibility == "public",
                        Reel.is_safe.is_(True),
                    )
                    .all()
                }

                if len(valid_reel_ids) == len(cached_reels):
                    return cached_response

            elif not cached_reels:
                pass

    except Exception:
        pass

    reels_db = get_recommended_reels(
        db=db,
        user_id=current_user.id,
        limit=limit,
        exclude_reel_ids=[],
        offset=offset,
    )

    reels = enrich_reels_for_viewer(db, reels_db, current_user.id)
    next_cursor = offset + len(reels_db) if len(reels_db) == limit else None
    response = {
        "success": True,
        "reels": reels,
        "count": len(reels),
        "next_cursor": next_cursor,
    }

    try:
        await get_redis().set(
            cache_key,
            json.dumps(response, default=str),
            ex=FEED_CACHE_TTL,
        )
    except Exception:
        pass

    return response


# =========================================================
# FOLLOWING USERS REPOSTS FEED
# =========================================================


def _repost_profile_access(owner_id, owner_private, viewer_id):
    mutual_follow = and_(
        exists()
        .where(
            and_(
                UserFollow.follower_id == viewer_id,
                UserFollow.following_id == owner_id,
            )
        )
        .correlate_except(UserFollow),
        exists()
        .where(
            and_(
                UserFollow.follower_id == owner_id,
                UserFollow.following_id == viewer_id,
            )
        )
        .correlate_except(UserFollow),
    )

    connected = (
        exists()
        .where(
            and_(
                UserConnection.status == "connected",
                or_(
                    and_(
                        UserConnection.user_one_id == viewer_id,
                        UserConnection.user_two_id == owner_id,
                    ),
                    and_(
                        UserConnection.user_one_id == owner_id,
                        UserConnection.user_two_id == viewer_id,
                    ),
                ),
            )
        )
        .correlate_except(UserConnection)
    )

    return or_(
        owner_private.is_(False),
        owner_id == viewer_id,
        mutual_follow,
        connected,
    )
