
# =========================================================
# USANEX - UPSTASH REDIS CLIENT
# backend/core/redis_client.py
#
# Features:
# - Upstash TLS (rediss://)
# - Connection validation
# - Redis ping health check
# - Graceful failure handling
# - Automatic connection management
# - Safe shutdown
# =========================================================

import logging
from typing import Optional
from urllib.parse import urlsplit

import redis.asyncio as aioredis
from redis.exceptions import RedisError

from backend.config import settings

logger = logging.getLogger(__name__)

# =========================================================
# GLOBAL REDIS CLIENT
# =========================================================

_redis: Optional[aioredis.Redis] = None


# =========================================================
# GET REDIS URL
# =========================================================

def get_redis_url() -> str:

    redis_url = getattr(settings, "redis_url", None)

    if not redis_url:
        raise RuntimeError(
            "REDIS_URL is missing. "
            "Configure your Upstash Redis URL in .env"
        )

    redis_url = str(redis_url).strip()

    if not redis_url:
        raise RuntimeError("REDIS_URL is empty")

    # Upstash requires TLS.
    if not redis_url.startswith("rediss://"):
        raise RuntimeError(
            "Invalid Redis URL scheme. "
            "Upstash requires rediss://, not redis://"
        )

    try:
        parsed = urlsplit(redis_url)

        if not parsed.hostname:
            raise ValueError("Redis hostname is missing")

        if not parsed.port:
            raise ValueError("Redis port is missing")

    except ValueError as exc:
        raise RuntimeError(
            f"Invalid REDIS_URL configuration: {exc}"
        ) from exc

    return redis_url


# =========================================================
# INITIALIZE REDIS
# =========================================================

def init_redis() -> aioredis.Redis:

    global _redis

    # Reuse existing client.
    if _redis is not None:
        return _redis

    redis_url = get_redis_url()

    logger.info(
        "Initializing Upstash Redis TLS connection..."
    )

    try:

        _redis = aioredis.from_url(
            redis_url,

            # Response settings
            encoding="utf-8",
            decode_responses=True,

            # Connection pool
            max_connections=20,

            # Connection timeout
            socket_connect_timeout=10,
            socket_timeout=10,

            # Health checks
            health_check_interval=30,

            # TCP settings
            socket_keepalive=True,

        )

        logger.info(
            "Upstash Redis client initialized successfully"
        )

        return _redis

    except Exception:

        logger.exception(
            "Failed to initialize Upstash Redis client"
        )

        _redis = None

        raise


# =========================================================
# GET REDIS CLIENT
# =========================================================

def get_redis() -> aioredis.Redis:

    if _redis is None:

        raise RuntimeError(
            "Redis client is not initialized. "
            "Call init_redis() first."
        )

    return _redis


# =========================================================
# REDIS CONNECTION STATUS
# =========================================================

async def ping_redis() -> bool:

    try:

        client = get_redis()

        result = await client.ping()

        if result:

            logger.info(
                "Upstash Redis PING successful"
            )

            return True

        logger.warning(
            "Upstash Redis PING returned False"
        )

        return False

    except (RedisError, RuntimeError) as exc:

        logger.error(
            "Upstash Redis ping failed: %s",
            exc
        )

        return False

    except Exception:

        logger.exception(
            "Unexpected Redis health check error"
        )

        return False


# =========================================================
# REDIS HEALTH STATUS
# =========================================================

async def redis_is_healthy() -> bool:

    return await ping_redis()


# =========================================================
# SAFE REDIS OPERATION
# =========================================================

async def redis_available() -> bool:

    if _redis is None:
        return False

    return await ping_redis()


# =========================================================
# CLOSE REDIS CONNECTION
# =========================================================

async def close_redis() -> None:

    global _redis

    if _redis is None:
        return

    client = _redis

    try:

        await client.aclose()

        logger.info(
            "Upstash Redis connection closed successfully"
        )

    except Exception:

        logger.exception(
            "Redis shutdown error"
        )

    finally:

        _redis = None


# =========================================================
# REDIS CLIENT STATUS
# =========================================================

def redis_initialized() -> bool:

    return _redis is not None


# =========================================================
# RESET REDIS CLIENT
# =========================================================

async def reset_redis() -> None:

    await close_redis()

    logger.info(
        "Redis client reset completed"
    )
