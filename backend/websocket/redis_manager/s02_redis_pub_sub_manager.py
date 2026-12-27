from __future__ import annotations
import asyncio
import json
from typing import Awaitable, Callable, Optional
from redis.exceptions import RedisError
from redis.exceptions import TimeoutError as RedisTimeoutError
from backend.core.redis_client import get_redis_cloud
from .s01_redis_pub_sub_manager_mixin import (
    CHANNEL,
    MAX_PUBLISH_RETRIES,
    PUBLISH_TIMEOUT_SECONDS,
    RedisPubSubManagerMixin,
    logger,
)


class RedisPubSubManager(RedisPubSubManagerMixin):
    """
    One-per-process Redis Cloud Pub/Sub manager.

    Responsibilities:
        - Publish cross-worker WebSocket messages.
        - Subscribe to the shared broadcast channel.
        - Dispatch messages to registered callbacks.
        - Reconnect automatically after connection failures.
    """

    def __init__(self) -> None:
        self.channel = CHANNEL
        self.pubsub = None

        self._listen_task: Optional[asyncio.Task] = None

        self._callbacks: dict[str, Callable[[dict], Awaitable[None]]] = {}

        self._running = False
        self._stopping = False

    # -----------------------------------------------------
    # CALLBACK REGISTRATION
    # -----------------------------------------------------

    def register(
        self,
        scope: str,
        callback: Callable[[dict], Awaitable[None]],
    ) -> None:

        if not scope:
            raise ValueError("Redis callback scope is required")

        if not callable(callback):
            raise TypeError("Redis callback must be callable")

        self._callbacks[scope] = callback

        logger.info(
            "[Redis Cloud] WS callback registered: %s",
            scope,
        )

    def unregister(self, scope: str) -> None:

        self._callbacks.pop(scope, None)

        logger.info(
            "[Redis Cloud] WS callback unregistered: %s",
            scope,
        )

    def set_callback(
        self,
        callback: Callable[[dict], Awaitable[None]],
    ) -> None:

        self.register("broadcast", callback)

    # -----------------------------------------------------
    # PUBLISH
    # -----------------------------------------------------

    async def publish(
        self,
        message: dict,
        scope: str = "broadcast",
    ) -> bool:
        """
        Publish a WebSocket message using Redis Cloud.

        Timeout:
            No retry because PUBLISH may already have succeeded.

        Redis connection errors:
            Retry with bounded exponential backoff.
        """

        if not isinstance(message, dict):
            logger.error("[Redis Cloud] Publish rejected: message must be a dict")
            return False

        if not scope:
            scope = "broadcast"

        try:
            r = get_redis_cloud()

        except Exception:
            logger.exception(
                "[Redis Cloud] Client unavailable: scope=%s",
                scope,
            )
            return False

        payload = dict(message)
        payload["scope"] = scope

        try:
            serialized = json.dumps(
                payload,
                ensure_ascii=False,
                default=str,
            )

        except (TypeError, ValueError):
            logger.exception(
                "[Redis Cloud] Payload serialization failed: %s",
                scope,
            )
            return False

        for attempt in range(MAX_PUBLISH_RETRIES + 1):
            try:
                await asyncio.wait_for(
                    r.publish(
                        self.channel,
                        serialized,
                    ),
                    timeout=PUBLISH_TIMEOUT_SECONDS,
                )

                return True

            except asyncio.CancelledError:
                raise

            except (
                RedisTimeoutError,
                asyncio.TimeoutError,
                TimeoutError,
            ):
                logger.warning(
                    "[Redis Cloud] Publish timeout: scope=%s attempt=%s. Not retrying.",
                    scope,
                    attempt + 1,
                )

                return False

            except RedisError as exc:
                if attempt >= MAX_PUBLISH_RETRIES:
                    logger.error(
                        "[Redis Cloud] Publish failed: scope=%s error=%s",
                        scope,
                        exc,
                    )

                    return False

                delay = min(
                    0.5 * (2**attempt),
                    3.0,
                )

                logger.warning(
                    "[Redis Cloud] Publish connection error: "
                    "scope=%s attempt=%s retry_in=%.1fs error=%s",
                    scope,
                    attempt + 1,
                    delay,
                    exc,
                )

                await asyncio.sleep(delay)

            except Exception:
                logger.exception(
                    "[Redis Cloud] Unexpected publish error: %s",
                    scope,
                )

                return False

        return False

    # -----------------------------------------------------
    # START
    # -----------------------------------------------------

    async def start(self) -> None:
        """Start subscriber loop. Safe to call more than once."""

        if self._listen_task is not None and not self._listen_task.done():
            logger.debug("[Redis Cloud] Listener already running")
            return

        self._running = True
        self._stopping = False

        self._listen_task = asyncio.create_task(
            self._listen_forever(),
            name="usanex-redis-cloud-listener",
        )

        logger.info("[Redis Cloud] WebSocket listener started")

    # -----------------------------------------------------
    # STOP
    # -----------------------------------------------------


redis_ws_manager = RedisPubSubManager()
