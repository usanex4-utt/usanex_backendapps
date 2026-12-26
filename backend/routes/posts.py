import json
import logging
import os
import tempfile
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import case, func, or_
from sqlalchemy.orm import Session

from ..database.database import get_db
from ..database.models import Post, PostMedia, PostLike, PostComment, PostInteraction, PostRecommendationFeedback, PostReport, User, UserConnection, UserFollow
from ..services.uploadthing_service import upload_media
from .auth import get_current_user_from_request

logger = logging.getLogger(__name__)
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
        owner.id: owner
        for owner in db.query(User).filter(User.id.in_(owner_ids)).all()
    }

    following_ids = {
        following_id
        for (following_id,) in db.query(UserFollow.following_id).filter(
            UserFollow.follower_id == viewer_id,
            UserFollow.following_id.in_(owner_ids),
        ).all()
    }

    serialized = []
    for post in posts:
        media = media_by_post.get(post.id, [])
        owner = owners.get(post.user_id)
        serialized.append({
            "id": post.id,
            "user_id": post.user_id,
            "author_user_id": owner.user_id if owner and owner.user_id else str(post.user_id),
            "is_own_post": post.user_id == viewer_id,
            "username": owner.username if owner else "",
            "name": owner.name if owner else "",
            "profile_photo": owner.profile_photo if owner else None,
            "is_following": post.user_id in following_ids,
            "caption": post.content or "",
            "content": post.content or "",
            "media": [
                {"url": item.media_url, "type": item.media_type, "position": item.position}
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
        })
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
        raise HTTPException(status_code=415, detail="Posts support JPG, PNG and WebP photos only")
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
                    raise HTTPException(status_code=413, detail="Each media file must be 50 MB or smaller")
                temp.write(chunk)
        if size == 0:
            raise HTTPException(status_code=400, detail="Empty photo file")
        with open(temp_path, "rb") as uploaded_file:
            signature = uploaded_file.read(12)
        valid_signature = (
            (content_type == "image/jpeg" and signature.startswith(b"\xff\xd8\xff"))
            or (content_type == "image/png" and signature.startswith(b"\x89PNG\r\n\x1a\n"))
            or (content_type == "image/webp" and signature.startswith(b"RIFF") and signature[8:12] == b"WEBP")
        )
        if not valid_signature:
            raise HTTPException(status_code=415, detail="The selected file is not a valid JPG, PNG or WebP photo")
        result = await upload_media(temp_path, file.filename or f"post-{current_user.id}{suffix}", content_type)
        return {"success": True, "url": result.get("url"), "file_key": result.get("fileKey"), "media_type": "image"}
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Post media upload failed")
        raise HTTPException(status_code=502, detail="Media upload failed. Please try again.") from exc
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
        raise HTTPException(status_code=400, detail="A post can contain up to 10 photos")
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
        media_type="carousel" if len(body.media) > 1 else (body.media[0]["type"] if body.media else "text"),
        visibility=body.visibility,
    )
    db.add(post)
    db.flush()
    for index, item in enumerate(body.media):
        db.add(PostMedia(
            post_id=post.id,
            media_url=item["url"],
            media_type=item["type"],
            file_key=item.get("file_key"),
            position=index,
        ))
    db.commit()
    db.refresh(post)
    return {"success": True, "post": _serialize(post, db, user.id)}


