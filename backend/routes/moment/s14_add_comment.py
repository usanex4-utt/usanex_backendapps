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
    _invalidate_author_cache,
    get_authenticated_user,
    logger,
    router,
)
from .s04_moment_update_body import CommentBody, ReportBody


# =========================================================
# ADD COMMENT
# =========================================================


@router.post("/{moment_id}/comments")
async def add_comment(
    moment_id: int,
    payload: CommentBody,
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

    creator_pref = db.execute(
        text("""
            SELECT comments_enabled
            FROM nex_moment_settings
            WHERE user_id = :u
        """),
        {"u": row["user_id"]},
    ).scalar()

    if creator_pref is False:
        raise HTTPException(
            status_code=403,
            detail="Comments disabled by creator",
        )

    # Validate parent comment belongs to the same moment.
    if payload.parent_comment_id is not None:
        parent = db.execute(
            text("""
                SELECT id
                FROM nex_moment_comments
                WHERE id = :comment_id
                  AND moment_id = :moment_id
                  AND is_deleted = FALSE
            """),
            {
                "comment_id": payload.parent_comment_id,
                "moment_id": moment_id,
            },
        ).scalar()

        if not parent:
            raise HTTPException(
                status_code=404,
                detail="Parent comment not found",
            )

    try:
        content = payload.content.strip()

        if not content:
            raise HTTPException(
                status_code=400,
                detail="Comment cannot be empty",
            )

        result = (
            db.execute(
                text("""
                INSERT INTO nex_moment_comments
                    (
                        moment_id,
                        user_id,
                        content,
                        parent_comment_id,
                        created_at,
                        updated_at
                    )
                VALUES (
                    :m,
                    :u,
                    :c,
                    :p,
                    NOW(),
                    NOW()
                )
                RETURNING id, created_at
            """),
                {
                    "m": moment_id,
                    "u": user.user_id,
                    "c": content,
                    "p": payload.parent_comment_id,
                },
            )
            .mappings()
            .first()
        )

        if not result:
            raise RuntimeError("Comment insert returned no row")

        _notify(
            db,
            row["user_id"],
            user.user_id,
            moment_id,
            "comment",
            content[:100],
        )

        db.commit()

        # Comment count in serialized moments has changed.
        await _invalidate_author_cache(row["user_id"])

        return {
            "success": True,
            "comment": {
                "id": result["id"],
                "user_id": user.user_id,
                "content": content,
                "created_at": (
                    result["created_at"].isoformat() if result["created_at"] else None
                ),
                "name": user.name,
                "username": user.username,
                "profile_photo": user.profile_photo,
                "is_owner": True,
            },
        }

    except HTTPException:
        db.rollback()
        raise

    except Exception:
        db.rollback()
        logger.exception("Add moment comment failed")

        raise HTTPException(
            status_code=500,
            detail="Comment failed",
        )


# =========================================================
# DELETE COMMENT
# =========================================================


@router.delete("/{moment_id}/comments/{comment_id}")
async def delete_comment(
    moment_id: int,
    comment_id: int,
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

    comment = (
        db.execute(
            text("""
            SELECT id, user_id
            FROM nex_moment_comments
            WHERE id = :c
              AND moment_id = :m
              AND is_deleted = FALSE
        """),
            {
                "c": comment_id,
                "m": moment_id,
            },
        )
        .mappings()
        .first()
    )

    if not comment:
        raise HTTPException(
            status_code=404,
            detail="Comment not found",
        )

    if comment["user_id"] != user.user_id and row["user_id"] != user.user_id:
        raise HTTPException(
            status_code=403,
            detail="Not allowed",
        )

    try:
        db.execute(
            text("""
                UPDATE nex_moment_comments
                SET is_deleted = TRUE
                WHERE id = :c
                  AND moment_id = :m
            """),
            {
                "c": comment_id,
                "m": moment_id,
            },
        )

        db.commit()

        await _invalidate_author_cache(row["user_id"])

        return {"success": True}

    except Exception:
        db.rollback()
        logger.exception("Delete moment comment failed")

        raise HTTPException(
            status_code=500,
            detail="Unable to delete comment",
        )


# =========================================================
# REPORT MOMENT
# =========================================================


@router.post("/{moment_id}/report")
async def report_moment(
    moment_id: int,
    payload: ReportBody,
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
                INSERT INTO nex_moment_reports
                    (
                        moment_id,
                        reporter_user_id,
                        reason,
                        description
                    )
                VALUES (
                    :m,
                    :u,
                    :r,
                    :d
                )
            """),
            {
                "m": moment_id,
                "u": user.user_id,
                "r": payload.reason.strip(),
                "d": (payload.description.strip() if payload.description else None),
            },
        )

        db.commit()

        return {
            "success": True,
            "message": "Report submitted",
        }

    except Exception:
        db.rollback()
        logger.exception("Moment report failed")

        raise HTTPException(
            status_code=500,
            detail="Report submission failed",
        )
