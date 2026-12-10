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
            "Configure REDIS_URL in your .env file."
        )

    redis_url = str(redis_url).strip()

    if not redis_url:
        raise RuntimeError("REDIS_URL is empty")

    environment = str(
        getattr(settings, "environment", "development")
    ).strip().lower()

    try:
        parsed = urlsplit(redis_url)

        scheme = parsed.scheme.lower()

        if scheme not in ("redis", "rediss"):
            raise ValueError(
                "Unsupported Redis URL scheme. "
                "Use redis:// or rediss://"
            )

        if not parsed.hostname:
            raise ValueError("Redis hostname is missing")

        if parsed.port is None:
            raise ValueError("Redis port is missing")

        if parsed.port < 1 or parsed.port > 65535:
            raise ValueError("Redis port is invalid")

        # -------------------------------------------------
        # DEVELOPMENT VALIDATION
        # -------------------------------------------------

        if environment in ("development", "dev", "local"):

            if scheme == "redis":
                allowed_hosts = (
                    "localhost",
                    "127.0.0.1",
                    "::1",
                )

                if parsed.hostname.lower() not in allowed_hosts:
                    raise ValueError(
                        "Development redis:// connections "
                        "are allowed only for localhost."
                    )

            logger.info(
                "Development Redis configuration validated."
            )

        # -------------------------------------------------
        # PRODUCTION VALIDATION
        # -------------------------------------------------

        elif environment == "production":

            if scheme != "rediss":
                raise ValueError(
                    "Production requires rediss:// TLS. "
                    "Do not use redis:// in production."
                )

            if parsed.port != 6379:
                raise ValueError(
                    "Upstash Redis must use port 6379."
                )

            if not parsed.password:
                raise ValueError(
                    "Redis password is missing."
                )

            logger.info(
                "Production Redis TLS configuration validated."
            )

        else:
            raise ValueError(
                f"Unsupported ENVIRONMENT: {environment}"
            )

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

    environment = str(
        getattr(settings, "environment", "development")
    ).strip().lower()

    scheme = urlsplit(redis_url).scheme.lower()

    logger.info(
        "Initializing Redis connection: environment=%s scheme=%s",
        environment,
        scheme,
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
            # Blocking commands (BRPOP) need a longer socket timeout.
            socket_timeout=30,

            # Health checks
            health_check_interval=30,

            # TCP settings
            socket_keepalive=True,
        )

        logger.info(
            "Redis client initialized successfully."
        )

        return _redis

    except Exception:

        logger.exception(
            "Failed to initialize Redis client."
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
            logger.info("Redis PING successful.")
            return True

        logger.warning("Redis PING returned False.")

        return False

    except (RedisError, RuntimeError) as exc:

        logger.error(
            "Redis ping failed: %s",
            exc,
        )

        return False

    except Exception:

        logger.exception(
            "Unexpected Redis health check error."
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
            "Redis connection closed successfully."
        )

    except Exception:

        logger.exception(
            "Redis shutdown error."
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
        "Redis client reset completed."
    )