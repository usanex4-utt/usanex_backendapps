from fastapi import (
    Depends,
    HTTPException,
    Request,
)
from sqlalchemy import text
from sqlalchemy.orm import Session
from ...database.database import get_db
from .s02_save_audience import _can_view, _get_moment_row, _notify
from .s01_cache_set import (
    VALID_REACTIONS,
    _invalidate_author_cache,
    get_authenticated_user,
    logger,
    router,
)
from .s04_moment_update_body import ReactionBody


# =========================================================
# ADD REACTION
# =========================================================


@router.post("/{moment_id}/reactions")
async def add_reaction(
    moment_id: int,
    payload: ReactionBody,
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

    if payload.reaction not in VALID_REACTIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Reaction must be one of {sorted(VALID_REACTIONS)}",
        )

    creator_pref = db.execute(
        text("""
            SELECT reactions_enabled
            FROM nex_moment_settings
            WHERE user_id = :u
        """),
        {"u": row["user_id"]},
    ).scalar()

    if creator_pref is False:
        raise HTTPException(
            status_code=403,
            detail="Reactions disabled by creator",
        )

    try:
        previous_reaction = db.execute(
            text("""
                SELECT reaction
                FROM nex_moment_reactions
                WHERE moment_id = :m AND user_id = :u
            """),
            {"m": moment_id, "u": user.user_id},
        ).scalar()

        is_new_like = (
            payload.reaction == "❤️"
            and previous_reaction != "❤️"
            and row["user_id"] != user.user_id
        )
        notifications_enabled = (
            db.execute(
                text("""
                SELECT notifications_enabled
                FROM nex_moment_settings
                WHERE user_id = :u
            """),
                {"u": row["user_id"]},
            ).scalar()
            is not False
        )

        db.execute(
            text("""
                INSERT INTO nex_moment_reactions
                    (moment_id, user_id, reaction_type, reaction)
                VALUES (
                    :m,
                    :u,
                    :reaction_type,
                    :reaction_value
                )
                ON CONFLICT (moment_id, user_id)
                DO UPDATE SET
                    reaction_type = EXCLUDED.reaction_type,
                    reaction = EXCLUDED.reaction,
                    created_at = CASE
                        WHEN nex_moment_reactions.reaction IS DISTINCT FROM EXCLUDED.reaction
                        THEN NOW()
                        ELSE nex_moment_reactions.created_at
                    END
            """),
            {
                "m": moment_id,
                "u": user.user_id,
                "reaction_type": payload.reaction,
                "reaction_value": payload.reaction,
            },
        )

        if is_new_like and notifications_enabled:
            _notify(
                db,
                row["user_id"],
                user.user_id,
                moment_id,
                "moment_like",
                "liked your status",
            )

        db.commit()

        if is_new_like and notifications_enabled:
            try:
                recipient_pk = db.execute(
                    text("SELECT id FROM public.users WHERE user_id = :u"),
                    {"u": row["user_id"]},
                ).scalar()
                actor = (
                    db.execute(
                        text("""
                        SELECT username, name, profile_photo
                        FROM public.users WHERE user_id = :u
                    """),
                        {"u": user.user_id},
                    )
                    .mappings()
                    .first()
                )
                if recipient_pk and actor:
                    from ...services.fcm_service import send_push_to_user

                    actor_label = actor["name"] or actor["username"] or "Someone"
                    await send_push_to_user(
                        db=db,
                        user_id=int(recipient_pk),
                        title="UtaNexa",
                        body=f"Your status liked by {actor_label}",
                        data={
                            "type": "moment_like",
                            "moment_id": str(moment_id),
                            "actor_user_id": str(user.user_id),
                            "actor_name": actor_label,
                            "actor_username": actor["username"] or "",
                            "actor_photo": actor["profile_photo"] or "",
                            "screen": "notifications",
                        },
                    )
            except Exception:
                logger.exception("Moment like push notification failed")

        # Reaction changes count and my_reaction in serialized moments.
        await _invalidate_author_cache(row["user_id"])

        saved_reaction = (
            db.execute(
                text("""
                SELECT id, moment_id, user_id, reaction, created_at
                FROM nex_moment_reactions
                WHERE moment_id = :m AND user_id = :u
            """),
                {"m": moment_id, "u": user.user_id},
            )
            .mappings()
            .first()
        )

        reaction_count = (
            db.execute(
                text("""
                SELECT COUNT(*)
                FROM nex_moment_reactions
                WHERE moment_id = :m
            """),
                {"m": moment_id},
            ).scalar()
            or 0
        )

        return {
            "success": True,
            "reaction": payload.reaction,
            "liked": payload.reaction == "❤️",
            "notification_created": is_new_like,
            "reaction_count": int(reaction_count),
            "my_reaction": saved_reaction["reaction"] if saved_reaction else None,
            "reaction_record": dict(saved_reaction) if saved_reaction else None,
        }

    except Exception:
        db.rollback()
        logger.exception("Moment reaction failed")

        raise HTTPException(
            status_code=500,
            detail="Reaction failed",
        )


# =========================================================
# REMOVE REACTION
# =========================================================


@router.delete("/{moment_id}/reactions")
async def remove_reaction(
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

    try:
        db.execute(
            text("""
                DELETE FROM nex_moment_reactions
                WHERE moment_id = :m
                  AND user_id = :u
            """),
            {
                "m": moment_id,
                "u": user.user_id,
            },
        )

        db.commit()

        await _invalidate_author_cache(row["user_id"])

        return {"success": True}

    except Exception:
        db.rollback()
        logger.exception("Remove moment reaction failed")

        raise HTTPException(
            status_code=500,
            detail="Unable to remove reaction",
        )
