# backend/routes/moment.py

import json
import logging
import uuid

import httpx
from pathlib import Path
from typing import Literal, Optional

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..database.database import get_db
from ..database.moment_migrate import run_moment_migrations
from ..services.supabase_storage import (
    upload_moment_media,
    delete_moment_media,
    get_supabase_client,
)
from .auth import get_current_user_from_request


logger = logging.getLogger(__name__)


# =========================================================
# REDIS CACHE HELPERS
# =========================================================

async def _cache_set(surface: str, user_id: str, payload: dict):
    """
    Cache writes must never break the API response.
    """
    try:
        from ..services.moment_cache import set_cache

        await set_cache(surface, str(user_id), payload)
    except Exception:
        logger.warning(
            "Moment cache set failed: surface=%s user=%s",
            surface,
            user_id,
            exc_info=True,
        )


async def _cache_get(surface: str, user_id: str):
    """
    Cache reads must never break the API response.
    """
    try:
        from ..services.moment_cache import get_cache

        return await get_cache(surface, str(user_id))
    except Exception:
        logger.warning(
            "Moment cache get failed: surface=%s user=%s",
            surface,
            user_id,
            exc_info=True,
        )
        return None


async def _invalidate_viewer_cache(user_id: str):
    """
    Invalidate a viewer's story row and feed after viewing a moment.
    """
    try:
        from ..services.moment_cache import invalidate_viewer_storyrow

        await invalidate_viewer_storyrow(str(user_id))
    except Exception:
        logger.warning(
            "Moment viewer cache invalidation failed: user=%s",
            user_id,
            exc_info=True,
        )


async def _invalidate_author_cache(author_id: str):
    """
    Invalidate the author's mine/archive cache and shared feed/story-row caches.
    """
    try:
        from ..services.moment_cache import invalidate_author_moments

        await invalidate_author_moments(str(author_id))
    except Exception:
        logger.warning(
            "Moment author cache invalidation failed: author=%s",
            author_id,
            exc_info=True,
        )


# =========================================================
# SCHEMA GUARD
# =========================================================

def ensure_moment_schema():
    try:
        run_moment_migrations()
    except Exception:
        logger.exception("[Usanex Moments] Schema check failed")
        raise HTTPException(
            status_code=500,
            detail="Moment schema unavailable",
        )


router = APIRouter(
    prefix="/api/moments",
    tags=["Nex Moments"],
    dependencies=[Depends(ensure_moment_schema)],
)


# =========================================================
# CONSTANTS
# =========================================================

VALID_TYPES = {
    "text",
    "image",
    "video",
    "gif",
    "countdown",
    "emoji_slider",
}

VALID_AUDIENCE = {
    "connections",
    "following",
    "followers",
    "selected_people",
    "only_me",
}

VALID_REACTIONS = {
    "❤️",
    "😂",
    "😮",
    "😢",
    "🔥",
    "👍",
    "🙏",
    "🎉",
}

ALLOWED_MEDIA = {
    "image/jpeg": ("image", ".jpg"),
    "image/png": ("image", ".png"),
    "image/webp": ("image", ".webp"),
    "image/gif": ("image", ".gif"),
    "video/mp4": ("video", ".mp4"),
    "video/webm": ("video", ".webm"),
}

MAX_MEDIA = 50 * 1024 * 1024


# =========================================================
# AUTHENTICATION
# =========================================================

async def get_authenticated_user(request: Request, db: Session):
    user = await get_current_user_from_request(request, db)

    if not user:
        raise HTTPException(
            status_code=401,
            detail="Login required",
        )

    return user


# =========================================================
# GENERAL HELPERS
# =========================================================

def _signed(
    path: Optional[str],
    expires: int = 3600,
) -> Optional[str]:

    if not path:
        return None

    # Local storage or already absolute URL.
    if path.startswith(("http://", "https://", "/")):
        return path

    # Supabase storage key.
    try:
        sb = get_supabase_client()

        result = sb.storage.from_("nex-moments").create_signed_url(
            path,
            expires,
        )

        return (
            result.get("signedURL")
            or result.get("signed_url")
            or result.get("signedUrl")
        )

    except Exception:
        logger.warning(
            "Signed URL failed for %s",
            path,
            exc_info=True,
        )
        return None



