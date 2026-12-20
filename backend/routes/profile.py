
import logging
import os
import tempfile
from uuid import uuid4

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    UploadFile,
    File,
)
from pydantic import BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from ..services.uploadthing_service import (
    upload_media,
    delete_media,
)
from ..database.database import get_db
from ..database.models import (
    Post,
    Reel,
    User,
    UserConnection,
    UserFollow,
)
from .auth import get_current_user_from_request

from backend.ai_spirit.models import (
    AiSpirit,
    AiSpiritConsent,
)

logger = logging.getLogger(__name__)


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

    return len(
        get_connected_user_ids(db, user_id)
    )


# =========================================================
# FOLLOWERS / FOLLOWING
# =========================================================

def get_followers_count(
    db: Session,
    user_id: int,
) -> int:

    count = (
        db.query(func.count(UserFollow.id))
        .filter(
            UserFollow.following_id == user_id
        )
        .scalar()
    )

    return int(count or 0)


def get_following_count(
    db: Session,
    user_id: int,
) -> int:

    count = (
        db.query(func.count(UserFollow.id))
        .filter(
            UserFollow.follower_id == user_id
        )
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
        .filter(
            Post.user_id == user_id
        )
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

    base_query = (
        db.query(Reel.id)
        .filter(
            Reel.user_id == user_id,
            Reel.status.notin_([
                "deleting",
                "deleted",
            ]),
            Reel.visibility.notin_([
                "deleting",
                "deleted",
            ]),
        )
    )

    reels_count = (
        base_query
        .filter(Reel.duration < 150)
        .count()
    )

    videos_count = (
        base_query
        .filter(
            Reel.duration >= 150,
            Reel.duration <= 600,
        )
        .count()
    )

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
        "views": int(
            getattr(post, "views", 0) or 0
        ),
        "created_at": (
            post.created_at.isoformat()
            if getattr(post, "created_at", None)
            else None
        ),
    }


# =========================================================
# AI SPIRIT AVAILABILITY
# =========================================================

def check_ai_spirit_availability(
    db: Session,
    current_user: User,
    target_user: User,
    connected: bool,
) -> bool:

    # Never expose AI Spirit to disconnected users.
    if current_user.id == target_user.id:
        return False

    if not connected:
        return False

    # Check whether owner has an enabled AI Spirit.
    spirit = (
        db.query(AiSpirit)
        .filter(
            AiSpirit.owner_id == target_user.id,
            AiSpirit.enabled.is_(True),
        )
        .first()
    )

    if spirit is None:
        return False

    # Check owner's consent for connected users.
    consent = (
        db.query(AiSpiritConsent)
        .filter(
            AiSpiritConsent.owner_id == target_user.id,
            AiSpiritConsent.learning_enabled.is_(True),
            AiSpiritConsent.allow_connected_users.is_(True),
            AiSpiritConsent.revoked_at.is_(None),
        )
        .first()
    )

    return consent is not None


# =========================================================
# PROFILE RESPONSE BUILDER
# =========================================================

def build_profile_response(
    db: Session,
    current_user: User,
    target_user: User,
    is_self: bool,
):

    # Connection status.
    connected = is_connected(
        db=db,
        user_one_id=current_user.id,
        user_two_id=target_user.id,
    )

    # AI Spirit availability.
    ai_spirit_available = check_ai_spirit_availability(
        db=db,
        current_user=current_user,
        target_user=target_user,
        connected=connected,
    )

    # Followers.
    followers_count = get_followers_count(
        db,
        target_user.id,
    )

    # Following.
    following_count = get_following_count(
        db,
        target_user.id,
    )

    # Connections.
    connected_count = get_connected_count(
        db,
        target_user.id,
    )

    # Posts.
    posts = get_user_posts(
        db,
        target_user.id,
    )

    # Reels and videos.
    reels_count, videos_count = get_user_reel_video_counts(
        db,
        target_user.id,
    )

    # Total content count includes regular posts, Reels, and videos.
    total_posts_count = (
        len(posts)
        + reels_count
        + videos_count
    )

    # Serialize posts.
    content = [
        serialize_post(post)
        for post in posts
    ]

    # Final response.
    return {
        "success": True,

        "user": {
            "id": target_user.id,
            "user_id": target_user.user_id,
            "username": target_user.username,
            "name": target_user.name,
            "profile_photo": target_user.profile_photo,
            "bio": target_user.bio,
            "website": target_user.website,
            "instagram": target_user.instagram,
            "social_link": target_user.social_link,
            "is_private": bool(target_user.is_private),
        },

        "ai_spirit_available": ai_spirit_available,

        "relationship": {
            "is_self": is_self,
            "is_connected": connected,
        },

        "stats": {
            "followers": followers_count,
            "connected": connected_count,
            "following": following_count,
            "posts": total_posts_count,
            "reels": reels_count,
            "videos": videos_count,
        },

        "content": content,
    }


