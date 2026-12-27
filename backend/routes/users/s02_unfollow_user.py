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
from .s01_get_authenticated_user import (
    get_authenticated_user,
    get_connection_status,
    get_followers_count,
    get_following_count,
    is_following,
    router,
)


# =========================================================
# UNFOLLOW USER
# =========================================================


@router.delete("/{user_id}/follow")
async def unfollow_user(
    user_id: str,
    request: Request,
    db: Session = Depends(get_db),
):

    current_user = await get_authenticated_user(
        request,
        db,
    )

    target_user = db.query(User).filter(User.user_id == user_id).first()

    if target_user is None:
        raise HTTPException(
            status_code=404,
            detail="User not found",
        )

    follow = (
        db.query(UserFollow)
        .filter(
            UserFollow.follower_id == current_user.id,
            UserFollow.following_id == target_user.id,
        )
        .first()
    )

    if follow is None:
        return {
            "success": True,
            "message": "You are not following this user",
            "following": False,
            "followers_count": get_followers_count(
                db,
                target_user.id,
            ),
        }

    try:
        db.delete(follow)
        db.commit()

    except Exception:
        db.rollback()

        raise HTTPException(
            status_code=500,
            detail="Unable to unfollow user",
        )

    return {
        "success": True,
        "message": "User unfollowed successfully",
        "following": False,
        "followers_count": get_followers_count(
            db,
            target_user.id,
        ),
        "following_count": get_following_count(
            db,
            current_user.id,
        ),
    }


# =========================================================
# FOLLOW STATUS
# =========================================================


@router.get("/{user_id}/follow-status")
async def follow_status(
    user_id: str,
    request: Request,
    db: Session = Depends(get_db),
):

    current_user = await get_authenticated_user(
        request,
        db,
    )

    target_user = db.query(User).filter(User.user_id == user_id).first()

    if target_user is None:
        raise HTTPException(
            status_code=404,
            detail="User not found",
        )

    if target_user.id == current_user.id:
        return {
            "success": True,
            "is_self": True,
            "following": False,
            "followers_count": get_followers_count(
                db,
                target_user.id,
            ),
            "following_count": get_following_count(
                db,
                target_user.id,
            ),
        }

    return {
        "success": True,
        "is_self": False,
        "following": is_following(
            db,
            current_user.id,
            target_user.id,
        ),
        "followers_count": get_followers_count(
            db,
            target_user.id,
        ),
        "following_count": get_following_count(
            db,
            target_user.id,
        ),
    }


# =========================================================
# PEOPLE / HOME LIST
# =========================================================


@router.get("/people")
async def get_people(
    request: Request,
    limit: int = Query(default=20, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):

    current_user = await get_authenticated_user(
        request,
        db,
    )

    users = (
        db.query(User)
        .filter(User.id != current_user.id)
        .order_by(User.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )

    result = []

    for user in users:
        result.append(
            {
                "id": user.id,
                "username": user.username,
                "user_id": user.user_id,
                "name": user.name,
                "profile_photo": user.profile_photo,
                "bio": user.bio,
                "connection_status": get_connection_status(
                    db,
                    current_user.id,
                    user.id,
                ),
                "following": is_following(
                    db,
                    current_user.id,
                    user.id,
                ),
                "followers_count": get_followers_count(
                    db,
                    user.id,
                ),
                "following_count": get_following_count(
                    db,
                    user.id,
                ),
            }
        )

    return {
        "success": True,
        "users": result,
        "pagination": {
            "limit": limit,
            "offset": offset,
            "count": len(result),
        },
    }


# =========================================================
# GET FOLLOWERS
# =========================================================


@router.get("/{user_id}/followers")
async def get_user_followers(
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
            UserFollow.follower_id == User.id,
        )
        .filter(
            UserFollow.following_id == target.id,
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
