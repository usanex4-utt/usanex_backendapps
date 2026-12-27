from __future__ import annotations
from fastapi import (
    Depends,
    HTTPException,
    Query,
)
from sqlalchemy.orm import Session
from ...database.database import get_db
from ...database.models import (
    User,
    ReelComment,
    ReelCommentLike,
    ReelInteraction,
)
from .s02_serialize_reel_for_viewer import (
    CommentRequest,
    create_interaction,
    ensure_reel_access,
    get_reel_or_404,
)
from .s01_configure_cloudinary import (
    get_creator,
    get_current_user,
    router,
    serialize_user,
    utc_now,
)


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

    rows = (
        db.query(ReelInteraction)
        .filter(
            ReelInteraction.user_id == current_user.id,
            ReelInteraction.reel_id == reel_id,
            (ReelInteraction.interested.is_(True))
            | (ReelInteraction.not_interested.is_(True)),
        )
        .all()
    )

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
        parent = (
            db.query(ReelComment)
            .filter(
                ReelComment.id == payload.parent_comment_id,
                ReelComment.reel_id == reel_id,
                ReelComment.is_deleted.is_(False),
            )
            .first()
        )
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
        db,
        user_id=current_user.id,
        reel=reel,
        event_type="comment",
        commented=True,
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
            "created_at": comment.created_at.isoformat()
            if comment.created_at
            else None,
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
        likes_count = (
            db.query(ReelCommentLike)
            .filter(
                ReelCommentLike.comment_id == comment.id,
            )
            .count()
        )
        liked = (
            db.query(ReelCommentLike.id)
            .filter(
                ReelCommentLike.comment_id == comment.id,
                ReelCommentLike.user_id == current_user.id,
            )
            .first()
            is not None
        )

        response.append(
            {
                "id": comment.id,
                "user_id": comment.user_id,
                "reel_id": comment.reel_id,
                "parent_comment_id": comment.parent_comment_id,
                "likes_count": likes_count,
                "liked": liked,
                "content": comment.content,
                "created_at": comment.created_at.isoformat()
                if comment.created_at
                else None,
                "user": serialize_user(user),
            }
        )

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
    comment = (
        db.query(ReelComment)
        .filter(
            ReelComment.id == comment_id,
            ReelComment.is_deleted.is_(False),
        )
        .first()
    )
    if comment is None:
        raise HTTPException(status_code=404, detail="Comment not found")
    reel = get_reel_or_404(db, comment.reel_id)
    ensure_reel_access(db, reel, current_user)

    existing = (
        db.query(ReelCommentLike)
        .filter(
            ReelCommentLike.comment_id == comment_id,
            ReelCommentLike.user_id == current_user.id,
        )
        .first()
    )

    if existing:
        db.delete(existing)
        liked = False
    else:
        db.add(ReelCommentLike(comment_id=comment_id, user_id=current_user.id))
        liked = True

    db.commit()

    likes_count = (
        db.query(ReelCommentLike)
        .filter(
            ReelCommentLike.comment_id == comment_id,
        )
        .count()
    )

    return {
        "success": True,
        "comment_id": comment_id,
        "liked": liked,
        "likes_count": likes_count,
    }
