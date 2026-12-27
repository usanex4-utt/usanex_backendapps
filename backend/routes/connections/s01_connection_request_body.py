from __future__ import annotations
import logging
from datetime import datetime
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel
from sqlalchemy import or_
from sqlalchemy.orm import Session
from ...database.database import get_db
from ...database.models import (
    ConnectionNotification,
    ConnectionRequest,
    User,
    UserConnection,
    UserConnectionCategory,
    UserFollow,
)
from ..auth import get_current_user_from_request


logger = logging.getLogger(__package__)


# `redirect_slashes=False` prevents 307 loops on /api/connections.
router = APIRouter(
    prefix="/api/connections",
    tags=["Connections"],
    redirect_slashes=False,
)


VALID_PERSONAL_CATEGORIES = {"friend", "family"}


CATEGORY_ALIASES = {
    "friend": "friend",
    "friends": "friend",
    "family": "family",
}


NOTIFICATIONS_PAGE_LIMIT = 100


# ============================================================
# REQUEST MODELS
# ============================================================


class ConnectionRequestBody(BaseModel):
    user_id: str


class FollowBody(BaseModel):
    user_id: str


class LegacyFollowBody(BaseModel):
    """Legacy clients still pass one of several field names."""

    requester_id: Optional[str] = None
    target_user_id: Optional[str] = None
    requester_user_id: Optional[str] = None
    target_id: Optional[str] = None


class ActionBody(BaseModel):
    notification_id: int
    user_id: Optional[str] = None


class NotificationReadBody(BaseModel):
    notification_id: int
    user_id: Optional[str] = None


class PersonalCategoryBody(BaseModel):
    connected_user_id: str
    category: str


# ============================================================
# HELPERS
# ============================================================


async def get_authenticated_user(request: Request, db: Session):
    """Resolve the caller or raise 401."""
    user = await get_current_user_from_request(request=request, db=db)
    if user is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    return user


def normalize_personal_category(category: str) -> str:
    """Canonicalise a personal category value or raise 400."""
    if not category:
        raise HTTPException(status_code=400, detail="Category is required")

    value = category.strip().lower()
    normalized = CATEGORY_ALIASES.get(value)

    if normalized is None:
        raise HTTPException(
            status_code=400,
            detail="Invalid personal category. Allowed categories: friend, family",
        )
    return normalized


def get_pair_connection(db: Session, user_a_id: int, user_b_id: int):
    """Return the accepted UserConnection between two users, if any."""
    return (
        db.query(UserConnection)
        .filter(
            UserConnection.status == "connected",
            or_(
                (UserConnection.user_one_id == user_a_id)
                & (UserConnection.user_two_id == user_b_id),
                (UserConnection.user_one_id == user_b_id)
                & (UserConnection.user_two_id == user_a_id),
            ),
        )
        .order_by(UserConnection.id.desc())
        .first()
    )


def get_latest_request(db: Session, sender_id: int, receiver_id: int):
    """Newest ConnectionRequest from sender -> receiver (any status)."""
    return (
        db.query(ConnectionRequest)
        .filter(
            ConnectionRequest.sender_id == sender_id,
            ConnectionRequest.receiver_id == receiver_id,
        )
        .order_by(ConnectionRequest.id.desc())
        .first()
    )


def get_latest_notification_for_request(db: Session, request_id: int):
    """Newest ConnectionNotification that belongs to a specific request."""
    return (
        db.query(ConnectionNotification)
        .filter(ConnectionNotification.connection_request_id == request_id)
        .order_by(ConnectionNotification.id.desc())
        .first()
    )


def get_personal_category(db: Session, user_id: int, connected_user_id: int):
    """The category one viewer assigned to another user."""
    return (
        db.query(UserConnectionCategory)
        .filter(
            UserConnectionCategory.user_id == user_id,
            UserConnectionCategory.connected_user_id == connected_user_id,
        )
        .first()
    )


def get_follow(db: Session, follower_id: int, following_id: int):
    """The UserFollow row for follower -> following, if it exists."""
    return (
        db.query(UserFollow)
        .filter(
            UserFollow.follower_id == follower_id,
            UserFollow.following_id == following_id,
        )
        .first()
    )


