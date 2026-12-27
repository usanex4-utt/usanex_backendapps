from __future__ import annotations
import logging
import os
from datetime import datetime, timezone
from typing import Any, Optional
import cloudinary
import cloudinary.uploader
import cloudinary.api
import cloudinary.exceptions
import cloudinary.utils
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
)
from sqlalchemy.orm import Session
from ...core.redis_client import get_redis
from ...database.database import get_db
from ...database.models import (
    User,
    UserSession,
    Reel,
)
from ...services.redis import session_service


# =========================================================
# ROUTER
# =========================================================

logger = logging.getLogger(__package__)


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


def get_creator(db: Session, user_id: int) -> Optional[User]:
    return db.query(User).filter(User.id == user_id).first()
