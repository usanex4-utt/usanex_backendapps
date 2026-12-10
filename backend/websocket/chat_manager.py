"""
Chat WebSocket manager — one user, many sockets.

Unlike the couple manager, a user may hold several chat sockets at once
(multiple tabs, desktop + mobile). Presence is reference-counted at the
global `services.presence` level; this manager increments on `connect`
and decrements only when the *last* socket for a user disappears.
"""

from __future__ import annotations

import logging

from fastapi import WebSocket

from backend.services.presence import add_connection, remove_connection
from .redis_manager import redis_ws_manager

logger = logging.getLogger(__name__)


class ChatConnectionManager:
    def __init__(self) -> None:
        self.active_connections: dict[int, set[WebSocket]] = {}
        redis_ws_manager.register("chat", self._handle_redis_message)

    # ---------------------------------------------------------------------
    # Redis fan-in
    # ---------------------------------------------------------------------

    async def _handle_redis_message(self, data: dict) -> None:
        """Forward a pub/sub payload to every socket for the receiver."""
        receiver_id = data.get("receiver_id")
        if receiver_id is None:
            return

        sockets = list(self.active_connections.get(receiver_id, set()))
        if not sockets:
            return

        payload = data.get("payload")
        if not isinstance(payload, dict):
            return

        for ws in sockets:
            try:
                await ws.send_json(payload)
            except Exception as exc:
                logger.error(
                    "Chat WS send error for user %s: %s", receiver_id, exc
                )
                await self._remove(receiver_id, ws)

    # ---------------------------------------------------------------------
    # Socket bookkeeping
    # ---------------------------------------------------------------------

    async def _remove(self, user_id: int, ws: WebSocket) -> None:
        """
        Drop one socket. Decrements the presence ref-count only when the
        last socket for the user goes away.
        """
        sockets = self.active_connections.get(user_id)
        if not sockets:
            return

        sockets.discard(ws)

        if not sockets:
            self.active_connections.pop(user_id, None)
            await remove_connection(user_id)

    # ---------------------------------------------------------------------
    # Lifecycle
    # ---------------------------------------------------------------------

    async def connect(self, user_id: int, websocket: WebSocket) -> bool:
        """
        Attach a socket. Returns True when this is the user's first
        connection (0 -> 1 presence transition).
        """
        self.active_connections.setdefault(user_id, set()).add(websocket)
        return await add_connection(user_id)

    async def disconnect(self, user_id: int, websocket: WebSocket) -> bool:
        """
        Detach a socket.

        Returns True when the user has no remaining sockets — a signal
        that the caller may want to broadcast "offline".
        """
        await self._remove(user_id, websocket)
        return user_id not in self.active_connections

    def is_online(self, user_id: int) -> bool:
        """Whether this worker holds at least one socket for the user."""
        return user_id in self.active_connections

    # ---------------------------------------------------------------------
    # Delivery helpers
    # ---------------------------------------------------------------------

    async def send_presence(
        self,
        receiver_id: int,
        user_id: int,
        is_online: bool,
        last_seen: str | None = None,
    ) -> bool:
        return await self.send_to_user(
            receiver_id,
            {
                "type": "presence",
                "user_id": user_id,
                "online": is_online,
                "last_seen": last_seen,
            },
        )

    async def send_typing(
        self,
        sender_id: int,
        receiver_id: int,
        is_typing: bool,
    ) -> bool:
        return await self.send_to_user(
            receiver_id,
            {
                "type": "typing",
                "user_id": sender_id,
                "typing": is_typing,
            },
        )

    async def send_to_user(self, user_id: int, event: dict) -> bool:
        """
        Publish via Redis. Returns True only if *this* worker also holds
        a socket for the user (best-effort "delivered locally" hint).

        If Redis publish fails, falls back to direct socket sends on this
        worker so a broken pub/sub does not break single-worker delivery.
        """
        local = user_id in self.active_connections

        try:
            await redis_ws_manager.publish(
                {"receiver_id": user_id, "payload": event},
                scope="chat",
            )
        except Exception as exc:
            logger.error("Chat Redis publish failed: %s", exc)
            for ws in list(self.active_connections.get(user_id, set())):
                try:
                    await ws.send_json(event)
                except Exception:
                    pass

        return local


chat_manager = ChatConnectionManager()