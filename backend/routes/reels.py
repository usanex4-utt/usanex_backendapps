from __future__ import annotations

import json
import logging
import os
import tempfile
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Optional

import cloudinary
import cloudinary.uploader
import cloudinary.api
import cloudinary.exceptions
import cloudinary.utils

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, aliased
from sqlalchemy import func, case, and_, or_, exists, text

from ..core.redis_client import get_redis
from ..database.database import get_db
from ..database.models import (
    User,
    UserSession,
    UserConnection,
    Reel,
    ReelComment,
    ReelCommentLike,
    ReelReport,
    ReelSave,
    ReelRepost,
    ReelDownload,
    ReelShare,
    ReelLike,
    ReelInteraction,
    UserReelHistory,
    ReelAIFeature,
    UserFollow,
)
from ..services.access_control import (
    can_view_profile_content,
    PRIVATE_CONTENT_MESSAGE,
)
from ..services.cloudinary_service import build_watermarked_video_url
from ..services.uploadthing_service import (
    upload_media,
    delete_media,
    delete_media_batch,
)
from ..services.reel_recommendation import get_recommended_reels
from ..services.redis import session_service

# New imports for thumbnail job + feed cache invalidation
from ..services.job_producer import (
    enqueue_thumbnail_batch,
    enqueue_transcode,
    enqueue_watermark_download,
)
from ..services.feed_cache import invalidate_profile_feeds, invalidate_search_feeds


# =========================================================
# ROUTER
# =========================================================

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/reels", tags=["Reels"])


# =========================================================
# CONSTANTS
# =========================================================

DEFAULT_FEED_LIMIT = 10
MAX_FEED_LIMIT = 50
MAX_REEL_LIST_LIMIT = 100

MAX_COMMENT_LENGTH = 2000
MAX_REPORT_DESCRIPTION = 2000
MAX_CAPTION_LENGTH = 5000
MAX_HASHTAGS_LENGTH = 2000

MAX_VIDEO_SIZE = 2 * 1024 * 1024 * 1024  # 2 GB

ALLOWED_VIDEO_TYPES = {
    "video/mp4",
    "video/webm",
    "video/quicktime",
    "video/x-matroska",
}

ALLOWED_VIDEO_EXTENSIONS = {".mp4", ".webm", ".mov", ".mkv"}

FEED_CACHE_TTL = 30
FEED_CACHE_PATTERN = "usanex:reels:feed:*"


# =========================================================
# CLOUDINARY
# =========================================================

def configure_cloudinary() -> bool:
    cloudinary_url = os.getenv("CLOUDINARY_URL")
    cloud_name = os.getenv("CLOUDINARY_CLOUD_NAME")
    api_key = os.getenv("CLOUDINARY_API_KEY")
    api_secret = os.getenv("CLOUDINARY_API_SECRET")

    try:
        if cloudinary_url:
            cloudinary.config(cloudinary_url=cloudinary_url, secure=True)
        elif cloud_name and api_key and api_secret:
            cloudinary.config(
                cloud_name=cloud_name,
                api_key=api_key,
                api_secret=api_secret,
                secure=True,
            )
        else:
            return False

        cfg = cloudinary.config()
        return bool(cfg.cloud_name and cfg.api_key and cfg.api_secret)
    except Exception:
        return False


CLOUDINARY_CONFIGURED = configure_cloudinary()


def cloudinary_ready() -> bool:
    global CLOUDINARY_CONFIGURED
    if CLOUDINARY_CONFIGURED:
        return True
    CLOUDINARY_CONFIGURED = configure_cloudinary()
    return CLOUDINARY_CONFIGURED


async def invalidate_feed_cache() -> None:
    try:
        r = get_redis()
        async for key in r.scan_iter(match=FEED_CACHE_PATTERN, count=200):
            await r.delete(key)
    except Exception:
        pass


async def invalidate_user_feed_cache(user_id: int) -> None:
    try:
        r = get_redis()
        pattern = f"usanex:reels:feed:{user_id}:*"
        async for key in r.scan_iter(match=pattern, count=200):
            await r.delete(key)
    except Exception:
        pass


# =========================================================
# TIME
# =========================================================

def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# =========================================================
# AUTH (Redis-first)
# =========================================================

async def get_current_user(
    request: Request,
    db: Session = Depends(get_db),
) -> User:
    token = request.cookies.get("usanex_session")
    if not token:
        token = request.cookies.get("session_token")

    if not token:
        authorization = request.headers.get("authorization", "")
        if authorization.lower().startswith("bearer "):
            token = authorization[7:].strip()

    if not token:
        raise HTTPException(status_code=401, detail="Not authenticated")

    cached = await session_service.get_session(token)
    if cached:
        user = db.query(User).filter(User.id == cached.get("user_id")).first()
        if user is None:
            await session_service.delete_session(token, cached.get("user_id"))
            raise HTTPException(status_code=401, detail="User not found")
        if not getattr(user, "is_active", True):
            raise HTTPException(status_code=403, detail="Inactive account")
        return user

    session = db.query(UserSession).filter(UserSession.session_token == token).first()
    if session is None or not getattr(session, "is_active", True):
        raise HTTPException(status_code=401, detail="Invalid session")

    expires_at = session.expires_at
    if expires_at is None:
        db.delete(session)
        db.commit()
        raise HTTPException(status_code=401, detail="Invalid session")

    if getattr(expires_at, "tzinfo", None) is not None:
        expires_at = expires_at.replace(tzinfo=None)

    if utc_now() >= expires_at:
        db.delete(session)
        db.commit()
        await session_service.delete_session(token, session.user_id)
        raise HTTPException(status_code=401, detail="Session expired")

    user = db.query(User).filter(User.id == session.user_id).first()
    if user is None:
        db.delete(session)
        db.commit()
        raise HTTPException(status_code=401, detail="User not found")

    if not getattr(user, "is_active", True):
        raise HTTPException(status_code=403, detail="Inactive account")

    expires_at_aware = expires_at.replace(tzinfo=timezone.utc)
    await session_service.cache_session(token, user.id, expires_at_aware)

    return user


# =========================================================
# SERIALIZATION
# =========================================================

def serialize_user(
    user: Optional[User],
    is_following: Optional[bool] = None,
) -> Optional[dict[str, Any]]:
    if user is None:
        return None
    data = {
        "id": user.id,
        "username": user.username,
        "user_id": user.user_id,
        "name": user.name,
        "profile_photo": user.profile_photo,
        "hide_reel_counts": bool(getattr(user, "hide_reel_counts", False)),
    }
    
    if is_following is not None:
        data["is_following"] = bool(is_following)
    return data


