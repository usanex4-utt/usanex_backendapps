from __future__ import annotations
from datetime import datetime
from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import case, func, or_
from sqlalchemy.orm import Session
from ...database.database import get_db
from ...database.models import (
    ChatMessage,
    User,
    UserConnection,
    UserConnectionArchive,
    UserConnectionCategory,
)
from backend.ai_spirit.models import (
    AiSpirit,
    AiSpiritConsent,
)
from .s01_connection_request_body import (
    ConnectionRequestBody,
    get_authenticated_user,
    get_latest_notification_for_request,
    get_latest_request,
    get_pair_connection,
    router,
)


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
            for row in db.query(AiSpirit.owner_id)
            .filter(
                AiSpirit.owner_id.in_(other_ids),
                AiSpirit.enabled.is_(True),
            )
            .all()
        }

        consent_spirit_ids = {
            row.owner_id
            for row in db.query(AiSpiritConsent.owner_id)
            .filter(
                AiSpiritConsent.owner_id.in_(other_ids),
                AiSpiritConsent.learning_enabled.is_(True),
                AiSpiritConsent.allow_connected_users.is_(True),
                AiSpiritConsent.revoked_at.is_(None),
            )
            .all()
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
        category_map = {item.connected_user_id: item.category for item in category_rows}

        archived_ids = {
            row.connected_user_id
            for row in db.query(UserConnectionArchive.connected_user_id)
            .filter(
                UserConnectionArchive.user_id == current_user.id,
                UserConnectionArchive.connected_user_id.in_(other_ids),
            )
            .all()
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
        unread_count_map = {item.other_id: item.unread_count for item in unread_rows}

        users = []
        for other_id, connection_created_at in connection_entries:
            user = user_map.get(other_id)
            if user is None:
                continue

            category = category_map.get(other_id)
            last_message_at = last_message_map.get(other_id)
            users.append(
                {
                    "id": user.id,
                    "user_id": user.user_id,
                    "username": user.username,
                    "name": user.name,
                    "profile_photo": user.profile_photo,
                    "category": category,
                    "is_archived": other_id in archived_ids,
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
                        if connection_created_at
                        else None
                    ),
                }
            )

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

    target_user = db.query(User).filter(User.user_id == body.user_id.strip()).first()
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

    target_user = db.query(User).filter(User.user_id == user_id.strip()).first()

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


# ============================================================
# ARCHIVE / UNARCHIVE CONNECTION (PER VIEWER)
# ============================================================

@router.post("/archive/{connected_user_id}")
async def archive_connection(
    connected_user_id: str,
    request: Request,
    db: Session = Depends(get_db),
):
    current_user = await get_authenticated_user(request, db)
    connected_user = db.query(User).filter(User.user_id == connected_user_id.strip()).first()
    if connected_user is None:
        raise HTTPException(status_code=404, detail="User not found")
    if connected_user.id == current_user.id:
        raise HTTPException(status_code=400, detail="You cannot archive yourself")
    if get_pair_connection(db, current_user.id, connected_user.id) is None:
        raise HTTPException(status_code=403, detail="You can archive only a connected user")

    existing = db.query(UserConnectionArchive).filter(
        UserConnectionArchive.user_id == current_user.id,
        UserConnectionArchive.connected_user_id == connected_user.id,
    ).first()
    if existing is None:
        db.add(UserConnectionArchive(user_id=current_user.id, connected_user_id=connected_user.id))
        db.commit()
    return {"success": True, "is_archived": True, "connected_user_id": connected_user.user_id}


@router.delete("/archive/{connected_user_id}")
async def unarchive_connection(
    connected_user_id: str,
    request: Request,
    db: Session = Depends(get_db),
):
    current_user = await get_authenticated_user(request, db)
    connected_user = db.query(User).filter(User.user_id == connected_user_id.strip()).first()
    if connected_user is None:
        raise HTTPException(status_code=404, detail="User not found")
    existing = db.query(UserConnectionArchive).filter(
        UserConnectionArchive.user_id == current_user.id,
        UserConnectionArchive.connected_user_id == connected_user.id,
    ).first()
    if existing is not None:
        db.delete(existing)
        db.commit()
    return {"success": True, "is_archived": False, "connected_user_id": connected_user.user_id}
