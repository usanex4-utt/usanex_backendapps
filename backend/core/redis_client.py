
import logging
import os
from typing import Optional
from urllib.parse import urlsplit

import redis.asyncio as aioredis
from redis.exceptions import RedisError

from backend.config import settings

logger = logging.getLogger(__name__)

# Separate independent Redis clients and connection pools.
_redis: Optional[aioredis.Redis] = None
_redis_cloud: Optional[aioredis.Redis] = None


def _validate_redis_url(
    redis_url: str,
    service_name: str,
    environment: str,
    *,
    required_port: Optional[int] = None,
) -> str:
    redis_url = str(redis_url or "").strip()

    if not redis_url:
        raise RuntimeError(f"{service_name} URL is missing")

    try:
        parsed = urlsplit(redis_url)
        scheme = parsed.scheme.lower()

        if scheme not in ("redis", "rediss"):
            raise ValueError("Use redis:// or rediss://")

        if not parsed.hostname:
            raise ValueError("Redis hostname is missing")

        if parsed.port is None or not 1 <= parsed.port <= 65535:
            raise ValueError("Redis port is invalid or missing")

        if environment == "production":
            if scheme != "rediss":
                raise ValueError("Production requires rediss:// TLS")

            if not parsed.password:
                raise ValueError("Redis password is missing")

            if required_port and parsed.port != required_port:
                raise ValueError(
                    f"{service_name} must use port {required_port}"
                )

        elif environment in ("development", "dev", "local"):
            if scheme == "redis":
                allowed_hosts = ("localhost", "127.0.0.1", "::1")
                if parsed.hostname.lower() not in allowed_hosts:
                    raise ValueError(
                        "Non-TLS development Redis is allowed only locally"
                    )
        else:
            raise ValueError(f"Unsupported ENVIRONMENT: {environment}")

    except ValueError as exc:
        raise RuntimeError(
            f"Invalid {service_name} configuration: {exc}"
        ) from exc

    return redis_url


def get_redis_url() -> str:
    """Existing Upstash URL. Keep this for authentication and sessions."""
    redis_url = getattr(settings, "redis_url", None)

    environment = str(
        getattr(settings, "environment", "development")
    ).strip().lower()

    return _validate_redis_url(
        redis_url,
        "REDIS_URL (Upstash)",
        environment,
        required_port=6379 if environment == "production" else None,
    )


def get_redis_cloud_url() -> str:
    """Redis Cloud URL, read directly from the process environment."""
    redis_url = os.getenv("REDIS_CLOUD_URL")

    environment = str(
        getattr(settings, "environment", "development")
    ).strip().lower()

    return _validate_redis_url(
        redis_url,
        "REDIS_CLOUD_URL",
        environment,
    )


def _create_client(redis_url: str, pool_size: int) -> aioredis.Redis:
    return aioredis.from_url(
        redis_url,
        encoding="utf-8",
        decode_responses=True,
        max_connections=pool_size,
        socket_connect_timeout=10,
        socket_timeout=30,
        health_check_interval=30,
        socket_keepalive=True,
    )


# ---------------------------------------------------------
# UPSTASH
# ---------------------------------------------------------

def init_redis() -> aioredis.Redis:
    """Initialize the existing Upstash connection."""
    global _redis

    if _redis is not None:
        return _redis

    redis_url = get_redis_url()

    try:
        _redis = _create_client(redis_url, pool_size=20)
        logger.info("[Redis] Upstash client initialized")
        return _redis
    except Exception:
        _redis = None
        logger.exception("[Redis] Upstash initialization failed")
        raise


def get_redis() -> aioredis.Redis:
    """Return Upstash. Existing callers remain compatible."""
    if _redis is None:
        raise RuntimeError("Upstash is not initialized; call init_redis()")
    return _redis


async def ping_redis() -> bool:
    try:
        return bool(await get_redis().ping())
    except Exception as exc:
        logger.error("[Redis] Upstash ping failed: %s", exc)
        return False


async def redis_available() -> bool:
    if _redis is None:
        return False
    return await ping_redis()


def redis_initialized() -> bool:
    return _redis is not None


# ---------------------------------------------------------
# REDIS CLOUD
# ---------------------------------------------------------

def init_redis_cloud() -> aioredis.Redis:
    """Initialize the separate Redis Cloud connection."""
    global _redis_cloud

    if _redis_cloud is not None:
        return _redis_cloud

    redis_url = get_redis_cloud_url()

    try:
        _redis_cloud = _create_client(redis_url, pool_size=30)
        logger.info("[Redis] Redis Cloud client initialized")
        return _redis_cloud
    except Exception:
        _redis_cloud = None
        logger.exception("[Redis] Redis Cloud initialization failed")
        raise


def get_redis_cloud() -> aioredis.Redis:
    if _redis_cloud is None:
        raise RuntimeError(
            "Redis Cloud is not initialized; call init_redis_cloud()"
        )
    return _redis_cloud


async def ping_redis_cloud() -> bool:
    try:
        return bool(await get_redis_cloud().ping())
    except Exception as exc:
        logger.error("[Redis] Redis Cloud ping failed: %s", exc)
        return False


def redis_cloud_initialized() -> bool:
    return _redis_cloud is not None


# ---------------------------------------------------------
# SHUTDOWN
# ---------------------------------------------------------

async def close_redis() -> None:
    """Close both clients independently."""
    global _redis, _redis_cloud

    clients = (
        ("Upstash", _redis),
        ("Redis Cloud", _redis_cloud),
    )

    _redis = None
    _redis_cloud = None

    for name, client in clients:
        if client is None:
            continue

        try:
            await client.aclose()
            logger.info("[Redis] %s connection closed", name)
        except Exception:
            logger.exception("[Redis] Error closing %s", name)


async def reset_redis() -> None:
    await close_redis()
    logger.info("[Redis] Both Redis clients reset")