def serialize_reel(reel: Reel, creator: Optional[User] = None) -> dict[str, Any]:
    return {
        "id": reel.id,
        "user_id": reel.user_id,
        "video_url": getattr(reel, "uploadthing_processed_url", None) or reel.video_url,
        "thumbnail_url": reel.thumbnail_url,
        "cloudinary_public_id": getattr(reel, "cloudinary_public_id", None),
        "duration": float(reel.duration or 0),
        "file_size": int(reel.file_size or 0),
        "caption": reel.caption,
        "hashtags": reel.hashtags,
        "language": reel.language,
        "category": reel.category,
        "visibility": reel.visibility,
        "status": reel.status,
        "views_count": int(reel.views_count or 0),
        "unique_views_count": int(reel.unique_views_count or 0),
        "completed_views_count": int(reel.completed_views_count or 0),
        "replay_count": int(reel.replay_count or 0),
        "share_count": int(reel.share_count or 0),
        "save_count": int(reel.save_count or 0),
        "disable_download": bool(getattr(reel, "disable_download", False)),
        "download_count": int(reel.download_count or 0),
        "comment_count": int(reel.comment_count or 0),
        "likes_count": int(reel.likes_count or 0),
        "interested_count": int(reel.interested_count or 0),
        "not_interested_count": int(reel.not_interested_count or 0),
        "two_star_count": int(getattr(reel, "two_star_count", 0) or 0),
        "three_star_count": int(getattr(reel, "three_star_count", 0) or 0),
        "ai_processed": bool(getattr(reel, "ai_processed", False)),
        "ai_processing_status": getattr(reel, "ai_processing_status", None),
        "ai_category": getattr(reel, "ai_category", None),
        "ai_confidence": getattr(reel, "ai_confidence", None),
        "is_safe": bool(getattr(reel, "is_safe", True)),
        "created_at": reel.created_at.isoformat() if reel.created_at else None,
        "updated_at": reel.updated_at.isoformat() if reel.updated_at else None,
        "creator": serialize_user(creator),
    }


def _attach_viewer_flags(
    data: dict[str, Any],
    is_liked: bool,
    is_saved: bool,
    is_following: bool,
    is_reposted: bool = False,
    repost_count: int = 0,
) -> dict[str, Any]:
    data["liked"] = bool(is_liked)
    data["saved"] = bool(is_saved)
    data["is_reposted"] = bool(is_reposted)
    data["repost_count"] = int(repost_count or 0)
    if data.get("creator") is not None:
        data["creator"]["is_following"] = bool(is_following)
    return data


def serialize_reel_for_viewer(
    db: Session,
    reel: Reel,
    viewer_id: int,
    creator: Optional[User] = None,
) -> dict[str, Any]:
    if creator is None:
        creator = get_creator(db, reel.user_id)

    is_liked = db.query(ReelLike.id).filter(
        ReelLike.reel_id == reel.id,
        ReelLike.user_id == viewer_id,
    ).first() is not None

    is_saved = db.query(ReelSave.id).filter(
        ReelSave.reel_id == reel.id,
        ReelSave.user_id == viewer_id,
    ).first() is not None
    is_reposted = db.query(ReelRepost.id).filter(
      ReelRepost.reel_id == reel.id,
      ReelRepost.user_id == viewer_id,
    ).first() is not None
    repost_count = db.query(func.count(ReelRepost.id)).filter(
      ReelRepost.reel_id == reel.id,
    ).scalar() or 0

    is_following = False
    if creator is not None and creator.id != viewer_id:
        is_following = db.query(UserFollow.id).filter(
            UserFollow.follower_id == viewer_id,
            UserFollow.following_id == reel.user_id,
        ).first() is not None

    return _attach_viewer_flags(
        serialize_reel(reel, creator),
        is_liked,
        is_saved,
        is_following,
        is_reposted,
        repost_count,
    )


def enrich_reels_for_viewer(
    db: Session,
    reels_db: list[Reel],
    viewer_id: int,
) -> list[dict[str, Any]]:
    if not reels_db:
        return []

    reel_ids = [r.id for r in reels_db]
    creator_ids = list({r.user_id for r in reels_db if r.user_id})

    liked_ids: set[int] = set()
    saved_ids: set[int] = set()
    following_ids: set[int] = set()
    reposted_ids: set[int] = set()
    repost_counts: dict[int, int] = {}

    if reel_ids:
        liked_ids = {
            row[0]
            for row in db.query(ReelLike.reel_id).filter(
                ReelLike.user_id == viewer_id,
                ReelLike.reel_id.in_(reel_ids),
            ).all()
        }
        saved_ids = {
            row[0]
            for row in db.query(ReelSave.reel_id).filter(
                ReelSave.user_id == viewer_id,
                ReelSave.reel_id.in_(reel_ids),
            ).all()
        }

        reposted_ids = {
          row[0]
          for row in db.query(ReelRepost.reel_id).filter(
             ReelRepost.user_id == viewer_id,
             ReelRepost.reel_id.in_(reel_ids),
           ).all()
         }

        repost_counts = {
            row[0]: int(row[1] or 0)
            for row in db.query(
                ReelRepost.reel_id,
                func.count(ReelRepost.id),
            ).filter(
                ReelRepost.reel_id.in_(reel_ids)
            ).group_by(ReelRepost.reel_id).all()
        }

    if creator_ids:
        following_ids = {
            row[0]
            for row in db.query(UserFollow.following_id).filter(
                UserFollow.follower_id == viewer_id,
                UserFollow.following_id.in_(creator_ids),
            ).all()
        }

    creators: dict[int, User] = {}
    if creator_ids:
        creators = {
            u.id: u
            for u in db.query(User).filter(User.id.in_(creator_ids)).all()
        }

    result: list[dict[str, Any]] = []
    for reel in reels_db:
        creator = creators.get(reel.user_id)
        is_following = (
            creator is not None
            and creator.id != viewer_id
            and creator.id in following_ids
        )
        result.append(
            _attach_viewer_flags(
                serialize_reel(reel, creator),
                reel.id in liked_ids,
                reel.id in saved_ids,
                is_following,
                reel.id in reposted_ids,
                repost_counts.get(reel.id, 0),
            )
        )
    return result


# =========================================================
# REQUEST MODELS
# =========================================================

class WatchEventRequest(BaseModel):
    watch_time: float = Field(default=0, ge=0, le=86400)
    watch_percentage: float = Field(default=0, ge=0, le=100)
    completed: bool = False
    replayed: bool = False
    replay_count: int = Field(default=0, ge=0, le=100)
    session_id: Optional[str] = Field(default=None, max_length=100)
    feed_position: Optional[int] = Field(default=None, ge=0, le=10000)
    source: Optional[str] = Field(default=None, max_length=50)


class ShareRequest(BaseModel):
    share_type: Optional[str] = Field(default=None, max_length=50)


class CommentRequest(BaseModel):
    content: str = Field(min_length=1, max_length=MAX_COMMENT_LENGTH)
    parent_comment_id: Optional[int] = None


class ReportRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=100)
    description: Optional[str] = Field(default=None, max_length=MAX_REPORT_DESCRIPTION)

class ReelUpdateRequest(BaseModel):
    caption: Optional[str] = Field(default=None, max_length=MAX_CAPTION_LENGTH)
    category: Optional[str] = Field(default=None, max_length=100)
    hashtags: Optional[str] = Field(default=None, max_length=MAX_HASHTAGS_LENGTH)
    language: Optional[str] = Field(default=None, max_length=50)
    
class ReelDownloadPreferenceRequest(BaseModel):
    disable_download: bool


# =========================================================
# HELPERS
# =========================================================

