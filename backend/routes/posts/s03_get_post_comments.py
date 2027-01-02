from fastapi import Depends, HTTPException, Request
from sqlalchemy import or_
from sqlalchemy.orm import Session
from ...database.database import get_db
from ...database.models import (
    Post,
    PostMedia,
    PostLike,
    PostComment,
    PostInteraction,
    PostRecommendationFeedback,
    PostReport,
    User,
    UserConnection,
)
from ..auth import get_current_user_from_request
from .s01_post_create_body import (
    CommentBody,
    PostReportBody,
    RecommendationFeedbackBody,
    _require_user,
    router,
    _serialize_many,
)


@router.get("/{post_id}/comments")
async def get_post_comments(
    post_id: int, request: Request, db: Session = Depends(get_db)
):
    user = _require_user(await get_current_user_from_request(request=request, db=db))
    if not db.query(Post.id).filter(Post.id == post_id).first():
        raise HTTPException(status_code=404, detail="Post not found")
    rows = (
        db.query(PostComment)
        .filter(PostComment.post_id == post_id)
        .order_by(PostComment.created_at.asc())
        .limit(300)
        .all()
    )
    result = []
    for row in rows:
        author = db.query(User).filter(User.id == row.user_id).first()
        result.append(
            {
                "id": row.id,
                "post_id": row.post_id,
                "user_id": row.user_id,
                "username": author.username if author else "",
                "name": author.name if author else "",
                "profile_photo": author.profile_photo if author else None,
                "parent_id": row.parent_id,
                "content": row.content,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
        )
    return {"success": True, "comments": result}


@router.post("/{post_id}/comments")
async def add_post_comment(
    post_id: int, body: CommentBody, request: Request, db: Session = Depends(get_db)
):
    user = _require_user(await get_current_user_from_request(request=request, db=db))
    post = db.query(Post).filter(Post.id == post_id).first()
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    content = body.content.strip()
    if not content:
        raise HTTPException(status_code=400, detail="Comment cannot be empty")
    if (
        body.parent_id
        and not db.query(PostComment.id)
        .filter(PostComment.id == body.parent_id, PostComment.post_id == post_id)
        .first()
    ):
        raise HTTPException(status_code=404, detail="Parent comment not found")
    comment = PostComment(
        post_id=post_id, user_id=user.id, parent_id=body.parent_id, content=content
    )
    db.add(comment)
    if (
        not db.query(PostInteraction.id)
        .filter(
            PostInteraction.post_id == post_id,
            PostInteraction.user_id == user.id,
            PostInteraction.action == "comment",
        )
        .first()
    ):
        db.add(PostInteraction(post_id=post_id, user_id=user.id, action="comment"))
    db.commit()
    db.refresh(comment)
    return {
        "success": True,
        "comment": {
            "id": comment.id,
            "post_id": post_id,
            "user_id": user.id,
            "parent_id": comment.parent_id,
            "content": comment.content,
            "created_at": comment.created_at.isoformat(),
        },
    }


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
        connected = (
            db.query(UserConnection.id)
            .filter(
                UserConnection.status == "connected",
                or_(
                    (UserConnection.user_one_id == user.id)
                    & (UserConnection.user_two_id == post.user_id),
                    (UserConnection.user_one_id == post.user_id)
                    & (UserConnection.user_two_id == user.id),
                ),
            )
            .first()
            is not None
        )
        if (
            owner is None
            or post.visibility == "private"
            or (post.visibility == "connections" and not connected)
            or (bool(owner.is_private) and not connected)
        ):
            raise HTTPException(
                status_code=403, detail="You cannot interact with this post"
            )

    existing = (
        db.query(PostInteraction)
        .filter(
            PostInteraction.post_id == post_id,
            PostInteraction.user_id == user.id,
            PostInteraction.action == action,
        )
        .first()
    )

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
    connected = (
        db.query(UserConnection.id)
        .filter(
            UserConnection.status == "connected",
            or_(
                (UserConnection.user_one_id == user.id)
                & (UserConnection.user_two_id == post.user_id),
                (UserConnection.user_one_id == post.user_id)
                & (UserConnection.user_two_id == user.id),
            ),
        )
        .first()
        is not None
    )
    if post.user_id != user.id and (
        owner is None
        or post.visibility == "private"
        or (post.visibility == "connections" and not connected)
        or (bool(owner.is_private) and not connected)
    ):
        raise HTTPException(
            status_code=403, detail="You cannot give feedback on this post"
        )

    existing = (
        db.query(PostRecommendationFeedback)
        .filter(
            PostRecommendationFeedback.post_id == post_id,
            PostRecommendationFeedback.user_id == user.id,
        )
        .first()
    )
    if body.feedback == "none":
        if existing:
            db.delete(existing)
    elif existing:
        existing.feedback = body.feedback
    else:
        db.add(
            PostRecommendationFeedback(
                post_id=post_id,
                user_id=user.id,
                feedback=body.feedback,
            )
        )
    db.commit()
    return {
        "success": True,
        "post_id": post_id,
        "feedback": None if body.feedback == "none" else body.feedback,
    }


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
    connected = (
        db.query(UserConnection.id)
        .filter(
            UserConnection.status == "connected",
            or_(
                (UserConnection.user_one_id == user.id)
                & (UserConnection.user_two_id == post.user_id),
                (UserConnection.user_one_id == post.user_id)
                & (UserConnection.user_two_id == user.id),
            ),
        )
        .first()
        is not None
    )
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
    return {
        "success": True,
        "message": "Post reported successfully",
        "report_id": report.id,
    }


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
    db.query(PostReport).filter(PostReport.post_id == post_id).delete(
        synchronize_session=False
    )
    db.query(PostMedia).filter(PostMedia.post_id == post_id).delete(
        synchronize_session=False
    )
    db.query(PostLike).filter(PostLike.post_id == post_id).delete(
        synchronize_session=False
    )
    db.query(PostComment).filter(PostComment.post_id == post_id).delete(
        synchronize_session=False
    )
    db.query(PostInteraction).filter(PostInteraction.post_id == post_id).delete(
        synchronize_session=False
    )
    db.delete(post)
    db.commit()
    return {"success": True, "deleted": True}


@router.get("/me/liked")
async def get_liked_posts(
    request: Request,
    limit: int = 50,
    offset: int = 0,
    db: Session = Depends(get_db),
):
    user = _require_user(await get_current_user_from_request(request=request, db=db))
    limit = max(1, min(int(limit), 100))
    offset = max(0, int(offset))
    rows = (
        db.query(Post)
        .join(PostLike, PostLike.post_id == Post.id)
        .filter(
            PostLike.user_id == user.id,
            ((Post.user_id == user.id) | (Post.visibility == "public")),
        )
        .order_by(PostLike.created_at.desc(), PostLike.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return {
        "success": True,
        "posts": _serialize_many(rows, db, user.id),
        "count": len(rows),
    }


@router.get("/me/saved")
async def get_saved_posts(
    request: Request,
    limit: int = 50,
    offset: int = 0,
    db: Session = Depends(get_db),
):
    user = _require_user(await get_current_user_from_request(request=request, db=db))
    limit = max(1, min(int(limit), 100))
    offset = max(0, int(offset))
    rows = (
        db.query(Post)
        .join(PostInteraction, PostInteraction.post_id == Post.id)
        .filter(
            PostInteraction.user_id == user.id,
            PostInteraction.action == "save",
            ((Post.user_id == user.id) | (Post.visibility == "public")),
        )
        .order_by(PostInteraction.created_at.desc(), PostInteraction.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return {
        "success": True,
        "posts": _serialize_many(rows, db, user.id),
        "count": len(rows),
    }
