# backend/schemas/reel.py
from datetime import datetime
from typing import Optional, List
from pydantic import Field

from .common import BaseSchema
def serialize_reel_for_feed(reel) -> dict:
    return {
        "id": reel.id,
        "user_id": reel.user_id,
        "video_url": reel.video_url,
        "thumbnail_url": reel.thumbnail_url,
        "cloudinary_public_id": getattr(reel, "cloudinary_public_id", None),
        "duration": float(reel.duration or 0),
        "file_size": int(getattr(reel, "file_size", 0) or 0),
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
        "likes_count": int(getattr(reel, "likes_count", 0) or 0),
        "interested_count": int(reel.interested_count or 0),
        "not_interested_count": int(reel.not_interested_count or 0),
        "two_star_count": int(getattr(reel, "two_star_count", 0) or 0),
        "three_star_count": int(getattr(reel, "three_star_count", 0) or 0),
        "ai_processed": bool(reel.ai_processed),
        "ai_processing_status": getattr(reel, "ai_processing_status", None),
        "ai_category": reel.ai_category,
        "ai_confidence": getattr(reel, "ai_confidence", None),
        "is_safe": bool(reel.is_safe),
        "created_at": reel.created_at.isoformat() if reel.created_at else None,
        "updated_at": reel.updated_at.isoformat() if reel.updated_at else None,
    }

class ReelCreate(BaseSchema):
    video_url: str
    thumbnail_url: Optional[str] = None
    caption: Optional[str] = None
    hashtags: Optional[str] = None
    language: Optional[str] = None
    category: Optional[str] = None
    visibility: str = "public"


class ReelResponse(BaseSchema):
    id: int
    user_id: int
    video_url: str
    thumbnail_url: Optional[str] = None
    duration: float
    caption: Optional[str] = None
    hashtags: Optional[str] = None
    language: Optional[str] = None
    category: Optional[str] = None
    visibility: str
    status: str
    views_count: int
    unique_views_count: int
    completed_views_count: int
    replay_count: int
    share_count: int
    save_count: int
    download_count: int
    comment_count: int
    interested_count: int
    not_interested_count: int
    ai_processed: bool
    ai_category: Optional[str] = None
    is_safe: bool
    created_at: datetime
    updated_at: datetime


class ReelCommentCreate(BaseSchema):
    content: str = Field(..., min_length=1)
    parent_comment_id: Optional[int] = None


class ReelCommentResponse(BaseSchema):
    id: int
    user_id: int
    reel_id: int
    parent_comment_id: Optional[int] = None
    content: str
    is_deleted: bool
    created_at: datetime
    updated_at: datetime


class ReelInteractionEvent(BaseSchema):
    reel_id: int
    creator_id: int
    event_type: str
    session_id: Optional[str] = None
    feed_position: Optional[int] = None
    source: Optional[str] = None
    watch_time: float = 0
    watch_percentage: float = 0
    completed: bool = False
    replayed: bool = False
    replay_count: int = 0
    interested: bool = False
    not_interested: bool = False
    saved: bool = False
    downloaded: bool = False
    shared: bool = False
    commented: bool = False
    muted: bool = False


class ReelReportRequest(BaseSchema):
    reason: str = Field(..., max_length=100)
    description: Optional[str] = None