def get_reel_or_404(db: Session, reel_id: int) -> Reel:
    reel = db.query(Reel).filter(Reel.id == reel_id).first()
    if reel is None:
        raise HTTPException(status_code=404, detail="Reel not found")
    return reel


def get_creator(db: Session, user_id: int) -> Optional[User]:
    return db.query(User).filter(User.id == user_id).first()

def ensure_reel_access(db: Session, reel: Reel, current_user: User) -> None:
    if (
        reel.status in {"deleting", "deleted"}
        or reel.visibility in {"deleting", "deleted"}
    ):
        raise HTTPException(status_code=404, detail="Reel not found")

    if reel.user_id == current_user.id:
        return

    owner = db.query(User).filter(User.id == reel.user_id).first()
    if owner is None:
        raise HTTPException(status_code=404, detail="Reel not found")

    if not can_view_profile_content(db, current_user, owner):
        raise HTTPException(status_code=403, detail=PRIVATE_CONTENT_MESSAGE)

    if (
        reel.visibility != "public"
        or reel.status != "published"
        or not getattr(reel, "is_safe", True)
    ):
        raise HTTPException(status_code=404, detail="Reel not found")


def create_interaction(
    db: Session,
    *,
    user_id: int,
    reel: Reel,
    event_type: str,
    **kwargs,
) -> ReelInteraction:
    now = utc_now()
    interaction = ReelInteraction(
        user_id=user_id,
        reel_id=reel.id,
        creator_id=reel.user_id,
        event_type=event_type,
        created_at=now,
        updated_at=now,
        **kwargs,
    )
    db.add(interaction)
    db.flush()
    return interaction


def update_reel_history(
    db: Session,
    user_id: int,
    reel: Reel,
    watch_time: float,
    watch_percentage: float,
    completed: bool,
    replay_count: int,
) -> tuple[UserReelHistory, bool]:
    history = db.query(UserReelHistory).filter(
        UserReelHistory.user_id == user_id,
        UserReelHistory.reel_id == reel.id,
    ).first()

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
    history.max_watch_percentage = max(history.max_watch_percentage or 0, watch_percentage)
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
                    for row in db.query(Reel.id).filter(
                        Reel.id.in_(cached_reel_ids),
                        Reel.status == "published",
                        Reel.visibility == "public",
                        Reel.is_safe.is_(True),
                    ).all()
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
        exists().where(
            and_(
                UserFollow.follower_id == viewer_id,
                UserFollow.following_id == owner_id,
            )
        ).correlate_except(UserFollow),

        exists().where(
            and_(
                UserFollow.follower_id == owner_id,
                UserFollow.following_id == viewer_id,
            )
        ).correlate_except(UserFollow),
    )

    connected = exists().where(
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
    ).correlate_except(UserConnection)

    return or_(
        owner_private.is_(False),
        owner_id == viewer_id,
        mutual_follow,
        connected,
        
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
            repost.created_at.isoformat()
            if repost.created_at else None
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
    reel = (
        db.query(Reel)
        .filter(Reel.id == reel_id)
        .with_for_update()
        .first()
    )

    if reel is None:
        raise HTTPException(status_code=404, detail="Reel not found")
    ensure_reel_access(db, reel, current_user)

    try:
        existing_repost = db.query(ReelRepost).filter(
            ReelRepost.user_id == current_user.id,
            ReelRepost.reel_id == reel.id,
        ).first()

        if existing_repost:
            db.delete(existing_repost)
            is_reposted = False
            message = "Repost removed"
        else:
            db.add(ReelRepost(
                user_id=current_user.id,
                reel_id=reel.id,
                created_at=utc_now(),
            ))
            is_reposted = True
            message = "Reel reposted successfully"

        db.commit()

    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Repost could not be processed. Please try again."
        )

    repost_count = db.query(func.count(ReelRepost.id)).filter(
        ReelRepost.reel_id == reel.id
    ).scalar() or 0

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
        owner_is_following = db.query(UserFollow.id).filter(
            UserFollow.follower_id == current_user.id,
            UserFollow.following_id == profile_user.id,
        ).first() is not None

    return {
        "success": True,
        "reels": reels,
        "count": len(reels),
        "owner": serialize_user(profile_user, is_following=owner_is_following),
    }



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
    profile_user = (
        db.query(User)
        .filter(User.user_id == user_id)
        .first()
    )

    if profile_user is None:
        raise HTTPException(
            status_code=404,
            detail="User not found",
        )

    if not can_view_profile_content(
        db, current_user, profile_user
    ):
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
            repost.created_at.isoformat()
            if repost.created_at else None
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
            r.id: r
            for r in db.query(Reel).filter(Reel.id.in_(reel_ids)).all()
        }
        reels_db = [reels_map[rid] for rid in reel_ids if rid in reels_map]

    reels = enrich_reels_for_viewer(db, reels_db, current_user.id)
    return {"success": True, "reels": reels, "count": len(reels)}


# =========================================================
# THUMBNAIL BACKFILL
# =========================================================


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


# =========================================================
# UPLOAD
# =========================================================