# =========================================================
# GET MY PROFILE
# =========================================================

@router.get("/me")
async def get_my_profile(
    request: Request,
    db: Session = Depends(get_db),
):

    current_user = await get_current_user_from_request(
        request=request,
        db=db,
    )

    if current_user is None:
        raise HTTPException(
            status_code=401,
            detail="Authentication required",
        )

    return build_profile_response(
        db=db,
        current_user=current_user,
        target_user=current_user,
        is_self=True,
    )


# =========================================================
# UPDATE MY PROFILE
# =========================================================

@router.put("/me")
async def update_my_profile(
    data: UpdateProfileRequest,
    request: Request,
    db: Session = Depends(get_db),
):

    current_user = await get_current_user_from_request(
        request=request,
        db=db,
    )

    if current_user is None:
        raise HTTPException(
            status_code=401,
            detail="Authentication required",
        )

    name = data.name.strip()

    if not name:
        raise HTTPException(
            status_code=400,
            detail="Name cannot be empty",
        )

    if len(name) > 100:
        raise HTTPException(
            status_code=400,
            detail="Name must be 100 characters or less.",
        )

    current_user.name = name
    current_user.bio = clean_optional_text(data.bio)
    current_user.website = clean_optional_text(data.website)
    current_user.instagram = clean_optional_text(data.instagram)
    current_user.social_link = clean_optional_text(data.social_link)

    try:
        db.add(current_user)
        db.commit()
        db.refresh(current_user)

    except Exception:
        db.rollback()

        logger.exception("Profile update failed")

        raise HTTPException(
            status_code=500,
            detail="Unable to update profile.",
        )

    return {
        "success": True,
        "message": "Profile updated successfully",

        "user": {
            "id": current_user.id,
            "user_id": current_user.user_id,
            "username": current_user.username,
            "name": current_user.name,
            "profile_photo": current_user.profile_photo,
            "bio": current_user.bio,
            "website": current_user.website,
            "instagram": current_user.instagram,
            "social_link": current_user.social_link,
            "is_private": bool(current_user.is_private),
        },
    }


# =========================================================
# UPDATE MY PRIVACY
# =========================================================

@router.patch("/me/privacy")
async def update_my_privacy(
    body: PrivacyToggleBody,
    request: Request,
    db: Session = Depends(get_db),
):

    user = await get_current_user_from_request(
        request=request,
        db=db,
    )

    if user is None:
        raise HTTPException(
            status_code=401,
            detail="Login required",
        )

    try:
        user.is_private = body.is_private

        db.add(user)
        db.commit()
        db.refresh(user)

    except Exception:
        db.rollback()

        logger.exception("Privacy update failed")

        raise HTTPException(
            status_code=500,
            detail="Unable to update privacy settings",
        )

    return {
        "success": True,
        "is_private": bool(user.is_private),
        "message": "Privacy settings updated successfully",
    }


# =========================================================
# GET REEL PREFERENCES
# =========================================================

@router.get("/me/reel-preferences")
async def get_reel_preferences(
    request: Request,
    db: Session = Depends(get_db),
):

    user = await get_current_user_from_request(
        request=request,
        db=db,
    )

    if user is None:
        raise HTTPException(
            status_code=401,
            detail="Login required",
        )

    return {
        "success": True,
        "hide_reel_counts": bool(user.hide_reel_counts),
        "disable_reel_downloads": bool(user.disable_reel_downloads),
    }


# =========================================================
# UPDATE REEL PREFERENCES
# =========================================================

@router.patch("/me/reel-preferences")
async def update_reel_preferences(
    body: ReelPreferencesBody,
    request: Request,
    db: Session = Depends(get_db),
):

    user = await get_current_user_from_request(
        request=request,
        db=db,
    )

    if user is None:
        raise HTTPException(
            status_code=401,
            detail="Login required",
        )

    if (
        body.hide_reel_counts is None
        and body.disable_reel_downloads is None
    ):
        raise HTTPException(
            status_code=400,
            detail="At least one preference is required",
        )

    try:

        if body.hide_reel_counts is not None:
            user.hide_reel_counts = body.hide_reel_counts

        if body.disable_reel_downloads is not None:
            user.disable_reel_downloads = body.disable_reel_downloads

        db.add(user)
        db.commit()
        db.refresh(user)

    except Exception:
        db.rollback()

        logger.exception("Reel preferences update failed")

        raise HTTPException(
            status_code=500,
            detail="Unable to update Reel preferences",
        )

    # Invalidate feed caches.
    try:
        from .reels import invalidate_feed_cache

        await invalidate_feed_cache()

    except Exception:
        logger.exception(
            "Unable to invalidate Reel feed cache"
        )

    return {
        "success": True,
        "hide_reel_counts": bool(user.hide_reel_counts),
        "disable_reel_downloads": bool(user.disable_reel_downloads),
        "message": "Reel preferences updated successfully",
    }


