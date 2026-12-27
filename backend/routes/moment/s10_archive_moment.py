from fastapi import (
    Depends,
    HTTPException,
    Request,
)
from sqlalchemy import text
from sqlalchemy.orm import Session
from ...database.database import get_db
from .s02_save_audience import _audit, _can_view, _get_moment_row
from .s01_cache_set import (
    _invalidate_author_cache,
    _invalidate_viewer_cache,
    get_authenticated_user,
    logger,
    router,
)
from .s03_serialize_moment import _moment_media_exists


# =========================================================
# ARCHIVE MOMENT
# =========================================================


@router.post("/{moment_id}/archive")
async def archive_moment(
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

    if row["archived_at"]:
        return {
            "success": True,
            "already_archived": True,
        }

    try:
        db.execute(
            text("""
                UPDATE nex_moments
                SET archived_at = NOW()
                WHERE id = :id
            """),
            {"id": moment_id},
        )

        _audit(
            db,
            moment_id,
            user.user_id,
            "moment_archived",
        )

        db.commit()

        await _invalidate_author_cache(user.user_id)

        return {
            "success": True,
            "moment_id": moment_id,
            "archived": True,
        }

    except Exception:
        db.rollback()
        logger.exception("Moment archive failed")

        raise HTTPException(
            status_code=500,
            detail="Archive failed",
        )


# =========================================================
# RESTORE MOMENT
# =========================================================


@router.post("/{moment_id}/restore")
async def restore_moment(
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

    expired = db.execute(
        text("""
            SELECT
                expires_at IS NULL
                OR expires_at <= NOW()
            FROM nex_moments
            WHERE id = :id
        """),
        {"id": moment_id},
    ).scalar()

    if expired:
        raise HTTPException(
            status_code=400,
            detail="Expired Moment cannot be restored",
        )

    if not _moment_media_exists(db, moment_id):
        raise HTTPException(
            status_code=400,
            detail="Moment media is missing and cannot be restored",
        )

    try:
        db.execute(
            text("""
                UPDATE nex_moments
                SET archived_at = NULL
                WHERE id = :id
            """),
            {"id": moment_id},
        )

        _audit(
            db,
            moment_id,
            user.user_id,
            "moment_restored",
        )

        db.commit()

        await _invalidate_author_cache(user.user_id)

        return {
            "success": True,
            "moment_id": moment_id,
            "restored": True,
        }

    except Exception:
        db.rollback()
        logger.exception("Moment restore failed")

        raise HTTPException(
            status_code=500,
            detail="Restore failed",
        )


# =========================================================
# MARK VIEWED
# =========================================================


@router.post("/{moment_id}/view")
async def mark_viewed(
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

    # The owner opening their own status is not a viewer.
    if row["user_id"] == user.user_id:
        return {"success": True, "self_view": True}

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

    try:
        db.execute(
            text("""
                INSERT INTO nex_moment_views
                    (
                        moment_id,
                        viewer_user_id,
                        viewed_at
                    )
                VALUES (
                    :m,
                    :v,
                    NOW()
                )

                ON CONFLICT (
                    moment_id,
                    viewer_user_id
                )
                DO NOTHING
            """),
            {
                "m": moment_id,
                "v": user.user_id,
            },
        )

        db.commit()

        await _invalidate_viewer_cache(user.user_id)

        return {"success": True}

    except Exception:
        db.rollback()
        logger.exception("Mark moment viewed failed")

        raise HTTPException(
            status_code=500,
            detail="Unable to mark moment viewed",
        )