def _signed_many(paths, expires: int = 3600):
    """Generate signed URLs for multiple Supabase storage paths."""

    result = {}

    unique_paths = list(dict.fromkeys(
        path for path in paths
        if isinstance(path, str) and path
    ))

    sb_paths = []

    for path in unique_paths:
        if path.startswith(("http://", "https://", "/")):
            result[path] = path
        else:
            sb_paths.append(path)

    if not sb_paths:
        return result

    try:
        sb = get_supabase_client()

        items = sb.storage.from_("nex-moments").create_signed_urls(
            sb_paths,
            expires,
        )

        for item in items:
            path = item.get("path")
            signed_url = (
                item.get("signedURL")
                or item.get("signedUrl")
                or item.get("signed_url")
            )

            if path and signed_url and not item.get("error"):
                result[path] = signed_url

    except Exception:
        logger.warning(
            "Batch signed URL generation failed",
            exc_info=True,
        )

    # Fallback for missing or failed URLs
    for path in sb_paths:
        if path not in result:
            result[path] = _signed(path, expires)

    return result


def _norm_ids(ids):
    return list(
        dict.fromkeys(
            value.strip()
            for value in (ids or [])
            if value and value.strip()
        )
    )


def _validate_audience(audience, scope, selected):

    selected = _norm_ids(selected)

    if scope == "couple":
        if audience != "only_me" or selected:
            raise HTTPException(
                status_code=400,
                detail="Couple moment must use only_me",
            )

        return selected

    if scope != "normal":
        raise HTTPException(
            status_code=400,
            detail="Invalid moment scope",
        )

    if audience not in VALID_AUDIENCE:
        raise HTTPException(
            status_code=400,
            detail="Invalid audience",
        )

    if audience == "selected_people" and not selected:
        raise HTTPException(
            status_code=400,
            detail="Select at least one person",
        )

    if audience != "selected_people" and selected:
        raise HTTPException(
            status_code=400,
            detail="selected_user_ids only for selected_people",
        )

    return selected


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
        eligible = db.execute(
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
        ).scalars().all()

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

    return db.execute(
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
    ).mappings().first()


def _can_view(
    db: Session,
    moment_id,
    viewer,
    scope,
):

    function_name = (
        "can_view_couple_moment"
        if scope == "couple"
        else "can_view_normal_moment"
    )

    return bool(
        db.execute(
            text(
                f"SELECT {function_name}(:m, :v)"
            ),
            {
                "m": moment_id,
                "v": viewer,
            },
        ).scalar()
    )


def _serialize_moment(
    db: Session,
    row,
    viewer,
):

    moment_id = row["id"]

    counts = db.execute(
        text("""
            SELECT
                (
                    SELECT COUNT(*)
                    FROM nex_moment_views
                    WHERE moment_id = :m
                      AND viewer_user_id <> :owner
                ) AS views,

                (
                    SELECT COUNT(*)
                    FROM nex_moment_reactions
                    WHERE moment_id = :m
                ) AS reactions,

                (
                    SELECT COUNT(*)
                    FROM nex_moment_comments
                    WHERE moment_id = :m
                      AND is_deleted = FALSE
                ) AS comments,

                (
                    SELECT reaction
                    FROM nex_moment_reactions
                    WHERE moment_id = :m
                      AND user_id = :v
                ) AS my_reaction,

                (
                    SELECT 1
                    FROM nex_moment_views
                    WHERE moment_id = :m
                      AND viewer_user_id = :v
                      AND :v <> :owner
                    LIMIT 1
                ) AS viewed
        """),
        {
            "m": moment_id,
            "v": viewer,
            "owner": row["user_id"],
        },
    ).mappings().first()

    metadata = row["metadata"] or {}

    if isinstance(metadata, str):
        try:
            metadata = json.loads(metadata)
        except Exception:
            metadata = {}

    return {
        "id": moment_id,
        "user_id": row["user_id"],
        "moment_type": row["moment_type"],
        "caption": row["caption"],
        "media_url": row["media_url"],
        "signed_media_url": _signed(row["media_url"]),
        "audience": row["audience"],
        "moment_scope": row["moment_scope"],
        "moderation_status": row["moderation_status"],
        "metadata": metadata,

        "created_at": (
            row["created_at"].isoformat()
            if row["created_at"]
            else None
        ),

        "expires_at": (
            row["expires_at"].isoformat()
            if row["expires_at"]
            else None
        ),

        "is_mine": row["user_id"] == viewer,
        "viewed": bool(counts and counts["viewed"]),

        "views_count": (
            int(counts["views"])
            if counts
            else 0
        ),

        "reactions_count": (
            int(counts["reactions"])
            if counts
            else 0
        ),

        "comments_count": (
            int(counts["comments"])
            if counts
            else 0
        ),

        "my_reaction": (
            counts["my_reaction"]
            if counts
            else None
        ),
    }