@router.get("/feed")
async def posts_feed(
    request: Request,
    limit: int = 30,
    offset: int = 0,
    feed_type: str = "for_you",
    db: Session = Depends(get_db),
):
    """
    Post-only feed ranking. This endpoint is not used by the Home or Reels feeds.
    Relationship priority: connected > following > follower > other public creators.
    """
    user = _require_user(await get_current_user_from_request(request=request, db=db))
    limit = max(1, min(limit, 50))
    offset = max(0, offset)
    feed_type = (feed_type or "for_you").strip().lower()
    if feed_type not in {"following", "for_you"}:
        raise HTTPException(status_code=400, detail="Invalid post feed type")

    connected_ids = {
        row[0] for row in db.query(
            case(
                (UserConnection.user_one_id == user.id, UserConnection.user_two_id),
                else_=UserConnection.user_one_id,
            )
        ).filter(
            UserConnection.status == "connected",
            or_(UserConnection.user_one_id == user.id, UserConnection.user_two_id == user.id),
        ).all()
    }
    following_ids = {
        row[0] for row in db.query(UserFollow.following_id)
        .filter(UserFollow.follower_id == user.id).all()
    }
    follower_ids = {
        row[0] for row in db.query(UserFollow.follower_id)
        .filter(UserFollow.following_id == user.id).all()
    }

    relationship_ids = connected_ids | following_ids | follower_ids

    # Per-post visibility plus private-account access is checked before ranking.
    visible_posts = or_(
        Post.user_id == user.id,
        (
            (Post.visibility == "public")
            & ((User.is_private == False) | Post.user_id.in_(connected_ids))
        ),
        (Post.visibility == "connections") & Post.user_id.in_(connected_ids),
    )

    query = db.query(Post).join(User, User.id == Post.user_id).filter(visible_posts)

    # Explicit negative feedback removes that individual post from this viewer's feed.
    not_interested_ids = db.query(PostRecommendationFeedback.post_id).filter(
        PostRecommendationFeedback.user_id == user.id,
        PostRecommendationFeedback.feedback == "not_interested",
    )
    query = query.filter(~Post.id.in_(not_interested_ids))

    interested_ids = db.query(PostRecommendationFeedback.post_id).filter(
        PostRecommendationFeedback.user_id == user.id,
        PostRecommendationFeedback.feedback == "interested",
    )
    if feed_type == "following":
        query = query.filter(Post.user_id.in_(relationship_ids))

    relationship_rank = case(
        (Post.user_id.in_(connected_ids), 3),
        (Post.user_id.in_(following_ids), 2),
        (Post.user_id.in_(follower_ids), 1),
        else_=0,
    )

    # Learn creator affinity from this viewer's own post interactions.
    # Relationship tier remains the primary ordering signal.
    # Use legacy Like/Comment tables so existing user activity is learned too.
    like_affinity = (
        db.query(Post.user_id.label("creator_id"), func.count(PostLike.id).label("score"))
        .join(PostLike, PostLike.post_id == Post.id)
        .filter(PostLike.user_id == user.id)
        .group_by(Post.user_id)
        .subquery()
    )
    comment_affinity = (
        db.query(Post.user_id.label("creator_id"), func.count(PostComment.id).label("score"))
        .join(PostComment, PostComment.post_id == Post.id)
        .filter(PostComment.user_id == user.id)
        .group_by(Post.user_id)
        .subquery()
    )
    action_affinity = (
        db.query(
            Post.user_id.label("creator_id"),
            func.sum(
                case(
                    (PostInteraction.action == "share", 3),
                    (PostInteraction.action == "save", 4),
                    (PostInteraction.action == "repost", 3),
                    else_=0,
                )
            ).label("score"),
        )
        .join(PostInteraction, PostInteraction.post_id == Post.id)
        .filter(
            PostInteraction.user_id == user.id,
            PostInteraction.action.in_(["share", "save", "repost"]),
        )
        .group_by(Post.user_id)
        .subquery()
    )
    feedback_affinity = (
        db.query(
            Post.user_id.label("creator_id"),
            func.sum(
                case(
                    (PostRecommendationFeedback.feedback == "interested", 1),
                    (PostRecommendationFeedback.feedback == "not_interested", -1),
                    else_=0,
                )
            ).label("score"),
        )
        .join(PostRecommendationFeedback, PostRecommendationFeedback.post_id == Post.id)
        .filter(PostRecommendationFeedback.user_id == user.id)
        .group_by(Post.user_id)
        .subquery()
    )
    # Per-post popularity is a secondary signal after relationship and user affinity.
    post_like_popularity = (
        db.query(PostLike.post_id.label("post_id"), func.count(PostLike.id).label("score"))
        .group_by(PostLike.post_id)
        .subquery()
    )
    post_comment_popularity = (
        db.query(PostComment.post_id.label("post_id"), func.count(PostComment.id).label("score"))
        .group_by(PostComment.post_id)
        .subquery()
    )
    post_action_popularity = (
        db.query(
            PostInteraction.post_id.label("post_id"),
            func.sum(case(
                (PostInteraction.action == "share", 3),
                (PostInteraction.action == "save", 4),
                (PostInteraction.action == "repost", 3),
                else_=0,
            )).label("score"),
        )
        .filter(PostInteraction.action.in_(["share", "save", "repost"]))
        .group_by(PostInteraction.post_id)
        .subquery()
    )
    affinity_score = (
        func.coalesce(like_affinity.c.score, 0)
        + 2 * func.coalesce(comment_affinity.c.score, 0)
        + func.coalesce(action_affinity.c.score, 0)
        + func.coalesce(feedback_affinity.c.score, 0)
    )
    popularity_score = (
        func.coalesce(post_like_popularity.c.score, 0)
        + 2 * func.coalesce(post_comment_popularity.c.score, 0)
        + func.coalesce(post_action_popularity.c.score, 0)
    )

    rows = (
        query.outerjoin(like_affinity, like_affinity.c.creator_id == Post.user_id)
        .outerjoin(comment_affinity, comment_affinity.c.creator_id == Post.user_id)
        .outerjoin(action_affinity, action_affinity.c.creator_id == Post.user_id)
        .outerjoin(feedback_affinity, feedback_affinity.c.creator_id == Post.user_id)
        .outerjoin(post_like_popularity, post_like_popularity.c.post_id == Post.id)
        .outerjoin(post_comment_popularity, post_comment_popularity.c.post_id == Post.id)
        .outerjoin(post_action_popularity, post_action_popularity.c.post_id == Post.id)
        .order_by(
            relationship_rank.desc(),
            func.coalesce(feedback_affinity.c.score, 0).desc(),
            case((Post.id.in_(interested_ids), 1), else_=0).desc(),
            affinity_score.desc(),
            popularity_score.desc(),
            Post.created_at.desc(),
            Post.id.desc(),
        )
        .offset(offset)
        .limit(limit)
        .all()
    )
    return {
        "success": True,
        "feed_type": feed_type,
        "posts": _serialize_many(rows, db, user.id),
    }


