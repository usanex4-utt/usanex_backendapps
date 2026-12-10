# =========================================================
# USANEX — ADMIN NEX MOMENTS
# backend/routes/admin_moments.py
# =========================================================
"""
Admin moderation surface for the Moments feature.

Auth: caller must be an authenticated User with `is_admin=True`.
These routes do not use the separate AdminUser bearer — see
`admin_auth.get_current_admin` for that path.

Every moderation action is recorded in `nex_moment_audit_logs` with the
before/after status so the audit-logs endpoint can reconstruct history.
"""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..database.database import get_db
from .auth import get_current_user_from_request

router = APIRouter(
    prefix="/api/admin/moments",
    tags=["Admin Nex Moments"],
)

AUDIT_LOG_LIMIT_DEFAULT = 50
AUDIT_LOG_LIMIT_MAX = 100
MODERATION_REASON_MIN = 3
MODERATION_REASON_MAX = 1000


class ModerationRequest(BaseModel):
    reason: str = Field(
        min_length=MODERATION_REASON_MIN,
        max_length=MODERATION_REASON_MAX,
    )


def require_admin(user=Depends(get_current_user_from_request)):
    """Guard: authenticated user with `is_admin=True`."""
    if user is None:
        raise HTTPException(status_code=401, detail="Login required")
    if not getattr(user, "is_admin", False):
        raise HTTPException(status_code=403, detail="Admin access required")
    return user


# =========================================================
# LISTS
# =========================================================

@router.get("/moderation-list")
def moderation_list(
    status: str = Query(
        default="all",
        pattern="^(all|hidden|removed)$",
    ),
    limit: int = Query(default=50, ge=1, le=100),
    admin=Depends(require_admin),
    db: Session = Depends(get_db),
):
    conditions = ["moderation_status IN ('hidden', 'removed')"]
    params: dict = {"limit": limit}

    if status != "all":
        conditions.append("moderation_status = :status")
        params["status"] = status

    query = text(f"""
        SELECT id, user_id, caption, moment_type, audience,
               moderation_status, admin_moderation_reason,
               admin_hidden_at, admin_hidden_by,
               created_at, expires_at
        FROM nex_moments
        WHERE {" AND ".join(conditions)}
        ORDER BY admin_hidden_at DESC NULLS LAST, created_at DESC
        LIMIT :limit
    """)

    rows = db.execute(query, params).mappings().all()
    return {"items": [dict(row) for row in rows]}


# =========================================================
# MODERATION
# =========================================================

def moderate_moment(
    moment_id: int,
    action: str,
    reason: str,
    admin_user_id: str,
    db: Session,
):
    """
    Apply `hidden` or `removed` to a moment.

    Uses FOR UPDATE to serialize concurrent moderators. Refuses to
    re-hide an already-hidden moment and refuses to re-remove.
    """
    if action not in ("hidden", "removed"):
        raise HTTPException(
            status_code=400, detail="Invalid moderation action"
        )

    try:
        row = (
            db.execute(
                text("""
                    SELECT id, moderation_status
                    FROM nex_moments
                    WHERE id = :moment_id
                    FOR UPDATE
                """),
                {"moment_id": moment_id},
            )
            .mappings()
            .first()
        )

        if row is None:
            raise HTTPException(
                status_code=404, detail="Moment not found"
            )

        old_status = row["moderation_status"]

        if old_status == "removed":
            raise HTTPException(
                status_code=409, detail="Moment already removed"
            )

        if action == "hidden" and old_status == "hidden":
            raise HTTPException(
                status_code=409, detail="Moment already hidden"
            )

        db.execute(
            text("""
                UPDATE nex_moments
                SET moderation_status = :status,
                    admin_hidden_at = NOW(),
                    admin_hidden_by = :admin_id,
                    admin_moderation_reason = :reason
                WHERE id = :moment_id
            """),
            {
                "status": action,
                "admin_id": admin_user_id,
                "reason": reason,
                "moment_id": moment_id,
            },
        )

        db.execute(
            text("""
                INSERT INTO nex_moment_audit_logs
                (moment_id, user_id, action, old_data, new_data, action_at)
                VALUES (
                    :moment_id,
                    :admin_id,
                    :action,
                    CAST(:old_data AS jsonb),
                    CAST(:new_data AS jsonb),
                    NOW()
                )
            """),
            {
                "moment_id": moment_id,
                "admin_id": admin_user_id,
                "action": "moment_" + action,
                "old_data": json.dumps({"moderation_status": old_status}),
                "new_data": json.dumps({
                    "moderation_status": action,
                    "reason": reason,
                }),
            },
        )

        db.commit()

        return {
            "success": True,
            "moment_id": moment_id,
            "moderation_status": action,
        }

    except HTTPException:
        db.rollback()
        raise

    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=500, detail="Moderation operation failed"
        )


