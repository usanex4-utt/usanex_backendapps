import logging
import os
import tempfile
from typing import Optional
from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session
from ...database.database import get_db
from ...database.models import (
    Post,
    PostMedia,
    PostLike,
    PostComment,
    PostInteraction,
    PostRecommendationFeedback,
    User,
    UserFollow,
)
from ...services.uploadthing_service import upload_media
from ..auth import get_current_user_from_request


logger = logging.getLogger(__package__)


router = APIRouter(prefix="/api/posts", tags=["posts"])


MAX_MEDIA_ITEMS = 10


MAX_UPLOAD_BYTES = 50 * 1024 * 1024


ALLOWED_TYPES = {"image/jpeg", "image/png", "image/webp"}


class PostCreateBody(BaseModel):
    caption: Optional[str] = Field(default=None, max_length=5000)
    media: list[dict] = Field(default_factory=list, max_length=MAX_MEDIA_ITEMS)
    visibility: str = "public"


class CommentBody(BaseModel):
    content: str = Field(min_length=1, max_length=2000)
    parent_id: Optional[int] = None


class RecommendationFeedbackBody(BaseModel):
    feedback: str = Field(pattern="^(interested|not_interested|none)$")


class PostReportBody(BaseModel):
    reason: str = Field(min_length=1, max_length=100)
    description: Optional[str] = Field(default=None, max_length=2000)


def _require_user(user):
    if user is None:
        raise HTTPException(status_code=401, detail="Login required")
    return user


def _serialize_many(posts, db, viewer_id):
    """Serialize a page of posts with batched queries instead of per-post queries."""
    if not posts:
        return []

    post_ids = [post.id for post in posts]
    owner_ids = {post.user_id for post in posts}

    media_by_post = {}
    for media in (
        db.query(PostMedia)
        .filter(PostMedia.post_id.in_(post_ids))
        .order_by(PostMedia.post_id.asc(), PostMedia.position.asc())
        .all()
    ):
        media_by_post.setdefault(media.post_id, []).append(media)

    like_counts = {
        post_id: count
        for post_id, count in (
            db.query(PostLike.post_id, func.count(PostLike.id))
            .filter(PostLike.post_id.in_(post_ids))
            .group_by(PostLike.post_id)
            .all()
        )
    }
    comment_counts = {
        post_id: count
        for post_id, count in (
            db.query(PostComment.post_id, func.count(PostComment.id))
            .filter(PostComment.post_id.in_(post_ids))
            .group_by(PostComment.post_id)
            .all()
        )
    }

    interaction_counts = {}
    for post_id, action, count in (
        db.query(
            PostInteraction.post_id,
            PostInteraction.action,
            func.count(PostInteraction.id),
        )
        .filter(
            PostInteraction.post_id.in_(post_ids),
            PostInteraction.action.in_(["share", "repost", "save"]),
        )
        .group_by(PostInteraction.post_id, PostInteraction.action)
        .all()
    ):
        interaction_counts[(post_id, action)] = count

    liked_ids = {
        post_id
        for (post_id,) in db.query(PostLike.post_id)
        .filter(PostLike.post_id.in_(post_ids), PostLike.user_id == viewer_id)
        .all()
    }
    viewer_actions = {
        (post_id, action)
        for post_id, action in (
            db.query(PostInteraction.post_id, PostInteraction.action)
            .filter(
                PostInteraction.post_id.in_(post_ids),
                PostInteraction.user_id == viewer_id,
                PostInteraction.action.in_(["save", "repost"]),
            )
            .all()
        )
    }
    feedback_by_post = {
        post_id: feedback
        for post_id, feedback in (
            db.query(
                PostRecommendationFeedback.post_id,
                PostRecommendationFeedback.feedback,
            )
            .filter(
                PostRecommendationFeedback.post_id.in_(post_ids),
                PostRecommendationFeedback.user_id == viewer_id,
            )
            .all()
        )
    }
    owners = {
        owner.id: owner for owner in db.query(User).filter(User.id.in_(owner_ids)).all()
    }

    following_ids = {
        following_id
        for (following_id,) in db.query(UserFollow.following_id)
        .filter(
            UserFollow.follower_id == viewer_id,
            UserFollow.following_id.in_(owner_ids),
        )
        .all()
    }

    serialized = []
    for post in posts:
        media = media_by_post.get(post.id, [])
        owner = owners.get(post.user_id)
        serialized.append(
            {
                "id": post.id,
                "user_id": post.user_id,
                "author_user_id": owner.user_id
                if owner and owner.user_id
                else str(post.user_id),
                "is_own_post": post.user_id == viewer_id,
                "username": owner.username if owner else "",
                "name": owner.name if owner else "",
                "profile_photo": owner.profile_photo if owner else None,
                "is_following": post.user_id in following_ids,
                "caption": post.content or "",
                "content": post.content or "",
                "media": [
                    {
                        "url": item.media_url,
                        "type": item.media_type,
                        "position": item.position,
                    }
                    for item in media
                ],
                "media_url": media[0].media_url if media else (post.media_url or ""),
                "media_type": post.media_type,
                "visibility": post.visibility,
                "like_count": like_counts.get(post.id, 0),
                "comment_count": comment_counts.get(post.id, 0),
                "is_liked": post.id in liked_ids,
                "is_saved": (post.id, "save") in viewer_actions,
                "is_reposted": (post.id, "repost") in viewer_actions,
                "share_count": interaction_counts.get((post.id, "share"), 0),
                "repost_count": interaction_counts.get((post.id, "repost"), 0),
                "save_count": interaction_counts.get((post.id, "save"), 0),
                "recommendation_feedback": feedback_by_post.get(post.id),
                "created_at": post.created_at.isoformat() if post.created_at else None,
            }
        )
    return serialized


