from fastapi import (
    Depends,
    HTTPException,
    Request,
)
from sqlalchemy import text
from sqlalchemy.orm import Session
from ...database.database import get_db
from .s01_cache_set import (
    _cache_get,
    _cache_set,
    get_authenticated_user,
    logger,
    router,
)
from .s03_serialize_moment import _serialize_moment, _serialize_moments_bulk


# =========================================================
# STORY ROW
# =========================================================


@router.get("/story-row")
async def story_row(
    request: Request,
    db: Session = Depends(get_db),
):
    user = await get_authenticated_user(request, db)

    # 1. Check Redis cache first
    cached = await _cache_get("storyrow", user.user_id)

    if cached is not None:
        return cached

    try:
        # 2. Fetch active and visible moments
        rows = (
            db.execute(
                text("""
                SELECT *
                FROM nex_moments
                WHERE expires_at > NOW()
                  AND archived_at IS NULL
                  AND deleted_at IS NULL
                  AND moderation_status = 'active'
                  AND NOT EXISTS (
                    SELECT 1 FROM nex_moment_hidden h
                    WHERE h.viewer_user_id = :v AND h.moment_id = nex_moments.id
                  )
                  AND (
                    user_id = :v
                    OR (
                        moment_scope = 'normal'
                        AND can_view_normal_moment(id, :v)
                    )
                  )
                ORDER BY created_at ASC
            """),
                {"v": user.user_id},
            )
            .mappings()
            .all()
        )

        # 3. Serialize all moments using bulk query
        serialized_moments = _serialize_moments_bulk(
            db,
            rows,
            user.user_id,
        )

        # 4. Group moments by creator
        grouped = {}

        for moment in serialized_moments:
            grouped.setdefault(
                moment["user_id"],
                [],
            ).append(moment)

        # 5. Fetch all creator profiles in one query
        user_ids = list(grouped.keys())
        creators = {}

        if user_ids:
            creator_rows = (
                db.execute(
                    text("""
                    SELECT
                        user_id,
                        name,
                        username,
                        profile_photo
                    FROM public.users
                    WHERE user_id = ANY(:u)
                """),
                    {"u": user_ids},
                )
                .mappings()
                .all()
            )

            creators = {creator["user_id"]: dict(creator) for creator in creator_rows}

        # 6. Build response
        output = []

        for uid, moments in grouped.items():
            creator = creators.get(
                uid,
                {"user_id": uid},
            )

            output.append(
                {
                    "user_id": uid,
                    "name": creator.get("name"),
                    "username": creator.get("username"),
                    "profile_photo": creator.get("profile_photo"),
                    "is_mine": uid == user.user_id,
                    "has_unviewed": any(not moment["viewed"] for moment in moments),
                    "moments": moments,
                }
            )

        # 7. Sort: own story first, then unviewed stories
        output.sort(
            key=lambda group: (
                not group["is_mine"],
                not group["has_unviewed"],
            )
        )

        # 8. Prepare final response
        result = {
            "success": True,
            "groups": output,
        }

        # 9. Save response in Redis
        await _cache_set(
            "storyrow",
            user.user_id,
            result,
        )

        return result

    except Exception:
        logger.exception("Story row failed")

        raise HTTPException(
            status_code=500,
            detail="Unable to fetch story row",
        )


# =========================================================
# ARCHIVE
# =========================================================


@router.get("/archive")
async def archive(
    request: Request,
    db: Session = Depends(get_db),
):

    user = await get_authenticated_user(request, db)

    try:
        rows = (
            db.execute(
                text("""
                SELECT *
                FROM nex_moments

                WHERE user_id = :u
                  AND archived_at IS NOT NULL
                  AND deleted_at IS NULL

                ORDER BY archived_at DESC
            """),
                {"u": user.user_id},
            )
            .mappings()
            .all()
        )

        result = {
            "success": True,
            "moments": [
                _serialize_moment(
                    db,
                    row,
                    user.user_id,
                )
                for row in rows
            ],
        }

        await _cache_set(
            "archive",
            user.user_id,
            result,
        )

        return result

    except Exception:
        logger.exception("Moment archive failed")

        raise HTTPException(
            status_code=500,
            detail="Unable to fetch archive",
        )


# =========================================================
# MINE
# =========================================================


@router.get("/mine")
async def mine(
    request: Request,
    db: Session = Depends(get_db),
):

    user = await get_authenticated_user(request, db)

    try:
        rows = (
            db.execute(
                text("""
                SELECT *
                FROM nex_moments

                WHERE user_id = :u
                  AND deleted_at IS NULL
                  AND archived_at IS NULL
                  AND expires_at > NOW()

                ORDER BY created_at DESC
            """),
                {"u": user.user_id},
            )
            .mappings()
            .all()
        )

        result = {
            "success": True,
            "moments": [
                _serialize_moment(
                    db,
                    row,
                    user.user_id,
                )
                for row in rows
            ],
        }

        await _cache_set(
            "mine",
            user.user_id,
            result,
        )

        return result

    except Exception:
        logger.exception("My moments failed")

        raise HTTPException(
            status_code=500,
            detail="Unable to fetch your moments",
        )


# =========================================================
# SETTINGS
# =========================================================


@router.get("/settings")
async def get_settings(
    request: Request,
    db: Session = Depends(get_db),
):

    user = await get_authenticated_user(request, db)

    row = (
        db.execute(
            text("""
            SELECT
                default_audience,
                comments_enabled,
                reactions_enabled,
                viewers_visible,
                notifications_enabled
            FROM nex_moment_settings
            WHERE user_id = :u
        """),
            {"u": user.user_id},
        )
        .mappings()
        .first()
    )

    if not row:
        return {
            "success": True,
            "settings": {
                "default_audience": "connections",
                "comments_enabled": True,
                "reactions_enabled": True,
                "viewers_visible": True,
                "notifications_enabled": True,
            },
        }

    return {
        "success": True,
        "settings": dict(row),
    }
