
"""
Cross-worker WebSocket delivery via Redis Cloud Pub/Sub.

Every worker subscribes to one Redis Cloud channel.
Publishers send messages to the same channel.

Connection loss triggers exponential-backoff reconnect.
Publish timeouts are treated as ambiguous and are not retried.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Awaitable, Callable, Optional

from redis.exceptions import RedisError
from redis.exceptions import TimeoutError as RedisTimeoutError

from backend.core.redis_client import get_redis_cloud

logger = logging.getLogger(__name__)

# ---------------------------------------------------------
# PUBLISH CONFIGURATION
# ---------------------------------------------------------

PUBLISH_TIMEOUT_SECONDS = 8.0
MAX_PUBLISH_RETRIES = 2

# ---------------------------------------------------------
# SUBSCRIBE CONFIGURATION
# ---------------------------------------------------------

SUBSCRIBE_TIMEOUT_SECONDS = 10.0
LISTENER_POLL_TIMEOUT_SECONDS = 1.0

# ---------------------------------------------------------
# RECONNECT CONFIGURATION
# ---------------------------------------------------------

INITIAL_RECONNECT_DELAY_SECONDS = 1.0
MAX_RECONNECT_DELAY_SECONDS = 30.0

CHANNEL = "usanex:ws:broadcast"


class RedisPubSubManager:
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

        self._callbacks: dict[
            str,
            Callable[[dict], Awaitable[None]]
        ] = {}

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
            logger.error(
                "[Redis Cloud] Publish rejected: message must be a dict"
            )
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
                    "[Redis Cloud] Publish timeout: "
                    "scope=%s attempt=%s. Not retrying.",
                    scope,
                    attempt + 1,
                )

                return False

            except RedisError as exc:

                if attempt >= MAX_PUBLISH_RETRIES:

                    logger.error(
                        "[Redis Cloud] Publish failed: "
                        "scope=%s error=%s",
                        scope,
                        exc,
                    )

                    return False

                delay = min(
                    0.5 * (2 ** attempt),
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

        if (
            self._listen_task is not None
            and not self._listen_task.done()
        ):
            logger.debug(
                "[Redis Cloud] Listener already running"
            )
            return

        self._running = True
        self._stopping = False

        self._listen_task = asyncio.create_task(
            self._listen_forever(),
            name="usanex-redis-cloud-listener",
        )

        logger.info(
            "[Redis Cloud] WebSocket listener started"
        )

    # -----------------------------------------------------
    # STOP
    # -----------------------------------------------------

    async def stop(self) -> None:

        self._running = False
        self._stopping = True

        task = self._listen_task

        if task is not None:

            if not task.done():
                task.cancel()

            try:
                await task

            except asyncio.CancelledError:
                pass

            except Exception:
                logger.exception(
                    "[Redis Cloud] Listener shutdown error"
                )

            finally:
                self._listen_task = None

        logger.info(
            "[Redis Cloud] WebSocket listener stopped"
        )

    # -----------------------------------------------------
    # STATUS
    # -----------------------------------------------------

    def is_running(self) -> bool:

        return (
            self._running
            and self._listen_task is not None
            and not self._listen_task.done()
        )

    # -----------------------------------------------------
    # RECONNECT SUPERVISOR
    # -----------------------------------------------------

    async def _listen_forever(self) -> None:

        backoff = INITIAL_RECONNECT_DELAY_SECONDS

        while self._running:

            try:
                await self._listen_loop()

                if not self._running:
                    break

                raise ConnectionError(
                    "Redis Cloud listener stopped unexpectedly"
                )

            except asyncio.CancelledError:
                raise

            except Exception:

                logger.exception(
                    "[Redis Cloud] Listener disconnected. "
                    "Reconnecting in %.1f seconds.",
                    backoff,
                )

                if not self._running:
                    break

                try:
                    await asyncio.sleep(backoff)

                except asyncio.CancelledError:
                    raise

                backoff = min(
                    backoff * 2,
                    MAX_RECONNECT_DELAY_SECONDS,
                )

        logger.info(
            "[Redis Cloud] Listener supervisor exited"
        )

    # -----------------------------------------------------
    # SUBSCRIBE LOOP
    # -----------------------------------------------------

    async def _listen_loop(self) -> None:
        """Subscribe using the Redis Cloud client."""

        r = get_redis_cloud()

        self.pubsub = r.pubsub(
            ignore_subscribe_messages=True
        )

        try:

            await asyncio.wait_for(
                self.pubsub.subscribe(self.channel),
                timeout=SUBSCRIBE_TIMEOUT_SECONDS,
            )

            logger.info(
                "[Redis Cloud] Subscribed to channel: %s",
                self.channel,
            )

            while self._running:

                message = await self.pubsub.get_message(
                    ignore_subscribe_messages=True,
                    timeout=LISTENER_POLL_TIMEOUT_SECONDS,
                )

                if message is None:
                    continue

                if message.get("type") != "message":
                    continue

                await self._dispatch(message)

        finally:

            current_pubsub = self.pubsub
            self.pubsub = None

            if current_pubsub is not None:

                try:
                    await current_pubsub.aclose()

                    logger.debug(
                        "[Redis Cloud] PubSub connection closed"
                    )

                except asyncio.CancelledError:
                    raise

                except Exception:
                    logger.exception(
                        "[Redis Cloud] PubSub cleanup failed"
                    )

    # -----------------------------------------------------
    # MESSAGE DISPATCH
    # -----------------------------------------------------

    async def _dispatch(self, message: dict) -> None:

        raw_data = message.get("data")

        try:

            if isinstance(raw_data, bytes):
                raw_data = raw_data.decode("utf-8")

            data = json.loads(raw_data)

            if not isinstance(data, dict):
                raise ValueError(
                    "Redis message must be a JSON object"
                )

        except (
            json.JSONDecodeError,
            UnicodeDecodeError,
            TypeError,
            ValueError,
        ):

            logger.warning(
                "[Redis Cloud] Invalid Pub/Sub message received"
            )

            return

        scope = data.get("scope", "broadcast")

        callback = self._callbacks.get(scope)

        if callback is None:
            callback = self._callbacks.get("broadcast")

        if callback is None:

            logger.debug(
                "[Redis Cloud] No callback registered: %s",
                scope,
            )

            return

        try:

            await callback(data)

        except asyncio.CancelledError:
            raise

        except Exception:

            logger.exception(
                "[Redis Cloud] WebSocket callback failed: %s",
                scope,
            )


redis_ws_manager = RedisPubSubManager()