# =========================================================
# UPLOAD PROFILE PHOTO (UPLOADTHING)
# =========================================================

@router.post("/me/photo")
async def upload_profile_photo(
    request: Request,
    photo: UploadFile = File(...),
    db: Session = Depends(get_db),
):

    current_user = await get_current_user_from_request(
        request=request,
        db=db,
    )

    if current_user is None:
        raise HTTPException(
            status_code=401,
            detail="Authentication required",
        )

    content_type = (
        photo.content_type or ""
    ).lower()

    if content_type not in ALLOWED_IMAGE_TYPES:
        raise HTTPException(
            status_code=400,
            detail="Only JPG, PNG, WEBP or GIF images are allowed.",
        )

    file_data = await photo.read()

    if not file_data:
        raise HTTPException(
            status_code=400,
            detail="Empty image file.",
        )

    if len(file_data) > MAX_PROFILE_PHOTO_SIZE:
        raise HTTPException(
            status_code=400,
            detail="Profile photo must be 10 MB or smaller.",
        )

    extensions = {
        "image/jpeg": ".jpg",
        "image/png": ".png",
        "image/webp": ".webp",
        "image/gif": ".gif",
    }

    extension = extensions[content_type]

    filename = (
        f"user_{current_user.id}_"
        f"{uuid4().hex}{extension}"
    )

    temp_path = None
    file_key = None
    database_saved = False

    try:

        # Create temporary file.
        with tempfile.NamedTemporaryFile(
            delete=False,
            suffix=extension,
        ) as temp_file:

            temp_path = temp_file.name
            temp_file.write(file_data)

        # Upload to UploadThing.
        result = await upload_media(
            temp_path,
            filename,
            content_type,
        )

        photo_url = result.get("url")
        file_key = result.get("fileKey")

        if not photo_url or not file_key:
            raise RuntimeError(
                "UploadThing did not return photo URL or file key"
            )

        # Update database.
        current_user.profile_photo = photo_url

        db.add(current_user)
        db.commit()

        database_saved = True

        db.refresh(current_user)

        return {
            "success": True,
            "message": "Profile photo updated successfully",
            "profile_photo": current_user.profile_photo,

            "user": {
                "id": current_user.id,
                "user_id": current_user.user_id,
                "username": current_user.username,
                "name": current_user.name,
                "profile_photo": current_user.profile_photo,
                "is_private": bool(current_user.is_private),
            },
        }

    except HTTPException:

        db.rollback()
        raise

    except Exception:

        db.rollback()

        logger.exception(
            "UploadThing profile photo upload failed"
        )

        # Delete uploaded file only if DB save did not succeed.
        if file_key and not database_saved:
            try:
                await delete_media(file_key)
            except Exception:
                logger.exception(
                    "Failed to cleanup uploaded profile photo"
                )

        raise HTTPException(
            status_code=500,
            detail="Unable to upload profile photo.",
        )

    finally:

        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                logger.warning(
                    "Unable to remove temporary profile photo"
                )

        await photo.close()


# =========================================================
# GET OTHER USER PROFILE
# =========================================================

@router.get("/{user_id}")
async def get_profile(
    user_id: str,
    request: Request,
    db: Session = Depends(get_db),
):

    # Authenticate.
    current_user = await get_current_user_from_request(
        request=request,
        db=db,
    )

    if current_user is None:
        raise HTTPException(
            status_code=401,
            detail="Authentication required",
        )

    # Find target user.
    target_user = (
        db.query(User)
        .filter(
            User.user_id == user_id
        )
        .first()
    )

    if target_user is None:
        raise HTTPException(
            status_code=404,
            detail="User not found",
        )

    # Check whether the profile belongs to current user.
    is_self = (
        current_user.id == target_user.id
    )

    # Check private account permissions.
    if not can_view_user_content(
        db=db,
        current_user=current_user,
        target_user=target_user,
    ):

        raise HTTPException(
            status_code=403,
            detail=(
                "This account is private. "
                "Connect with this user to view their profile."
            ),
        )

    # Build profile response.
    return build_profile_response(
        db=db,
        current_user=current_user,
        target_user=target_user,
        is_self=is_self,
    )
