"""
Consumer for C++ media-worker results.

Runs as a background task started by `core.lifecycle`. Blocking BRPOP
is wrapped in `asyncio.to_thread` for the DB writes only; the BRPOP
itself stays async.

Each result type owns its own handler so a bug in one save path cannot
poison the others. JSON-decode errors are swallowed (log only); other
exceptions sleep and retry so a transient DB outage does not kill the
consumer.
"""

from __future__ import annotations

import asyncio
import json
import logging

from backend.core.redis_client import get_redis
from backend.database.database import SessionLocal
from backend.database.models import Reel, ReelDownload
from backend.services.feed_cache import invalidate_profile_feeds

logger = logging.getLogger(__name__)

RESULT_QUEUE = "usanex:jobs:media:results"
BRPOP_TIMEOUT_SECONDS = 5
RETRY_SLEEP_SECONDS = 2


# ---------------------------------------------------------------------------
# Result handlers
# ---------------------------------------------------------------------------

def _save_thumbnail_result(result: dict) -> None:
    """Persist the first uploaded thumbnail URL for a reel."""
    reel_id = result.get("reelId")
    thumbnails = result.get("thumbnails") or []

    if not reel_id:
        logger.warning("[media-result] Thumbnail result has no reelId")
        return

    thumbnail = next(
        (
            item for item in thumbnails
            if isinstance(item, dict) and item.get("url")
        ),
        None,
    )
    if not thumbnail:
        logger.warning(
            "[media-result] No uploaded thumbnail URL for reel %s", reel_id
        )
        return

    db = SessionLocal()
    try:
        reel = db.query(Reel).filter(Reel.id == reel_id).first()
        if not reel:
            logger.warning("[media-result] Reel %s not found", reel_id)
            return

        reel.thumbnail_url = thumbnail["url"]
        reel.thumbnail_file_key = thumbnail.get("fileKey")
        db.commit()
        logger.info("[media-result] Thumbnail updated for reel %s", reel_id)

        # The profile feed may have been cached before this background
        # thumbnail job completed. Clear it so the next profile request
        # receives the newly persisted thumbnail_url.
        await invalidate_profile_feeds(reel.user_id)
        logger.info(
            "[media-result] Profile feed invalidated for reel %s",
            reel_id,
        )

    except Exception:
        db.rollback()
        raise

    finally:
        db.close()


def _save_transcode_result(result: dict) -> None:
    """Persist processed-video URL or error state for a reel."""
    reel_id = result.get("reelId")
    if not reel_id:
        logger.warning("[media-result] Transcode result has no reelId")
        return

    db = SessionLocal()
    try:
        reel = db.query(Reel).filter(Reel.id == reel_id).first()
        if not reel:
            logger.warning("[media-result] Reel %s not found", reel_id)
            return

        if result.get("success") and result.get("url"):
            reel.uploadthing_processed_url = result["url"]
            reel.uploadthing_processed_file_key = result.get("fileKey")
            reel.media_processing_status = "completed"
            reel.media_processing_error = None
            logger.info(
                "[media-result] Transcode completed for reel %s", reel_id
            )
        else:
            reel.media_processing_status = "failed"
            reel.media_processing_error = str(
                result.get("error")
                or result.get("uploadError")
                or "Video processing failed"
            )[:2000]
            logger.warning(
                "[media-result] Transcode failed for reel %s: %s",
                reel_id,
                reel.media_processing_error,
            )

        db.commit()

    except Exception:
        db.rollback()
        raise

    finally:
        db.close()


def _save_watermark_download_result(result: dict) -> None:
    """Persist the watermarked download URL or error state."""
    download_id = result.get("downloadId")
    reel_id = result.get("reelId")

    if not download_id:
        logger.warning(
            "[media-result] Watermark result has no downloadId"
        )
        return

    db = SessionLocal()
    try:
        download = (
            db.query(ReelDownload)
            .filter(ReelDownload.id == download_id)
            .first()
        )
        if not download:
            logger.warning(
                "[media-result] Download %s not found", download_id
            )
            return

        if result.get("success") and result.get("url"):
            download.status = "completed"
            download.download_url = result["url"]
            download.uploadthing_file_key = result.get("fileKey")
            download.error = None
            logger.info(
                "[media-result] Watermark download completed: %s",
                download_id,
            )
        else:
            download.status = "failed"
            download.error = str(
                result.get("error") or "Watermark processing failed"
            )[:2000]
            logger.warning(
                "[media-result] Watermark download failed: %s", download_id
            )

        db.commit()

    except Exception:
        db.rollback()
        raise

    finally:
        db.close()


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------

async def consume_media_results() -> None:
    """
    Block on BRPOP and dispatch each result to its handler.

    Runs until cancelled by `core.lifecycle.shutdown`.
    """
    logger.info("[media-result] Consumer started")

    while True:
        try:
            item = await get_redis().brpop(
                RESULT_QUEUE, timeout=BRPOP_TIMEOUT_SECONDS
            )
            if not item:
                continue

            _, raw_result = item
            result = json.loads(raw_result)
            result_type = result.get("type")

            if result_type == "thumbnail_batch":
                await asyncio.to_thread(_save_thumbnail_result, result)

            elif result_type == "transcode":
                await asyncio.to_thread(_save_transcode_result, result)

            elif result_type == "watermark_download":
                await asyncio.to_thread(
                    _save_watermark_download_result, result
                )

            else:
                logger.warning(
                    "[media-result] Unknown result type: %s", result_type
                )

        except asyncio.CancelledError:
            logger.info("[media-result] Consumer cancelled")
            raise

        except json.JSONDecodeError:
            logger.exception(
                "[media-result] Invalid JSON received from Redis"
            )

        except Exception:
            logger.exception(
                "[media-result] Error while processing result"
            )
            await asyncio.sleep(RETRY_SLEEP_SECONDS)