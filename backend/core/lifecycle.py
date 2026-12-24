
"""
Application lifespan: startup and shutdown sequence.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx
from fastapi import FastAPI
from sqlalchemy import text as _sql_text

from backend.core.logging import configure_logging
from backend.core.redis_client import (
    close_redis,
    init_redis,
    init_redis_cloud,
    ping_redis,
    ping_redis_cloud,
)
from backend.database.database import Base, engine
from backend.database.migrate import run_migrations
from backend.database.moment_migrate import run_moment_migrations
from backend.firebase_init import init_firebase
from backend.services.media_result_consumer import consume_media_results
from backend.websocket.redis_manager import redis_ws_manager

logger = logging.getLogger(__name__)

SELF_PING_URL = "https://usanex-backendapps-vlty.onrender.com/health"
SELF_PING_INTERVAL = 600.0
SELF_PING_TIMEOUT = 20.0


async def _self_ping_loop() -> None:
    async with httpx.AsyncClient(timeout=SELF_PING_TIMEOUT) as client:
        while True:
            try:
                await asyncio.sleep(SELF_PING_INTERVAL)
                response = await client.get(SELF_PING_URL)
                response.raise_for_status()
                logger.debug("[Usanex] Self-ping successful")
            except asyncio.CancelledError:
                logger.info("[Usanex] Self-ping task cancelled")
                raise
            except Exception as exc:
                logger.warning("[Usanex] Self-ping failed: %s", exc)


async def startup(app: FastAPI) -> dict[str, Any]:
    configure_logging()
    logger.info("[Usanex] Starting application...")

    init_firebase()
    logger.info("[Usanex] Firebase Admin initialized")

    with engine.begin() as conn:
        conn.execute(_sql_text("CREATE EXTENSION IF NOT EXISTS vector"))

    logger.info("[Usanex] pgvector extension ready")

    Base.metadata.create_all(bind=engine)
    logger.info("[Usanex] Database tables created successfully")

    run_migrations()
    logger.info("[Usanex] Database migrations completed")

    run_moment_migrations()
    logger.info("[Usanex] Moment schema ready")

    # -----------------------------------------------------
    # UPSTASH: Authentication / sessions
    # -----------------------------------------------------

    upstash_initialized = False
    upstash_ok = False

    try:
        init_redis()
        upstash_initialized = True
        upstash_ok = await ping_redis()
    except Exception:
        logger.exception("[Usanex] Upstash initialization failed")

    if upstash_ok:
        logger.info("[Usanex] Upstash connected")
    else:
        logger.warning("[Usanex] Upstash unavailable")

    # -----------------------------------------------------
    # REDIS CLOUD: WebSocket / media queue
    # -----------------------------------------------------

    redis_cloud_initialized = False
    redis_cloud_ok = False

    try:
        init_redis_cloud()
        redis_cloud_initialized = True
        redis_cloud_ok = await ping_redis_cloud()
    except Exception:
        logger.exception("[Usanex] Redis Cloud initialization failed")

    if redis_cloud_ok:
        logger.info("[Usanex] Redis Cloud connected")

        try:
            await redis_ws_manager.start()
            logger.info("[Usanex] Redis Cloud WebSocket manager started")
        except Exception:
            logger.exception(
                "[Usanex] Redis Cloud WebSocket manager failed to start"
            )
    else:
        logger.warning(
            "[Usanex] Redis Cloud unavailable; "
            "WebSocket Pub/Sub is in degraded mode"
        )

    # Start consumer only when Redis Cloud client was initialized.
    # Its own retry loop handles temporary Redis outages.
    media_result_task = None

    if redis_cloud_initialized:
        media_result_task = asyncio.create_task(
            consume_media_results(),
            name="usanex-media-result-consumer",
        )
        logger.info("[Usanex] Media Result Consumer scheduled")
    else:
        logger.warning(
            "[Usanex] Media Result Consumer not started: "
            "Redis Cloud is not configured"
        )

    ping_task = asyncio.create_task(
        _self_ping_loop(),
        name="usanex-self-ping",
    )

    return {
        "media_result_task": media_result_task,
        "ping_task": ping_task,
        "upstash_initialized": upstash_initialized,
        "redis_cloud_initialized": redis_cloud_initialized,
    }


async def shutdown(handles: dict[str, Any]) -> None:
    media_result_task = handles.get("media_result_task")
    ping_task = handles.get("ping_task")

    for task_name, task in (
        ("Media Result Consumer", media_result_task),
        ("Self-ping", ping_task),
    ):
        if task is None:
            continue

        logger.info("[Usanex] Stopping %s...", task_name)
        task.cancel()

        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("[Usanex] Error stopping %s", task_name)

    logger.info("[Usanex] Stopping WebSocket Redis Manager...")

    try:
        await redis_ws_manager.stop()
    except Exception:
        logger.exception("[Usanex] WebSocket manager shutdown error")

    try:
        await close_redis()
    except Exception:
        logger.exception("[Usanex] Redis shutdown error")

    logger.info("[Usanex] Shutdown complete")
