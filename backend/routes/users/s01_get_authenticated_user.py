from datetime import datetime
import logging
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
)
from sqlalchemy import func, or_
from sqlalchemy.orm import Session
from ...database.database import get_db
from ...database.models import (
    User,
    UserFollow,
    ConnectionRequest,
    UserConnection,
)
from ...services.fcm_service import send_push_to_user
from ..auth import get_current_user_from_request


router = APIRouter(
    prefix="/api/users",
    tags=["Users"],
)


logger = logging.getLogger(__package__)


# =========================================================
# AUTHENTICATION HELPER
# =========================================================


async def get_authenticated_user(request: Request, db: Session):
    current_user = await get_current_user_from_request(
        request=request,
        db=db,
    )

    if current_user is None:
        raise HTTPException(
            status_code=401,
            detail="Authentication required",
        )

    return current_user


# =========================================================
# CONNECTION STATUS
# =========================================================


def get_connection_status(
    db: Session,
    current_user_id: int,
    target_user_id: int,
):
    connection = (
        db.query(UserConnection)
        .filter(
            UserConnection.status == "connected",
            or_(
                (UserConnection.user_one_id == current_user_id)
                & (UserConnection.user_two_id == target_user_id),
                (UserConnection.user_one_id == target_user_id)
                & (UserConnection.user_two_id == current_user_id),
            ),
        )
        .first()
    )

    if connection:
        return "connected"

    following = (
        db.query(UserFollow)
        .filter(
            UserFollow.follower_id == current_user_id,
            UserFollow.following_id == target_user_id,
        )
        .first()
    )

    if following:
        return "following"

    request_row = (
        db.query(ConnectionRequest)
        .filter(
            or_(
                (ConnectionRequest.sender_id == current_user_id)
                & (ConnectionRequest.receiver_id == target_user_id),
                (ConnectionRequest.sender_id == target_user_id)
                & (ConnectionRequest.receiver_id == current_user_id),
            )
        )
        .order_by(ConnectionRequest.id.desc())
        .first()
    )

    if request_row:
        if request_row.status == "pending":
            if request_row.sender_id == current_user_id:
                return "requested"

            if request_row.receiver_id == current_user_id:
                return "request"

        if request_row.status == "rejected":
            return "rejected"

    return "none"


# =========================================================
# FOLLOW CHECK
# =========================================================


def is_following(
    db: Session,
    follower_id: int,
    following_id: int,
) -> bool:

    return (
        db.query(UserFollow)
        .filter(
            UserFollow.follower_id == follower_id,
            UserFollow.following_id == following_id,
        )
        .first()
        is not None
    )


# =========================================================
# FOLLOWERS COUNT
# =========================================================


def get_followers_count(db: Session, user_id: int) -> int:

    count = (
        db.query(func.count(UserFollow.id))
        .filter(UserFollow.following_id == user_id)
        .scalar()
    )

    return int(count or 0)


# =========================================================
# FOLLOWING COUNT
# =========================================================


def get_following_count(db: Session, user_id: int) -> int:

    count = (
        db.query(func.count(UserFollow.id))
        .filter(UserFollow.follower_id == user_id)
        .scalar()
    )

    return int(count or 0)


# =========================================================
# PUSH NOTIFICATION HELPER
# =========================================================


async def send_follow_notification(
    db: Session,
    current_user: User,
    target_user: User,
):
    """
    Send FCM notification after successful follow.
    Notification failure must not undo the follow.
    """

    try:
        await send_push_to_user(
            db=db,
            user_id=target_user.id,
            title="New follower",
            body=f"{current_user.name or current_user.username} started following you",
            data={
                "type": "follow",
                "sender_id": str(current_user.id),
                "sender_photo": current_user.profile_photo or "",
                "sender_user_id": str(current_user.user_id),
            },
        )

    except Exception:
        logger.exception(
            "Failed to send follow notification to user %s",
            target_user.id,
        )


# =========================================================
# FOLLOW USER
# =========================================================


@router.post("/{user_id}/follow")
async def follow_user(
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
        raise HTTPException(
            status_code=400,
            detail="You cannot follow yourself",
        )

    existing_follow = (
        db.query(UserFollow)
        .filter(
            UserFollow.follower_id == current_user.id,
            UserFollow.following_id == target_user.id,
        )
        .first()
    )

    if existing_follow:
        return {
            "success": True,
            "message": "Already following",
            "following": True,
            "followers_count": get_followers_count(
                db,
                target_user.id,
            ),
            "following_count": get_following_count(
                db,
                current_user.id,
            ),
        }

    # -----------------------------------------------------
    # CREATE FOLLOW
    # -----------------------------------------------------

    try:
        follow = UserFollow(
            follower_id=current_user.id,
            following_id=target_user.id,
            created_at=datetime.utcnow(),
        )

        db.add(follow)
        db.commit()
        db.refresh(follow)

    except Exception:
        db.rollback()

        logger.exception("Failed to create follow")

        raise HTTPException(
            status_code=500,
            detail="Unable to follow user",
        )

    # -----------------------------------------------------
    # SEND PUSH NOTIFICATION
    # -----------------------------------------------------

    await send_follow_notification(
        db=db,
        current_user=current_user,
        target_user=target_user,
    )

    # -----------------------------------------------------
    # RESPONSE
    # -----------------------------------------------------

    return {
        "success": True,
        "message": "User followed successfully",
        "following": True,
        "followers_count": get_followers_count(
            db,
            target_user.id,
        ),
        "following_count": get_following_count(
            db,
            current_user.id,
        ),
    }
