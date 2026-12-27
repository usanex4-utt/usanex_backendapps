from __future__ import annotations
import asyncio
from datetime import datetime, timezone
from fastapi import (
    WebSocket,
    WebSocketDisconnect,
)
from ...database.database import SessionLocal
from ...database.models import (
    User,
    UserSession,
)
from ...services.redis import (
    presence_service,
    session_service,
)
from ...websocket.chat_manager import chat_manager
from .s01_get_db import SESSION_COOKIE_NAME, WS_CLOSE_UNAUTHORIZED, logger, router
from .s04_send_message import _presence_heartbeat, _update_ws_message_receipt


# ========================================================
# HOME CHAT ACTIVITY WEBSOCKET
# ========================================================


@router.websocket("/home/ws")
async def home_chat_websocket(websocket: WebSocket):
    """
    Home-screen WS: receives chat events for the logged-in user and
    acknowledges delivered messages. Auth via cookie or `?token=`.
    """
    db = SessionLocal()
    current_user = None
    registered = False
    heartbeat_task = None

    try:
        session_token = websocket.cookies.get(SESSION_COOKIE_NAME)
        if not session_token:
            session_token = websocket.query_params.get("token")

        if not session_token:
            await websocket.close(code=WS_CLOSE_UNAUTHORIZED)
            return

        cached = await session_service.get_session(session_token)
        if cached:
            current_user = (
                db.query(User).filter(User.id == cached.get("user_id")).first()
            )
            if current_user is not None and not getattr(
                current_user, "is_active", True
            ):
                current_user = None

        if current_user is None:
            session = (
                db.query(UserSession)
                .filter(UserSession.session_token == session_token)
                .first()
            )
            if session is None or not session.is_active or not session.expires_at:
                await websocket.close(code=WS_CLOSE_UNAUTHORIZED)
                return

            expires_at = session.expires_at
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)

            if datetime.now(timezone.utc) >= expires_at:
                await websocket.close(code=WS_CLOSE_UNAUTHORIZED)
                return

            current_user = db.query(User).filter(User.id == session.user_id).first()
            if current_user is None or not getattr(current_user, "is_active", True):
                await websocket.close(code=WS_CLOSE_UNAUTHORIZED)
                return

            await session_service.cache_session(
                session_token, current_user.id, expires_at
            )

        # Release the authentication DB connection before the long-lived
        # home chat WebSocket loop. The socket does not need this DB session.
        db.close()

        await websocket.accept()
        await chat_manager.connect(current_user.id, websocket)
        registered = True

        await presence_service.set_online(current_user.id)
        heartbeat_task = asyncio.create_task(
            _presence_heartbeat(current_user.id),
            name=f"home-chat-presence-{current_user.id}",
        )

        while True:
            payload = await websocket.receive_json()
            if not isinstance(payload, dict):
                continue

            event_type = payload.get("type")

            if event_type == "ping":
                await websocket.send_json({"type": "pong"})

            elif event_type == "delivered":
                message_id = payload.get("message_id")
                if not isinstance(message_id, int) or isinstance(message_id, bool):
                    continue

                receipt = _update_ws_message_receipt(
                    message_id,
                    current_user.id,
                    "delivered",
                )
                if receipt:
                    sender_id, updated_message_id = receipt
                    await chat_manager.send_to_user(
                        sender_id,
                        {"type": "delivered", "message_id": updated_message_id},
                    )

    except WebSocketDisconnect:
        pass

    except Exception:
        logger.exception("Home Chat WebSocket error")

    finally:
        if heartbeat_task is not None:
            heartbeat_task.cancel()
            try:
                await heartbeat_task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception("Home heartbeat shutdown error")

        if registered and current_user is not None:
            try:
                await chat_manager.disconnect(current_user.id, websocket)
            except Exception:
                logger.exception("Home Chat WebSocket disconnect error")

        db.close()