def _serialize(post, db, viewer_id):
    """Compatibility wrapper for single-post responses."""
    return _serialize_many([post], db, viewer_id)[0]


@router.post("/upload")
async def upload_post_media(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user_from_request),
):
    _require_user(current_user)
    content_type = (file.content_type or "").lower()
    if content_type not in ALLOWED_TYPES:
        raise HTTPException(
            status_code=415, detail="Posts support JPG, PNG and WebP photos only"
        )
    suffix = os.path.splitext(file.filename or "")[1][:12] or ".bin"
    temp_path = None
    size = 0
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as temp:
            temp_path = temp.name
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail="Each media file must be 50 MB or smaller",
                    )
                temp.write(chunk)
        if size == 0:
            raise HTTPException(status_code=400, detail="Empty photo file")
        with open(temp_path, "rb") as uploaded_file:
            signature = uploaded_file.read(12)
        valid_signature = (
            (content_type == "image/jpeg" and signature.startswith(b"\xff\xd8\xff"))
            or (
                content_type == "image/png"
                and signature.startswith(b"\x89PNG\r\n\x1a\n")
            )
            or (
                content_type == "image/webp"
                and signature.startswith(b"RIFF")
                and signature[8:12] == b"WEBP"
            )
        )
        if not valid_signature:
            raise HTTPException(
                status_code=415,
                detail="The selected file is not a valid JPG, PNG or WebP photo",
            )
        result = await upload_media(
            temp_path, file.filename or f"post-{current_user.id}{suffix}", content_type
        )
        return {
            "success": True,
            "url": result.get("url"),
            "file_key": result.get("fileKey"),
            "media_type": "image",
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Post media upload failed")
        raise HTTPException(
            status_code=502, detail="Media upload failed. Please try again."
        ) from exc
    finally:
        await file.close()
        if temp_path and os.path.exists(temp_path):
            os.unlink(temp_path)


@router.post("")
async def create_post(
    body: PostCreateBody,
    request: Request,
    db: Session = Depends(get_db),
):
    user = _require_user(await get_current_user_from_request(request=request, db=db))
    if len(body.media) > MAX_MEDIA_ITEMS:
        raise HTTPException(
            status_code=400, detail="A post can contain up to 10 photos"
        )
    if not body.media and not (body.caption or "").strip():
        raise HTTPException(status_code=400, detail="Add a photo or caption")
    if body.visibility not in {"public", "private", "connections"}:
        raise HTTPException(status_code=400, detail="Invalid post visibility")
    for item in body.media:
        if not item.get("url") or item.get("type") != "image":
            raise HTTPException(status_code=400, detail="Posts accept photo media only")
    post = Post(
        user_id=user.id,
        content=(body.caption or "").strip() or None,
        media_url=body.media[0]["url"] if body.media else None,
        media_type="carousel"
        if len(body.media) > 1
        else (body.media[0]["type"] if body.media else "text"),
        visibility=body.visibility,
    )
    db.add(post)
    db.flush()
    for index, item in enumerate(body.media):
        db.add(
            PostMedia(
                post_id=post.id,
                media_url=item["url"],
                media_type=item["type"],
                file_key=item.get("file_key"),
                position=index,
            )
        )
    db.commit()
    db.refresh(post)
    return {"success": True, "post": _serialize(post, db, user.id)}
