from __future__ import annotations
from datetime import datetime
from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session
from ...database.database import get_db
from ...database.models import (
    ConnectionNotification,
    ConnectionRequest,
    User,
    UserConnectionCategory,
)
from .s02_send_connection_request import reject_connection_request
from .s01_connection_request_body import (
    ActionBody,
    NOTIFICATIONS_PAGE_LIMIT,
    NotificationReadBody,
    PersonalCategoryBody,
    get_authenticated_user,
    get_pair_connection,
    get_personal_category,
    normalize_personal_category,
    router,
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
            result.append(
                {
                    "id": row.id,
                    "request_id": row.id,
                    "sender_id": sender.id,
                    "sender_user_id": sender.user_id,
                    "sender_username": sender.username,
                    "sender_name": sender.name,
                    "sender_profile_photo": sender.profile_photo,
                    "receiver_user_id": current_user.user_id,
                    "status": row.status,
                    "created_at": row.created_at.isoformat()
                    if row.created_at
                    else None,
                }
            )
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
            result.append(
                {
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
                    "created_at": row.created_at.isoformat()
                    if row.created_at
                    else None,
                }
            )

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
        db.query(User).filter(User.user_id == body.connected_user_id.strip()).first()
    )
    if connected_user is None:
        raise HTTPException(status_code=404, detail="Connected user not found")
    if connected_user.id == current_user.id:
        raise HTTPException(status_code=400, detail="You cannot categorize yourself")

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
        db.add(
            UserConnectionCategory(
                user_id=current_user.id,
                connected_user_id=connected_user.id,
                category=category,
                created_at=now,
                updated_at=now,
            )
        )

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
        db.query(User).filter(User.user_id == connected_user_id.strip()).first()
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