def _serialize_moments_bulk(db: Session, rows, viewer):
    if not rows:
        return []

    moment_ids = [row["id"] for row in rows]

    stats_rows = db.execute(
        text("""
            SELECT
                m.id AS moment_id,

                (
                    SELECT COUNT(*)
                    FROM nex_moment_views v
                    WHERE v.moment_id = m.id
                      AND v.viewer_user_id <> m.user_id
                ) AS views,

                (
                    SELECT COUNT(*)
                    FROM nex_moment_reactions r
                    WHERE r.moment_id = m.id
                ) AS reactions,

                (
                    SELECT COUNT(*)
                    FROM nex_moment_comments c
                    WHERE c.moment_id = m.id
                      AND c.is_deleted = FALSE
                ) AS comments,

                (
                    SELECT r.reaction
                    FROM nex_moment_reactions r
                    WHERE r.moment_id = m.id
                      AND r.user_id = :viewer
                    LIMIT 1
                ) AS my_reaction,

                EXISTS (
                    SELECT 1
                    FROM nex_moment_views v
                    WHERE v.moment_id = m.id
                      AND v.viewer_user_id = :viewer
                      AND m.user_id <> :viewer
                ) AS viewed

            FROM nex_moments m
            WHERE m.id = ANY(:moment_ids)
        """),
        {
            "moment_ids": moment_ids,
            "viewer": viewer,
        },
    ).mappings().all()

    stats = {
        item["moment_id"]: item
        for item in stats_rows
    }

    # Generate signed URLs in one batch
    signed_urls = _signed_many([
        row["media_url"]
        for row in rows
    ])

    output = []

    for row in rows:
        moment_id = row["id"]
        counts = stats.get(moment_id)

        metadata = row["metadata"] or {}

        if isinstance(metadata, str):
            try:
                metadata = json.loads(metadata)
            except Exception:
                metadata = {}

        media_url = row["media_url"]

        if media_url and media_url.startswith(
            ("http://", "https://", "/")
        ):
            signed_media_url = media_url
        else:
            signed_media_url = signed_urls.get(media_url)

        output.append({
            "id": moment_id,
            "user_id": row["user_id"],
            "moment_type": row["moment_type"],
            "caption": row["caption"],
            "media_url": media_url,
            "signed_media_url": signed_media_url,
            "audience": row["audience"],
            "moment_scope": row["moment_scope"],
            "moderation_status": row["moderation_status"],
            "metadata": metadata,

            "created_at": (
                row["created_at"].isoformat()
                if row["created_at"]
                else None
            ),

            "expires_at": (
                row["expires_at"].isoformat()
                if row["expires_at"]
                else None
            ),

            "is_mine": row["user_id"] == viewer,
            "viewed": bool(counts["viewed"]) if counts else False,
            "views_count": counts["views"] if counts else 0,
            "reactions_count": counts["reactions"] if counts else 0,
            "comments_count": counts["comments"] if counts else 0,

            "my_reaction": (
                counts["my_reaction"]
                if counts
                else None
            ),
        })

    return output


def _detect_mime(data: bytes):

    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"

    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"

    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"

    if (
        len(data) >= 12
        and data[:4] == b"RIFF"
        and data[8:12] == b"WEBP"
    ):
        return "image/webp"

    if len(data) >= 12 and data[4:8] == b"ftyp":
        return "video/mp4"

    if data.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm"

    return None


def _moment_media_exists(
    db: Session,
    moment_id: int,
) -> bool:

    media = db.execute(
        text("""
            SELECT storage_path, thumbnail_path
            FROM nex_moment_media
            WHERE moment_id = :moment_id
        """),
        {"moment_id": moment_id},
    ).mappings().first()

    # Text-only moment does not need media.
    if not media:
        return True

    paths = [
        path
        for path in (
            media["storage_path"],
            media["thumbnail_path"],
        )
        if path
    ]

    if not paths:
        return False

    try:
        from ..services.moment_cleanup import storage_file_exists

        bucket = get_supabase_client().storage.from_("nex-moments")

        return all(
            storage_file_exists(bucket, path)
            for path in paths
        )

    except Exception:
        logger.exception(
            "Moment media existence check failed: moment_id=%s",
            moment_id,
        )
        return False


