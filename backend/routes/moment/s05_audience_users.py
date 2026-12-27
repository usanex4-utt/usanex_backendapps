import json
from typing import Literal
from fastapi import (
    Depends,
    HTTPException,
    Query,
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
from .s02_save_audience import _audit, _get_moment_row, _save_audience
from .s03_serialize_moment import MomentCreateBody, _serialize_moment


@router.get("/audience-users")
async def audience_users(
    request: Request,
    type: Literal[
        "connections",
        "following",
        "followers",
    ] = Query("connections"),
    db: Session = Depends(get_db),
):

    user = await get_authenticated_user(request, db)
    try:
        rows = (
            db.execute(
                text("""
                WITH me AS (
                    SELECT id, user_id
                    FROM public.users
                    WHERE user_id = :u
                )

                SELECT DISTINCT
                    u.user_id,
                    u.name,
                    u.username,
                    u.profile_photo

                FROM public.users u
                CROSS JOIN me

                WHERE u.id != me.id
                  AND (
                    (
                        :t = 'connections'
                        AND EXISTS (
                            SELECT 1
                            FROM public.user_connections c
                            WHERE c.status = 'connected'
                              AND (
                                (
                                    c.user_one_id = me.id
                                    AND c.user_two_id = u.id
                                )
                                OR
                                (
                                    c.user_two_id = me.id
                                    AND c.user_one_id = u.id
                                )
                              )
                        )
                    )

                    OR (
                        :t = 'following'
                        AND EXISTS (
                            SELECT 1
                            FROM public.user_follows f
                            WHERE f.follower_id = me.id
                              AND f.following_id = u.id
                        )
                    )

                    OR (
                        :t = 'followers'
                        AND EXISTS (
                            SELECT 1
                            FROM public.user_follows f
                            WHERE f.follower_id = u.id
                              AND f.following_id = me.id
                        )
                    )
                  )

                ORDER BY u.name ASC
            """),
                {
                    "u": user.user_id,
                    "t": type,
                },
            )
            .mappings()
            .all()
        )

        return {
            "success": True,
            "type": type,
            "count": len(rows),
            "users": [dict(row) for row in rows],
        }

    except Exception:
        logger.exception("Audience users failed")

        raise HTTPException(
            status_code=500,
            detail="Unable to fetch audience users",
        )


# =========================================================
# CREATE MOMENT
# =========================================================


@router.post("/create")
async def create_moment(
    payload: MomentCreateBody,
    request: Request,
    db: Session = Depends(get_db),
):

    user = await get_authenticated_user(request, db)

    selected = _validate_audience(
        payload.audience,
        payload.moment_scope,
        payload.selected_user_ids,
    )

    if payload.moment_type == "gif" and not payload.gif_url:
        raise HTTPException(
            status_code=400,
            detail="gif_url is required for GIF moment",
        )

    if payload.moment_type == "countdown" and not payload.metadata.get("target_date"):
        raise HTTPException(
            status_code=400,
            detail="metadata.target_date required",
        )

    if payload.moment_type == "emoji_slider" and not payload.metadata.get("emoji"):
        raise HTTPException(
            status_code=400,
            detail="metadata.emoji required",
        )

    try:
        row = (
            db.execute(
                text("""
                INSERT INTO nex_moments
                    (
                        user_id,
                        moment_type,
                        caption,
                        media_url,
                        audience,
                        moment_scope,
                        moderation_status,
                        metadata,
                        created_at,
                        expires_at
                    )
                VALUES (
                    :u,
                    :t,
                    :c,
                    :m,
                    :a,
                    :s,
                    'active',
                    CAST(:meta AS jsonb),
                    NOW(),
                    NOW() + INTERVAL '24 hours'
                )
                RETURNING id
            """),
                {
                    "u": user.user_id,
                    "t": payload.moment_type,
                    "c": payload.caption.strip(),
                    "m": (payload.gif_url if payload.moment_type == "gif" else None),
                    "a": payload.audience,
                    "s": payload.moment_scope,
                    "meta": json.dumps(payload.metadata or {}),
                },
            )
            .mappings()
            .first()
        )

        if not row:
            raise RuntimeError("Moment insert returned no row")

        moment_id = row["id"]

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
            "moment_created",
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
        logger.exception("Create moment failed")

        raise HTTPException(
            status_code=500,
            detail="Moment creation failed",
        )
