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
# LIST REACTIONS
# =========================================================


@router.get("/{moment_id}/reactions")
async def list_reactions(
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

    if row["user_id"] != user.user_id:
        raise HTTPException(
            status_code=403,
            detail="Only the status owner can view the reaction list",
        )

    rows = (
        db.execute(
            text("""
            SELECT
                r.user_id,
                r.reaction,
                r.created_at,
                u.name,
                u.username,
                u.profile_photo

            FROM nex_moment_reactions r

            LEFT JOIN public.users u
              ON u.user_id = r.user_id

            WHERE r.moment_id = :m
        """),
            {"m": moment_id},
        )
        .mappings()
        .all()
    )

    counts = {}

    for reaction_row in rows:
        reaction = reaction_row["reaction"]

        counts[reaction] = counts.get(reaction, 0) + 1

    my_reaction = next(
        (
            reaction_row["reaction"]
            for reaction_row in rows
            if reaction_row["user_id"] == user.user_id
        ),
        None,
    )

    return {
        "success": True,
        "counts": counts,
        "my_reaction": my_reaction,
        "reactions": [
            {
                **dict(reaction_row),
                "created_at": (
                    reaction_row["created_at"].isoformat()
                    if reaction_row["created_at"]
                    else None
                ),
            }
            for reaction_row in rows
        ],
    }


# =========================================================
# LIST COMMENTS
# =========================================================


@router.get("/{moment_id}/comments")
async def list_comments(
    moment_id: int,
    request: Request,
    limit: int = 100,
    db: Session = Depends(get_db),
):

    user = await get_authenticated_user(request, db)

    if limit < 1:
        raise HTTPException(
            status_code=400,
            detail="Invalid limit",
        )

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

    # Comment content and commenter identities are private to the Moment owner.
    if row["user_id"] != user.user_id:
        raise HTTPException(
            status_code=403,
            detail="Only the status owner can view comments",
        )

    rows = (
        db.execute(
            text("""
            SELECT
                c.id,
                c.user_id,
                c.content,
                c.parent_comment_id,
                c.created_at,
                u.name,
                u.username,
                u.profile_photo

            FROM nex_moment_comments c

            LEFT JOIN public.users u
              ON u.user_id = c.user_id

            WHERE c.moment_id = :m
              AND c.is_deleted = FALSE

            ORDER BY c.created_at DESC
            LIMIT :l
        """),
            {
                "m": moment_id,
                "l": min(limit, 200),
            },
        )
        .mappings()
        .all()
    )

    return {
        "success": True,
        "comments": [
            {
                **dict(comment_row),
                "created_at": (
                    comment_row["created_at"].isoformat()
                    if comment_row["created_at"]
                    else None
                ),
                "is_owner": (comment_row["user_id"] == user.user_id),
            }
            for comment_row in rows
        ],
    }
