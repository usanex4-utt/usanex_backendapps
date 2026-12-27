from fastapi import (
    Depends,
    HTTPException,
    Request,
)
from sqlalchemy import text
from sqlalchemy.orm import Session
from ...database.database import get_db
from .s01_cache_set import (
    _invalidate_viewer_cache,
    _signed,
    get_authenticated_user,
    logger,
    router,
)
from .s04_moment_update_body import SettingsBody
from .s03_serialize_moment import _serialize_moments_bulk


@router.put("/settings")
async def update_settings(
    payload: SettingsBody,
    request: Request,
    db: Session = Depends(get_db),
):

    user = await get_authenticated_user(request, db)

    try:
        current = (
            db.execute(
                text("""
                SELECT *
                FROM nex_moment_settings
                WHERE user_id = :u
            """),
                {"u": user.user_id},
            )
            .mappings()
            .first()
        )

        data = (
            dict(current)
            if current
            else {
                "default_audience": "connections",
                "comments_enabled": True,
                "reactions_enabled": True,
                "viewers_visible": True,
                "notifications_enabled": True,
            }
        )

        for key, value in payload.dict(exclude_unset=True).items():
            if value is not None:
                data[key] = value

        db.execute(
            text("""
                INSERT INTO nex_moment_settings
                    (
                        user_id,
                        default_audience,
                        comments_enabled,
                        reactions_enabled,
                        viewers_visible,
                        notifications_enabled,
                        updated_at
                    )
                VALUES (
                    :u,
                    :da,
                    :ce,
                    :re,
                    :vv,
                    :ne,
                    NOW()
                )

                ON CONFLICT (user_id)
                DO UPDATE SET
                    default_audience = EXCLUDED.default_audience,
                    comments_enabled = EXCLUDED.comments_enabled,
                    reactions_enabled = EXCLUDED.reactions_enabled,
                    viewers_visible = EXCLUDED.viewers_visible,
                    notifications_enabled = EXCLUDED.notifications_enabled,
                    updated_at = NOW()
            """),
            {
                "u": user.user_id,
                "da": data["default_audience"],
                "ce": data["comments_enabled"],
                "re": data["reactions_enabled"],
                "vv": data["viewers_visible"],
                "ne": data["notifications_enabled"],
            },
        )

        db.commit()

        return {
            "success": True,
            "settings": data,
        }

    except Exception:
        db.rollback()
        logger.exception("Moment settings update failed")

        raise HTTPException(
            status_code=500,
            detail="Settings update failed",
        )


# =========================================================
# HIDDEN MOMENTS
# =========================================================


@router.get("/hidden")
async def hidden_moments(
    request: Request,
    db: Session = Depends(get_db),
):
    user = await get_authenticated_user(request, db)
    try:
        rows = (
            db.execute(
                text("""
                SELECT m.*
                FROM nex_moment_hidden h
                JOIN nex_moments m ON m.id = h.moment_id
                WHERE h.viewer_user_id = :u
                  AND m.expires_at > NOW()
                  AND m.deleted_at IS NULL
                  AND m.archived_at IS NULL
                  AND m.moderation_status = 'active'
                ORDER BY h.created_at DESC
            """),
                {"u": user.user_id},
            )
            .mappings()
            .all()
        )
        return {
            "success": True,
            "moments": _serialize_moments_bulk(db, rows, user.user_id),
        }
    except Exception:
        logger.exception("Hidden moments fetch failed")
        raise HTTPException(status_code=500, detail="Unable to fetch hidden moments")


@router.post("/{moment_id}/hide")
async def hide_moment(
    moment_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    user = await get_authenticated_user(request, db)
    try:
        moment = (
            db.execute(
                text("""
                SELECT id, user_id
                FROM nex_moments
                WHERE id = :m
                  AND expires_at > NOW()
                  AND deleted_at IS NULL
                  AND archived_at IS NULL
                  AND moderation_status = 'active'
            """),
                {"m": moment_id},
            )
            .mappings()
            .first()
        )
        if not moment:
            raise HTTPException(status_code=404, detail="Moment not found")
        if str(moment["user_id"]) == str(user.user_id):
            raise HTTPException(
                status_code=400, detail="You cannot hide your own moment"
            )
        db.execute(
            text("""
                INSERT INTO nex_moment_hidden (viewer_user_id, moment_id)
                VALUES (:u, :m)
                ON CONFLICT (viewer_user_id, moment_id) DO NOTHING
            """),
            {"u": user.user_id, "m": moment_id},
        )
        db.commit()
        await _invalidate_viewer_cache(user.user_id)
        return {"success": True, "hidden": True, "moment_id": moment_id}
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        logger.exception("Hide moment failed")
        raise HTTPException(status_code=500, detail="Unable to hide moment")


@router.delete("/{moment_id}/hide")
async def unhide_moment(
    moment_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    user = await get_authenticated_user(request, db)
    try:
        db.execute(
            text("""
                DELETE FROM nex_moment_hidden
                WHERE viewer_user_id = :u AND moment_id = :m
            """),
            {"u": user.user_id, "m": moment_id},
        )
        db.commit()
        await _invalidate_viewer_cache(user.user_id)
        return {"success": True, "hidden": False, "moment_id": moment_id}
    except Exception:
        db.rollback()
        logger.exception("Unhide moment failed")
        raise HTTPException(status_code=500, detail="Unable to unhide moment")


# =========================================================
# NOTIFICATIONS
# =========================================================


@router.get("/notifications/list")
async def moment_notifications(
    request: Request,
    limit: int = 50,
    db: Session = Depends(get_db),
):

    user = await get_authenticated_user(request, db)

    if limit < 1:
        raise HTTPException(
            status_code=400,
            detail="Invalid limit",
        )

    rows = (
        db.execute(
            text("""
            SELECT
                n.id,
                n.actor_user_id,
                n.moment_id,
                n.notification_type,
                n.message,
                n.is_read,
                n.created_at,
                m.media_url AS moment_media_url,
                u.name AS actor_name,
                u.username AS actor_username,
                u.profile_photo AS actor_photo

            FROM nex_moment_notifications n

            LEFT JOIN nex_moments m ON m.id = n.moment_id
            LEFT JOIN public.users u
              ON u.user_id = n.actor_user_id

            WHERE n.recipient_user_id = :u

            ORDER BY n.created_at DESC
            LIMIT :l
        """),
            {
                "u": user.user_id,
                "l": min(limit, 100),
            },
        )
        .mappings()
        .all()
    )

    return {
        "success": True,
        "notifications": [
            {
                **dict(row),
                "moment_media_url": _signed(row["moment_media_url"])
                if row["moment_media_url"]
                else None,
                "created_at": (
                    row["created_at"].isoformat() if row["created_at"] else None
                ),
            }
            for row in rows
        ],
    }
