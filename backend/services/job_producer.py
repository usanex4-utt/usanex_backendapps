"""
Redis producer for the C++ media worker.

The worker consumes `usanex:jobs:media` and pushes results back on
`usanex:jobs:media:results`. Only three job types are used today:

    thumbnail_batch     -- extract + upload multiple thumbnails
    transcode           -- normalise video for the feed
    watermark_download  -- watermarked download render

Enqueue failures are logged and reported via the return value; callers
must treat job submission as best-effort.
"""

from __future__ import annotations

import json
import logging

from backend.core.redis_client import get_redis

logger = logging.getLogger(__name__)

QUEUE = "usanex:jobs:media"


async def enqueue(job: dict) -> bool:
    """LPUSH a JSON job onto the media queue. Returns True on success."""
    try:
        await get_redis().lpush(QUEUE, json.dumps(job))
        logger.info("[job] enqueued %s", job.get("type"))
        return True
    except Exception as exc:
        logger.warning("job enqueue failed: %s", exc)
        return False


async def enqueue_thumbnail_batch(reel_id: int, video_url: str) -> bool:
    return await enqueue({
        "type": "thumbnail_batch",
        "reelId": reel_id,
        "inputPath": video_url,
        "outputDir": f"/tmp/reels/{reel_id}",
    })


async def enqueue_transcode(reel_id: int, video_url: str) -> bool:
    return await enqueue({
        "type": "transcode",
        "reelId": reel_id,
        "inputPath": video_url,
        "outputPath": f"/tmp/reels/{reel_id}/processed.mp4",
    })


async def enqueue_watermark_download(
    reel_id: int,
    download_id: int,
    video_url: str,
    username: str,
) -> bool:
    return await enqueue({
        "type": "watermark_download",
        "reelId": reel_id,
        "downloadId": download_id,
        "inputPath": video_url,
        "outputPath": f"/tmp/reels/downloads/{download_id}.mp4",
        "username": username,
    })