@router.get("/mine")
async def my_posts(
    request: Request,
    db: Session = Depends(get_db),
):
    viewer = _require_user(await get_current_user_from_request(request=request, db=db))
    rows = db.query(Post).filter(Post.user_id == viewer.id).order_by(Post.created_at.desc(), Post.id.desc()).all()
    return {"success": True, "posts": _serialize_many(rows, db, viewer.id)}


@router.get("/user/{user_id}")
async def user_posts(
    user_id: str,
    request: Request,
    db: Session = Depends(get_db),
):
    viewer = _require_user(await get_current_user_from_request(request=request, db=db))
    owner = db.query(User).filter(User.user_id == str(user_id)).first()
    if owner is None and str(user_id).isdigit():
        owner = db.query(User).filter(User.id == int(user_id)).first()
    if owner is None:
        raise HTTPException(status_code=404, detail="User not found")
    if owner.is_private and owner.id != viewer.id:
        from ..routes.profile import is_connected
        if not is_connected(db, viewer.id, owner.id):
            raise HTTPException(status_code=403, detail="This account is private")
    rows = db.query(Post).filter(Post.user_id == owner.id).order_by(Post.created_at.desc(), Post.id.desc()).all()
    return {"success": True, "posts": _serialize_many(rows, db, viewer.id)}


