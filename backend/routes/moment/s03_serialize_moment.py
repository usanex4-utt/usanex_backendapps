import json
from typing import Literal, Optional
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session
from ...services.supabase_storage import (
    get_supabase_client,
)
from .s01_cache_set import _signed, _signed_many, logger


def _serialize_moment(
    db: Session,
    row,
    viewer,
):

    moment_id = row["id"]

    counts = (
        db.execute(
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
        )
        .mappings()
        .first()
    )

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
        "created_at": (row["created_at"].isoformat() if row["created_at"] else None),
        "expires_at": (row["expires_at"].isoformat() if row["expires_at"] else None),
        "is_mine": row["user_id"] == viewer,
        "viewed": bool(counts and counts["viewed"]),
        "views_count": (int(counts["views"]) if counts else 0),
        "reactions_count": (int(counts["reactions"]) if counts else 0),
        "comments_count": (int(counts["comments"]) if counts else 0),
        "my_reaction": (counts["my_reaction"] if counts else None),
    }


def _serialize_moments_bulk(db: Session, rows, viewer):
    if not rows:
        return []

    moment_ids = [row["id"] for row in rows]

    stats_rows = (
        db.execute(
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
        )
        .mappings()
        .all()
    )

    stats = {item["moment_id"]: item for item in stats_rows}

    # Generate signed URLs in one batch
    signed_urls = _signed_many([row["media_url"] for row in rows])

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

        if media_url and media_url.startswith(("http://", "https://", "/")):
            signed_media_url = media_url
        else:
            signed_media_url = signed_urls.get(media_url)

        output.append(
            {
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
                    row["created_at"].isoformat() if row["created_at"] else None
                ),
                "expires_at": (
                    row["expires_at"].isoformat() if row["expires_at"] else None
                ),
                "is_mine": row["user_id"] == viewer,
                "viewed": bool(counts["viewed"]) if counts else False,
                "views_count": counts["views"] if counts else 0,
                "reactions_count": counts["reactions"] if counts else 0,
                "comments_count": counts["comments"] if counts else 0,
                "my_reaction": (counts["my_reaction"] if counts else None),
            }
        )

    return output


def _detect_mime(data: bytes):

    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"

    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"

    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"

    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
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

    media = (
        db.execute(
            text("""
            SELECT storage_path, thumbnail_path
            FROM nex_moment_media
            WHERE moment_id = :moment_id
        """),
            {"moment_id": moment_id},
        )
        .mappings()
        .first()
    )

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
        from ...services.moment_cleanup import storage_file_exists

        bucket = get_supabase_client().storage.from_("nex-moments")

        return all(storage_file_exists(bucket, path) for path in paths)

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
