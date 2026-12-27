from typing import Literal, Optional
from fastapi import (
    Depends,
    HTTPException,
)
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session
from ...database.database import get_db
from ...database.moment_migrate import run_moment_migrations
from .s01_cache_set import logger, router


class MomentUpdateBody(BaseModel):
    caption: Optional[str] = Field(
        default=None,
        max_length=2000,
    )

    audience: Optional[
        Literal[
            "connections",
            "following",
            "followers",
            "selected_people",
            "only_me",
        ]
    ] = None

    selected_user_ids: Optional[list[str]] = None

    metadata: Optional[dict] = None


class ReactionBody(BaseModel):
    reaction: str = Field(
        min_length=1,
        max_length=30,
    )


class CommentBody(BaseModel):
    content: str = Field(
        min_length=1,
        max_length=2000,
    )

    parent_comment_id: Optional[int] = None


class ReportBody(BaseModel):
    reason: str = Field(
        min_length=1,
        max_length=100,
    )

    description: Optional[str] = Field(
        default=None,
        max_length=2000,
    )


class SettingsBody(BaseModel):
    default_audience: Optional[
        Literal[
            "connections",
            "following",
            "followers",
            "only_me",
        ]
    ] = None

    comments_enabled: Optional[bool] = None
    reactions_enabled: Optional[bool] = None
    viewers_visible: Optional[bool] = None
    notifications_enabled: Optional[bool] = None


# =========================================================
# STATIC ROUTES
# Keep these before /{moment_id}
# =========================================================


@router.get("/health")
def health():

    return {
        "success": True,
        "service": "moments",
        "status": "online",
    }


@router.get("/_diag")
def diag(db: Session = Depends(get_db)):

    try:
        tables = (
            db.execute(
                text("""
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = 'public'
                  AND table_name LIKE 'nex_moment%'
                ORDER BY table_name
            """)
            )
            .scalars()
            .all()
        )

        functions = (
            db.execute(
                text("""
                SELECT DISTINCT routine_name
                FROM information_schema.routines
                WHERE routine_schema = 'public'
                  AND routine_name IN (
                    'can_view_normal_moment',
                    'can_view_couple_moment'
                  )
            """)
            )
            .scalars()
            .all()
        )

        comment_columns = (
            db.execute(
                text("""
                SELECT
                    column_name,
                    data_type,
                    is_nullable,
                    column_default
                FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = 'nex_moment_comments'
                ORDER BY ordinal_position
            """)
            )
            .mappings()
            .all()
        )

        required_comment_columns = {
            "id",
            "moment_id",
            "user_id",
            "content",
            "parent_comment_id",
            "is_deleted",
            "created_at",
            "updated_at",
        }
        actual_comment_columns = {column["column_name"] for column in comment_columns}

        comment_indexes = (
            db.execute(
                text("""
                SELECT indexname, indexdef
                FROM pg_indexes
                WHERE schemaname = 'public'
                  AND tablename = 'nex_moment_comments'
                ORDER BY indexname
            """)
            )
            .mappings()
            .all()
        )

        comment_constraints = (
            db.execute(
                text("""
                SELECT
                    con.conname AS constraint_name,
                    con.contype AS constraint_type,
                    pg_get_constraintdef(con.oid) AS definition
                FROM pg_constraint con
                JOIN pg_class tbl ON tbl.oid = con.conrelid
                JOIN pg_namespace ns ON ns.oid = tbl.relnamespace
                WHERE ns.nspname = 'public'
                  AND tbl.relname = 'nex_moment_comments'
                ORDER BY con.conname
            """)
            )
            .mappings()
            .all()
        )

        return {
            "success": True,
            "tables": tables,
            "functions": functions,
            "comment_indexes": [dict(index) for index in comment_indexes],
            "comment_constraints": [
                dict(constraint) for constraint in comment_constraints
            ],
            "comment_columns": [dict(column) for column in comment_columns],
            "comment_schema_ok": (
                required_comment_columns.issubset(actual_comment_columns)
            ),
            "missing_comment_columns": sorted(
                required_comment_columns - actual_comment_columns
            ),
            "ready": (
                "nex_moments" in tables
                and {"can_view_normal_moment", "can_view_couple_moment"}.issubset(
                    set(functions)
                )
                and required_comment_columns.issubset(actual_comment_columns)
            ),
        }

    except Exception:
        logger.exception("Moment diagnostic failed")

        raise HTTPException(
            status_code=500,
            detail="Moment diagnostic failed",
        )


@router.post("/_admin/migrate")
def force_migrate():

    try:
        run_moment_migrations(force=True)

        return {
            "success": True,
            "message": "Migration re-run complete",
        }

    except Exception:
        logger.exception("Force moment migration failed")

        raise HTTPException(
            status_code=500,
            detail="Migration failed",
        )
