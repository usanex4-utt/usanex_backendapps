from __future__ import annotations
from datetime import datetime
from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session
from ...database.database import get_db
from ...database.models import (
    ConnectionNotification,
    ConnectionRequest,
    User,
    UserConnection,
)
from .s01_connection_request_body import (
    ActionBody,
    ConnectionRequestBody,
    LegacyFollowBody,
    get_authenticated_user,
    get_latest_notification_for_request,
    get_latest_request,
    get_pair_connection,
    get_personal_category,
    logger,
    router,
)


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

    target_user = db.query(User).filter(User.user_id == body.user_id.strip()).first()
    if target_user is None:
        raise HTTPException(status_code=404, detail="User not found")
    if target_user.id == current_user.id:
        raise HTTPException(status_code=400, detail="You cannot connect with yourself")

    existing_connection = get_pair_connection(db, current_user.id, target_user.id)
    if existing_connection:
        personal_category = get_personal_category(db, current_user.id, target_user.id)
        return {
            "success": True,
            "status": "connected",
            "message": "Already connected",
            "category": (personal_category.category if personal_category else None),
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
        from ...services.fcm_service import send_push_to_user

        await send_push_to_user(
            db=db,
            user_id=target_user.id,
            title="New connection request",
            body=f"{current_user.name or current_user.username} wants to connect with you",
            data={
                "type": "connection_request",
                "sender_id": str(current_user.id),
                "sender_photo": current_user.profile_photo or "",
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
        raise HTTPException(status_code=400, detail="Target user ID is required")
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
        db.query(ConnectionRequest).filter(ConnectionRequest.id == request_id).first()
    )
    if connection_request is None:
        raise HTTPException(status_code=404, detail="Connection request not found")
    if connection_request.receiver_id != current_user.id:
        raise HTTPException(status_code=403, detail="You cannot accept this request")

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
        raise HTTPException(status_code=400, detail="This request is no longer pending")

    now = datetime.utcnow()
    connection_request.status = "accepted"
    connection_request.updated_at = now

    existing_connection = get_pair_connection(
        db, connection_request.sender_id, connection_request.receiver_id
    )
    if existing_connection is None:
        db.add(
            UserConnection(
                user_one_id=connection_request.sender_id,
                user_two_id=connection_request.receiver_id,
                status="connected",
                created_at=now,
                updated_at=now,
            )
        )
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
        from ...services.fcm_service import send_push_to_user

        await send_push_to_user(
            db=db,
            user_id=connection_request.sender_id,
            title="Connection Accepted",
            body=f"{current_user.name} accepted your connection request",
            data={
                "type": "connection_accepted",
                "sender_id": str(current_user.id),
                "sender_photo": current_user.profile_photo or "",
            },
        )
    except ImportError:
        logger.warning("FCM service unavailable; connection accepted without push.")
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
        db.query(ConnectionRequest).filter(ConnectionRequest.id == request_id).first()
    )
    if connection_request is None:
        raise HTTPException(status_code=404, detail="Connection request not found")
    if connection_request.receiver_id != current_user.id:
        raise HTTPException(status_code=403, detail="You cannot reject this request")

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

    db.add(
        ConnectionNotification(
            receiver_id=connection_request.sender_id,
            sender_id=current_user.id,
            connection_request_id=connection_request.id,
            verification_id=None,
            notification_type="connection_rejected",
            encrypted_code=None,
            is_read=0,
            created_at=now,
        )
    )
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
