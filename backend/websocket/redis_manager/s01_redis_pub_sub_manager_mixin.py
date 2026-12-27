from __future__ import annotations
import asyncio
import json
import logging
from backend.core.redis_client import get_redis_cloud


logger = logging.getLogger(__package__)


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


class RedisPubSubManagerMixin:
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
                logger.exception("[Redis Cloud] Listener shutdown error")

            finally:
                self._listen_task = None

        logger.info("[Redis Cloud] WebSocket listener stopped")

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

                raise ConnectionError("Redis Cloud listener stopped unexpectedly")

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

        logger.info("[Redis Cloud] Listener supervisor exited")

    # -----------------------------------------------------
    # SUBSCRIBE LOOP
    # -----------------------------------------------------

    async def _listen_loop(self) -> None:
        """Subscribe using the Redis Cloud client."""

        r = get_redis_cloud()

        self.pubsub = r.pubsub(ignore_subscribe_messages=True)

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

                    logger.debug("[Redis Cloud] PubSub connection closed")

                except asyncio.CancelledError:
                    raise

                except Exception:
                    logger.exception("[Redis Cloud] PubSub cleanup failed")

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
                raise ValueError("Redis message must be a JSON object")

        except (
            json.JSONDecodeError,
            UnicodeDecodeError,
            TypeError,
            ValueError,
        ):
            logger.warning("[Redis Cloud] Invalid Pub/Sub message received")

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
