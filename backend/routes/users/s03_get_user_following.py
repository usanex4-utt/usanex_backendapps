from fastapi import (
    Depends,
    HTTPException,
    Query,
    Request,
)
from sqlalchemy.orm import Session
from ...database.database import get_db
from ...database.models import (
    User,
    UserFollow,
)
from .s01_get_authenticated_user import get_authenticated_user, is_following, router


# =========================================================
# GET FOLLOWING
# =========================================================


@router.get("/{user_id}/following")
async def get_user_following(
    user_id: str,
    request: Request,
    limit: int = Query(100, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):

    current_user = await get_authenticated_user(
        request,
        db,
    )

    target = db.query(User).filter(User.user_id == user_id).first()

    if target is None:
        raise HTTPException(
            status_code=404,
            detail="User not found",
        )

    rows = (
        db.query(User)
        .join(
            UserFollow,
            UserFollow.following_id == User.id,
        )
        .filter(
            UserFollow.follower_id == target.id,
        )
        .order_by(UserFollow.created_at.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )

    users = []

    for user in rows:
        users.append(
            {
                "user_id": user.user_id,
                "name": user.name,
                "username": user.username,
                "profile_photo": user.profile_photo,
                "is_following": is_following(
                    db,
                    current_user.id,
                    user.id,
                ),
            }
        )

    return {
        "success": True,
        "users": users,
        "pagination": {
            "limit": limit,
            "offset": offset,
            "count": len(users),
        },
    }