# =========================================================
# PYDANTIC MODELS
# =========================================================

class MomentCreateBody(BaseModel):

    moment_type: Literal[
        "text",
        "countdown",
        "emoji_slider",
        "gif",
    ] = "text"

    caption: str = Field(
        default="",
        max_length=2000,
    )

    audience: Literal[
        "connections",
        "following",
        "followers",
        "selected_people",
        "only_me",
    ] = "connections"

    moment_scope: Literal[
        "normal",
        "couple",
    ] = "normal"

    selected_user_ids: list[str] = Field(
        default_factory=list,
    )

    metadata: dict = Field(
        default_factory=dict,
    )

    gif_url: Optional[str] = None


class MomentUpdateBody(BaseModel):

    caption: Optional[str] = Field(
        default=None,
        max_length=2000,
    )

    audience: Optional[Literal[
        "connections",
        "following",
        "followers",
        "selected_people",
        "only_me",
    ]] = None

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

    default_audience: Optional[Literal[
        "connections",
        "following",
        "followers",
        "only_me",
    ]] = None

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
        tables = db.execute(
            text("""
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = 'public'
                  AND table_name LIKE 'nex_moment%'
                ORDER BY table_name
            """)
        ).scalars().all()

        functions = db.execute(
            text("""
                SELECT DISTINCT routine_name
                FROM information_schema.routines
                WHERE routine_schema = 'public'
                  AND routine_name IN (
                    'can_view_normal_moment',
                    'can_view_couple_moment'
                  )
            """)
        ).scalars().all()

        comment_columns = db.execute(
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
        ).mappings().all()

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
        actual_comment_columns = {
            column["column_name"]
            for column in comment_columns
        }

        comment_indexes = db.execute(
            text("""
                SELECT indexname, indexdef
                FROM pg_indexes
                WHERE schemaname = 'public'
                  AND tablename = 'nex_moment_comments'
                ORDER BY indexname
            """)
        ).mappings().all()

        comment_constraints = db.execute(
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
        ).mappings().all()

        return {
            "success": True,
            "tables": tables,
            "functions": functions,
            "comment_indexes": [
                dict(index)
                for index in comment_indexes
            ],
            "comment_constraints": [
                dict(constraint)
                for constraint in comment_constraints
            ],
            "comment_columns": [
                dict(column)
                for column in comment_columns
            ],
            "comment_schema_ok": (
                required_comment_columns.issubset(
                    actual_comment_columns
                )
            ),
            "missing_comment_columns": sorted(
                required_comment_columns - actual_comment_columns
            ),
            "ready": (
                "nex_moments" in tables
                and {"can_view_normal_moment", "can_view_couple_moment"}.issubset(set(functions))
                and required_comment_columns.issubset(
                    actual_comment_columns
                )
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
        rows = db.execute(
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
        ).mappings().all()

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

    if (
        payload.moment_type == "countdown"
        and not payload.metadata.get("target_date")
    ):
        raise HTTPException(
            status_code=400,
            detail="metadata.target_date required",
        )

    if (
        payload.moment_type == "emoji_slider"
        and not payload.metadata.get("emoji")
    ):
        raise HTTPException(
            status_code=400,
            detail="metadata.emoji required",
        )

    try:
        row = db.execute(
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
                "m": (
                    payload.gif_url
                    if payload.moment_type == "gif"
                    else None
                ),
                "a": payload.audience,
                "s": payload.moment_scope,
                "meta": json.dumps(payload.metadata or {}),
            },
        ).mappings().first()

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


# =========================================================
# UPLOAD MOMENT
# =========================================================

@router.post("/upload")
async def upload_moment(
    request: Request,
    file: UploadFile = File(...),
    caption: str = Form(""),
    audience: Literal[
        "connections",
        "following",
        "followers",
        "selected_people",
        "only_me",
    ] = Form("connections"),
    moment_scope: Literal["normal"] = Form("normal"),
    selected_user_ids: list[str] = Form(default=[]),
    metadata: str = Form("{}"),
    db: Session = Depends(get_db),
):

    user = await get_authenticated_user(request, db)

    selected = _validate_audience(
        audience,
        moment_scope,
        selected_user_ids,
    )

    storage_uploaded = False
    storage_path = None

    try:
        if len(caption) > 2000:
            raise HTTPException(
                status_code=400,
                detail="Caption exceeds 2000 chars",
            )

        try:
            moment_metadata = json.loads(metadata or "{}")
            if not isinstance(moment_metadata, dict):
                raise ValueError("metadata must be an object")
        except (TypeError, ValueError, json.JSONDecodeError):
            raise HTTPException(status_code=400, detail="Invalid moment metadata")

        data = await file.read(MAX_MEDIA + 1)

        if not data:
            raise HTTPException(
                status_code=400,
                detail="Empty file",
            )

        if len(data) > MAX_MEDIA:
            raise HTTPException(
                status_code=413,
                detail="Max 50 MB",
            )

        mime = _detect_mime(data)

        if mime is None or mime not in ALLOWED_MEDIA:
            raise HTTPException(
                status_code=415,
                detail="Unsupported media",
            )

        media_type, extension = ALLOWED_MEDIA[mime]

        storage_path = (
            f"{user.user_id}/{uuid.uuid4().hex}{extension}"
        )

        media_url = upload_moment_media(
            file_bytes=data,
            file_path=storage_path,
            content_type=mime,
        )

        storage_uploaded = True

        row = db.execute(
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
                    'normal',
                    'active',
                    CAST(:meta AS jsonb),
                    NOW(),
                    NOW() + INTERVAL '24 hours'
                )
                RETURNING id
            """),
            {
                "u": user.user_id,
                "t": media_type,
                "c": caption.strip(),
                "m": media_url,
                "a": audience,
                "meta": json.dumps(moment_metadata),
            },
        ).mappings().first()

        if not row:
            raise RuntimeError("Moment upload insert failed")

        moment_id = row["id"]

        db.execute(
            text("""
                INSERT INTO nex_moment_media
                    (
                        moment_id,
                        uploader_user_id,
                        media_type,
                        storage_path,
                        original_file_name,
                        mime_type,
                        file_size_bytes
                    )
                VALUES (
                    :m,
                    :u,
                    :t,
                    :p,
                    :n,
                    :mt,
                    :sz
                )
            """),
            {
                "m": moment_id,
                "u": user.user_id,
                "t": media_type,
                "p": storage_path,
                "n": Path(
                    (file.filename or "upload").replace("\\", "/")
                ).name[:255],
                "mt": mime,
                "sz": len(data),
            },
        )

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
            "moment_uploaded",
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

        if storage_uploaded and storage_path:
            try:
                delete_moment_media(storage_path)
            except Exception:
                logger.warning(
                    "Uploaded media cleanup failed: %s",
                    storage_path,
                    exc_info=True,
                )

        raise

    except Exception:
        db.rollback()
        logger.exception("Upload moment failed")

        if storage_uploaded and storage_path:
            try:
                delete_moment_media(storage_path)
            except Exception:
                logger.warning(
                    "Uploaded media cleanup failed: %s",
                    storage_path,
                    exc_info=True,
                )

        raise HTTPException(
            status_code=500,
            detail="Moment upload failed",
        )

    finally:
        await file.close()


# =========================================================
# FEED
# =========================================================


@router.get("/feed")
async def feed(
    request: Request,
    limit: int = 50,
    db: Session = Depends(get_db),
):
    user = await get_authenticated_user(request, db)

    if limit < 1 or limit > 100:
        raise HTTPException(
            status_code=400,
            detail="Limit 1-100",
        )

    # Check Redis cache first
    cache_key = f"feed:{limit}"
    cached = await _cache_get(cache_key, user.user_id)

    if cached is not None:
        return cached

    try:
        rows = db.execute(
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
                    OR (
                        moment_scope = 'couple'
                        AND can_view_couple_moment(id, :v)
                    )
                  )
                ORDER BY created_at DESC
                LIMIT :l
            """),
            {
                "v": user.user_id,
                "l": limit,
            },
        ).mappings().all()

        result = {
            "success": True,
            "count": len(rows),
            "moments": _serialize_moments_bulk(
                db,
                rows,
                user.user_id,
            ),
        }

        await _cache_set(
            cache_key,
            user.user_id,
            result,
        )

        return result

    except Exception:
        logger.exception("Moment feed failed")
        raise HTTPException(
            status_code=500,
            detail="Unable to fetch moments",
        )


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
        rows = db.execute(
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
        ).mappings().all()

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
            creator_rows = db.execute(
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
            ).mappings().all()

            creators = {
                creator["user_id"]: dict(creator)
                for creator in creator_rows
            }

        # 6. Build response
        output = []

        for uid, moments in grouped.items():
            creator = creators.get(
                uid,
                {"user_id": uid},
            )

            output.append({
                "user_id": uid,
                "name": creator.get("name"),
                "username": creator.get("username"),
                "profile_photo": creator.get("profile_photo"),
                "is_mine": uid == user.user_id,
                "has_unviewed": any(
                    not moment["viewed"]
                    for moment in moments
                ),
                "moments": moments,
            })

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
        rows = db.execute(
            text("""
                SELECT *
                FROM nex_moments

                WHERE user_id = :u
                  AND archived_at IS NOT NULL
                  AND deleted_at IS NULL

                ORDER BY archived_at DESC
            """),
            {"u": user.user_id},
        ).mappings().all()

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
        rows = db.execute(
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
        ).mappings().all()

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

    row = db.execute(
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
    ).mappings().first()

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


