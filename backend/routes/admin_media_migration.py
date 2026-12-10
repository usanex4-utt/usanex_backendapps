# =========================================================
# USANEX — ADMIN MEDIA MIGRATION
# backend/routes/admin_media_migration.py
# =========================================================
"""
Migrate reel videos from Cloudinary to UploadThing, in batches.

For each reel that still points at a `cloudinary.com` URL and has no
`uploadthing_file_key`, this endpoint streams the video to a temp file,
uploads it to UploadThing, and updates the Reel row. The original
Cloudinary URL is preserved in `cloudinary_original_url` for rollback.

The batch limit is capped at 5 per request so a single call cannot blow
past the request timeout.
"""

from __future__ import annotations

import logging
import mimetypes
import os
import tempfile
from pathlib import Path
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Security
from fastapi.security import HTTPBearer
from sqlalchemy.orm import Session

from ..database.database import get_db
from ..database.models import Reel
from ..services.uploadthing_service import upload_media
from .auth import get_current_user_from_request

logger = logging.getLogger(__name__)

bearer_scheme = HTTPBearer(auto_error=False)

router = APIRouter(
    prefix="/api/admin/media-migration",
    tags=["Admin Media Migration"],
)

MAX_VIDEO_SIZE = 2 * 1024 * 1024 * 1024
MAX_BATCH_LIMIT = 5
DEFAULT_BATCH_LIMIT = 5

# 15-minute read/write timeouts — 2 GB uploads on slow links.
UPLOAD_TIMEOUT = httpx.Timeout(
    connect=30.0,
    read=900.0,
    write=900.0,
    pool=30.0,
)


def require_admin(
    user=Depends(get_current_user_from_request),
    credentials=Security(bearer_scheme),
):
    """
    Guard: authenticated user with `is_admin=True`.

    The `credentials` parameter is kept for FastAPI's OpenAPI
    documentation — `get_current_user_from_request` already reads the
    Bearer header itself.
    """
    if user is None:
        raise HTTPException(status_code=401, detail="Login required")
    if not getattr(user, "is_admin", False):
        raise HTTPException(status_code=403, detail="Admin access required")
    return user


def validate_cloudinary_url(url: str):
    """Ensure `url` is a real Cloudinary HTTPS URL. Returns the parsed URL."""
    parsed = urlparse(url)
    hostname = (parsed.hostname or "").lower()

    if (
        parsed.scheme != "https"
        or not hostname
        or not (
            hostname == "cloudinary.com"
            or hostname.endswith(".cloudinary.com")
        )
    ):
        raise ValueError("Invalid Cloudinary video URL")

    return parsed


async def migrate_one_reel(reel: Reel):
    """
    Download one reel from Cloudinary and upload to UploadThing.

    Returns `{url, file_key, size}`. Raises on any failure; the caller
    is responsible for rolling back the DB row.
    """
    original_url = reel.video_url
    if not original_url:
        raise ValueError("Reel has no video URL")

    parsed = validate_cloudinary_url(original_url)
    suffix = Path(parsed.path).suffix.lower() or ".mp4"
    filename = f"reel-{reel.id}{suffix}"

    temp_path = None

    try:
        total_size = 0
        content_type = ""

        with tempfile.NamedTemporaryFile(
            delete=False, suffix=suffix
        ) as temp_file:
            temp_path = temp_file.name

            async with httpx.AsyncClient(
                timeout=UPLOAD_TIMEOUT,
                follow_redirects=False,
            ) as client:
                async with client.stream("GET", original_url) as response:
                    # `raise_for_status` does not raise for 3xx; reject
                    # anything that isn't a clean 2xx to avoid uploading
                    # an HTML redirect body as if it were a video.
                    if response.status_code < 200 or response.status_code >= 300:
                        raise ValueError(
                            f"Unexpected status {response.status_code} "
                            "from Cloudinary"
                        )

                    content_type = (
                        response.headers.get("content-type", "")
                        .split(";")[0]
                        .strip()
                    )

                    if not content_type.startswith("video/"):
                        guessed_type, _ = mimetypes.guess_type(filename)
                        content_type = guessed_type or "video/mp4"

                    async for chunk in response.aiter_bytes(1024 * 1024):
                        if not chunk:
                            continue

                        total_size += len(chunk)
                        if total_size > MAX_VIDEO_SIZE:
                            raise ValueError("Video exceeds 2 GB limit")

                        temp_file.write(chunk)

        if total_size <= 0:
            raise ValueError("Downloaded Cloudinary video is empty")

        upload_result = await upload_media(
            temp_path, filename, content_type
        )

        new_url = upload_result.get("url")
        new_file_key = upload_result.get("fileKey")

        if not new_url or not new_file_key:
            raise RuntimeError(
                "UploadThing did not return URL or file key"
            )

        return {
            "url": new_url,
            "file_key": new_file_key,
            "size": total_size,
        }

    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                logger.warning(
                    "[MediaMigration] Failed to delete temp file %s",
                    temp_path,
                )


@router.post("/migrate-batch")
async def migrate_cloudinary_reels(
    limit: int = Query(default=DEFAULT_BATCH_LIMIT, ge=1, le=MAX_BATCH_LIMIT),
    admin=Depends(require_admin),
    db: Session = Depends(get_db),
):
    if not os.getenv("UPLOADTHING_TOKEN"):
        raise HTTPException(
            status_code=503,
            detail="UploadThing is not configured",
        )

    reels = (
        db.query(Reel)
        .filter(
            Reel.cloudinary_public_id.isnot(None),
            Reel.uploadthing_file_key.is_(None),
            Reel.video_url.isnot(None),
            Reel.video_url.like("%cloudinary.com/%"),
        )
        .order_by(Reel.id.asc())
        .limit(limit)
        .all()
    )

    results = []

    for reel in reels:
        reel_id = reel.id
        uploaded_file_key = None  # reset per iteration

        try:
            original_url = reel.video_url

            uploaded = await migrate_one_reel(reel)
            uploaded_file_key = uploaded["file_key"]

            if not reel.cloudinary_original_url:
                reel.cloudinary_original_url = original_url

            reel.video_url = uploaded["url"]
            reel.uploadthing_file_key = uploaded_file_key
            reel.file_size = uploaded["size"]

            db.commit()

            results.append({
                "reel_id": reel_id,
                "status": "migrated",
                "uploadthing_file_key": uploaded_file_key,
            })
            logger.info(
                "[MediaMigration] Reel %s migrated successfully", reel_id
            )

        except Exception as exc:
            db.rollback()
            logger.exception(
                "[MediaMigration] Reel %s migration failed", reel_id
            )
            results.append({
                "reel_id": reel_id,
                "status": "failed",
                "error": str(exc)[:500],
            })

    remaining = (
        db.query(Reel)
        .filter(
            Reel.cloudinary_public_id.isnot(None),
            Reel.uploadthing_file_key.is_(None),
            Reel.video_url.isnot(None),
            Reel.video_url.like("%cloudinary.com/%"),
        )
        .count()
    )

    return {
        "success": True,
        "processed": len(results),
        "migrated": sum(1 for item in results if item["status"] == "migrated"),
        "failed": sum(1 for item in results if item["status"] == "failed"),
        "remaining": remaining,
        "results": results,
        "cloudinary_assets_deleted": False,
    }