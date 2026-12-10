"""
Cross-worker WebSocket delivery via Redis pub/sub.

Every worker subscribes to one Redis channel. Callers publish a
`{"receiver_id", "payload", "scope"}` message; each subscriber looks up
the scope's callback and forwards the payload to any socket held by
that worker. This gives us fan-out without coordinating workers.

Connection loss triggers exponential-backoff reconnect. Publishes are
bounded: a timeout is treated as ambiguous (the command may have been
applied) and is *not* retried; only clean connection errors are retried.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Awaitable, Callable, Optional

from redis.exceptions import RedisError
from redis.exceptions import TimeoutError as RedisTimeoutError

from backend.core.redis_client import get_redis

logger = logging.getLogger(__name__)

# Publish tuning
PUBLISH_TIMEOUT_SECONDS = 8.0
MAX_PUBLISH_RETRIES = 2

# Subscribe tuning
SUBSCRIBE_TIMEOUT_SECONDS = 10.0
LISTENER_POLL_TIMEOUT_SECONDS = 1.0

# Reconnect backoff
INITIAL_RECONNECT_DELAY_SECONDS = 1.0
MAX_RECONNECT_DELAY_SECONDS = 30.0

CHANNEL = "usanex:ws:broadcast"


class RedisPubSubManager:
    """
    One-per-process pub/sub bridge.

    Responsibilities:
        - subscribe to `CHANNEL` and dispatch messages to registered
          scope callbacks
        - publish a message to `CHANNEL` (bounded retries)
        - automatically reconnect with backoff if the subscriber drops
    """

    def __init__(self) -> None:
        self.channel = CHANNEL
        self.pubsub = None
        self._listen_task: Optional[asyncio.Task] = None
        self._callbacks: dict[str, Callable[[dict], Awaitable[None]]] = {}
        self._running = False
        self._stopping = False

    # ---------------------------------------------------------------------
    # Callback registration
    # ---------------------------------------------------------------------

    def register(
        self,
        scope: str,
        callback: Callable[[dict], Awaitable[None]],
    ) -> None:
        """Register a coroutine to handle messages for a given scope."""
        if not scope:
            raise ValueError("Redis callback scope is required")

        if not callable(callback):
            raise TypeError("Redis callback must be callable")

        self._callbacks[scope] = callback
        logger.info("Redis WS callback registered: %s", scope)

    def unregister(self, scope: str) -> None:
        """Remove a scope callback. No-op if not registered."""
        self._callbacks.pop(scope, None)
        logger.info("Redis WS callback unregistered: %s", scope)

    def set_callback(
        self,
        callback: Callable[[dict], Awaitable[None]],
    ) -> None:
        """Legacy single-callback registration (scope="broadcast")."""
        self.register("broadcast", callback)

    # ---------------------------------------------------------------------
    # Publish
    # ---------------------------------------------------------------------

    async def publish(self, message: dict, scope: str = "broadcast") -> bool:
        """
        Publish `message` on `CHANNEL` under the given scope.

        Retry policy:
            - Timeout: return False (ambiguous; not retried).
            - RedisError: retry up to MAX_PUBLISH_RETRIES with backoff.
            - Other errors: return False.

        Returns True on success, False otherwise. Never raises.
        """
        if not isinstance(message, dict):
            logger.error("Redis publish rejected: message must be a dict")
            return False

        if not scope:
            scope = "broadcast"

        try:
            r = get_redis()
            if r is None:
                logger.warning("Redis unavailable: publish skipped (%s)", scope)
                return False
        except Exception:
            logger.exception("Could not obtain Redis client: %s", scope)
            return False

        payload = dict(message)
        payload["scope"] = scope

        try:
            serialized = json.dumps(payload, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            logger.exception("Redis payload serialization failed: %s", scope)
            return False

        for attempt in range(MAX_PUBLISH_RETRIES + 1):
            try:
                await asyncio.wait_for(
                    r.publish(self.channel, serialized),
                    timeout=PUBLISH_TIMEOUT_SECONDS,
                )
                return True

            except asyncio.CancelledError:
                raise

            except (RedisTimeoutError, asyncio.TimeoutError, TimeoutError):
                logger.warning(
                    "Redis publish timeout: scope=%s attempt=%s. "
                    "Not retrying an ambiguous PUBLISH.",
                    scope,
                    attempt + 1,
                )
                return False

            except RedisError as exc:
                if attempt >= MAX_PUBLISH_RETRIES:
                    logger.error(
                        "Redis publish failed: scope=%s error=%s", scope, exc
                    )
                    return False

                delay = min(0.5 * (2 ** attempt), 3.0)
                logger.warning(
                    "Redis publish connection error: "
                    "scope=%s attempt=%s retry_in=%.1fs error=%s",
                    scope,
                    attempt + 1,
                    delay,
                    exc,
                )
                await asyncio.sleep(delay)

            except Exception:
                logger.exception("Unexpected Redis publish error: %s", scope)
                return False

        return False

    # ---------------------------------------------------------------------
    # Lifecycle
    # ---------------------------------------------------------------------

    async def start(self) -> None:
        """Start the subscriber loop (idempotent)."""
        if self._listen_task and not self._listen_task.done():
            logger.debug("Redis listener is already running")
            return

        self._running = True
        self._stopping = False
        self._listen_task = asyncio.create_task(
            self._listen_forever(),
            name="usanex-redis-listener",
        )
        logger.info("Upstash Redis WS listener started")

    async def stop(self) -> None:
        """Cancel the subscriber loop and await its exit."""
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
                logger.exception("Redis listener shutdown error")
            finally:
                self._listen_task = None

        logger.info("Upstash Redis WS listener stopped")

    def is_running(self) -> bool:
        return (
            self._running
            and self._listen_task is not None
            and not self._listen_task.done()
        )

    # ---------------------------------------------------------------------
    # Listener loop
    # ---------------------------------------------------------------------

    async def _listen_forever(self) -> None:
        """Supervisor: reconnect on any failure until `stop()` is called."""
        backoff = INITIAL_RECONNECT_DELAY_SECONDS

        while self._running:
            try:
                await self._listen_loop()

                if not self._running:
                    break

                raise ConnectionError("Redis listener stopped unexpectedly")

            except asyncio.CancelledError:
                raise

            except Exception:
                logger.exception(
                    "Redis listener disconnected. Reconnecting in %.1f seconds.",
                    backoff,
                )

                if not self._running:
                    break

                try:
                    await asyncio.sleep(backoff)
                except asyncio.CancelledError:
                    raise

                backoff = min(backoff * 2, MAX_RECONNECT_DELAY_SECONDS)

        logger.info("Redis listener loop exited")

    async def _listen_loop(self) -> None:
        """One subscribe-then-read cycle. Raises to trigger reconnect."""
        r = get_redis()
        if r is None:
            raise ConnectionError("Redis client is unavailable")

        # redis-py PubSub takes a dedicated connection from the pool.
        self.pubsub = r.pubsub(ignore_subscribe_messages=True)

        try:
            await asyncio.wait_for(
                self.pubsub.subscribe(self.channel),
                timeout=SUBSCRIBE_TIMEOUT_SECONDS,
            )
            logger.info("Subscribed to Redis channel: %s", self.channel)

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
                    logger.debug("Redis PubSub connection closed")
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("Redis PubSub cleanup failed")

    async def _dispatch(self, message: dict) -> None:
        """Decode a raw message and invoke the matching scope callback."""
        raw_data = message.get("data")

        try:
            if isinstance(raw_data, bytes):
                raw_data = raw_data.decode("utf-8")
            data = json.loads(raw_data)
            if not isinstance(data, dict):
                raise ValueError("Redis message must be a JSON object")
        except (json.JSONDecodeError, UnicodeDecodeError, TypeError, ValueError):
            logger.warning("Invalid Redis message received")
            return

        scope = data.get("scope", "broadcast")

        callback = self._callbacks.get(scope)
        if callback is None:
            # Legacy fallback: the broadcast handler accepts any scope.
            callback = self._callbacks.get("broadcast")

        if callback is None:
            logger.debug("No Redis callback registered for scope: %s", scope)
            return

        try:
            await callback(data)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Redis WebSocket callback failed: %s", scope)


redis_ws_manager = RedisPubSubManager()