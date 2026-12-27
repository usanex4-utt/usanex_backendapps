from __future__ import annotations
from typing import Any, Optional
from fastapi import (
    HTTPException,
)
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from sqlalchemy import func
from ...database.models import (
    User,
    Reel,
    ReelSave,
    ReelRepost,
    ReelLike,
    ReelInteraction,
    UserFollow,
)
from ...services.access_control import (
    can_view_profile_content,
    PRIVATE_CONTENT_MESSAGE,
)
from .s01_configure_cloudinary import (
    MAX_CAPTION_LENGTH,
    MAX_COMMENT_LENGTH,
    MAX_HASHTAGS_LENGTH,
    MAX_REPORT_DESCRIPTION,
    _attach_viewer_flags,
    get_creator,
    serialize_reel,
    utc_now,
)


def serialize_reel_for_viewer(
    db: Session,
    reel: Reel,
    viewer_id: int,
    creator: Optional[User] = None,
) -> dict[str, Any]:
    if creator is None:
        creator = get_creator(db, reel.user_id)

    is_liked = (
        db.query(ReelLike.id)
        .filter(
            ReelLike.reel_id == reel.id,
            ReelLike.user_id == viewer_id,
        )
        .first()
        is not None
    )

    is_saved = (
        db.query(ReelSave.id)
        .filter(
            ReelSave.reel_id == reel.id,
            ReelSave.user_id == viewer_id,
        )
        .first()
        is not None
    )
    is_reposted = (
        db.query(ReelRepost.id)
        .filter(
            ReelRepost.reel_id == reel.id,
            ReelRepost.user_id == viewer_id,
        )
        .first()
        is not None
    )
    repost_count = (
        db.query(func.count(ReelRepost.id))
        .filter(
            ReelRepost.reel_id == reel.id,
        )
        .scalar()
        or 0
    )

    is_following = False
    if creator is not None and creator.id != viewer_id:
        is_following = (
            db.query(UserFollow.id)
            .filter(
                UserFollow.follower_id == viewer_id,
                UserFollow.following_id == reel.user_id,
            )
            .first()
            is not None
        )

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
            for row in db.query(ReelLike.reel_id)
            .filter(
                ReelLike.user_id == viewer_id,
                ReelLike.reel_id.in_(reel_ids),
            )
            .all()
        }
        saved_ids = {
            row[0]
            for row in db.query(ReelSave.reel_id)
            .filter(
                ReelSave.user_id == viewer_id,
                ReelSave.reel_id.in_(reel_ids),
            )
            .all()
        }

        reposted_ids = {
            row[0]
            for row in db.query(ReelRepost.reel_id)
            .filter(
                ReelRepost.user_id == viewer_id,
                ReelRepost.reel_id.in_(reel_ids),
            )
            .all()
        }

        repost_counts = {
            row[0]: int(row[1] or 0)
            for row in db.query(
                ReelRepost.reel_id,
                func.count(ReelRepost.id),
            )
            .filter(ReelRepost.reel_id.in_(reel_ids))
            .group_by(ReelRepost.reel_id)
            .all()
        }

    if creator_ids:
        following_ids = {
            row[0]
            for row in db.query(UserFollow.following_id)
            .filter(
                UserFollow.follower_id == viewer_id,
                UserFollow.following_id.in_(creator_ids),
            )
            .all()
        }

    creators: dict[int, User] = {}
    if creator_ids:
        creators = {
            u.id: u for u in db.query(User).filter(User.id.in_(creator_ids)).all()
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


def ensure_reel_access(db: Session, reel: Reel, current_user: User) -> None:
    if reel.status in {"deleting", "deleted"} or reel.visibility in {
        "deleting",
        "deleted",
    }:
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
