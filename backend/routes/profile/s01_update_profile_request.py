import logging
from fastapi import (
    APIRouter,
)
from pydantic import BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.orm import Session
from ...database.models import (
    Post,
    Reel,
    User,
    UserConnection,
    UserFollow,
)


logger = logging.getLogger(__package__)


# =========================================================
# ROUTER
# =========================================================

router = APIRouter(
    prefix="/api/profile",
    tags=["profile"],
)


# =========================================================
# CONSTANTS
# =========================================================

ALLOWED_IMAGE_TYPES = {
    "image/jpeg",
    "image/png",
    "image/webp",
    "image/gif",
}


MAX_PROFILE_PHOTO_SIZE = 10 * 1024 * 1024


# =========================================================
# REQUEST SCHEMAS
# =========================================================


class UpdateProfileRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    bio: str | None = Field(default=None, max_length=500)
    website: str | None = Field(default=None, max_length=500)
    instagram: str | None = Field(default=None, max_length=500)
    social_link: str | None = Field(default=None, max_length=500)
    district: str | None = Field(default=None, max_length=100)
    state: str | None = Field(default=None, max_length=100)
    country: str | None = Field(default=None, max_length=100)
    gender: str | None = Field(default=None, max_length=30)
    account_type: str | None = Field(default=None, max_length=20)


class PrivacyToggleBody(BaseModel):
    is_private: bool


class ReelPreferencesBody(BaseModel):
    hide_reel_counts: bool | None = None
    disable_reel_downloads: bool | None = None


# =========================================================
# TEXT CLEANER
# =========================================================


def clean_optional_text(value):
    if value is None:
        return None

    value = str(value).strip()

    return value or None


# =========================================================
# CONNECTION CHECK
# =========================================================


def is_connected(
    db: Session,
    user_one_id: int,
    user_two_id: int,
) -> bool:

    if user_one_id == user_two_id:
        return True

    connection = (
        db.query(UserConnection.id)
        .filter(
            UserConnection.status == "connected",
            or_(
                (
                    (UserConnection.user_one_id == user_one_id)
                    & (UserConnection.user_two_id == user_two_id)
                ),
                (
                    (UserConnection.user_one_id == user_two_id)
                    & (UserConnection.user_two_id == user_one_id)
                ),
            ),
        )
        .first()
    )

    return connection is not None


# =========================================================
# PRIVATE ACCOUNT ACCESS CHECK
# =========================================================


def can_view_user_content(
    db: Session,
    current_user: User,
    target_user: User,
) -> bool:

    # Own profile is always accessible.
    if current_user.id == target_user.id:
        return True

    # Public profiles are accessible to authenticated users.
    if not bool(target_user.is_private):
        return True

    # Private profiles require an accepted connection.
    return is_connected(
        db=db,
        user_one_id=current_user.id,
        user_two_id=target_user.id,
    )


# =========================================================
# CONNECTED USER IDS
# =========================================================


def get_connected_user_ids(
    db: Session,
    user_id: int,
) -> set[int]:

    rows = (
        db.query(
            UserConnection.user_one_id,
            UserConnection.user_two_id,
        )
        .filter(
            UserConnection.status == "connected",
            or_(
                UserConnection.user_one_id == user_id,
                UserConnection.user_two_id == user_id,
            ),
        )
        .all()
    )

    connected_ids = set()

    for row in rows:
        if row.user_one_id == user_id:
            if row.user_two_id != user_id:
                connected_ids.add(row.user_two_id)

        elif row.user_two_id == user_id:
            if row.user_one_id != user_id:
                connected_ids.add(row.user_one_id)

    return connected_ids


def get_connected_count(
    db: Session,
    user_id: int,
) -> int:

    return len(get_connected_user_ids(db, user_id))


# =========================================================
# FOLLOWERS / FOLLOWING
# =========================================================


def get_followers_count(
    db: Session,
    user_id: int,
) -> int:

    count = (
        db.query(func.count(UserFollow.id))
        .filter(UserFollow.following_id == user_id)
        .scalar()
    )

    return int(count or 0)


def get_following_count(
    db: Session,
    user_id: int,
) -> int:

    count = (
        db.query(func.count(UserFollow.id))
        .filter(UserFollow.follower_id == user_id)
        .scalar()
    )

    return int(count or 0)


# =========================================================
# USER POSTS
# =========================================================


def get_user_posts(
    db: Session,
    user_id: int,
):

    return (
        db.query(Post)
        .filter(Post.user_id == user_id)
        .order_by(
            Post.created_at.desc(),
            Post.id.desc(),
        )
        .all()
    )


# =========================================================
# REEL / VIDEO COUNTS
# =========================================================


def get_user_reel_video_counts(
    db: Session,
    user_id: int,
):

    base_query = db.query(Reel.id).filter(
        Reel.user_id == user_id,
        Reel.status.notin_(
            [
                "deleting",
                "deleted",
            ]
        ),
        Reel.visibility.notin_(
            [
                "deleting",
                "deleted",
            ]
        ),
    )

    reels_count = base_query.filter(Reel.duration < 150).count()

    videos_count = base_query.filter(
        Reel.duration >= 150,
        Reel.duration <= 600,
    ).count()

    return reels_count, videos_count


# =========================================================
# POST SERIALIZER
# =========================================================


def serialize_post(post):

    return {
        "id": post.id,
        "content": getattr(post, "content", None) or "",
        "media_url": getattr(post, "media_url", None) or "",
        "media_type": getattr(post, "media_type", None) or "",
        "views": int(getattr(post, "views", 0) or 0),
        "created_at": (
            post.created_at.isoformat() if getattr(post, "created_at", None) else None
        ),
    }