# ============================================================
# FOLLOW
# ============================================================


@router.post("/follow")
async def follow_user(
    body: FollowBody,
    request: Request,
    db: Session = Depends(get_db),
):
    current_user = await get_authenticated_user(request, db)

    target_user = db.query(User).filter(User.user_id == body.user_id.strip()).first()
    if target_user is None:
        raise HTTPException(status_code=404, detail="User not found")

    if target_user.id == current_user.id:
        raise HTTPException(status_code=400, detail="You cannot follow yourself")

    existing_follow = get_follow(db, current_user.id, target_user.id)
    if existing_follow:
        return {
            "success": True,
            "status": "following",
            "message": "Already following",
            "user_id": target_user.user_id,
        }

    now = datetime.utcnow()

    try:
        follow = UserFollow(
            follower_id=current_user.id,
            following_id=target_user.id,
            created_at=now,
        )
        db.add(follow)
        db.flush()

        notif = ConnectionNotification(
            receiver_id=target_user.id,
            sender_id=current_user.id,
            connection_request_id=None,
            verification_id=None,
            notification_type="follow",
            encrypted_code=None,
            is_read=0,
            created_at=now,
        )
        db.add(notif)

        db.commit()
        db.refresh(follow)
        db.refresh(notif)

        return {
            "success": True,
            "status": "following",
            "message": "User followed successfully",
            "user_id": target_user.user_id,
            "notification_id": notif.id,
        }

    except Exception:
        db.rollback()
        raise


@router.post("/unfollow")
async def unfollow_user(
    body: FollowBody,
    request: Request,
    db: Session = Depends(get_db),
):
    current_user = await get_authenticated_user(request, db)

    target_user = db.query(User).filter(User.user_id == body.user_id.strip()).first()
    if target_user is None:
        raise HTTPException(status_code=404, detail="User not found")
    if target_user.id == current_user.id:
        raise HTTPException(status_code=400, detail="You cannot unfollow yourself")

    existing_follow = get_follow(db, current_user.id, target_user.id)
    if existing_follow:
        db.delete(existing_follow)
        db.commit()

    return {
        "success": True,
        "status": "none",
        "message": "User unfollowed successfully",
        "user_id": target_user.user_id,
    }


@router.get("/follow-status/{user_id}")
async def get_follow_status(
    user_id: str,
    request: Request,
    db: Session = Depends(get_db),
):
    current_user = await get_authenticated_user(request, db)

    def _read_follow_status():
        # Resolve target and follow state in one database round-trip.
        follow_row = (
            db.query(User.id, UserFollow.id)
            .outerjoin(
                UserFollow,
                (UserFollow.follower_id == current_user.id)
                & (UserFollow.following_id == User.id),
            )
            .filter(User.user_id == user_id.strip())
            .first()
        )
        if follow_row is None:
            return None

        target_user_id, follow_id = follow_row
        if target_user_id == current_user.id:
            return {
                "success": True,
                "is_following": False,
                "is_self": True,
                "status": "not_following",
            }

        following = follow_id is not None
        return {
            "success": True,
            "is_following": following,
            "is_self": False,
            "status": "following" if following else "not_following",
        }

    result = await run_in_threadpool(_read_follow_status)
    if result is None:
        raise HTTPException(status_code=404, detail="User not found")
    return result


@router.get("/follow-counts/{user_id}")
async def get_follow_counts(
    user_id: str,
    request: Request,
    db: Session = Depends(get_db),
):
    await get_authenticated_user(request, db)

    target_user = db.query(User).filter(User.user_id == user_id.strip()).first()
    if target_user is None:
        raise HTTPException(status_code=404, detail="User not found")

    followers = (
        db.query(UserFollow).filter(UserFollow.following_id == target_user.id).count()
    )
    following = (
        db.query(UserFollow).filter(UserFollow.follower_id == target_user.id).count()
    )
    return {"success": True, "followers": followers, "following": following}
