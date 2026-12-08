# backend/services/job_producer.py
import json
import logging
from backend.core.redis_client import get_redis

logger = logging.getLogger(__name__)

QUEUE = "usanex:jobs:media"

async def enqueue(job: dict) -> bool:
    try:
        await get_redis().lpush(QUEUE, json.dumps(job))
        logger.info("[job] enqueued %s", job.get("type"))
        return True
    except Exception as e:
        logger.warning("job enqueue failed: %s", e)
        return False

async def enqueue_thumbnail_batch(reel_id: int, video_url: str):
    return await enqueue({
        "type": "thumbnail_batch",
        "reelId": reel_id,
        "inputPath": video_url,
        "outputDir": f"/tmp/reels/{reel_id}",
    })

async def enqueue_transcode(reel_id: int, video_url: str):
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
):
    return await enqueue({
        "type": "watermark_download",
        "reelId": reel_id,
        "downloadId": download_id,
        "inputPath": video_url,
        "outputPath": f"/tmp/reels/downloads/{download_id}.mp4",
        "username": username,
    })