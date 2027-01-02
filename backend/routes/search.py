# =========================================================
# USANEX — SEARCH ROUTES
# backend/routes/search.py
# =========================================================

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import or_
from sqlalchemy.orm import Session

from ..database.database import get_db
from ..database.models import (
    User,
    ConnectionRequest,
    UserConnection,
)
from .auth import get_current_user_from_request


# =========================================================
# ROUTER
# =========================================================

router = APIRouter(
    prefix="/api/search",
    tags=["Search"],
)


# =========================================================
# SEARCH PEOPLE
#
# Search by:
# - Name
# - User ID
# - Mobile Number
#
# Username support:
# - Automatically used if User model has username field
#
# Connection status:
# - self
# - none
# - pending_sent
# - pending_received
# - connected
# - rejected
# =========================================================


@router.get("/people")
async def search_people(
    request: Request,
    q: str = Query(
        default="",
        min_length=1,
        max_length=100,
    ),
    limit: int = Query(
        default=20,
        ge=1,
        le=50,
    ),
    offset: int = Query(
        default=0,
        ge=0,
    ),
    db: Session = Depends(get_db),
):
    """
    Search Usanex users.

    Supported search:
        - Name
        - User ID
        - Mobile number
        - Username if available in User model

    Returns connection status relative to
    currently logged-in user.
    """

    # =====================================================
    # CURRENT USER
    # =====================================================

    current_user = await get_current_user_from_request(
        request=request,
        db=db,
    )

    if current_user is None:
        raise HTTPException(
            status_code=401,
            detail="Authentication required",
        )

    # =====================================================
    # CLEAN SEARCH TEXT
    # =====================================================

    search_text = (q or "").strip()

    if not search_text:
        return {
            "success": True,
            "ok": True,
            "users": [],
            "results": [],
            "pagination": {
                "limit": limit,
                "offset": offset,
                "count": 0,
            },
        }

    search_pattern = f"%{search_text}%"

    # =====================================================
    # SEARCH FILTERS
    #
    # IMPORTANT:
    # Current User model has:
    #   user_id
    #   name
    #   mobile
    #   profile_photo
    #
    # Username is added ONLY if model supports it.
    # =====================================================

    search_filters = [
        User.name.ilike(search_pattern),
        User.user_id.ilike(search_pattern),
        User.mobile.ilike(search_pattern),
    ]

    # -----------------------------------------------------
    # OPTIONAL USERNAME
    # -----------------------------------------------------

    username_column = getattr(
        User,
        "username",
        None,
    )

    if username_column is not None:
        search_filters.append(username_column.ilike(search_pattern))

    # =====================================================
    # FIND USERS
    # =====================================================

    users = (
        db.query(User)
        .filter(or_(*search_filters))
        .order_by(User.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )

    result_users = []

    # =====================================================
    # BUILD RESULT
    # =====================================================

    for user in users:
        # =================================================
        # OWN ACCOUNT
        # =================================================

        if user.id == current_user.id:
            user_username = getattr(
                user,
                "username",
                None,
            )

            result_users.append(
                {
                    "username": user_username or user.user_id,
                    "user_id": user.user_id,
                    "name": user.name,
                    "profile_photo": user.profile_photo,
                    "connection_status": "self",
                    "is_self": True,
                    "is_connected": False,
                    "request_sent": False,
                    "request_received": False,
                }
            )

            continue

        # =================================================
        # DEFAULT CONNECTION VALUES
        # =================================================

        connection_status = "none"

        is_connected = False

        request_sent = False

        request_received = False

        # =================================================
        # STEP 1
        # CHECK REAL CONNECTION
        # =================================================

        connection = (
            db.query(UserConnection)
            .filter(
                UserConnection.status == "connected",
                or_(
                    (UserConnection.user_one_id == current_user.id)
                    & (UserConnection.user_two_id == user.id),
                    (UserConnection.user_one_id == user.id)
                    & (UserConnection.user_two_id == current_user.id),
                ),
            )
            .order_by(UserConnection.id.desc())
            .first()
        )

        if connection is not None:
            is_connected = True

            connection_status = "connected"

        else:
            # =============================================
            # STEP 2
            # OUTGOING REQUEST
            # =============================================

            outgoing_request = (
                db.query(ConnectionRequest)
                .filter(
                    ConnectionRequest.sender_id == current_user.id,
                    ConnectionRequest.receiver_id == user.id,
                )
                .order_by(ConnectionRequest.id.desc())
                .first()
            )

            # =============================================
            # STEP 3
            # INCOMING REQUEST
            # =============================================

            incoming_request = (
                db.query(ConnectionRequest)
                .filter(
                    ConnectionRequest.sender_id == user.id,
                    ConnectionRequest.receiver_id == current_user.id,
                )
                .order_by(ConnectionRequest.id.desc())
                .first()
            )

            # =============================================
            # PENDING OUTGOING
            # =============================================

            if outgoing_request is not None and outgoing_request.status == "pending":
                request_sent = True

                connection_status = "pending_sent"

            # =============================================
            # PENDING INCOMING
            # =============================================

            elif incoming_request is not None and incoming_request.status == "pending":
                request_received = True

                connection_status = "pending_received"

            else:
                # =========================================
                # CHECK REJECTED
                # =========================================

                candidates = []

                if (
                    outgoing_request is not None
                    and outgoing_request.status == "rejected"
                ):
                    candidates.append(outgoing_request)

                if (
                    incoming_request is not None
                    and incoming_request.status == "rejected"
                ):
                    candidates.append(incoming_request)

                if candidates:
                    rejected_request = max(
                        candidates,
                        key=lambda item: item.id,
                    )

                    if rejected_request:
                        connection_status = "rejected"

                else:
                    connection_status = "none"

        # =================================================
        # USERNAME
        # =================================================

        user_username = getattr(
            user,
            "username",
            None,
        )

        # =================================================
        # APPEND USER
        # =================================================

        result_users.append(
            {
                "username": user_username or user.user_id,
                "user_id": user.user_id,
                "name": user.name,
                "mobile": user.mobile,
                "profile_photo": user.profile_photo,
                "profile_picture": user.profile_photo,
                "connection_status": connection_status,
                "is_self": False,
                "is_connected": is_connected,
                "request_sent": request_sent,
                "request_received": request_received,
            }
        )

    # =====================================================
    # RESPONSE
    # =====================================================

    return {
        "success": True,
        "ok": True,
        "users": result_users,
        "results": result_users,
        "pagination": {
            "limit": limit,
            "offset": offset,
            "count": len(result_users),
        },
    }


# =========================================================
# DISCOVER PEOPLE
# =========================================================

@router.get("/discover")
async def discover_people(
    request: Request,
    limit: int = Query(default=20, ge=1, le=40),
    db: Session = Depends(get_db),
):
    """Return privacy-safe people suggestions grouped by discovery signal."""
    current_user = await get_current_user_from_request(request=request, db=db)
    if current_user is None:
        raise HTTPException(status_code=401, detail="Authentication required")

    from ..database.models import UserFollow

    # Existing relationships are excluded from discovery suggestions.
    following_rows = db.query(UserFollow).filter(
        UserFollow.follower_id == current_user.id
    ).all()
    following_ids = {row.following_id for row in following_rows}

    connection_rows = db.query(UserConnection).filter(
        UserConnection.status == "connected",
        or_(
            UserConnection.user_one_id == current_user.id,
            UserConnection.user_two_id == current_user.id,
        ),
    ).all()
    connected_ids = {
        row.user_two_id if row.user_one_id == current_user.id else row.user_one_id
        for row in connection_rows
    }

    pending_rows = db.query(ConnectionRequest).filter(
        or_(
            ConnectionRequest.sender_id == current_user.id,
            ConnectionRequest.receiver_id == current_user.id,
        ),
        ConnectionRequest.status == "pending",
    ).all()
    pending_ids = set()
    for row in pending_rows:
        pending_ids.add(row.receiver_id if row.sender_id == current_user.id else row.sender_id)

    excluded_ids = following_ids | connected_ids | pending_ids | {current_user.id}
    candidates = (
        db.query(User)
        .filter(User.is_active == True, User.is_private == False, User.id != current_user.id)
        .order_by(User.created_at.desc())
        .limit(300)
        .all()
    )
    candidates = [person for person in candidates if person.id not in excluded_ids]

    # Mutual connections: count how many of the viewer's connections connect to a candidate.
    mutual_counts = {}
    if connected_ids:
        mutual_rows = db.query(UserConnection).filter(
            UserConnection.status == "connected",
            or_(
                UserConnection.user_one_id.in_(connected_ids),
                UserConnection.user_two_id.in_(connected_ids),
            ),
        ).all()
        for row in mutual_rows:
            if row.user_one_id in connected_ids and row.user_two_id not in connected_ids and row.user_two_id != current_user.id:
                mutual_counts[row.user_two_id] = mutual_counts.get(row.user_two_id, 0) + 1
            if row.user_two_id in connected_ids and row.user_one_id not in connected_ids and row.user_one_id != current_user.id:
                mutual_counts[row.user_one_id] = mutual_counts.get(row.user_one_id, 0) + 1

    # Follower counts are used only to rank public creator suggestions.
    follower_counts = {}
    follower_rows = db.query(UserFollow).all()
    for row in follower_rows:
        follower_counts[row.following_id] = follower_counts.get(row.following_id, 0) + 1

    def serialize(person, reason):
        return {
            "id": person.id,
            "user_id": person.user_id,
            "username": person.username,
            "name": person.name,
            "profile_photo": person.profile_photo,
            "bio": person.bio,
            "is_following": person.id in following_ids,
            "is_connected": person.id in connected_ids,
            "request_sent": person.id in pending_ids,
            "mutual_connections": mutual_counts.get(person.id, 0),
            "reason": reason,
        }

    similar = [
        person for person in candidates
        if (person.district and current_user.district and person.district.casefold() == current_user.district.casefold())
        or (person.state and current_user.state and person.state.casefold() == current_user.state.casefold())
    ]
    similar.sort(key=lambda person: (
        int(bool(person.district and current_user.district and person.district.casefold() == current_user.district.casefold())),
        mutual_counts.get(person.id, 0),
    ), reverse=True)

    mutual = [person for person in candidates if mutual_counts.get(person.id, 0) > 0]
    mutual.sort(key=lambda person: mutual_counts.get(person.id, 0), reverse=True)

    creators = sorted(
        candidates,
        key=lambda person: follower_counts.get(person.id, 0),
        reverse=True,
    )

    # People you may know are friends-of-friends first, then recent public users.
    known = sorted(
        candidates,
        key=lambda person: (mutual_counts.get(person.id, 0), person.created_at),
        reverse=True,
    )

    return {
        "success": True,
        "similar_users": [serialize(person, "Similar to your profile") for person in similar[:limit]],
        "mutual_connections": [serialize(person, "Mutual connections") for person in mutual[:limit]],
        "people_you_may_know": [serialize(person, "People you may know") for person in known[:limit]],
        "suggested_creators": [serialize(person, "Suggested creator") for person in creators[:limit]],
    }
