
"""
Consumer for C++ media-worker results.

Uses Redis Cloud for media result queues.
The C++ media worker must push results to the same Redis Cloud instance.

Database writes run in worker threads so the async event loop stays
responsive. Redis BRPOP remains asynchronous.

Each result type has its own handler. Invalid JSON is logged and skipped.
Transient Redis or database errors are logged and retried.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from backend.core.redis_client import get_redis_cloud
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

def _save_thumbnail_result(result: dict[str, Any]):
    """Persist the first uploaded thumbnail URL for a reel."""
    reel_id = result.get("reelId")
    thumbnails = result.get("thumbnails") or []

    if not reel_id:
        logger.warning("[media-result] Thumbnail result has no reelId")
        return None

    thumbnail = next(
        (
            item
            for item in thumbnails
            if isinstance(item, dict) and item.get("url")
        ),
        None,
    )

    if not thumbnail:
        logger.warning(
            "[media-result] No uploaded thumbnail URL for reel %s",
            reel_id,
        )
        return None

    db = SessionLocal()

    try:
        reel = db.query(Reel).filter(Reel.id == reel_id).first()

        if not reel:
            logger.warning("[media-result] Reel %s not found", reel_id)
            return None

        reel.thumbnail_url = thumbnail["url"]
        reel.thumbnail_file_key = thumbnail.get("fileKey")

        user_id = reel.user_id

        db.commit()

        logger.info(
            "[media-result] Thumbnail updated for reel %s",
            reel_id,
        )

        return user_id

    except Exception:
        db.rollback()
        raise

    finally:
        db.close()


def _save_transcode_result(result: dict[str, Any]) -> None:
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
                "[media-result] Transcode completed for reel %s",
                reel_id,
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


def _save_watermark_download_result(result: dict[str, Any]) -> None:
    """Persist the watermarked download URL or error state."""
    download_id = result.get("downloadId")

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
                "[media-result] Download %s not found",
                download_id,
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
                result.get("error")
                or "Watermark processing failed"
            )[:2000]

            logger.warning(
                "[media-result] Watermark download failed: %s",
                download_id,
            )

        db.commit()

    except Exception:
        db.rollback()
        raise

    finally:
        db.close()


# ---------------------------------------------------------------------------
# Main consumer loop
# ---------------------------------------------------------------------------

async def consume_media_results() -> None:
    """
    Consume media-worker results from Redis Cloud.

    Runs until cancelled by core.lifecycle.shutdown.
    """
    logger.info(
        "[media-result] Redis Cloud consumer started; queue=%s",
        RESULT_QUEUE,
    )

    while True:
        try:
            # Redis Cloud: media worker and consumer must use the same instance.
            redis_client = get_redis_cloud()

            item = await redis_client.brpop(
                RESULT_QUEUE,
                timeout=BRPOP_TIMEOUT_SECONDS,
            )

            if not item:
                continue

            _, raw_result = item

            if isinstance(raw_result, bytes):
                raw_result = raw_result.decode("utf-8")

            result = json.loads(raw_result)

            if not isinstance(result, dict):
                logger.warning(
                    "[media-result] Ignoring non-object result: %s",
                    type(result).__name__,
                )
                continue

            result_type = result.get("type")

            if result_type == "thumbnail_batch":
                user_id = await asyncio.to_thread(
                    _save_thumbnail_result,
                    result,
                )

                if user_id is not None:
                    await invalidate_profile_feeds(user_id)

                    logger.info(
                        "[media-result] Profile feed invalidated for reel %s",
                        result.get("reelId"),
                    )

            elif result_type == "transcode":
                await asyncio.to_thread(
                    _save_transcode_result,
                    result,
                )

            elif result_type == "watermark_download":
                await asyncio.to_thread(
                    _save_watermark_download_result,
                    result,
                )

            else:
                logger.warning(
                    "[media-result] Unknown result type: %s",
                    result_type,
                )

        except asyncio.CancelledError:
            logger.info("[media-result] Consumer cancelled")
            raise

        except json.JSONDecodeError:
            logger.exception(
                "[media-result] Invalid JSON received from Redis Cloud"
            )

        except Exception:
            logger.exception(
                "[media-result] Redis Cloud consumer error; retrying in %s seconds",
                RETRY_SLEEP_SECONDS,
            )

            await asyncio.sleep(RETRY_SLEEP_SECONDS)
