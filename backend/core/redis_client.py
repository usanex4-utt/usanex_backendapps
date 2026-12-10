"""
Process-wide Redis client lifecycle.

Responsibilities:
    - one async Redis client shared across the process
    - startup / shutdown helpers for the FastAPI lifespan
    - readiness probe (ping) used by /health
    - connection-pool introspection for diagnostics

Contract (unchanged):
    - `init_redis()` is synchronous and idempotent; the client opens
      TCP connections lazily on the first command.
    - `get_redis()` raises if init has not run.
    - `ping_redis()` never raises.
"""

from __future__ import annotations

import logging
from typing import Optional
from urllib.parse import urlsplit

import redis.asyncio as redis
from redis.exceptions import RedisError

from backend.config import settings

logger = logging.getLogger(__name__)

_redis: Optional[redis.Redis] = None


# ---------------------------------------------------------------------------
# URL validation
# ---------------------------------------------------------------------------

def get_redis_url() -> str:
    """
    Return the configured Redis URL after environment-specific validation.

    Rules (unchanged):
        development   redis:// allowed only to localhost; rediss:// allowed
        production    rediss:// only, port 6379, password required
    """
    redis_url = getattr(settings, "redis_url", None)

    if not redis_url:
        raise RuntimeError(
            "REDIS_URL is missing. Configure REDIS_URL in your .env file."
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
                "Unsupported Redis URL scheme. Use redis:// or rediss://"
            )

        if not parsed.hostname:
            raise ValueError("Redis hostname is missing")

        if parsed.port is None:
            raise ValueError("Redis port is missing")

        if not 1 <= parsed.port <= 65535:
            raise ValueError("Redis port is invalid")

        if environment in ("development", "dev", "local"):
            if scheme == "redis":
                allowed_hosts = {"localhost", "127.0.0.1", "::1"}
                if parsed.hostname.lower() not in allowed_hosts:
                    raise ValueError(
                        "Development redis:// connections "
                        "are allowed only for localhost."
                    )
            logger.info("Development Redis configuration validated.")

        elif environment == "production":
            if scheme != "rediss":
                raise ValueError(
                    "Production requires rediss:// TLS. "
                    "Do not use redis:// in production."
                )
            if parsed.port != 6379:
                raise ValueError("Upstash Redis must use port 6379.")
            if not parsed.password:
                raise ValueError("Redis password is missing.")
            logger.info("Production Redis TLS configuration validated.")

        else:
            raise ValueError(f"Unsupported ENVIRONMENT: {environment}")

    except ValueError as exc:
        raise RuntimeError(
            f"Invalid REDIS_URL configuration: {exc}"
        ) from exc

    return redis_url


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------

def init_redis() -> redis.Redis:
    """Create the process-wide client (idempotent)."""
    global _redis

    if _redis is not None:
        return _redis

    redis_url = get_redis_url()
    environment = str(
        getattr(settings, "environment", "development")
    ).strip().lower()
    scheme = urlsplit(redis_url).scheme.lower()

    logger.info(
        "Initializing Redis client: environment=%s scheme=%s",
        environment,
        scheme,
    )

    try:
        _redis = redis.from_url(
            redis_url,
            encoding="utf-8",
            decode_responses=True,
            max_connections=20,
            socket_connect_timeout=10,
            socket_timeout=10,
            health_check_interval=30,
            socket_keepalive=True,
        )
        logger.info("Redis client initialized successfully.")
        return _redis

    except Exception:
        logger.exception("Failed to initialize Redis client.")
        _redis = None
        raise


def get_redis() -> redis.Redis:
    """Return the initialised client. Raises if init has not run."""
    if _redis is None:
        raise RuntimeError(
            "Redis client is not initialized. Call init_redis() first."
        )
    return _redis


def redis_initialized() -> bool:
    """Whether `init_redis()` has produced a client."""
    return _redis is not None


async def close_redis() -> None:
    """Close the client and clear the module reference. Idempotent."""
    global _redis
    if _redis is None:
        return

    client = _redis
    try:
        await client.aclose()
        logger.info("Redis connection closed successfully.")
    except Exception:
        logger.exception("Redis shutdown error.")
    finally:
        _redis = None


async def reset_redis() -> None:
    """Close then re-create the client. Used by tests."""
    await close_redis()
    logger.info("Redis client reset completed.")


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------

async def ping_redis() -> bool:
    """Round-trip PING. Never raises."""
    try:
        result = await get_redis().ping()
        if result:
            logger.info("Redis PING successful.")
            return True
        logger.warning("Redis PING returned False.")
        return False

    except (RedisError, RuntimeError) as exc:
        logger.error("Redis ping failed: %s", exc)
        return False

    except Exception:
        logger.exception("Unexpected Redis health check error.")
        return False


async def redis_is_healthy() -> bool:
    """Alias of `ping_redis()`, kept for compatibility."""
    return await ping_redis()


async def redis_available() -> bool:
    """True when a client exists and responds to PING."""
    if _redis is None:
        return False
    return await ping_redis()


# ---------------------------------------------------------------------------
# Diagnostics
# ---------------------------------------------------------------------------

def get_pool_stats() -> dict:
    """Snapshot of the connection pool. Returns {} when not initialised."""
    if _redis is None:
        return {}

    pool = getattr(_redis, "connection_pool", None)
    if pool is None:
        return {}

    try:
        return {
            "max_connections": getattr(pool, "max_connections", None),
            "created_connections": getattr(pool, "_created_connections", None),
            "available_connections": len(
                getattr(pool, "_available_connections", []) or []
            ),
            "in_use_connections": len(
                getattr(pool, "_in_use_connections", []) or []
            ),
        }
    except Exception:
        logger.exception("Failed to read Redis pool stats.")
        return {}