
# =========================================================
# USANEX - UPSTASH REDIS WEBSOCKET MANAGER
# Production Hardened Version
# backend/websocket/redis_manager.py
# =========================================================

import asyncio
import json
import logging

from typing import Callable, Awaitable, Optional

from redis.exceptions import RedisError, TimeoutError as RedisTimeoutError

from backend.core.redis_client import get_redis


logger = logging.getLogger(__name__)


# =========================================================
# CONFIGURATION
# =========================================================

PUBLISH_TIMEOUT = 8.0

SUBSCRIBE_TIMEOUT = 10.0

LISTENER_POLL_TIMEOUT = 1.0

INITIAL_RECONNECT_DELAY = 1.0

MAX_RECONNECT_DELAY = 30.0

MAX_PUBLISH_RETRIES = 2


# =========================================================
# REDIS PUBSUB MANAGER
# =========================================================

class RedisPubSubManager:

    def __init__(self):

        self.channel = "usanex:ws:broadcast"

        self.pubsub = None

        self._listen_task: Optional[asyncio.Task] = None

        self._callbacks: dict[
            str,
            Callable[[dict], Awaitable[None]]
        ] = {}

        self._running = False

        self._stopping = False

        self._publish_lock = asyncio.Lock()

    # =====================================================
    # REGISTER CALLBACK
    # =====================================================

    def register(
        self,
        scope: str,
        callback: Callable[[dict], Awaitable[None]]
    ):

        if not scope:
            raise ValueError("Redis callback scope is required")

        if not callable(callback):
            raise TypeError("Redis callback must be callable")

        self._callbacks[scope] = callback

        logger.info(
            "Redis WS callback registered: %s",
            scope
        )

    # =====================================================
    # UNREGISTER CALLBACK
    # =====================================================

    def unregister(self, scope: str):

        self._callbacks.pop(scope, None)

        logger.info(
            "Redis WS callback unregistered: %s",
            scope
        )

    # =====================================================
    # LEGACY CALLBACK SUPPORT
    # =====================================================

    def set_callback(
        self,
        callback: Callable[[dict], Awaitable[None]]
    ):

        self.register("broadcast", callback)

    # =====================================================
    # PUBLISH MESSAGE
    # =====================================================

    async def publish(
        self,
        message: dict,
        scope: str = "broadcast"
    ) -> bool:

        if not isinstance(message, dict):
            logger.error(
                "Redis publish rejected: message must be a dict"
            )
            return False

        if not scope:
            scope = "broadcast"

        # ---------------------------------------------
        # GET SHARED REDIS CLIENT
        # ---------------------------------------------

        try:

            r = get_redis()

            if r is None:
                logger.warning(
                    "Redis unavailable: publish skipped (%s)",
                    scope
                )
                return False

        except Exception:

            logger.exception(
                "Could not obtain Redis client: %s",
                scope
            )

            return False

        # ---------------------------------------------
        # SERIALIZE PAYLOAD
        # ---------------------------------------------

        payload = dict(message)

        payload["scope"] = scope

        try:

            serialized = json.dumps(
                payload,
                ensure_ascii=False,
                default=str
            )

        except (TypeError, ValueError):

            logger.exception(
                "Redis payload serialization failed: %s",
                scope
            )

            return False

        # ---------------------------------------------
        # PUBLISH WITH BOUNDED RETRIES
        # ---------------------------------------------

        # A timeout can happen after Redis has already
        # processed PUBLISH. Retrying may duplicate delivery.
        # Therefore, retry only errors where execution is
        # known not to have reached the command response stage
        # as a best-effort optimization.

        for attempt in range(MAX_PUBLISH_RETRIES + 1):

            try:

                await asyncio.wait_for(
                    r.publish(
                        self.channel,
                        serialized
                    ),
                    timeout=PUBLISH_TIMEOUT
                )

                return True

            except asyncio.CancelledError:

                raise

            except (
                RedisTimeoutError,
                asyncio.TimeoutError,
                TimeoutError
            ):

                logger.warning(
                    "Redis publish timeout: scope=%s attempt=%s. "
                    "Not retrying an ambiguous PUBLISH.",
                    scope,
                    attempt + 1
                )

                return False

            except RedisError as exc:

                if attempt >= MAX_PUBLISH_RETRIES:

                    logger.error(
                        "Redis publish failed: scope=%s error=%s",
                        scope,
                        exc
                    )

                    return False

                delay = min(
                    0.5 * (2 ** attempt),
                    3.0
                )

                logger.warning(
                    "Redis publish connection error: "
                    "scope=%s attempt=%s retry_in=%.1fs error=%s",
                    scope,
                    attempt + 1,
                    delay,
                    exc
                )

                await asyncio.sleep(delay)

            except Exception:

                logger.exception(
                    "Unexpected Redis publish error: %s",
                    scope
                )

                return False

        return False

    # =====================================================
    # START REDIS LISTENER
    # =====================================================

    async def start(self):

        if self._listen_task and not self._listen_task.done():
            logger.debug(
                "Redis listener is already running"
            )
            return

        self._running = True

        self._stopping = False

        self._listen_task = asyncio.create_task(
            self._listen_forever(),
            name="usanex-redis-listener"
        )

        logger.info(
            "Upstash Redis WS listener started"
        )

    # =====================================================
    # AUTOMATIC RECONNECTION
    # =====================================================

    async def _listen_forever(self):

        backoff = INITIAL_RECONNECT_DELAY

        while self._running:

            try:

                await self._listen_loop()

                if not self._running:
                    break

                raise ConnectionError(
                    "Redis listener stopped unexpectedly"
                )

            except asyncio.CancelledError:

                raise

            except Exception:

                logger.exception(
                    "Redis listener disconnected. "
                    "Reconnecting in %.1f seconds.",
                    backoff
                )

                if not self._running:
                    break

                try:

                    await asyncio.sleep(backoff)

                except asyncio.CancelledError:
                    raise

                backoff = min(
                    backoff * 2,
                    MAX_RECONNECT_DELAY
                )

        logger.info(
            "Redis listener loop exited"
        )

    # =====================================================
    # REDIS SUBSCRIBE LOOP
    # =====================================================

    async def _listen_loop(self):

        r = get_redis()

        if r is None:
            raise ConnectionError(
                "Redis client is unavailable"
            )

        # redis-py PubSub automatically uses a dedicated
        # connection from the Redis connection pool.

        self.pubsub = r.pubsub(
            ignore_subscribe_messages=True
        )

        try:

            # -----------------------------------------
            # SUBSCRIBE
            # -----------------------------------------

            await asyncio.wait_for(
                self.pubsub.subscribe(
                    self.channel
                ),
                timeout=SUBSCRIBE_TIMEOUT
            )

            logger.info(
                "Subscribed to Redis channel: %s",
                self.channel
            )

            # -----------------------------------------
            # LISTEN FOR MESSAGES
            # -----------------------------------------

            while self._running:

                message = await self.pubsub.get_message(
                    ignore_subscribe_messages=True,
                    timeout=LISTENER_POLL_TIMEOUT
                )

                if message is None:
                    continue

                if message.get("type") != "message":
                    continue

                # -------------------------------------
                # DECODE MESSAGE
                # -------------------------------------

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
                    ValueError
                ):

                    logger.warning(
                        "Invalid Redis message received"
                    )

                    continue

                # -------------------------------------
                # GET SCOPE
                # -------------------------------------

                scope = data.get(
                    "scope",
                    "broadcast"
                )

                # -------------------------------------
                # GET CALLBACK
                # -------------------------------------

                callback = self._callbacks.get(scope)

                # Legacy fallback:
                # broadcast callback can handle other scopes.

                if callback is None:
                    callback = self._callbacks.get("broadcast")

                if callback is None:
                    logger.debug(
                        "No Redis callback registered for scope: %s",
                        scope
                    )
                    continue

                # -------------------------------------
                # EXECUTE CALLBACK
                # -------------------------------------

                try:

                    await callback(data)

                except asyncio.CancelledError:

                    raise

                except Exception:

                    logger.exception(
                        "Redis WebSocket callback failed: %s",
                        scope
                    )

        finally:

            # -----------------------------------------
            # CLEANUP PUBSUB
            # -----------------------------------------

            current_pubsub = self.pubsub

            self.pubsub = None

            if current_pubsub is not None:

                try:

                    await current_pubsub.aclose()

                    logger.debug(
                        "Redis PubSub connection closed"
                    )

                except asyncio.CancelledError:

                    raise

                except Exception:

                    logger.exception(
                        "Redis PubSub cleanup failed"
                    )

    # =====================================================
    # STOP REDIS LISTENER
    # =====================================================

    async def stop(self):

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
                    "Redis listener shutdown error"
                )

            finally:

                self._listen_task = None

        logger.info(
            "Upstash Redis WS listener stopped"
        )

    # =====================================================
    # STATUS
    # =====================================================

    def is_running(self) -> bool:

        return (
            self._running
            and self._listen_task is not None
            and not self._listen_task.done()
        )


# =========================================================
# GLOBAL INSTANCE
# =========================================================

redis_ws_manager = RedisPubSubManager()

