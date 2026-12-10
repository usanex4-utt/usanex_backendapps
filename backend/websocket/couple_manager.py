"""
Couple WebSocket manager — one user, one active socket.

Last tab wins: opening a new socket closes the previous one and rebinds
the presence ref-count so it never leaks per tab-switch. Heartbeats are
tracked via `_last_activity` for diagnostics; the actual presence TTL
refresh goes through `presence_service.set_online`.
"""

from __future__ import annotations

import logging
import time
from typing import Optional

from fastapi import WebSocket

from backend.services.presence import add_connection, remove_connection
from backend.services.redis import presence_service
from .redis_manager import redis_ws_manager

logger = logging.getLogger(__name__)


class ConnectionManager:
    def __init__(self) -> None:
        self.active_connections: dict[int, WebSocket] = {}
        self._last_activity: dict[WebSocket, float] = {}
        redis_ws_manager.register("couple", self._handle_redis_message)

    # ---------------------------------------------------------------------
    # Redis fan-in
    # ---------------------------------------------------------------------

    async def _handle_redis_message(self, data: dict) -> None:
        receiver_id = data.get("receiver_id")
        if receiver_id is None:
            return

        ws = self.active_connections.get(receiver_id)
        if ws is None:
            return

        payload = data.get("payload")
        if not isinstance(payload, dict):
            return

        try:
            await ws.send_json(payload)
        except Exception as exc:
            logger.error(
                "Couple WS send error for user %s: %s", receiver_id, exc
            )
            self.active_connections.pop(receiver_id, None)
            self._last_activity.pop(ws, None)

            # The broken socket is gone — decrement the ref-count so the
            # user does not stay "online forever".
            try:
                await remove_connection(receiver_id)
            except Exception:
                pass

    # ---------------------------------------------------------------------
    # Lifecycle
    # ---------------------------------------------------------------------

    async def connect(self, websocket: WebSocket, user_id: int) -> None:
        """
        Attach a socket, replacing any previous one for the same user.

        The replaced socket's presence contribution is undone before the
        new socket's contribution is added, keeping the ref-count stable.
        """
        old_ws = self.active_connections.get(user_id)

        if old_ws is not None and old_ws is not websocket:
            self._last_activity.pop(old_ws, None)

            # Undo the ref-count for the socket we're about to replace.
            try:
                await remove_connection(user_id)
            except Exception:
                pass

            # Close the old socket cleanly so it cannot become an orphan.
            try:
                await old_ws.close(code=1000, reason="Replaced by newer tab")
            except Exception:
                pass

        self.active_connections[user_id] = websocket
        await self.touch(websocket, user_id=user_id)
        await add_connection(user_id)

    async def disconnect(
        self,
        user_id: int,
        websocket: WebSocket | None = None,
    ) -> None:
        """
        Detach a socket.

        Passing `websocket=None` disconnects whichever socket is current
        for the user. Passing a specific socket has no effect if it is
        not the current owner (stale sockets must not touch the ref-count,
        because their contribution was already returned during a
        tab-switch).
        """
        current = self.active_connections.get(user_id)

        if current is not None and (websocket is None or current is websocket):
            self.active_connections.pop(user_id, None)
            self._last_activity.pop(current, None)
            await remove_connection(user_id)

        elif websocket is not None:
            # Stale socket — clean the heartbeat entry only.
            self._last_activity.pop(websocket, None)

    # ---------------------------------------------------------------------
    # Heartbeat
    # ---------------------------------------------------------------------

    async def touch(
        self,
        websocket: WebSocket,
        user_id: Optional[int] = None,
    ) -> None:
        """
        Refresh the presence TTL for this socket.

        Pass `user_id` when known (the normal path) to skip the O(n) scan
        of active_connections.
        """
        self._last_activity[websocket] = time.monotonic()

        if user_id is not None:
            try:
                # Direct set_online — do NOT use add_connection (heartbeat
                # must not grow the ref-count).
                await presence_service.set_online(user_id)
            except Exception:
                pass
            return

        for uid, ws in self.active_connections.items():
            if ws is websocket:
                try:
                    await presence_service.set_online(uid)
                except Exception:
                    pass
                break

    def heartbeat_age(self, websocket: WebSocket) -> Optional[float]:
        """Seconds since the last heartbeat, or None if unknown."""
        last = self._last_activity.get(websocket)
        if last is None:
            return None
        return time.monotonic() - last

    # ---------------------------------------------------------------------
    # Presence & events
    # ---------------------------------------------------------------------

    def is_online(self, user_id: int) -> bool:
        return user_id in self.active_connections

    async def send_presence(
        self,
        receiver_id: int,
        user_id: int,
        is_online: bool,
        last_seen: Optional[str] = None,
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

    # ---------------------------------------------------------------------
    # Delivery
    # ---------------------------------------------------------------------

    async def send_to_user(self, user_id: int, event: dict) -> bool:
        """
        Publish to `scope="couple"`. If Redis publish fails, falls back to
        direct socket send on this worker. Never raises.
        """
        local = user_id in self.active_connections

        try:
            await redis_ws_manager.publish(
                {"receiver_id": user_id, "payload": event},
                scope="couple",
            )
        except Exception as exc:
            logger.error(
                "Couple Redis publish failed for user %s: %s", user_id, exc
            )
            ws = self.active_connections.get(user_id)
            if ws is not None:
                try:
                    await ws.send_json(event)
                except Exception:
                    pass

        return local

    async def send_personal_message(self, user_id: int, message: dict) -> bool:
        """Alias for `send_to_user` — matches couple_chat.py call sites."""
        return await self.send_to_user(user_id, message)


couple_manager = ConnectionManager()