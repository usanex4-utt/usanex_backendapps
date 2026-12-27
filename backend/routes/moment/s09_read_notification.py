import json
from fastapi import (
    Depends,
    HTTPException,
    Request,
)
from sqlalchemy import text
from sqlalchemy.orm import Session
from ...database.database import get_db
from .s01_cache_set import (
    _invalidate_author_cache,
    _validate_audience,
    get_authenticated_user,
    logger,
    router,
)
from .s02_save_audience import _audit, _can_view, _get_moment_row, _save_audience
from .s03_serialize_moment import _serialize_moment
from .s04_moment_update_body import MomentUpdateBody


@router.post("/notifications/read")
async def read_notification(
    request: Request,
    db: Session = Depends(get_db),
):

    user = await get_authenticated_user(request, db)

    try:
        body = await request.json()
    except Exception:
        body = {}

    notification_id = body.get("notification_id")

    if not notification_id:
        raise HTTPException(
            status_code=400,
            detail="notification_id required",
        )

    try:
        db.execute(
            text("""
                UPDATE nex_moment_notifications
                SET is_read = TRUE
                WHERE id = :id
                  AND recipient_user_id = :u
            """),
            {
                "id": notification_id,
                "u": user.user_id,
            },
        )

        db.commit()

        return {"success": True}

    except Exception:
        db.rollback()
        logger.exception("Notification read failed")

        raise HTTPException(
            status_code=500,
            detail="Unable to update notification",
        )


# =========================================================
# DYNAMIC ROUTES
# Keep after all static routes.
# =========================================================


@router.get("/{moment_id}")
async def get_one(
    moment_id: int,
    request: Request,
    db: Session = Depends(get_db),
):

    user = await get_authenticated_user(request, db)

    row = _get_moment_row(db, moment_id)

    if not row or row["deleted_at"]:
        raise HTTPException(
            status_code=404,
            detail="Moment not found",
        )

    if (
        row["moment_scope"] == "normal"
        and row["archived_at"]
        and row["user_id"] != user.user_id
    ):
        raise HTTPException(
            status_code=404,
            detail="Moment not found",
        )

    if not _can_view(
        db,
        moment_id,
        user.user_id,
        row["moment_scope"],
    ):
        raise HTTPException(
            status_code=403,
            detail="Not allowed",
        )

    return {
        "success": True,
        "moment": _serialize_moment(
            db,
            row,
            user.user_id,
        ),
    }


# =========================================================
# UPDATE MOMENT
# =========================================================


@router.put("/{moment_id}")
async def update_moment(
    moment_id: int,
    payload: MomentUpdateBody,
    request: Request,
    db: Session = Depends(get_db),
):

    user = await get_authenticated_user(request, db)

    row = _get_moment_row(db, moment_id)

    if not row or row["deleted_at"]:
        raise HTTPException(
            status_code=404,
            detail="Not found",
        )

    if row["user_id"] != user.user_id:
        raise HTTPException(
            status_code=403,
            detail="Not your moment",
        )

    selected = None

    if payload.audience is not None or payload.selected_user_ids is not None:
        new_audience = payload.audience or row["audience"]

        selected = _validate_audience(
            new_audience,
            row["moment_scope"],
            (
                payload.selected_user_ids
                if payload.selected_user_ids is not None
                else []
            ),
        )

    try:
        db.execute(
            text("""
                UPDATE nex_moments
                SET
                    caption = COALESCE(:c, caption),
                    audience = COALESCE(:a, audience),
                    metadata = COALESCE(
                        CAST(:meta AS jsonb),
                        metadata
                    )
                WHERE id = :id
            """),
            {
                "c": (payload.caption.strip() if payload.caption is not None else None),
                "a": payload.audience,
                "meta": (
                    json.dumps(payload.metadata)
                    if payload.metadata is not None
                    else None
                ),
                "id": moment_id,
            },
        )

        if selected is not None:
            _save_audience(
                db,
                moment_id,
                selected,
                user.user_id,
            )

        _audit(
            db,
            moment_id,
            user.user_id,
            "moment_updated",
        )

        db.commit()

        fresh = _get_moment_row(db, moment_id)

        result = {
            "success": True,
            "moment": _serialize_moment(
                db,
                fresh,
                user.user_id,
            ),
        }

        await _invalidate_author_cache(user.user_id)

        return result

    except HTTPException:
        db.rollback()
        raise

    except Exception:
        db.rollback()
        logger.exception("Moment update failed")

        raise HTTPException(
            status_code=500,
            detail="Update failed",
        )


# =========================================================
# DELETE MOMENT
# =========================================================


@router.delete("/{moment_id}")
async def delete_moment(
    moment_id: int,
    request: Request,
    db: Session = Depends(get_db),
):

    user = await get_authenticated_user(request, db)

    row = _get_moment_row(db, moment_id)

    if not row or row["deleted_at"]:
        raise HTTPException(
            status_code=404,
            detail="Not found",
        )

    if row["user_id"] != user.user_id:
        raise HTTPException(
            status_code=403,
            detail="Not your moment",
        )

    try:
        db.execute(
            text("""
                UPDATE nex_moments
                SET deleted_at = NOW()
                WHERE id = :id
            """),
            {"id": moment_id},
        )

        _audit(
            db,
            moment_id,
            user.user_id,
            "moment_deleted",
        )

        db.commit()

        await _invalidate_author_cache(user.user_id)

        return {
            "success": True,
            "moment_id": moment_id,
        }

    except Exception:
        db.rollback()
        logger.exception("Moment delete failed")

        raise HTTPException(
            status_code=500,
            detail="Delete failed",
        )