@router.post("/{post_id}/like")
async def toggle_post_like(post_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(await get_current_user_from_request(request=request, db=db))
    post = db.query(Post).filter(Post.id == post_id).first()
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    existing = db.query(PostLike).filter(PostLike.post_id == post_id, PostLike.user_id == user.id).first()
    if existing:
        db.delete(existing)
        db.query(PostInteraction).filter(
            PostInteraction.post_id == post_id,
            PostInteraction.user_id == user.id,
            PostInteraction.action == "like",
        ).delete(synchronize_session=False)
        liked = False
    else:
        db.add(PostLike(post_id=post_id, user_id=user.id))
        if not db.query(PostInteraction.id).filter(
            PostInteraction.post_id == post_id,
            PostInteraction.user_id == user.id,
            PostInteraction.action == "like",
        ).first():
            db.add(PostInteraction(post_id=post_id, user_id=user.id, action="like"))
        liked = True
    db.commit()
    count = db.query(PostLike).filter(PostLike.post_id == post_id).count()
    return {"success": True, "is_liked": liked, "like_count": count}


@router.get("/{post_id}/comments")
async def get_post_comments(post_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(await get_current_user_from_request(request=request, db=db))
    if not db.query(Post.id).filter(Post.id == post_id).first():
        raise HTTPException(status_code=404, detail="Post not found")
    rows = db.query(PostComment).filter(PostComment.post_id == post_id).order_by(PostComment.created_at.asc()).limit(300).all()
    result = []
    for row in rows:
        author = db.query(User).filter(User.id == row.user_id).first()
        result.append({"id": row.id, "post_id": row.post_id, "user_id": row.user_id, "username": author.username if author else "", "name": author.name if author else "", "profile_photo": author.profile_photo if author else None, "parent_id": row.parent_id, "content": row.content, "created_at": row.created_at.isoformat() if row.created_at else None})
    return {"success": True, "comments": result}


@router.post("/{post_id}/comments")
async def add_post_comment(post_id: int, body: CommentBody, request: Request, db: Session = Depends(get_db)):
    user = _require_user(await get_current_user_from_request(request=request, db=db))
    post = db.query(Post).filter(Post.id == post_id).first()
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    content = body.content.strip()
    if not content:
        raise HTTPException(status_code=400, detail="Comment cannot be empty")
    if body.parent_id and not db.query(PostComment.id).filter(PostComment.id == body.parent_id, PostComment.post_id == post_id).first():
        raise HTTPException(status_code=404, detail="Parent comment not found")
    comment = PostComment(post_id=post_id, user_id=user.id, parent_id=body.parent_id, content=content)
    db.add(comment)
    if not db.query(PostInteraction.id).filter(
        PostInteraction.post_id == post_id,
        PostInteraction.user_id == user.id,
        PostInteraction.action == "comment",
    ).first():
        db.add(PostInteraction(post_id=post_id, user_id=user.id, action="comment"))
    db.commit()
    db.refresh(comment)
    return {"success": True, "comment": {"id": comment.id, "post_id": post_id, "user_id": user.id, "parent_id": comment.parent_id, "content": comment.content, "created_at": comment.created_at.isoformat()}}


@router.post("/{post_id}/interaction/{action}")
async def track_post_interaction(
    post_id: int,
    action: str,
    request: Request,
    db: Session = Depends(get_db),
):
    user = _require_user(await get_current_user_from_request(request=request, db=db))
    action = (action or "").strip().lower()
    if action not in {"share", "save", "repost"}:
        raise HTTPException(status_code=400, detail="Invalid post interaction")
    post = db.query(Post).filter(Post.id == post_id).first()
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    if post.user_id != user.id:
        owner = db.query(User).filter(User.id == post.user_id).first()
        connected = db.query(UserConnection.id).filter(
            UserConnection.status == "connected",
            or_(
                (UserConnection.user_one_id == user.id) & (UserConnection.user_two_id == post.user_id),
                (UserConnection.user_one_id == post.user_id) & (UserConnection.user_two_id == user.id),
            ),
        ).first() is not None
        if (
            owner is None
            or post.visibility == "private"
            or (post.visibility == "connections" and not connected)
            or (bool(owner.is_private) and not connected)
        ):
            raise HTTPException(status_code=403, detail="You cannot interact with this post")

    existing = db.query(PostInteraction).filter(
        PostInteraction.post_id == post_id,
        PostInteraction.user_id == user.id,
        PostInteraction.action == action,
    ).first()

    created = False
    if action in {"save", "repost"} and existing:
        db.delete(existing)
        active = False
    elif existing:
        active = True
    else:
        db.add(PostInteraction(post_id=post_id, user_id=user.id, action=action))
        active = True
        created = True

    db.commit()
    return {"success": True, "action": action, "active": active, "created": created}


@router.post("/{post_id}/recommendation-feedback")
async def set_post_recommendation_feedback(
    post_id: int,
    body: RecommendationFeedbackBody,
    request: Request,
    db: Session = Depends(get_db),
):
    user = _require_user(await get_current_user_from_request(request=request, db=db))
    post = db.query(Post).filter(Post.id == post_id).first()
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")

    owner = db.query(User).filter(User.id == post.user_id).first()
    connected = db.query(UserConnection.id).filter(
        UserConnection.status == "connected",
        or_(
            (UserConnection.user_one_id == user.id) & (UserConnection.user_two_id == post.user_id),
            (UserConnection.user_one_id == post.user_id) & (UserConnection.user_two_id == user.id),
        ),
    ).first() is not None
    if post.user_id != user.id and (
        owner is None
        or post.visibility == "private"
        or (post.visibility == "connections" and not connected)
        or (bool(owner.is_private) and not connected)
    ):
        raise HTTPException(status_code=403, detail="You cannot give feedback on this post")

    existing = db.query(PostRecommendationFeedback).filter(
        PostRecommendationFeedback.post_id == post_id,
        PostRecommendationFeedback.user_id == user.id,
    ).first()
    if body.feedback == "none":
        if existing:
            db.delete(existing)
    elif existing:
        existing.feedback = body.feedback
    else:
        db.add(PostRecommendationFeedback(
            post_id=post_id,
            user_id=user.id,
            feedback=body.feedback,
        ))
    db.commit()
    return {"success": True, "post_id": post_id, "feedback": None if body.feedback == "none" else body.feedback}


@router.post("/{post_id}/report")
async def report_post(
    post_id: int,
    body: PostReportBody,
    request: Request,
    db: Session = Depends(get_db),
):
    user = _require_user(await get_current_user_from_request(request=request, db=db))
    post = db.query(Post).filter(Post.id == post_id).first()
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    if post.user_id == user.id:
        raise HTTPException(status_code=400, detail="You cannot report your own post")

    owner = db.query(User).filter(User.id == post.user_id).first()
    connected = db.query(UserConnection.id).filter(
        UserConnection.status == "connected",
        or_(
            (UserConnection.user_one_id == user.id) & (UserConnection.user_two_id == post.user_id),
            (UserConnection.user_one_id == post.user_id) & (UserConnection.user_two_id == user.id),
        ),
    ).first() is not None
    if (
        owner is None
        or post.visibility == "private"
        or (post.visibility == "connections" and not connected)
        or (bool(owner.is_private) and not connected)
    ):
        raise HTTPException(status_code=403, detail="You cannot report this post")

    reason = body.reason.strip()
    if not reason:
        raise HTTPException(status_code=400, detail="Report reason is required")
    report = PostReport(
        post_id=post_id,
        user_id=user.id,
        reason=reason,
        description=body.description.strip() if body.description else None,
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    return {"success": True, "message": "Post reported successfully", "report_id": report.id}


@router.delete("/{post_id}")
async def delete_post(post_id: int, request: Request, db: Session = Depends(get_db)):
    user = _require_user(await get_current_user_from_request(request=request, db=db))
    post = db.query(Post).filter(Post.id == post_id, Post.user_id == user.id).first()
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    # Remove all post-owned records before deleting the parent post.
    # Keep this explicit because the existing database has no ON DELETE cascades.
    db.query(PostRecommendationFeedback).filter(
        PostRecommendationFeedback.post_id == post_id
    ).delete(synchronize_session=False)
    db.query(PostReport).filter(
        PostReport.post_id == post_id
    ).delete(synchronize_session=False)
    db.query(PostMedia).filter(PostMedia.post_id == post_id).delete(synchronize_session=False)
    db.query(PostLike).filter(PostLike.post_id == post_id).delete(synchronize_session=False)
    db.query(PostComment).filter(PostComment.post_id == post_id).delete(synchronize_session=False)
    db.query(PostInteraction).filter(PostInteraction.post_id == post_id).delete(synchronize_session=False)
    db.delete(post)
    db.commit()
    return {"success": True, "deleted": True}
