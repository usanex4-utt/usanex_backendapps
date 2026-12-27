from fastapi import (
    Depends,
    HTTPException,
    Request,
)
from sqlalchemy import text
from sqlalchemy.orm import Session
from ...database.database import get_db
from .s02_save_audience import _can_view, _get_moment_row
from .s01_cache_set import get_authenticated_user, router


# =========================================================
# VIEWERS
# =========================================================


@router.get("/{moment_id}/viewers")
async def viewers(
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
            detail="Only owner can view viewer list",
        )

    pref = db.execute(
        text("""
            SELECT viewers_visible
            FROM nex_moment_settings
            WHERE user_id = :u
        """),
        {"u": user.user_id},
    ).scalar()

    if pref is False:
        raise HTTPException(
            status_code=403,
            detail="Viewer list disabled in your settings",
        )

    rows = (
        db.execute(
            text("""
            SELECT
                v.viewer_user_id AS user_id,
                u.name,
                u.username,
                u.profile_photo,
                v.viewed_at,
                EXISTS (
                    SELECT 1
                    FROM nex_moments active_m
                    WHERE active_m.user_id = v.viewer_user_id
                      AND active_m.moment_scope = 'normal'
                      AND active_m.deleted_at IS NULL
                      AND active_m.archived_at IS NULL
                      AND active_m.expires_at > NOW()
                ) AS has_active_status,
                EXISTS (
                    SELECT 1
                    FROM nex_moments unseen_m
                    WHERE unseen_m.user_id = v.viewer_user_id
                      AND unseen_m.moment_scope = 'normal'
                      AND unseen_m.deleted_at IS NULL
                      AND unseen_m.archived_at IS NULL
                      AND unseen_m.expires_at > NOW()
                      AND NOT EXISTS (
                          SELECT 1
                          FROM nex_moment_views seen_v
                          WHERE seen_v.moment_id = unseen_m.id
                            AND seen_v.viewer_user_id = :viewer_user_id
                      )
                ) AS has_unseen_status

            FROM nex_moment_views v

            LEFT JOIN public.users u
              ON u.user_id = v.viewer_user_id

            WHERE v.moment_id = :m
              AND v.viewer_user_id <> :owner_user_id

            ORDER BY v.viewed_at DESC
        """),
            {
                "m": moment_id,
                "viewer_user_id": user.user_id,
                "owner_user_id": row["user_id"],
            },
        )
        .mappings()
        .all()
    )

    return {
        "success": True,
        "viewers": [
            {
                **dict(row),
                "viewed_at": (
                    row["viewed_at"].isoformat() if row["viewed_at"] else None
                ),
            }
            for row in rows
        ],
    }


# =========================================================
# VIEWS COUNT
# =========================================================


@router.get("/{moment_id}/views-count")
async def views_count(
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

    count = (
        db.execute(
            text("""
            SELECT COUNT(*)
            FROM nex_moment_views
            WHERE moment_id = :m
              AND viewer_user_id <> :owner_user_id
        """),
            {"m": moment_id, "owner_user_id": row["user_id"]},
        ).scalar()
        or 0
    )

    return {
        "success": True,
        "count": int(count),
    }