@router.put("/settings")
async def update_settings(
    payload: SettingsBody,
    request: Request,
    db: Session = Depends(get_db),
):

    user = await get_authenticated_user(request, db)

    try:
        current = db.execute(
            text("""
                SELECT *
                FROM nex_moment_settings
                WHERE user_id = :u
            """),
            {"u": user.user_id},
        ).mappings().first()

        data = dict(current) if current else {
            "default_audience": "connections",
            "comments_enabled": True,
            "reactions_enabled": True,
            "viewers_visible": True,
            "notifications_enabled": True,
        }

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
        rows = db.execute(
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
        ).mappings().all()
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
        moment = db.execute(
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
        ).mappings().first()
        if not moment:
            raise HTTPException(status_code=404, detail="Moment not found")
        if str(moment["user_id"]) == str(user.user_id):
            raise HTTPException(status_code=400, detail="You cannot hide your own moment")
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

    rows = db.execute(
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
    ).mappings().all()

    return {
        "success": True,
        "notifications": [
            {
                **dict(row),
                "moment_media_url": _signed(row["moment_media_url"]) if row["moment_media_url"] else None,
                "created_at": (
                    row["created_at"].isoformat()
                    if row["created_at"]
                    else None
                ),
            }
            for row in rows
        ],
    }


