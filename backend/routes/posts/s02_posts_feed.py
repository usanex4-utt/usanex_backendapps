from fastapi import Depends, HTTPException, Request
from sqlalchemy import case, func, or_
from sqlalchemy.orm import Session
from ...database.database import get_db
from ...database.models import (
    Post,
    PostLike,
    PostComment,
    PostInteraction,
    PostRecommendationFeedback,
    User,
    UserConnection,
    UserFollow,
)
from ..auth import get_current_user_from_request
from .s01_post_create_body import _require_user, _serialize_many, router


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
        row[0]
        for row in db.query(
            case(
                (UserConnection.user_one_id == user.id, UserConnection.user_two_id),
                else_=UserConnection.user_one_id,
            )
        )
        .filter(
            UserConnection.status == "connected",
            or_(
                UserConnection.user_one_id == user.id,
                UserConnection.user_two_id == user.id,
            ),
        )
        .all()
    }
    following_ids = {
        row[0]
        for row in db.query(UserFollow.following_id)
        .filter(UserFollow.follower_id == user.id)
        .all()
    }
    follower_ids = {
        row[0]
        for row in db.query(UserFollow.follower_id)
        .filter(UserFollow.following_id == user.id)
        .all()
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
        db.query(
            Post.user_id.label("creator_id"), func.count(PostLike.id).label("score")
        )
        .join(PostLike, PostLike.post_id == Post.id)
        .filter(PostLike.user_id == user.id)
        .group_by(Post.user_id)
        .subquery()
    )
    comment_affinity = (
        db.query(
            Post.user_id.label("creator_id"), func.count(PostComment.id).label("score")
        )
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
        db.query(
            PostLike.post_id.label("post_id"), func.count(PostLike.id).label("score")
        )
        .group_by(PostLike.post_id)
        .subquery()
    )
    post_comment_popularity = (
        db.query(
            PostComment.post_id.label("post_id"),
            func.count(PostComment.id).label("score"),
        )
        .group_by(PostComment.post_id)
        .subquery()
    )
    post_action_popularity = (
        db.query(
            PostInteraction.post_id.label("post_id"),
            func.sum(
                case(
                    (PostInteraction.action == "share", 3),
                    (PostInteraction.action == "save", 4),
                    (PostInteraction.action == "repost", 3),
                    else_=0,
                )
            ).label("score"),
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
        .outerjoin(
            post_comment_popularity, post_comment_popularity.c.post_id == Post.id
        )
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
    rows = (
        db.query(Post)
        .filter(Post.user_id == viewer.id)
        .order_by(Post.created_at.desc(), Post.id.desc())
        .all()
    )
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
        from ...routes.profile import is_connected

        if not is_connected(db, viewer.id, owner.id):
            raise HTTPException(status_code=403, detail="This account is private")
    rows = (
        db.query(Post)
        .filter(Post.user_id == owner.id)
        .order_by(Post.created_at.desc(), Post.id.desc())
        .all()
    )
    return {"success": True, "posts": _serialize_many(rows, db, viewer.id)}


@router.post("/{post_id}/like")
async def toggle_post_like(
    post_id: int, request: Request, db: Session = Depends(get_db)
):
    user = _require_user(await get_current_user_from_request(request=request, db=db))
    post = db.query(Post).filter(Post.id == post_id).first()
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    existing = (
        db.query(PostLike)
        .filter(PostLike.post_id == post_id, PostLike.user_id == user.id)
        .first()
    )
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
        if (
            not db.query(PostInteraction.id)
            .filter(
                PostInteraction.post_id == post_id,
                PostInteraction.user_id == user.id,
                PostInteraction.action == "like",
            )
            .first()
        ):
            db.add(PostInteraction(post_id=post_id, user_id=user.id, action="like"))
        liked = True
    db.commit()
    count = db.query(PostLike).filter(PostLike.post_id == post_id).count()
    return {"success": True, "is_liked": liked, "like_count": count}