@router.post("/{moment_id}/hide")
def hide_moment(
    moment_id: int,
    payload: ModerationRequest,
    admin=Depends(require_admin),
    db: Session = Depends(get_db),
):
    return moderate_moment(
        moment_id, "hidden", payload.reason, admin.user_id, db
    )


@router.post("/{moment_id}/remove")
def remove_moment(
    moment_id: int,
    payload: ModerationRequest,
    admin=Depends(require_admin),
    db: Session = Depends(get_db),
):
    return moderate_moment(
        moment_id, "removed", payload.reason, admin.user_id, db
    )


@router.post("/{moment_id}/unhide")
def unhide_moment(
    moment_id: int,
    admin=Depends(require_admin),
    db: Session = Depends(get_db),
):
    try:
        result = (
            db.execute(
                text("""
                    UPDATE nex_moments
                    SET moderation_status = 'active',
                        admin_hidden_at = NULL,
                        admin_hidden_by = NULL,
                        admin_moderation_reason = NULL
                    WHERE id = :moment_id
                      AND moderation_status = 'hidden'
                    RETURNING id
                """),
                {"moment_id": moment_id},
            )
            .first()
        )

        if result is None:
            db.rollback()
            raise HTTPException(
                status_code=404, detail="Hidden Moment not found"
            )

        db.execute(
            text("""
                INSERT INTO nex_moment_audit_logs
                (moment_id, user_id, action, old_data, new_data, action_at)
                VALUES (
                    :moment_id,
                    :admin_id,
                    'moment_unhidden',
                    CAST(:old_data AS jsonb),
                    CAST(:new_data AS jsonb),
                    NOW()
                )
            """),
            {
                "moment_id": moment_id,
                "admin_id": admin.user_id,
                "old_data": json.dumps({"moderation_status": "hidden"}),
                "new_data": json.dumps({
                    "moderation_status": "active",
                    "reason": "Admin unhidden Moment",
                }),
            },
        )

        db.commit()

        return {
            "success": True,
            "moment_id": moment_id,
            "moderation_status": "active",
        }

    except HTTPException:
        raise

    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=500, detail="Unhide operation failed"
        )


# =========================================================
# AUDIT LOGS
# =========================================================

@router.get("/audit-logs")
def audit_logs(
    limit: int = Query(
        default=AUDIT_LOG_LIMIT_DEFAULT,
        ge=1,
        le=AUDIT_LOG_LIMIT_MAX,
    ),
    moment_id: int | None = Query(default=None, ge=1),
    admin=Depends(require_admin),
    db: Session = Depends(get_db),
):
    params: dict = {"limit": limit}
    condition = ""

    if moment_id is not None:
        condition = "WHERE moment_id = :moment_id"
        params["moment_id"] = moment_id

    rows = (
        db.execute(
            text(f"""
                SELECT id, moment_id, user_id, action,
                       old_data, new_data, action_at
                FROM nex_moment_audit_logs
                {condition}
                ORDER BY action_at DESC
                LIMIT :limit
            """),
            params,
        )
        .mappings()
        .all()
    )

    return {"items": [dict(row) for row in rows]}