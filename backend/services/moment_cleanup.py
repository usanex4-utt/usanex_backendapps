"""
Cleanup job for expired Normal Moments.

Behaviour, in order:

    1. Archive every Normal Moment whose `expires_at` has passed (unless
       already deleted or archived). `dry_run=True` only counts.
    2. Read every media record whose Moment is expired.
    3. For each storage path: verify existence, delete local + Supabase
       copies, and confirm the file is really gone.

Any path that cannot be verified (Supabase not configured, unknown
scheme) is treated as failure rather than "already missing" so a broken
config does not silently mark media as cleaned.

Couple Moments are never touched — they don't expire.
"""

from __future__ import annotations

import logging

from sqlalchemy import text

from ..database.database import engine
from ..storage.supabase import (
    BUCKET,
    LOCAL_UPLOAD_ROOT,
    LOCAL_URL_PREFIX,
    _supabase_configured,
    get_supabase_client,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Local path resolution
# ---------------------------------------------------------------------------

def _get_local_path(file_path):
    """
    Resolve a stored media path to an absolute path inside the upload
    folder. Returns None for empty input; raises ValueError for paths
    that escape the root.
    """
    if not file_path:
        return None

    relative_path = file_path
    if relative_path.startswith(LOCAL_URL_PREFIX + "/"):
        relative_path = relative_path[len(LOCAL_URL_PREFIX) + 1:]

    relative_path = relative_path.lstrip("/")

    root = LOCAL_UPLOAD_ROOT.resolve()
    local_path = (root / relative_path).resolve()

    try:
        local_path.relative_to(root)
    except ValueError as exc:
        raise ValueError("Invalid local media path") from exc

    return local_path


# ---------------------------------------------------------------------------
# Storage checks
# ---------------------------------------------------------------------------

def storage_file_exists(bucket, file_path):
    """True if the file exists in local storage or the Supabase bucket."""
    if not file_path:
        return False

    local_path = _get_local_path(file_path)
    if local_path and local_path.is_file():
        return True

    # Local URL paths are not Supabase object keys.
    if file_path.startswith(LOCAL_URL_PREFIX + "/"):
        return False

    if bucket is None or "/" not in file_path:
        return False

    folder, filename = file_path.rsplit("/", 1)
    files = bucket.list(folder, {"search": filename, "limit": 100})

    return any(
        isinstance(item, dict) and item.get("name") == filename
        for item in files
    )


def _delete_media_file(bucket, file_path):
    """
    Delete the local and/or Supabase copy of `file_path`.

    Returns the number of copies removed. Raises if the file still
    exists after deletion (so the caller records a failure instead of
    silently marking cleanup complete).
    """
    if not file_path:
        return 0

    deleted = 0

    local_path = _get_local_path(file_path)
    if local_path and local_path.is_file():
        local_path.unlink()
        deleted += 1

    is_local_url = file_path.startswith(LOCAL_URL_PREFIX + "/")

    if bucket is not None and not is_local_url:
        if storage_file_exists(bucket, file_path):
            bucket.remove([file_path])
            deleted += 1

    if storage_file_exists(bucket, file_path):
        raise RuntimeError(
            f"Media still exists after deletion: {file_path}"
        )

    return deleted


# ---------------------------------------------------------------------------
# Main cleanup
# ---------------------------------------------------------------------------

def cleanup_expired_normal_moments(dry_run=True):
    """
    Archive expired Normal Moments and safely clean their media.

    Returns a summary dict (dry_run, archived, found, counts).
    """
    archived_count = 0

    if dry_run:
        with engine.connect() as conn:
            result = conn.execute(text("""
                SELECT COUNT(*)
                FROM nex_moments
                WHERE moment_scope = 'normal'
                  AND expires_at <= NOW()
                  AND deleted_at IS NULL
                  AND archived_at IS NULL
            """))
            archived_count = result.scalar() or 0
    else:
        with engine.begin() as conn:
            result = conn.execute(text("""
                UPDATE nex_moments
                SET archived_at = COALESCE(archived_at, expires_at)
                WHERE moment_scope = 'normal'
                  AND expires_at <= NOW()
                  AND deleted_at IS NULL
                  AND archived_at IS NULL
                RETURNING id
            """))
            archived_count = len(result.fetchall())

    with engine.connect() as conn:
        result = conn.execute(text("""
            SELECT
                nm.id  AS moment_id,
                mm.id  AS media_id,
                mm.storage_path,
                mm.thumbnail_path,
                nm.expires_at
            FROM nex_moments nm
            JOIN nex_moment_media mm
              ON mm.moment_id = nm.id
            WHERE nm.moment_scope = 'normal'
              AND nm.expires_at <= NOW()
            ORDER BY nm.expires_at ASC
        """))
        media_rows = [dict(row._mapping) for row in result]

    bucket = None
    if _supabase_configured():
        bucket = get_supabase_client().storage.from_(BUCKET)

    deleted_files = 0
    already_missing = 0
    available_files = 0
    failed = 0

    for media in media_rows:
        paths = list(dict.fromkeys(
            path for path in (
                media["storage_path"],
                media["thumbnail_path"],
            )
            if path
        ))

        if not paths:
            failed += 1
            logger.warning(
                "No storage paths: media_id=%s", media["media_id"]
            )
            continue

        for path in paths:
            try:
                local_path = _get_local_path(path)
                is_local_url = path.startswith(LOCAL_URL_PREFIX + "/")
                local_exists = local_path is not None and local_path.is_file()

                # Refuse to treat an uncheckable Supabase object as
                # already missing — that would silently hide a broken
                # config.
                if (
                    not is_local_url
                    and not local_exists
                    and bucket is None
                ):
                    raise RuntimeError(
                        "Supabase storage is not configured"
                    )

                exists = storage_file_exists(bucket, path)

                if not exists:
                    already_missing += 1
                    logger.info(
                        "MEDIA ALREADY MISSING: moment_id=%s media_id=%s",
                        media["moment_id"],
                        media["media_id"],
                    )
                    continue

                available_files += 1

                if dry_run:
                    continue

                deleted = _delete_media_file(bucket, path)
                deleted_files += deleted

                logger.info(
                    "MEDIA DELETED: moment_id=%s media_id=%s files=%s",
                    media["moment_id"],
                    media["media_id"],
                    deleted,
                )

            except Exception:
                failed += 1
                logger.exception(
                    "CLEANUP FAILED: moment_id=%s media_id=%s",
                    media["moment_id"],
                    media["media_id"],
                )

    return {
        "dry_run": dry_run,
        "archived": archived_count,
        "found": len(media_rows),
        "available_files": available_files,
        "already_missing": already_missing,
        "deleted_files": deleted_files,
        "failed": failed,
    }