@router.post("/upload")
async def upload_reel(
    video: UploadFile = File(...),
    caption: Optional[str] = Form(default=None),
    hashtags: Optional[str] = Form(default=None),
    language: Optional[str] = Form(default=None),
    category: Optional[str] = Form(default=None),
    moment_id: Optional[str] = Form(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    moment_id = (moment_id or "").strip() or None
    if moment_id and len(moment_id) > 100:
        raise HTTPException(status_code=400, detail="Invalid Moment ID")

    filename = video.filename or "video.mp4"
    extension = Path(filename).suffix.lower()
    content_type = (video.content_type or "").lower()

    if (
        content_type not in ALLOWED_VIDEO_TYPES
        and extension not in ALLOWED_VIDEO_EXTENSIONS
    ):
        raise HTTPException(
            status_code=400,
            detail="Unsupported video format",
        )

    caption_value = normalize_optional_text(caption, MAX_CAPTION_LENGTH)
    hashtags_value = normalize_optional_text(hashtags, MAX_HASHTAGS_LENGTH)
    language_value = normalize_optional_text(language, 50)
    category_value = normalize_optional_text(category, 100) or "reels"

    temp_path = None
    total_size = 0
    uploadthing_file_key = None
    db_committed = False
    moment_claimed = False

    try:
        if moment_id:
            # A permanent, database-enforced one-Reel-per-Moment claim.
            # The unique key also prevents simultaneous taps/devices from racing.
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS public.moment_reel_uploads (
                    id BIGSERIAL PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    moment_id VARCHAR(100) NOT NULL,
                    reel_id INTEGER NULL,
                    status VARCHAR(20) NOT NULL DEFAULT 'uploading',
                    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW(),
                    CONSTRAINT uq_moment_reel_upload_user_moment UNIQUE (user_id, moment_id)
                )
            """))
            moment_owner = db.execute(text("""
                SELECT id, user_id, moment_type, media_url, deleted_at
                FROM public.nex_moments
                WHERE id::text = :moment_id
                LIMIT 1
            """), {"moment_id": moment_id}).mappings().first()
            if not moment_owner:
                raise HTTPException(status_code=404, detail="Moment not found")
            if str(moment_owner["user_id"]) != str(current_user.user_id):
                raise HTTPException(status_code=403, detail="You can only convert your own Moment")
            if str(moment_owner["moment_type"]).lower() != "video" or not moment_owner["media_url"]:
                raise HTTPException(status_code=400, detail="Only video Moments can be added as a Reel")
            if moment_owner["deleted_at"] is not None:
                raise HTTPException(status_code=410, detail="Moment is no longer available")

            claimed = db.execute(text("""
                INSERT INTO public.moment_reel_uploads (user_id, moment_id, status)
                VALUES (:user_id, :moment_id, 'uploading')
                ON CONFLICT (user_id, moment_id) DO NOTHING
                RETURNING id
            """), {"user_id": current_user.id, "moment_id": moment_id}).scalar()
            if not claimed:
                existing_claim = db.execute(text("""
                    SELECT reel_id, status FROM public.moment_reel_uploads
                    WHERE user_id = :user_id AND moment_id = :moment_id
                """), {"user_id": current_user.id, "moment_id": moment_id}).mappings().first()
                db.rollback()
                raise HTTPException(
                    status_code=409,
                    detail="This Moment has already been uploaded as a Reel" if existing_claim and existing_claim["reel_id"] else "This Moment is already being uploaded. Please wait."
                )
            db.commit()
            moment_claimed = True

        suffix = extension if extension else ".mp4"

        with tempfile.NamedTemporaryFile(
            delete=False,
            suffix=suffix,
        ) as temp_file:
            temp_path = temp_file.name

            while True:
                chunk = await video.read(1024 * 1024)

                if not chunk:
                    break

                total_size += len(chunk)

                if total_size > MAX_VIDEO_SIZE:
                    raise HTTPException(
                        status_code=413,
                        detail="Video size exceeds 2 GB limit",
                    )

                temp_file.write(chunk)

        if total_size <= 0:
            raise HTTPException(
                status_code=400,
                detail="Video file is empty",
            )

        # Upload original video to UploadThing
        upload_result = await upload_media(
            temp_path,
            filename,
            content_type or "video/mp4",
        )

        video_url = upload_result.get("url")
        uploadthing_file_key = upload_result.get("fileKey")

        if not video_url or not uploadthing_file_key:
            raise RuntimeError(
                "UploadThing did not return video URL or file key"
            )

        now = utc_now()

        reel = Reel(
            user_id=current_user.id,
            video_url=video_url,
            thumbnail_url=None,
            duration=0,
            file_size=total_size,
            caption=caption_value,
            hashtags=hashtags_value,
            language=language_value,
            category=category_value,
            visibility="public",
            status="published",
            views_count=0,
            unique_views_count=0,
            completed_views_count=0,
            replay_count=0,
            share_count=0,
            save_count=0,
            download_count=0,
            comment_count=0,
            interested_count=0,
            not_interested_count=0,
            ai_processed=False,
            ai_processing_status="pending",
            is_safe=True,
            created_at=now,
            updated_at=now,
        )

        reel.uploadthing_file_key = uploadthing_file_key
        reel.media_processing_status = "pending"

        db.add(reel)
        db.commit()
        db_committed = True
        db.refresh(reel)

        if moment_id:
            db.execute(text("""
                UPDATE public.moment_reel_uploads
                SET reel_id = :reel_id, status = 'uploaded'
                WHERE user_id = :user_id AND moment_id = :moment_id
            """), {"reel_id": reel.id, "user_id": current_user.id, "moment_id": moment_id})
            db.commit()

        await invalidate_feed_cache()

        # Existing C++ media worker pipeline
        await enqueue_thumbnail_batch(
            reel.id,
            reel.video_url,
        )

        await enqueue_transcode(
            reel.id,
            reel.video_url,
        )

        await invalidate_profile_feeds(current_user.id)
        await invalidate_search_feeds()

        return {
            "success": True,
            "message": "Reel uploaded successfully",
            "storage": "uploadthing",
            "uploadthing_file_key": uploadthing_file_key,
            "reel": serialize_reel(reel, current_user),
        }

    except HTTPException:
        db.rollback()
        if moment_claimed and not db_committed and moment_id:
            try:
                db.execute(text("DELETE FROM public.moment_reel_uploads WHERE user_id = :user_id AND moment_id = :moment_id AND reel_id IS NULL"), {"user_id": current_user.id, "moment_id": moment_id})
                db.commit()
            except Exception:
                db.rollback()
                logger.exception("Moment Reel upload claim cleanup failed")

        if uploadthing_file_key and not db_committed:
            try:
                await delete_media(uploadthing_file_key)
            except Exception:
                logger.exception(
                    "UploadThing cleanup failed"
                )

        raise

    except Exception as exc:
        logger.exception(
            "Reel upload failed with unexpected error"
        )

        db.rollback()
        if moment_claimed and not db_committed and moment_id:
            try:
                db.execute(text("DELETE FROM public.moment_reel_uploads WHERE user_id = :user_id AND moment_id = :moment_id AND reel_id IS NULL"), {"user_id": current_user.id, "moment_id": moment_id})
                db.commit()
            except Exception:
                db.rollback()
                logger.exception("Moment Reel upload claim cleanup failed")

        if uploadthing_file_key and not db_committed:
            try:
                await delete_media(uploadthing_file_key)
            except Exception:
                logger.exception(
                    "UploadThing cleanup failed"
                )

        raise HTTPException(
            status_code=500,
            detail=f"Reel upload failed: {exc}",
        )

    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except Exception:
                logger.exception(
                    "Temporary video cleanup failed"
                )

        try:
            await video.close()
        except Exception:
            pass


# =========================================================
# REEL ANALYSIS - READ ONLY ANALYTICS API
# =========================================================

@router.get("/analytics")
def get_reel_analytics(
    period: str = Query("24_hours"),
    metric: str = Query("views"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    # Validate parameters
    valid_periods = {
        "hour", "24_hours", "weekly",
        "monthly", "6_months", "total"
    }

    valid_metrics = {
        "views", "likes", "comments",
        "interested", "not_interested"
    }

    if period not in valid_periods:
        raise HTTPException(
            status_code=400,
            detail="Invalid analytics period"
        )

    if metric not in valid_metrics:
        raise HTTPException(
            status_code=400,
            detail="Invalid analytics metric"
        )

    now = utc_now()

    period_days = {
        "hour": 1 / 24,
        "24_hours": 1,
        "weekly": 7,
        "monthly": 30,
        "6_months": 183,
        "total": None,
    }

    days = period_days[period]
    
    start_time = (
        now - timedelta(days=days)
        if days is not None else None
    )

# Keep 6-month summary and graph on the same calendar range
    if period == "6_months":
        month_index = now.year * 12 + now.month - 1 - 5
        start_year = month_index // 12
        start_month = month_index % 12 + 1

        start_time = datetime(
            start_year,
            start_month,
            1
        )
    

    # Only this creator's valid reels
    valid_reels = (
        db.query(Reel.id)
        .filter(
            Reel.user_id == current_user.id,
            Reel.status.notin_(["deleting", "deleted"]),
            Reel.visibility.notin_(["deleting", "deleted"]),
        )
        .subquery()
    )

    # Creator's interaction history
    query = db.query(ReelInteraction).filter(
        ReelInteraction.creator_id == current_user.id,
        ReelInteraction.reel_id.in_(valid_reels),
        ReelInteraction.created_at <= now,
    )

    if start_time is not None:
        query = query.filter(
            ReelInteraction.created_at >= start_time
        )

    # Summary counts
    summary_row = query.with_entities(
        func.coalesce(
            func.sum(
                case(
                    (
                        ReelInteraction.event_type.in_(
                            ["watch", "complete", "replay"]
                        ),
                        1,
                    ),
                    else_=0,
                )
            ), 0
        ).label("views"),

        func.coalesce(
            func.sum(
                case(
                    (ReelInteraction.event_type == "like", 1),
                    else_=0,
                )
            ), 0
        ).label("likes"),

        func.coalesce(
            func.sum(
                case(
                    (ReelInteraction.event_type == "comment", 1),
                    else_=0,
                )
            ), 0
        ).label("comments"),

        func.coalesce(
            func.sum(
                case(
                    (ReelInteraction.event_type == "interested", 1),
                    else_=0,
                )
            ), 0
        ).label("interested"),

        func.coalesce(
            func.sum(
                case(
                    (
                        ReelInteraction.event_type == "not_interested",
                        1,
                    ),
                    else_=0,
                )
            ), 0
        ).label("not_interested"),

        func.coalesce(
            func.sum(
                case(
                    (
                        ReelInteraction.event_type.in_(
                            ["watch", "complete", "replay"]
                        ),
                        ReelInteraction.watch_time,
                    ),
                    else_=0,
                )
            ), 0
        ).label("total_watch_time"),

    ).first()

    summary = {
        "views": int(summary_row.views or 0),
        "likes": int(summary_row.likes or 0),
        "comments": int(summary_row.comments or 0),
        "interested": int(summary_row.interested or 0),
        "not_interested": int(summary_row.not_interested or 0),
        "total_watch_time_seconds": round(
            float(summary_row.total_watch_time or 0), 2
        ),
    }

    # Graph grouping
    if period == "hour":
        bucket = "minute"
    elif period == "24_hours":
        bucket = "hour"
    elif period in ("weekly", "monthly"):
        bucket = "day"
    else:
        bucket = "month"

    event_map = {
        "views": ["watch", "complete", "replay"],
        "likes": ["like"],
        "comments": ["comment"],
        "interested": ["interested"],
        "not_interested": ["not_interested"],
    }

    bucket_expression = func.date_trunc(
        bucket, ReelInteraction.created_at
    )

    graph_rows = (
        query
        .filter(
            ReelInteraction.event_type.in_(event_map[metric])
        )
        .with_entities(
            bucket_expression.label("time_bucket"),
            func.count(ReelInteraction.id).label("event_count"),
        )
        .group_by(bucket_expression)
        .order_by(bucket_expression)
        .all()
    )

    
    # Fill missing graph intervals with zero values
    event_map_by_bucket = {
        row.time_bucket: int(row.event_count or 0)
        for row in graph_rows
    }

    labels = []
    values = []

    if period == "hour":
        step = timedelta(minutes=1)
        end_bucket = now.replace(second=0, microsecond=0)
        cursor = end_bucket - timedelta(minutes=59)

    elif period == "24_hours":
        step = timedelta(hours=1)
        end_bucket = now.replace(minute=0, second=0, microsecond=0)
        cursor = end_bucket - timedelta(hours=23)

    elif period == "weekly":
        step = timedelta(days=1)
        end_bucket = now.replace(hour=0, minute=0, second=0, microsecond=0)
        cursor = end_bucket - timedelta(days=6)

    elif period == "monthly":
        step = timedelta(days=1)
        end_bucket = now.replace(hour=0, minute=0, second=0, microsecond=0)
        cursor = end_bucket - timedelta(days=29)

    else:
        step = None
    if period in ("hour", "24_hours", "weekly", "monthly"):
        while cursor <= end_bucket:
            labels.append(cursor.isoformat())
            values.append(event_map_by_bucket.get(cursor, 0))
            cursor += step

    elif period in ("6_months", "total"):
        end_bucket = now.replace(
            day=1, hour=0, minute=0, second=0, microsecond=0
        )

        if period == "6_months":
            month_index = now.year * 12 + now.month - 1 - 5
            year = month_index // 12
            month = month_index % 12 + 1
            cursor = datetime(year, month, 1)
        elif graph_rows:
            cursor = graph_rows[0].time_bucket
        else:
            cursor = None

        while cursor is not None and cursor <= end_bucket:
            labels.append(cursor.isoformat())
            values.append(event_map_by_bucket.get(cursor, 0))

            if cursor.month == 12:
                cursor = cursor.replace(year=cursor.year + 1, month=1)
            else:
                cursor = cursor.replace(month=cursor.month + 1)
            
            
    

    
    return {
        "success": True,
        "period": period,
        "summary": summary,
        "graph": {
            "metric": metric,
            "labels": labels,
            "values": values,
        },
    }


# =========================================================
# SINGLE REEL
# =========================================================

@router.get("/{reel_id}")
def get_reel(
    reel_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    reel = get_reel_or_404(db, reel_id)
    ensure_reel_access(db, reel, current_user)
    return {
        "success": True,
        "reel": serialize_reel_for_viewer(db, reel, current_user.id),
    }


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

    history = db.query(UserReelHistory).filter(
        UserReelHistory.user_id == current_user.id,
        UserReelHistory.reel_id == reel_id,
    ).first()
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
        db, current_user.id, reel,
        payload.watch_time, payload.watch_percentage,
        payload.completed, replay_increment,
    )

    interaction = create_interaction(
        db,
        user_id=current_user.id,
        reel=reel,
        event_type="replay" if payload.replayed else ("complete" if payload.completed else "watch"),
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
    reel = (
        db.query(Reel)
        .filter(Reel.id == reel_id)
        .with_for_update()
        .first()
    )

    if reel is None:
        raise HTTPException(status_code=404, detail="Reel not found")
    if reel.user_id != current_user.id:
        raise HTTPException(
            status_code=403,
            detail="You can edit only your own Reel",
        )

    if (
        reel.status in {"deleting", "deleted"}
        or reel.visibility in {"deleting", "deleted"}
    ):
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
        "reel": serialize_reel_for_viewer(
           db, reel, current_user.id
         ),
        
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
    reel = (
        db.query(Reel)
        .filter(Reel.id == reel_id)
        .with_for_update()
        .first()
    )

    if reel is None:
        raise HTTPException(status_code=404, detail="Reel not found")
    if reel.user_id != current_user.id:
        raise HTTPException(
            status_code=403,
            detail="You can change download settings only for your own Reel",
        )

    if (
        reel.status in {"deleting", "deleted"}
        or reel.visibility in {"deleting", "deleted"}
    ):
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

    existing = db.query(ReelLike).filter(
        ReelLike.user_id == current_user.id,
        ReelLike.reel_id == reel_id,
    ).first()

    if existing:
        return {
            "success": True,
            "liked": True,
            "likes_count": reel.likes_count or 0,
        }

    db.add(ReelLike(
        user_id=current_user.id,
        reel_id=reel_id,
        created_at=utc_now(),
    ))
    reel.likes_count = (reel.likes_count or 0) + 1

    interaction = create_interaction(
        db, user_id=current_user.id, reel=reel, event_type="like",
    )

    db.commit()
    await invalidate_user_feed_cache(current_user.id)

    return {
        "success": True,
        "liked": True,
        "likes_count": reel.likes_count,
        "interaction_id": interaction.id,
    }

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

    existing = db.query(ReelLike).filter(
        ReelLike.user_id == current_user.id,
        ReelLike.reel_id == reel_id,
    ).first()

    if existing:
        db.delete(existing)
        reel.likes_count = max(0, (reel.likes_count or 0) - 1)

        create_interaction(
            db, user_id=current_user.id, reel=reel, event_type="unlike",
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

    liked = db.query(ReelLike.id).filter(
        ReelLike.user_id == current_user.id,
        ReelLike.reel_id == reel_id,
    ).first() is not None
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

    existing = db.query(ReelSave).filter(
        ReelSave.user_id == current_user.id,
        ReelSave.reel_id == reel_id,
    ).first()
    if existing:
        return {"success": True, "saved": True, "save_count": reel.save_count or 0}

    db.add(ReelSave(user_id=current_user.id, reel_id=reel_id, created_at=utc_now()))
    reel.save_count = (reel.save_count or 0) + 1
    interaction = create_interaction(
        db, user_id=current_user.id, reel=reel, event_type="save", saved=True,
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

    saved = db.query(ReelSave).filter(
        ReelSave.user_id == current_user.id,
        ReelSave.reel_id == reel_id,
    ).first()
    if saved is None:
        return {"success": True, "saved": False, "save_count": reel.save_count or 0}

    db.delete(saved)
    reel.save_count = max(0, (reel.save_count or 0) - 1)
    interaction = create_interaction(
        db, user_id=current_user.id, reel=reel, event_type="unsave",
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
    saved = db.query(ReelSave).filter(
        ReelSave.user_id == current_user.id,
        ReelSave.reel_id == reel_id,
    ).first()
    return {"success": True, "saved": saved is not None}


# =========================================================
# DOWNLOAD  (watermarked, single canonical endpoint)
# =========================================================


@router.post("/{reel_id}/download")
async def download_reel(
    reel_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        reel = get_reel_or_404(db, reel_id)
        ensure_reel_access(db, reel, current_user)

        if bool(getattr(reel, "disable_download", False)):
            raise HTTPException(
                status_code=403,
                detail="The creator has turned off downloading for this Reel",
            )

        owner = db.query(User).filter(User.id == reel.user_id).first()
        owner_username = owner.username if owner else "UtaNexa"

        # -------------------------------------------------
        # LEGACY CLOUDINARY REELS
        # -------------------------------------------------
        public_id = getattr(reel, "cloudinary_public_id", None)

        if public_id:
            watermarked_url = build_watermarked_video_url(
                public_id,
                owner_username,
            )

            download_record = ReelDownload(
                user_id=current_user.id,
                reel_id=reel.id,
                created_at=utc_now(),
                status="completed",
                download_url=watermarked_url,
            )
            db.add(download_record)

            reel.download_count = (reel.download_count or 0) + 1

            interaction = create_interaction(
                db,
                user_id=current_user.id,
                reel=reel,
                event_type="download",
                downloaded=True,
            )

            db.commit()

            return {
                "success": True,
                "status": "completed",
                "download_url": watermarked_url,
                "filename": f"utanexa-reel-{reel.id}.mp4",
                "download_count": reel.download_count,
                "interaction_id": interaction.id,
            }

        # -------------------------------------------------
        # UPLOADTHING REELS
        # -------------------------------------------------
        if not getattr(reel, "uploadthing_file_key", None):
            raise HTTPException(
                status_code=400,
                detail="Reel has no supported media asset",
            )

        if reel.media_processing_status != "completed":
            raise HTTPException(
                status_code=409,
                detail="Reel video is not ready for download yet",
            )

        source_url = reel.video_url

        if not source_url:
            raise HTTPException(
                status_code=400,
                detail="Reel video URL is missing",
            )

        download_record = ReelDownload(
            user_id=current_user.id,
            reel_id=reel.id,
            created_at=utc_now(),
            status="pending",
        )
        db.add(download_record)
        db.flush()

        reel.download_count = (reel.download_count or 0) + 1

        interaction = create_interaction(
            db,
            user_id=current_user.id,
            reel=reel,
            event_type="download",
            downloaded=True,
        )

        db.commit()

        try:
            queued = await enqueue_watermark_download(
                reel_id=reel.id,
                download_id=download_record.id,
                video_url=source_url,
                username=owner_username,
            )

            if not queued:
                raise RuntimeError("Could not enqueue watermark job")

        except Exception as queue_error:
            download_record.status = "failed"
            download_record.error = str(queue_error)[:2000]
            db.commit()

            raise HTTPException(
                status_code=503,
                detail="Could not start Reel download processing",
            )

        return {
            "success": True,
            "status": "pending",
            "download_id": download_record.id,
            "download_url": None,
            "filename": f"utanexa-reel-{reel.id}.mp4",
            "download_count": reel.download_count,
            "interaction_id": interaction.id,
            "message": "Your watermarked download is being prepared",
        }

    except HTTPException:
        db.rollback()
        raise

    except Exception as e:
        db.rollback()
        import traceback
        traceback.print_exc()
        raise HTTPException(
            status_code=500,
            detail=f"Server error: {str(e)}",
        )



@router.get("/downloads/{download_id}")
def get_reel_download_status(
    download_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    download = (
        db.query(ReelDownload)
        .filter(
            ReelDownload.id == download_id,
            ReelDownload.user_id == current_user.id,
        )
        .first()
    )

    if not download:
        raise HTTPException(
            status_code=404,
            detail="Download record not found",
        )

    return {
        "success": True,
        "download_id": download.id,
        "reel_id": download.reel_id,
        "status": download.status,
        "download_url": download.download_url,
        "error": download.error,
        "filename": f"utanexa-reel-{download.reel_id}.mp4",
    }


# =========================================================
# SHARE
# =========================================================

@router.post("/{reel_id}/share")
async def share_reel(
    reel_id: int,
    payload: ShareRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    # Lock this Reel row so simultaneous share requests for the same Reel
    # are processed one at a time (including repeated taps from one account).
    reel = (
        db.query(Reel)
        .filter(Reel.id == reel_id)
        .with_for_update()
        .first()
    )
    if reel is None:
        raise HTTPException(status_code=404, detail="Reel not found")
    ensure_reel_access(db, reel, current_user)

    # Instagram-style total share events: every completed share action counts,
    # including repeated shares by the same account.
    share_type = payload.share_type.strip() if payload.share_type else None
    db.add(ReelShare(
        user_id=current_user.id,
        reel_id=reel_id,
        share_type=share_type,
        created_at=utc_now(),
    ))
    interaction = create_interaction(
        db, user_id=current_user.id, reel=reel,
        event_type="share", shared=True,
    )
    reel.share_count = (reel.share_count or 0) + 1
    db.commit()

    await invalidate_feed_cache()

    return {
        "success": True,
        "share_count": reel.share_count,
        "interaction_id": interaction.id,
    }


# =========================================================
# INTERESTED / NOT INTERESTED
# =========================================================

def _set_reel_interest(
    reel_id: int,
    interested_choice: bool,
    db: Session,
    current_user: User,
):
    reel = get_reel_or_404(db, reel_id)
    ensure_reel_access(db, reel, current_user)

    rows = db.query(ReelInteraction).filter(
        ReelInteraction.user_id == current_user.id,
        ReelInteraction.reel_id == reel_id,
        (ReelInteraction.interested.is_(True)) | (ReelInteraction.not_interested.is_(True)),
    ).all()

    had_interested = any(row.interested for row in rows)
    had_not_interested = any(row.not_interested for row in rows)

    # No-op if the viewer already chose the same intent
    if interested_choice and had_interested and not had_not_interested:
        return {
            "success": True,
            "interested": True,
            "not_interested": False,
            "interested_count": reel.interested_count or 0,
            "not_interested_count": reel.not_interested_count or 0,
        }
    if (not interested_choice) and had_not_interested and not had_interested:
        return {
            "success": True,
            "interested": False,
            "not_interested": True,
            "interested_count": reel.interested_count or 0,
            "not_interested_count": reel.not_interested_count or 0,
        }

    # Roll back previous choice's counters
    if had_interested:
        reel.interested_count = max(0, (reel.interested_count or 0) - 1)
    if had_not_interested:
        reel.not_interested_count = max(0, (reel.not_interested_count or 0) - 1)

    for row in rows:
        row.interested = False
        row.not_interested = False

    if interested_choice:
        reel.interested_count = (reel.interested_count or 0) + 1
    else:
        reel.not_interested_count = (reel.not_interested_count or 0) + 1

    interaction = create_interaction(
        db,
        user_id=current_user.id,
        reel=reel,
        event_type="interested" if interested_choice else "not_interested",
        interested=interested_choice,
        not_interested=(not interested_choice),
    )
    db.commit()
    return {
        "success": True,
        "interested": interested_choice,
        "not_interested": not interested_choice,
        "interested_count": reel.interested_count or 0,
        "not_interested_count": reel.not_interested_count or 0,
        "interaction_id": interaction.id,
    }


@router.post("/{reel_id}/interested")
def mark_interested(
    reel_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return _set_reel_interest(reel_id, True, db, current_user)


@router.post("/{reel_id}/not-interested")
def mark_not_interested(
    reel_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return _set_reel_interest(reel_id, False, db, current_user)



# =========================================================
# COMMENTS
# =========================================================

@router.post("/{reel_id}/comments")
def add_comment(
    reel_id: int,
    payload: CommentRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    reel = get_reel_or_404(db, reel_id)
    ensure_reel_access(db, reel, current_user)

    content = payload.content.strip()
    if not content:
        raise HTTPException(status_code=400, detail="Comment cannot be empty")
    if payload.parent_comment_id is not None:
        parent = db.query(ReelComment).filter(
            ReelComment.id == payload.parent_comment_id,
            ReelComment.reel_id == reel_id,
            ReelComment.is_deleted.is_(False),
        ).first()
        if parent is None:
            raise HTTPException(status_code=404, detail="Parent comment not found")
    comment = ReelComment(
        user_id=current_user.id,
        reel_id=reel_id,
        parent_comment_id=payload.parent_comment_id,
        content=content,
        is_deleted=False,
        created_at=utc_now(),
    )
    db.add(comment)
    reel.comment_count = (reel.comment_count or 0) + 1
    interaction = create_interaction(
        db, user_id=current_user.id, reel=reel,
        event_type="comment", commented=True,
    )
    db.commit()
    db.refresh(comment)

    return {
        "success": True,
        "comment": {
            "id": comment.id,
            "user_id": comment.user_id,
            "reel_id": comment.reel_id,
            "parent_comment_id": comment.parent_comment_id,
            "content": comment.content,
            "created_at": comment.created_at.isoformat() if comment.created_at else None,
            "user": serialize_user(current_user),
        },
        "interaction_id": interaction.id,
    }


@router.get("/{reel_id}/comments")
def get_comments(
    reel_id: int,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    reel = get_reel_or_404(db, reel_id)
    ensure_reel_access(db, reel, current_user)

    comments = (
        db.query(ReelComment)
        .filter(ReelComment.reel_id == reel_id, ReelComment.is_deleted.is_(False))
        .order_by(ReelComment.created_at.desc(), ReelComment.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )

    response = []
    for comment in comments:
        user = get_creator(db, comment.user_id)
        likes_count = db.query(ReelCommentLike).filter(
            ReelCommentLike.comment_id == comment.id,
        ).count()
        liked = db.query(ReelCommentLike.id).filter(
            ReelCommentLike.comment_id == comment.id,
            ReelCommentLike.user_id == current_user.id,
        ).first() is not None

        response.append({
            "id": comment.id,
            "user_id": comment.user_id,
            "reel_id": comment.reel_id,
            "parent_comment_id": comment.parent_comment_id,
            "likes_count": likes_count,
            "liked": liked,
            "content": comment.content,
            "created_at": comment.created_at.isoformat() if comment.created_at else None,
            "user": serialize_user(user),
        })

    return {
        "success": True,
        "comments": response,
        "count": len(response),
        "limit": limit,
        "offset": offset,
    }


@router.post("/comments/{comment_id}/like")
def toggle_comment_like(
    comment_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    comment = db.query(ReelComment).filter(
        ReelComment.id == comment_id,
        ReelComment.is_deleted.is_(False),
    ).first()
    if comment is None:
        raise HTTPException(status_code=404, detail="Comment not found")
    reel = get_reel_or_404(db, comment.reel_id)
    ensure_reel_access(db, reel, current_user)

    existing = db.query(ReelCommentLike).filter(
        ReelCommentLike.comment_id == comment_id,
        ReelCommentLike.user_id == current_user.id,
    ).first()

    if existing:
        db.delete(existing)
        liked = False
    else:
        db.add(ReelCommentLike(comment_id=comment_id, user_id=current_user.id))
        liked = True

    db.commit()

    likes_count = db.query(ReelCommentLike).filter(
        ReelCommentLike.comment_id == comment_id,
    ).count()

    return {
        "success": True,
        "comment_id": comment_id,
        "liked": liked,
        "likes_count": likes_count,
    }


@router.delete("/{reel_id}/comments/{comment_id}")
def delete_comment(
    reel_id: int,
    comment_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    reel = get_reel_or_404(db, reel_id)
    ensure_reel_access(db, reel, current_user)
    comment = db.query(ReelComment).filter(
        ReelComment.id == comment_id,
        ReelComment.reel_id == reel_id,
    ).first()

    if comment is None:
        raise HTTPException(status_code=404, detail="Comment not found")
    if comment.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="You can delete only your own comment")
    if comment.is_deleted:
        return {"success": True, "message": "Comment already deleted"}

    comment.is_deleted = True
    reel.comment_count = max(0, (reel.comment_count or 0) - 1)
    interaction = create_interaction(
        db, user_id=current_user.id, reel=reel, event_type="comment_delete",
    )
    db.commit()
    return {
        "success": True,
        "message": "Comment deleted successfully",
        "comment_id": comment.id,
        "comment_count": reel.comment_count,
        "interaction_id": interaction.id,
    }


# =========================================================
# REPORT & DELETE
# =========================================================

@router.post("/{reel_id}/report")
def report_reel(
    reel_id: int,
    payload: ReportRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    reel = get_reel_or_404(db, reel_id)
    ensure_reel_access(db, reel, current_user)

    reason = payload.reason.strip()
    if not reason:
        raise HTTPException(status_code=400, detail="Report reason is required")
    description = payload.description.strip() if payload.description else None
    report = ReelReport(
        user_id=current_user.id,
        reel_id=reel_id,
        reason=reason,
        description=description,
        created_at=utc_now(),
    )
    db.add(report)
    interaction = create_interaction(
        db, user_id=current_user.id, reel=reel, event_type="report",
    )
    db.commit()

    return {
        "success": True,
        "message": "Reel reported successfully",
        "report_id": report.id,
        "interaction_id": interaction.id,
    }



@router.delete("/{reel_id}")
async def delete_my_reel(
    reel_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    reel = (
        db.query(Reel)
        .filter(Reel.id == reel_id)
        .with_for_update()
        .first()
    )

    if reel is None:
        raise HTTPException(status_code=404, detail="Reel not found")

    if (
        reel.status in {"deleting", "deleted"}
        or reel.visibility in {"deleting", "deleted"}
    ):
        raise HTTPException(status_code=404, detail="Reel not found")

    if reel.user_id != current_user.id:
        raise HTTPException(
            status_code=403,
            detail="You can delete only your own reel",
        )

    # Collect UploadThing media keys.
    uploadthing_keys = list(dict.fromkeys(
        key for key in [
            getattr(reel, "uploadthing_file_key", None),
            getattr(reel, "uploadthing_processed_file_key", None),
            getattr(reel, "thumbnail_file_key", None),
        ]
        if key
    ))

    cloudinary_public_id = getattr(
        reel,
        "cloudinary_public_id",
        None,
    )

    # Mixed storage needs manual review to avoid partial deletion.
    if uploadthing_keys and cloudinary_public_id:
        raise HTTPException(
            status_code=409,
            detail="Reel has both UploadThing and Cloudinary assets. Admin review required.",
        )

    if not uploadthing_keys and not cloudinary_public_id:
        raise HTTPException(
            status_code=409,
            detail="No media storage identifiers found. Reel was not deleted.",
        )

    is_uploadthing = bool(uploadthing_keys)

    if not is_uploadthing and not cloudinary_ready():
        raise HTTPException(
            status_code=503,
            detail="Cloudinary is not configured. Reel was not deleted.",
        )

    previous_status = reel.status
    previous_visibility = reel.visibility

    # Phase 1: Hide the Reel before deleting media.
    reel.status = "deleting"
    reel.visibility = "deleting"
    reel.updated_at = utc_now()

    try:
        db.commit()
    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Could not hide Reel. Media was not deleted.",
        )

    await invalidate_feed_cache()

    # Phase 2: Delete media from the correct storage provider.
    if is_uploadthing:
        try:
            deleted = await delete_media_batch(uploadthing_keys)
        except Exception:
            logger.exception(
                "[Reels] UploadThing deletion failed for reel %s",
                reel_id,
            )
            deleted = False

        if not deleted:
            # Keep the Reel hidden. Some files may already have been deleted.
            await invalidate_feed_cache()
            raise HTTPException(
                status_code=502,
                detail="UploadThing deletion failed. Reel remains hidden for admin review.",
            )

    else:
        try:
            result = cloudinary.uploader.destroy(
                cloudinary_public_id,
                resource_type="video",
                invalidate=True,
            )

            result_status = (
                result.get("result")
                if isinstance(result, dict)
                else None
            )

            if result_status == "not found":
                try:
                    cloudinary.api.resource(
                        cloudinary_public_id,
                        resource_type="video",
                    )
                except cloudinary.exceptions.NotFound:
                    pass
                else:
                    raise RuntimeError(
                        "Cloudinary asset still exists"
                    )

            elif result_status != "ok":
                raise RuntimeError(
                    "Cloudinary deletion was not confirmed"
                )

        except Exception:
            logger.exception(
                "[Reels] Cloudinary deletion failed for reel %s",
                reel_id,
            )

            # Restore only for legacy Cloudinary deletion failure.
            try:
                db.rollback()
                current_reel = (
                    db.query(Reel)
                    .filter(Reel.id == reel_id)
                    .with_for_update()
                    .first()
                )

                if (
                    current_reel
                    and current_reel.status == "deleting"
                    and current_reel.visibility == "deleting"
                ):
                    current_reel.status = previous_status
                    current_reel.visibility = previous_visibility
                    current_reel.updated_at = utc_now()
                    db.commit()

            except Exception:
                db.rollback()
                # Keep hidden for admin review.

            await invalidate_feed_cache()

            raise HTTPException(
                status_code=502,
                detail="Cloudinary deletion failed. Please retry or contact admin.",
            )

    # Phase 3: Mark the Reel as deleted.
    try:
        current_reel = (
            db.query(Reel)
            .filter(Reel.id == reel_id)
            .with_for_update()
            .first()
        )

        if current_reel is None:
            raise RuntimeError("Reel record disappeared")

        current_reel.status = "deleted"
        current_reel.visibility = "deleted"
        current_reel.updated_at = utc_now()

        db.commit()

    except Exception:
        db.rollback()
        await invalidate_feed_cache()

        raise HTTPException(
            status_code=500,
            detail="Media deleted. Reel remains hidden for admin review.",
        )

    await invalidate_feed_cache()
    await invalidate_profile_feeds(current_user.id)
    await invalidate_search_feeds()

    return {
        "success": True,
        "message": "Reel permanently deleted",
        "storage_deleted": (
            "uploadthing" if is_uploadthing else "cloudinary"
        ),
        "deleted_file_count": (
            len(uploadthing_keys) if is_uploadthing else 1
        ),
        "record_preserved": True,
    }

    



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

    saved = db.query(ReelSave).filter(
        ReelSave.user_id == current_user.id,
        ReelSave.reel_id == reel_id,
    ).first() is not None
    liked = db.query(ReelLike.id).filter(
        ReelLike.user_id == current_user.id,
        ReelLike.reel_id == reel_id,
    ).first() is not None

    interested = db.query(ReelInteraction).filter(
        ReelInteraction.user_id == current_user.id,
        ReelInteraction.reel_id == reel_id,
        ReelInteraction.interested.is_(True),
    ).first() is not None

    not_interested = db.query(ReelInteraction).filter(
        ReelInteraction.user_id == current_user.id,
        ReelInteraction.reel_id == reel_id,
        ReelInteraction.not_interested.is_(True),
    ).first() is not None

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
            if ai_feature else None
        ),
    }
