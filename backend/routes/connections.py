# ============================================================
# USANEX — CONNECTIONS ROUTES
# File: backend/routes/connections.py
# ============================================================
"""
Follow + connection-request graph.

Two independent graphs live here on purpose:

    Follow       -- one-way, no permissions needed, no code exchange.
    Connection   -- two-way, requires the receiver to accept.

Connection requests are tracked as `ConnectionRequest` rows with a
`ConnectionNotification` for each side. Personal categories (friend /
family) are stored per (viewer, target) pair.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel
from sqlalchemy import case, func, or_
from sqlalchemy.orm import Session

from ..database.database import get_db
from ..database.models import (
    ChatMessage,
    ConnectionNotification,
    ConnectionRequest,
    ConnectionVerification,
    User,
    UserConnection,
    UserConnectionCategory,
    UserFollow,
)
from .auth import get_current_user_from_request


from backend.ai_spirit.models import (
    AiSpirit,
    AiSpiritConsent,
)

logger = logging.getLogger(__name__)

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

    target_user = (
        db.query(User).filter(User.user_id == body.user_id.strip()).first()
    )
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

    target_user = (
        db.query(User).filter(User.user_id == body.user_id.strip()).first()
    )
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
        db.query(UserFollow)
        .filter(UserFollow.following_id == target_user.id)
        .count()
    )
    following = (
        db.query(UserFollow)
        .filter(UserFollow.follower_id == target_user.id)
        .count()
    )
    return {"success": True, "followers": followers, "following": following}


# ============================================================
# CONNECTION REQUESTS
# ============================================================

@router.post("/request")
@router.post("/request/send")
async def send_connection_request(
    body: ConnectionRequestBody,
    request: Request,
    db: Session = Depends(get_db),
):
    current_user = await get_authenticated_user(request, db)

    target_user = (
        db.query(User).filter(User.user_id == body.user_id.strip()).first()
    )
    if target_user is None:
        raise HTTPException(status_code=404, detail="User not found")
    if target_user.id == current_user.id:
        raise HTTPException(
            status_code=400, detail="You cannot connect with yourself"
        )

    existing_connection = get_pair_connection(
        db, current_user.id, target_user.id
    )
    if existing_connection:
        personal_category = get_personal_category(
            db, current_user.id, target_user.id
        )
        return {
            "success": True,
            "status": "connected",
            "message": "Already connected",
            "category": (
                personal_category.category if personal_category else None
            ),
        }

    outgoing = get_latest_request(db, current_user.id, target_user.id)
    incoming = get_latest_request(db, target_user.id, current_user.id)

    if outgoing and outgoing.status == "pending":
        return {
            "success": True,
            "status": "pending_sent",
            "message": "Connection request already sent",
            "request_id": outgoing.id,
        }
    if incoming and incoming.status == "pending":
        return {
            "success": True,
            "status": "pending_received",
            "message": "This user has already sent you a request",
            "request_id": incoming.id,
        }

    now = datetime.utcnow()

    if outgoing and outgoing.status == "rejected":
        outgoing.status = "pending"
        outgoing.updated_at = now
        request_row = outgoing
    else:
        request_row = ConnectionRequest(
            sender_id=current_user.id,
            receiver_id=target_user.id,
            status="pending",
            created_at=now,
            updated_at=now,
        )
        db.add(request_row)
        db.flush()

    notification = ConnectionNotification(
        receiver_id=target_user.id,
        sender_id=current_user.id,
        connection_request_id=request_row.id,
        verification_id=None,
        notification_type="connection_request",
        encrypted_code=None,
        is_read=0,
        created_at=now,
    )
    db.add(notification)
    db.commit()

    # FCM is best-effort — a push failure must not undo the request.
    try:
        from ..services.fcm_service import send_push_to_user

        await send_push_to_user(
            db=db,
            user_id=target_user.id,
            title="New connection request",
            body=f"{current_user.name or current_user.username} wants to connect with you",
            data={
                "type": "connection_request",
                "sender_id": str(current_user.id),
                "request_id": str(request_row.id),
            },
        )
    except ImportError:
        logger.warning(
            "FCM service unavailable; connection request saved without push."
        )
    except Exception:
        logger.exception(
            "FCM push failed for connection request id=%s; request was saved.",
            request_row.id,
        )

    return {
        "success": True,
        "status": "pending_sent",
        "message": "Connection request sent",
        "request_id": request_row.id,
        "notification_id": notification.id,
    }


@router.post("/follow-request")
async def follow_request_compatibility(
    body: LegacyFollowBody,
    request: Request,
    db: Session = Depends(get_db),
):
    """Legacy endpoint — forwards to `send_connection_request`."""
    target_id = body.target_user_id or body.target_id
    if not target_id:
        raise HTTPException(
            status_code=400, detail="Target user ID is required"
        )
    return await send_connection_request(
        ConnectionRequestBody(user_id=target_id), request, db
    )


@router.post("/request/{request_id}/accept")
async def accept_connection_request(
    request_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    current_user = await get_authenticated_user(request, db)

    connection_request = (
        db.query(ConnectionRequest)
        .filter(ConnectionRequest.id == request_id)
        .first()
    )
    if connection_request is None:
        raise HTTPException(status_code=404, detail="Connection request not found")
    if connection_request.receiver_id != current_user.id:
        raise HTTPException(
            status_code=403, detail="You cannot accept this request"
        )

    if connection_request.status == "accepted":
        existing = get_pair_connection(
            db, connection_request.sender_id, connection_request.receiver_id
        )
        if existing:
            return {
                "success": True,
                "status": "connected",
                "message": "Connection already accepted",
                "connection": True,
            }
        raise HTTPException(
            status_code=400,
            detail="Request was accepted but connection was not found",
        )

    if connection_request.status != "pending":
        raise HTTPException(
            status_code=400, detail="This request is no longer pending"
        )

    now = datetime.utcnow()
    connection_request.status = "accepted"
    connection_request.updated_at = now

    existing_connection = get_pair_connection(
        db, connection_request.sender_id, connection_request.receiver_id
    )
    if existing_connection is None:
        db.add(UserConnection(
            user_one_id=connection_request.sender_id,
            user_two_id=connection_request.receiver_id,
            status="connected",
            created_at=now,
            updated_at=now,
        ))
    else:
        existing_connection.updated_at = now

    original_notification = get_latest_notification_for_request(
        db, connection_request.id
    )
    if original_notification:
        original_notification.is_read = 1

    accepted_notification = ConnectionNotification(
        receiver_id=connection_request.sender_id,
        sender_id=current_user.id,
        connection_request_id=connection_request.id,
        verification_id=None,
        notification_type="connection_accepted",
        encrypted_code=None,
        is_read=0,
        created_at=now,
    )
    db.add(accepted_notification)
    db.commit()

    try:
        from ..services.fcm_service import send_push_to_user

        await send_push_to_user(
            db=db,
            user_id=connection_request.sender_id,
            title="Connection Accepted",
            body=f"{current_user.name} accepted your connection request",
            data={
                "type": "connection_accepted",
                "sender_id": str(current_user.id),
            },
        )
    except ImportError:
        logger.warning(
            "FCM service unavailable; connection accepted without push."
        )
    except Exception:
        logger.exception(
            "FCM push failed for accepted connection request id=%s.",
            connection_request.id,
        )

    return {
        "success": True,
        "status": "connected",
        "message": "Connection accepted",
        "connection": True,
    }


@router.post("/request/{request_id}/reject")
async def reject_connection_request(
    request_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    current_user = await get_authenticated_user(request, db)

    connection_request = (
        db.query(ConnectionRequest)
        .filter(ConnectionRequest.id == request_id)
        .first()
    )
    if connection_request is None:
        raise HTTPException(status_code=404, detail="Connection request not found")
    if connection_request.receiver_id != current_user.id:
        raise HTTPException(
            status_code=403, detail="You cannot reject this request"
        )

    if connection_request.status != "pending":
        return {
            "success": True,
            "status": connection_request.status,
            "message": "Request is no longer pending",
        }

    now = datetime.utcnow()
    connection_request.status = "rejected"
    connection_request.updated_at = now

    original_notification = get_latest_notification_for_request(
        db, connection_request.id
    )
    if original_notification:
        original_notification.is_read = 1

    db.add(ConnectionNotification(
        receiver_id=connection_request.sender_id,
        sender_id=current_user.id,
        connection_request_id=connection_request.id,
        verification_id=None,
        notification_type="connection_rejected",
        encrypted_code=None,
        is_read=0,
        created_at=now,
    ))
    db.commit()

    return {
        "success": True,
        "status": "rejected",
        "message": "Connection request rejected",
    }


# ============================================================
# LEGACY ACCEPT / REJECT
# (They receive a notification id, not a request id.)
# ============================================================

@router.post("/accept")
async def accept_compatibility(
    body: ActionBody,
    request: Request,
    db: Session = Depends(get_db),
):
    notification = (
        db.query(ConnectionNotification)
        .filter(ConnectionNotification.id == body.notification_id)
        .first()
    )
    if notification is None or notification.connection_request_id is None:
        raise HTTPException(status_code=404, detail="Notification not found")

    return await accept_connection_request(
        notification.connection_request_id, request, db
    )


@router.post("/reject")
async def reject_compatibility(
    body: ActionBody,
    request: Request,
    db: Session = Depends(get_db),
):
    notification = (
        db.query(ConnectionNotification)
        .filter(ConnectionNotification.id == body.notification_id)
        .first()
    )
    if notification is None or notification.connection_request_id is None:
        raise HTTPException(status_code=404, detail="Notification not found")

    return await reject_connection_request(
        notification.connection_request_id, request, db
    )


# ============================================================
# LISTS
# ============================================================

@router.get("/requests")
async def get_connection_requests(
    request: Request,
    db: Session = Depends(get_db),
):
    current_user = await get_authenticated_user(request, db)

    def _read_requests():
        # Fetch pending requests and sender profiles in one query (avoid N+1 queries).
        rows = (
            db.query(ConnectionRequest, User)
            .join(User, User.id == ConnectionRequest.sender_id)
            .filter(
                ConnectionRequest.receiver_id == current_user.id,
                ConnectionRequest.status == "pending",
            )
            .order_by(ConnectionRequest.id.desc())
            .all()
        )

        result = []
        for row, sender in rows:
            result.append({
                "id": row.id,
                "request_id": row.id,
                "sender_id": sender.id,
                "sender_user_id": sender.user_id,
                "sender_username": sender.username,
                "sender_name": sender.name,
                "sender_profile_photo": sender.profile_photo,
                "receiver_user_id": current_user.user_id,
                "status": row.status,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            })
        return {"success": True, "requests": result}

    return await run_in_threadpool(_read_requests)


@router.get("/notifications")
async def get_connection_notifications(
    request: Request,
    db: Session = Depends(get_db),
):
    current_user = await get_authenticated_user(request, db)

    def _read_notifications():
        # Fetch notifications, sender details, and related request in one query.
        rows = (
            db.query(ConnectionNotification, User, ConnectionRequest)
            .join(User, User.id == ConnectionNotification.sender_id)
            .outerjoin(
                ConnectionRequest,
                ConnectionRequest.id == ConnectionNotification.connection_request_id,
            )
            .filter(ConnectionNotification.receiver_id == current_user.id)
            .order_by(ConnectionNotification.id.desc())
            .limit(NOTIFICATIONS_PAGE_LIMIT)
            .all()
        )

        result = []
        for row, sender, request_row in rows:
            if row.notification_type == "connection_request":
                message = f"Request sent by @{sender.username} ({sender.user_id})"
            elif row.notification_type == "connection_accepted":
                message = f"@{sender.username} accepted your connection request."
            elif row.notification_type == "connection_rejected":
                message = f"@{sender.username} rejected your connection request."
            elif row.notification_type == "follow":
                message = f"@{sender.username} started following you."
            else:
                message = "You have a new notification."

            related_request_id = (
                request_row.id if request_row else row.connection_request_id
            )
            result.append({
                "id": row.id,
                "notification_id": row.id,
                "type": row.notification_type,
                "notification_type": row.notification_type,
                "sender_id": sender.id,
                "sender_user_id": sender.user_id,
                "sender_username": sender.username,
                "sender_name": sender.name,
                "sender_profile_picture": sender.profile_photo,
                "message": message,
                "connection_request_id": related_request_id,
                "request_id": related_request_id,
                "is_read": bool(row.is_read),
                "created_at": row.created_at.isoformat() if row.created_at else None,
            })

        return {"success": True, "notifications": result}

    return await run_in_threadpool(_read_notifications)


@router.get("/all")
async def get_all_notifications(
    request: Request,
    db: Session = Depends(get_db),
):
    return await get_connection_notifications(request, db)


# ============================================================
# NOTIFICATION READ
# ============================================================

@router.post("/notifications/read")
async def mark_notification_read(
    body: NotificationReadBody,
    request: Request,
    db: Session = Depends(get_db),
):
    current_user = await get_authenticated_user(request, db)

    notification = (
        db.query(ConnectionNotification)
        .filter(
            ConnectionNotification.id == body.notification_id,
            ConnectionNotification.receiver_id == current_user.id,
        )
        .first()
    )
    if notification is None:
        raise HTTPException(status_code=404, detail="Notification not found")

    notification.is_read = 1
    db.commit()
    return {"success": True, "message": "Notification marked as read"}


@router.post("/read")
async def mark_read_compatibility(
    body: NotificationReadBody,
    request: Request,
    db: Session = Depends(get_db),
):
    return await mark_notification_read(body, request, db)


# ============================================================
# PERSONAL CATEGORY
# ============================================================

@router.post("/category")
async def set_personal_category(
    body: PersonalCategoryBody,
    request: Request,
    db: Session = Depends(get_db),
):
    current_user = await get_authenticated_user(request, db)

    connected_user = (
        db.query(User)
        .filter(User.user_id == body.connected_user_id.strip())
        .first()
    )
    if connected_user is None:
        raise HTTPException(status_code=404, detail="Connected user not found")
    if connected_user.id == current_user.id:
        raise HTTPException(
            status_code=400, detail="You cannot categorize yourself"
        )

    connection = get_pair_connection(db, current_user.id, connected_user.id)
    if connection is None:
        raise HTTPException(
            status_code=403, detail="You can categorize only a connected user"
        )

    category = normalize_personal_category(body.category)
    now = datetime.utcnow()

    existing = get_personal_category(db, current_user.id, connected_user.id)
    if existing:
        existing.category = category
        existing.updated_at = now
    else:
        db.add(UserConnectionCategory(
            user_id=current_user.id,
            connected_user_id=connected_user.id,
            category=category,
            created_at=now,
            updated_at=now,
        ))

    db.commit()
    return {
        "success": True,
        "message": "Personal category updated",
        "connected_user_id": connected_user.user_id,
        "category": category,
    }


@router.delete("/category/{connected_user_id}")
async def remove_personal_category(
    connected_user_id: str,
    request: Request,
    db: Session = Depends(get_db),
):
    current_user = await get_authenticated_user(request, db)

    connected_user = (
        db.query(User)
        .filter(User.user_id == connected_user_id.strip())
        .first()
    )
    if connected_user is None:
        raise HTTPException(status_code=404, detail="User not found")

    existing = get_personal_category(db, current_user.id, connected_user.id)
    if existing:
        db.delete(existing)
        db.commit()

    return {
        "success": True,
        "message": "Personal category removed",
        "connected_user_id": connected_user.user_id,
        "category": None,
    }


# ============================================================
# HOME CONNECTIONS
# ============================================================

@router.get("")
@router.get("/")
async def get_connections(
    request: Request,
    db: Session = Depends(get_db),
):
    current_user = await get_authenticated_user(request, db)

    def _read_connections():
        # Keep the existing query and response contract, but run all sync ORM work
        # away from the event loop as one sequential unit.
        rows = (
            db.query(UserConnection)
            .filter(
                UserConnection.status == "connected",
                or_(
                    UserConnection.user_one_id == current_user.id,
                    UserConnection.user_two_id == current_user.id,
                ),
            )
            .order_by(UserConnection.id.desc())
            .all()
        )

        connection_entries = []
        seen = set()
        for row in rows:
            other_id = (
                row.user_two_id
                if row.user_one_id == current_user.id
                else row.user_one_id
            )
            if other_id not in seen:
                seen.add(other_id)
                connection_entries.append((other_id, row.created_at))

        other_ids = [item[0] for item in connection_entries]
        if not other_ids:
            return {"success": True, "users": [], "connections": []}

        user_rows = db.query(User).filter(User.id.in_(other_ids)).all()
        user_map = {user.id: user for user in user_rows}

        enabled_spirit_ids = {
            row.owner_id
            for row in db.query(AiSpirit.owner_id).filter(
                AiSpirit.owner_id.in_(other_ids),
                AiSpirit.enabled.is_(True),
            ).all()
        }

        consent_spirit_ids = {
            row.owner_id
            for row in db.query(AiSpiritConsent.owner_id).filter(
                AiSpiritConsent.owner_id.in_(other_ids),
                AiSpiritConsent.learning_enabled.is_(True),
                AiSpiritConsent.allow_connected_users.is_(True),
                AiSpiritConsent.revoked_at.is_(None),
            ).all()
        }

        available_spirit_ids = enabled_spirit_ids & consent_spirit_ids

        category_rows = (
            db.query(UserConnectionCategory)
            .filter(
                UserConnectionCategory.user_id == current_user.id,
                UserConnectionCategory.connected_user_id.in_(other_ids),
            )
            .all()
        )
        category_map = {
            item.connected_user_id: item.category for item in category_rows
        }

        other_user_id = case(
            (ChatMessage.sender_id == current_user.id, ChatMessage.receiver_id),
            else_=ChatMessage.sender_id,
        )
        message_times = (
            db.query(
                other_user_id.label("other_id"),
                func.max(ChatMessage.created_at).label("last_message_at"),
            )
            .filter(
                or_(
                    ChatMessage.sender_id == current_user.id,
                    ChatMessage.receiver_id == current_user.id,
                ),
                other_user_id.in_(other_ids),
            )
            .group_by(other_user_id)
            .all()
        )
        last_message_map = {
            item.other_id: item.last_message_at for item in message_times
        }

        unread_rows = (
            db.query(
                ChatMessage.sender_id.label("other_id"),
                func.count(ChatMessage.id).label("unread_count"),
            )
            .filter(
                ChatMessage.receiver_id == current_user.id,
                ChatMessage.sender_id.in_(other_ids),
                ChatMessage.is_read == 0,
                ChatMessage.is_deleted == 0,
            )
            .group_by(ChatMessage.sender_id)
            .all()
        )
        unread_count_map = {
            item.other_id: item.unread_count for item in unread_rows
        }

        users = []
        for other_id, connection_created_at in connection_entries:
            user = user_map.get(other_id)
            if user is None:
                continue

            category = category_map.get(other_id)
            last_message_at = last_message_map.get(other_id)
            users.append({
                "id": user.id,
                "user_id": user.user_id,
                "username": user.username,
                "name": user.name,
                "profile_photo": user.profile_photo,
                "category": category,
                "connection_category": category,
                "connection_type": category,
                "connection_status": "connected",
                "is_connected": True,
                "ai_spirit_available": other_id in available_spirit_ids,
                "unread_count": unread_count_map.get(other_id, 0),
                "last_message_at": (
                    last_message_at.isoformat() if last_message_at else None
                ),
                "connection_created_at": (
                    connection_created_at.isoformat()
                    if connection_created_at else None
                ),
            })

        return {"success": True, "users": users, "connections": users}

    return await run_in_threadpool(_read_connections)


@router.post("/request/cancel")
async def cancel_connection_request(
    body: ConnectionRequestBody,
    request: Request,
    db: Session = Depends(get_db),
):
    """Sender cancels their own pending outgoing request."""
    current_user = await get_authenticated_user(request, db)

    target_user = (
        db.query(User).filter(User.user_id == body.user_id.strip()).first()
    )
    if target_user is None:
        raise HTTPException(status_code=404, detail="User not found")

    if target_user.id == current_user.id:
        raise HTTPException(
            status_code=400,
            detail="You cannot cancel a request to yourself",
        )

    outgoing = get_latest_request(db, current_user.id, target_user.id)
    if outgoing is None or outgoing.status != "pending":
        return {
            "success": True,
            "status": "none",
            "message": "No pending request to cancel",
        }

    outgoing.status = "cancelled"
    outgoing.updated_at = datetime.utcnow()

    notif = get_latest_notification_for_request(db, outgoing.id)
    if notif is not None:
        db.delete(notif)

    db.commit()

    return {
        "success": True,
        "status": "none",
        "message": "Connection request cancelled",
        "request_id": outgoing.id,
    }


# ============================================================
# REQUEST STATUS (PROFILE PERSISTENCE)
# ============================================================

@router.get("/request/status/{user_id}")
async def get_connection_request_status(
    user_id: str,
    request: Request,
    db: Session = Depends(get_db),
):
    """Return the current connection state for profile buttons."""
    current_user = await get_authenticated_user(request, db)

    target_user = (
        db.query(User)
        .filter(User.user_id == user_id.strip())
        .first()
    )

    if target_user is None:
        raise HTTPException(status_code=404, detail="User not found")

    if target_user.id == current_user.id:
        return {"success": True, "status": "self"}

    connection = get_pair_connection(
        db,
        current_user.id,
        target_user.id,
    )

    if connection:
        return {"success": True, "status": "connected"}

    outgoing = get_latest_request(
        db,
        current_user.id,
        target_user.id,
    )

    incoming = get_latest_request(
        db,
        target_user.id,
        current_user.id,
    )

    if outgoing and outgoing.status == "pending":
        return {
            "success": True,
            "status": "pending_sent",
            "request_id": outgoing.id,
        }

    if incoming and incoming.status == "pending":
        return {
            "success": True,
            "status": "pending_received",
            "request_id": incoming.id,
        }

    return {
        "success": True,
        "status": "none",
    }
