import json
from fastapi import (
    HTTPException,
)
from sqlalchemy import text
from sqlalchemy.orm import Session
from .s01_cache_set import _norm_ids, logger


def _save_audience(
    db: Session,
    moment_id,
    ids,
    creator,
):

    ids = _norm_ids(ids)

    if len(ids) > 500:
        raise HTTPException(
            status_code=400,
            detail="Maximum 500 selected users",
        )

    if ids:
        eligible = (
            db.execute(
                text("""
                SELECT DISTINCT s.user_id
                FROM public.users c
                JOIN public.users s
                  ON s.user_id = ANY(:ids)
                WHERE c.user_id = :creator
                  AND c.id != s.id
                  AND (
                    EXISTS (
                        SELECT 1
                        FROM public.user_connections conn
                        WHERE conn.status = 'connected'
                          AND (
                            (
                                conn.user_one_id = c.id
                                AND conn.user_two_id = s.id
                            )
                            OR
                            (
                                conn.user_two_id = c.id
                                AND conn.user_one_id = s.id
                            )
                          )
                    )
                    OR EXISTS (
                        SELECT 1
                        FROM public.user_follows f
                        WHERE f.follower_id = c.id
                          AND f.following_id = s.id
                    )
                    OR EXISTS (
                        SELECT 1
                        FROM public.user_follows f
                        WHERE f.follower_id = s.id
                          AND f.following_id = c.id
                    )
                  )
            """),
                {
                    "ids": ids,
                    "creator": creator,
                },
            )
            .scalars()
            .all()
        )

        if set(eligible) != set(ids):
            raise HTTPException(
                status_code=400,
                detail="Some users are not eligible",
            )

    db.execute(
        text("""
            DELETE FROM public.nex_moment_audience
            WHERE moment_id = :m
        """),
        {"m": moment_id},
    )

    if ids:
        db.execute(
            text("""
                INSERT INTO public.nex_moment_audience
                    (moment_id, allowed_user_id)
                VALUES (:m, :uid)
            """),
            [
                {
                    "m": moment_id,
                    "uid": uid,
                }
                for uid in ids
            ],
        )


def _audit(
    db: Session,
    moment_id,
    user_id,
    action,
    old=None,
    new=None,
):
    try:
        db.execute(
            text("""
                INSERT INTO nex_moment_audit_logs
                    (
                        moment_id,
                        user_id,
                        action,
                        old_data,
                        new_data,
                        action_at
                    )
                VALUES (
                    :m,
                    :u,
                    :a,
                    CAST(:old AS jsonb),
                    CAST(:new AS jsonb),
                    NOW()
                )
            """),
            {
                "m": moment_id,
                "u": user_id,
                "a": action,
                "old": json.dumps(old or {}),
                "new": json.dumps(new or {}),
            },
        )

    except Exception:
        logger.warning(
            "Moment audit log failed",
            exc_info=True,
        )


def _notify(
    db: Session,
    recipient,
    actor,
    moment_id,
    kind,
    msg,
):
    # Use a savepoint: a notification-table/schema error must never poison
    # the main transaction that is saving the actual reaction.
    try:
        with db.begin_nested():
            if actor == recipient:
                return

            pref = db.execute(
                text("""
                    SELECT notifications_enabled
                    FROM nex_moment_settings
                    WHERE user_id = :u
                """),
                {"u": recipient},
            ).scalar()

            if pref is False:
                return

            db.execute(
                text("""
                    INSERT INTO nex_moment_notifications
                        (
                            recipient_user_id,
                            receiver_user_id,
                            actor_user_id,
                            moment_id,
                            notification_type,
                            message
                        )
                    VALUES (:r, :r, :a, :m, :k, :msg)
                """),
                {
                    "r": recipient,
                    "a": actor,
                    "m": moment_id,
                    "k": kind,
                    "msg": msg,
                },
            )

    except Exception:
        logger.warning(
            "Moment notification failed; reaction transaction preserved",
            exc_info=True,
        )


def _get_moment_row(db: Session, moment_id):

    return (
        db.execute(
            text("""
            SELECT
                id,
                user_id,
                moment_type,
                caption,
                media_url,
                audience,
                moment_scope,
                moderation_status,
                metadata,
                created_at,
                expires_at,
                archived_at,
                deleted_at
            FROM nex_moments
            WHERE id = :id
        """),
            {"id": moment_id},
        )
        .mappings()
        .first()
    )


def _can_view(
    db: Session,
    moment_id,
    viewer,
    scope,
):

    function_name = (
        "can_view_couple_moment" if scope == "couple" else "can_view_normal_moment"
    )

    return bool(
        db.execute(
            text(f"SELECT {function_name}(:m, :v)"),
            {
                "m": moment_id,
                "v": viewer,
            },
        ).scalar()
    )
