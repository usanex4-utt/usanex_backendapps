from __future__ import annotations
import asyncio
from datetime import datetime, timezone
from fastapi import (
    HTTPException,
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
from .s01_get_db import (
    SESSION_COOKIE_NAME,
    WS_CLOSE_FORBIDDEN,
    WS_CLOSE_NOT_FOUND,
    WS_CLOSE_UNAUTHORIZED,
    find_user,
    logger,
    require_connected,
    router,
    utc_now,
)
from .s04_send_message import (
    _last_seen_value,
    _presence_heartbeat,
    _update_ws_message_receipt,
)


# ========================================================
# CHAT PRESENCE / TYPING WEBSOCKET
# ========================================================


@router.websocket("/ws/{partner_user_id}")
async def chat_presence_websocket(
    websocket: WebSocket,
    partner_user_id: str,
):
    """
    Per-conversation WS: presence, typing, delivered, read.

    Auth via cookie or `?token=`. Close codes:
        4401 missing/invalid session
        4403 not connected (chat not permitted)
        4404 partner missing/inactive
    """
    db = SessionLocal()
    current_user = None
    partner = None
    registered = False
    heartbeat_task = None

    try:
        # ---------------------------------------------
        # Auth
        # ---------------------------------------------
        session_token = websocket.cookies.get(SESSION_COOKIE_NAME)
        if not session_token:
            session_token = websocket.query_params.get("token")

        if not session_token:
            logger.warning("Chat WS auth failed: missing session token")
            await websocket.close(code=WS_CLOSE_UNAUTHORIZED)
            return

        # Redis is only a session cache. If it is unavailable, continue
        # with the authoritative UserSession database lookup below.
        try:
            cached = await session_service.get_session(session_token)
        except Exception:
            logger.exception(
                "Chat WS Redis session lookup failed; falling back to database"
            )
            cached = None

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
            if session is None or not session.is_active:
                logger.warning("Chat WS auth rejected: session missing or inactive")
                await websocket.close(code=WS_CLOSE_UNAUTHORIZED)
                return

            if session.expires_at is None:
                logger.warning("Chat WS auth rejected: session expiry missing")
                await websocket.close(code=WS_CLOSE_UNAUTHORIZED)
                return

            expires_at = session.expires_at
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)

            if datetime.now(timezone.utc) >= expires_at:
                logger.warning("Chat WS auth rejected: session expired")
                await websocket.close(code=WS_CLOSE_UNAUTHORIZED)
                return

            current_user = db.query(User).filter(User.id == session.user_id).first()
            if current_user is None or not getattr(current_user, "is_active", True):
                await websocket.close(code=WS_CLOSE_UNAUTHORIZED)
                return

            # Redis cache warming is optional; the database session above
            # has already been validated. Do not fail the WebSocket handshake
            # if Redis is temporarily unavailable.
            try:
                await session_service.cache_session(
                    session_token, current_user.id, expires_at
                )
            except Exception:
                logger.exception(
                    "Chat WS Redis cache write failed; continuing with database auth"
                )

        # ---------------------------------------------
        # Partner + connection
        # ---------------------------------------------
        partner = find_user(db, partner_user_id)
        if partner is None or not partner.is_active:
            logger.warning(
                "Chat WS rejected: partner missing/inactive (partner_user_id=%s)",
                partner_user_id,
            )
            await websocket.close(code=WS_CLOSE_NOT_FOUND)
            return

        try:
            require_connected(db, current_user.id, partner.id)
        except HTTPException:
            logger.warning(
                "Chat WS rejected: users are not connected (user_id=%s, partner_id=%s)",
                current_user.id,
                partner.id,
            )
            await websocket.close(code=WS_CLOSE_FORBIDDEN)
            return

        partner_id = partner.id
        partner_last_seen = _last_seen_value(partner)

        # Release the authentication DB connection before the long-lived socket loop.
        db.close()

        # ---------------------------------------------
        # Connect
        # ---------------------------------------------
        await websocket.accept()
        await chat_manager.connect(current_user.id, websocket)
        registered = True

        await presence_service.set_online(current_user.id)
        heartbeat_task = asyncio.create_task(
            _presence_heartbeat(current_user.id),
            name=f"chat-presence-{current_user.id}",
        )

        partner_online = await presence_service.is_online(partner_id)

        await websocket.send_json(
            {
                "type": "presence",
                "user_id": partner_id,
                "online": partner_online,
                "last_seen": None if partner_online else partner_last_seen,
            }
        )

        await chat_manager.send_presence(
            receiver_id=partner_id,
            user_id=current_user.id,
            is_online=True,
            last_seen=None,
        )

        # ---------------------------------------------
        # Event loop
        # ---------------------------------------------
        while True:
            payload = await websocket.receive_json()
            if not isinstance(payload, dict):
                continue

            event_type = payload.get("type")

            if event_type == "typing":
                await chat_manager.send_typing(
                    sender_id=current_user.id,
                    receiver_id=partner_id,
                    is_typing=(payload.get("typing") is True),
                )

            elif event_type == "ping":
                await presence_service.set_online(current_user.id)
                try:
                    await websocket.send_json({"type": "pong"})
                except Exception:
                    pass

            elif event_type == "delivered":
                message_id = payload.get("message_id")
                if not isinstance(message_id, int) or isinstance(message_id, bool):
                    continue

                receipt = _update_ws_message_receipt(
                    message_id,
                    current_user.id,
                    "delivered",
                    sender_id=partner_id,
                )
                if receipt:
                    sender_id, updated_message_id = receipt
                    await chat_manager.send_to_user(
                        sender_id,
                        {"type": "delivered", "message_id": updated_message_id},
                    )

            elif event_type == "read":
                message_id = payload.get("message_id")
                if not isinstance(message_id, int) or isinstance(message_id, bool):
                    continue

                receipt = _update_ws_message_receipt(
                    message_id,
                    current_user.id,
                    "read",
                    sender_id=partner_id,
                )
                if receipt:
                    sender_id, updated_message_id = receipt
                    await chat_manager.send_to_user(
                        sender_id,
                        {"type": "read", "message_id": updated_message_id},
                    )

    except WebSocketDisconnect:
        pass

    except Exception:
        logger.exception("Chat WS error")

    finally:
        if heartbeat_task is not None:
            heartbeat_task.cancel()
            try:
                await heartbeat_task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception("Presence heartbeat shutdown error")

        if registered and current_user is not None:
            try:
                went_offline = await chat_manager.disconnect(current_user.id, websocket)
                if went_offline:
                    last_seen = None
                    try:
                        # Use a fresh session — the outer one may be
                        # mid-failure when we reach here.
                        last_seen_db = SessionLocal()
                        try:
                            user = (
                                last_seen_db.query(User)
                                .filter(User.id == current_user.id)
                                .first()
                            )
                            if user is not None:
                                user.last_seen_at = utc_now()
                                last_seen_db.commit()
                                last_seen = _last_seen_value(user)
                        finally:
                            last_seen_db.close()
                    except Exception:
                        logger.exception("Could not update last seen")

                    if partner is not None:
                        await chat_manager.send_presence(
                            receiver_id=partner.id,
                            user_id=current_user.id,
                            is_online=False,
                            last_seen=last_seen,
                        )
            except Exception:
                logger.exception("Chat WebSocket disconnect cleanup failed")

        db.close()
