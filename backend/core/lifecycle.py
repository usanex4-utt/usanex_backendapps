"""
Application lifespan: startup and shutdown sequence.

Extracted from main.py so the FastAPI entry point stays a thin router
wiring file. Order of operations matches the original startup logic.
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
    ping_redis,
)
from backend.database.database import Base, engine
from backend.database.migrate import run_migrations
from backend.database.moment_migrate import run_moment_migrations
from backend.firebase_init import init_firebase
from backend.services.media_result_consumer import consume_media_results
from backend.websocket.redis_manager import redis_ws_manager

logger = logging.getLogger(__name__)

# Public backend URL polled to keep the free tier warm.
SELF_PING_URL = "https://usanex-backendapps.onrender.com/health"
SELF_PING_INTERVAL = 600.0
SELF_PING_TIMEOUT = 20.0


async def startup(app: FastAPI) -> dict[str, Any]:
    """
    Run all boot-time work. Returns a handle dict consumed by `shutdown()`.
    """
    configure_logging()
    logger.info("[Usanex] Starting application...")

    # 1. Firebase Admin
    init_firebase()
    logger.info("[Usanex] Firebase Admin initialized")

    # 2. pgvector extension
    with engine.begin() as conn:
        conn.execute(_sql_text("CREATE EXTENSION IF NOT EXISTS vector"))
    logger.info("[Usanex] pgvector extension ready")

    # 3. Schema
    Base.metadata.create_all(bind=engine)
    logger.info("[Usanex] Database tables created successfully")

    run_migrations()
    logger.info("[Usanex] Database migrations completed")

    run_moment_migrations()
    logger.info("[Usanex] Moment schema ready")

    # 4. Redis
    init_redis()

    redis_ok = False
    try:
        redis_ok = await ping_redis()
    except Exception as exc:
        logger.warning("[Usanex] Redis ping raised error: %s", exc)

    if redis_ok:
        logger.info("[Usanex] Redis connected successfully")
        try:
            await redis_ws_manager.start()
            logger.info("[Usanex] WebSocket Redis Manager started")
        except Exception as exc:
            logger.warning(
                "[Usanex] WebSocket Redis Manager failed to start: %s", exc
            )
    else:
        logger.warning(
            "[Usanex] Redis is not reachable at startup; "
            "continuing in degraded mode"
        )

    # Start the result consumer even if the initial PING failed.
    # It retries Redis operations in its own loop and can recover when
    # Redis becomes reachable without requiring an API redeploy/restart.
    media_result_task = asyncio.create_task(consume_media_results())
    logger.info("[Usanex] Media Result Consumer task scheduled")

    # 5. Self-ping
    ping_task = asyncio.create_task(_self_ping_loop())

    return {
        "media_result_task": media_result_task,
        "ping_task": ping_task,
    }


async def shutdown(handles: dict[str, Any]) -> None:
    """Reverse of `startup()`. Cancels tasks, closes pools."""
    media_result_task = handles.get("media_result_task")
    ping_task = handles.get("ping_task")

    if media_result_task is not None:
        logger.info("[Usanex] Stopping Media Result Consumer...")
        media_result_task.cancel()
        try:
            await media_result_task
        except asyncio.CancelledError:
            pass

    if ping_task is not None:
        logger.info("[Usanex] Stopping Self-ping task...")
        ping_task.cancel()
        try:
            await ping_task
        except asyncio.CancelledError:
            pass

    logger.info("[Usanex] Stopping WebSocket Redis Manager...")
    try:
        await redis_ws_manager.stop()
    except Exception as exc:
        logger.warning(
            "[Usanex] Error stopping WebSocket Redis Manager: %s", exc
        )

    try:
        await close_redis()
    except Exception as exc:
        logger.warning("[Usanex] Error closing Redis: %s", exc)

    logger.info("[Usanex] Shutdown complete")


async def _self_ping_loop() -> None:
    """Poll the public URL every 10 minutes to keep the free tier warm."""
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