@router.post("/notifications/read")
async def read_notification(
    request: Request,
    db: Session = Depends(get_db),
):

    user = await get_authenticated_user(request, db)

    try:
        body = await request.json()
    except Exception:
        body = {}

    notification_id = body.get("notification_id")

    if not notification_id:
        raise HTTPException(
            status_code=400,
            detail="notification_id required",
        )

    try:
        db.execute(
            text("""
                UPDATE nex_moment_notifications
                SET is_read = TRUE
                WHERE id = :id
                  AND recipient_user_id = :u
            """),
            {
                "id": notification_id,
                "u": user.user_id,
            },
        )

        db.commit()

        return {"success": True}

    except Exception:
        db.rollback()
        logger.exception("Notification read failed")

        raise HTTPException(
            status_code=500,
            detail="Unable to update notification",
        )


# =========================================================
# DYNAMIC ROUTES
# Keep after all static routes.
# =========================================================

@router.get("/{moment_id}")
async def get_one(
    moment_id: int,
    request: Request,
    db: Session = Depends(get_db),
):

    user = await get_authenticated_user(request, db)

    row = _get_moment_row(db, moment_id)

    if not row or row["deleted_at"]:
        raise HTTPException(
            status_code=404,
            detail="Moment not found",
        )

    if (
        row["moment_scope"] == "normal"
        and row["archived_at"]
        and row["user_id"] != user.user_id
    ):
        raise HTTPException(
            status_code=404,
            detail="Moment not found",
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

    return {
        "success": True,
        "moment": _serialize_moment(
            db,
            row,
            user.user_id,
        ),
    }


# =========================================================
# UPDATE MOMENT
# =========================================================

@router.put("/{moment_id}")
async def update_moment(
    moment_id: int,
    payload: MomentUpdateBody,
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

    selected = None

    if (
        payload.audience is not None
        or payload.selected_user_ids is not None
    ):
        new_audience = payload.audience or row["audience"]

        selected = _validate_audience(
            new_audience,
            row["moment_scope"],
            (
                payload.selected_user_ids
                if payload.selected_user_ids is not None
                else []
            ),
        )

    try:
        db.execute(
            text("""
                UPDATE nex_moments
                SET
                    caption = COALESCE(:c, caption),
                    audience = COALESCE(:a, audience),
                    metadata = COALESCE(
                        CAST(:meta AS jsonb),
                        metadata
                    )
                WHERE id = :id
            """),
            {
                "c": (
                    payload.caption.strip()
                    if payload.caption is not None
                    else None
                ),
                "a": payload.audience,
                "meta": (
                    json.dumps(payload.metadata)
                    if payload.metadata is not None
                    else None
                ),
                "id": moment_id,
            },
        )

        if selected is not None:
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
            "moment_updated",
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
        logger.exception("Moment update failed")

        raise HTTPException(
            status_code=500,
            detail="Update failed",
        )


# =========================================================
# DELETE MOMENT
# =========================================================

@router.delete("/{moment_id}")
async def delete_moment(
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

    try:
        db.execute(
            text("""
                UPDATE nex_moments
                SET deleted_at = NOW()
                WHERE id = :id
            """),
            {"id": moment_id},
        )

        _audit(
            db,
            moment_id,
            user.user_id,
            "moment_deleted",
        )

        db.commit()

        await _invalidate_author_cache(user.user_id)

        return {
            "success": True,
            "moment_id": moment_id,
        }

    except Exception:
        db.rollback()
        logger.exception("Moment delete failed")

        raise HTTPException(
            status_code=500,
            detail="Delete failed",
        )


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

    rows = db.execute(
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
    ).mappings().all()

    return {
        "success": True,
        "viewers": [
            {
                **dict(row),
                "viewed_at": (
                    row["viewed_at"].isoformat()
                    if row["viewed_at"]
                    else None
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

    count = db.execute(
        text("""
            SELECT COUNT(*)
            FROM nex_moment_views
            WHERE moment_id = :m
              AND viewer_user_id <> :owner_user_id
        """),
        {"m": moment_id, "owner_user_id": row["user_id"]},
    ).scalar() or 0

    return {
        "success": True,
        "count": int(count),
    }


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
        notifications_enabled = db.execute(
            text("""
                SELECT notifications_enabled
                FROM nex_moment_settings
                WHERE user_id = :u
            """),
            {"u": row["user_id"]},
        ).scalar() is not False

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
                actor = db.execute(
                    text("""
                        SELECT username, name, profile_photo
                        FROM public.users WHERE user_id = :u
                    """),
                    {"u": user.user_id},
                ).mappings().first()
                if recipient_pk and actor:
                    from ..services.fcm_service import send_push_to_user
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

        saved_reaction = db.execute(
            text("""
                SELECT id, moment_id, user_id, reaction, created_at
                FROM nex_moment_reactions
                WHERE moment_id = :m AND user_id = :u
            """),
            {"m": moment_id, "u": user.user_id},
        ).mappings().first()

        reaction_count = db.execute(
            text("""
                SELECT COUNT(*)
                FROM nex_moment_reactions
                WHERE moment_id = :m
            """),
            {"m": moment_id},
        ).scalar() or 0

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

    rows = db.execute(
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
    ).mappings().all()

    counts = {}

    for reaction_row in rows:
        reaction = reaction_row["reaction"]

        counts[reaction] = (
            counts.get(reaction, 0) + 1
        )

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

    rows = db.execute(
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
    ).mappings().all()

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
                "is_owner": (
                    comment_row["user_id"] == user.user_id
                ),
            }
            for comment_row in rows
        ],
    }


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

        result = db.execute(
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
        ).mappings().first()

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
                    result["created_at"].isoformat()
                    if result["created_at"]
                    else None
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

    comment = db.execute(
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
    ).mappings().first()

    if not comment:
        raise HTTPException(
            status_code=404,
            detail="Comment not found",
        )

    if (
        comment["user_id"] != user.user_id
        and row["user_id"] != user.user_id
    ):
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
                "d": (
                    payload.description.strip()
                    if payload.description
                    else None
                ),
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