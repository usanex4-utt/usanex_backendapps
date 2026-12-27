from __future__ import annotations
import asyncio
import json
from fastapi import (
    WebSocket,
    WebSocketDisconnect,
)
from ...database.database import SessionLocal
from ...database.models import User
from ...database.couple_models import (
    CouplePresence,
)
from ...routes.auth import (
    SESSION_COOKIE_NAME,
)
from ...services.access_control import (
    can_chat,
    CHAT_BLOCKED_MESSAGE,
)
from ...services.couple_message_service import (
    get_or_create_couple_room,
    get_couple_messages,
    serialize_message,
)
from ...websocket.couple_manager import couple_manager
from .s01_utc_now_iso import (
    HEARTBEAT_CHECK_INTERVAL_SECONDS,
    HEARTBEAT_TIMEOUT_SECONDS,
    _authenticate_ws,
    _mark_seen_sync,
    _room_moods,
    get_presence_payload,
    get_user_by_public_id,
    logger,
    router,
    save_user_offline,
    save_user_online,
    to_utc_iso,
)
from .s02_handle_incoming_message import _handle_incoming_message


# =========================================================
# WEBSOCKET ENDPOINT
# =========================================================


@router.websocket("/ws/couple/{partner_user_id}")
async def couple_realtime(
    websocket: WebSocket,
    partner_user_id: str,
):
    db = SessionLocal()

    current_user: User | None = None
    partner: User | None = None
    room = None
    registered = False
    partner_id: int | None = None

    try:
        # -------------------------------------------------
        # 1. ACCEPT FIRST
        # -------------------------------------------------
        try:
            await websocket.accept()
        except Exception:
            logger.exception("WebSocket accept failed")
            return

        # -------------------------------------------------
        # 2. AUTHENTICATE
        # -------------------------------------------------
        session_token = websocket.cookies.get(SESSION_COOKIE_NAME)
        if not session_token:
            session_token = websocket.query_params.get("token")

        current_user = await _authenticate_ws(db, session_token or "")

        if current_user is None:
            logger.warning(
                "Couple WS auth failed: partner=%s",
                partner_user_id,
            )
            try:
                await websocket.send_json(
                    {
                        "type": "error",
                        "message": "Authentication required",
                    }
                )
            except Exception:
                pass
            await websocket.close(code=4401, reason="Unauthorized")
            return

        # -------------------------------------------------
        # 3. PARTNER LOOKUP
        # -------------------------------------------------
        partner = get_user_by_public_id(db, partner_user_id)

        if partner is None or not getattr(partner, "is_active", True):
            logger.warning(
                "Couple WS partner missing: user=%s partner=%s",
                current_user.id,
                partner_user_id,
            )
            try:
                await websocket.send_json(
                    {
                        "type": "error",
                        "message": "Partner not found",
                    }
                )
            except Exception:
                pass
            await websocket.close(code=4404, reason="Partner not found")
            return

        if partner.id == current_user.id:
            logger.warning(
                "Couple WS blocked self-chat: user=%s",
                current_user.id,
            )
            await websocket.close(code=1008, reason="Cannot chat with yourself")
            return

        partner_id = partner.id

        # -------------------------------------------------
        # 4. ACCESS GATE
        # -------------------------------------------------
        try:
            can_chat_access = can_chat(db, current_user.id, partner_id)
        except Exception:
            logger.exception(
                "can_chat() failed for user=%s partner=%s",
                current_user.id,
                partner_id,
            )
            can_chat_access = False

        if not can_chat_access:
            logger.warning(
                "Couple WS denied: user=%s partner=%s not connected",
                current_user.id,
                partner_id,
            )
            try:
                await websocket.send_json(
                    {
                        "type": "error",
                        "message": CHAT_BLOCKED_MESSAGE,
                    }
                )
            except Exception:
                pass
            await websocket.close(
                code=1008,
                reason="Connection required",
            )
            return

        # -------------------------------------------------
        # 5. REGISTER PRESENCE
        # -------------------------------------------------
        try:
            await couple_manager.connect(websocket, current_user.id)
            registered = True
        except Exception:
            logger.exception("couple_manager.connect failed")
            await websocket.close(code=1011, reason="Server error")
            return

        # -------------------------------------------------
        # 6. ROOM + PRESENCE DB
        # -------------------------------------------------
        try:
            room = await asyncio.to_thread(
                get_or_create_couple_room,
                db,
                current_user.id,
                partner_id,
            )
        except Exception:
            logger.exception("Could not prepare couple room")
            await websocket.close(code=1011, reason="Room setup failed")
            return

        save_user_online(db, current_user.id, room.id)

        # -------------------------------------------------
        # 7. INITIAL PRESENCE + MOOD
        # -------------------------------------------------
        partner_presence = await get_presence_payload(db, partner_id)

        room_mood = _room_moods.get(room.id)
        if room_mood is None:
            room_mood = "calm"
            _room_moods[room.id] = room_mood

        try:
            await websocket.send_json(
                {
                    "type": "connected",
                    "partner_online": partner_presence["is_online"],
                    "partner_last_seen": partner_presence["last_seen"],
                    "mood": room_mood,
                }
            )
        except Exception:
            logger.exception("failed to send connected event")

        # -------------------------------------------------
        # 8. MESSAGE HISTORY
        # -------------------------------------------------
        try:
            history = await get_couple_messages(db, room.id, limit=50)
            await websocket.send_json(
                {
                    "type": "message_history",
                    "messages": [serialize_message(m) for m in history],
                }
            )
        except Exception:
            logger.exception("failed to send message history")

        # -------------------------------------------------
        # 9. NOTIFY PARTNER: we're online
        # -------------------------------------------------
        try:
            await couple_manager.send_presence(
                receiver_id=partner_id,
                user_id=current_user.id,
                is_online=True,
                last_seen=None,
            )
        except Exception:
            pass

        # -------------------------------------------------
        # 10. HEARTBEAT TASK
        # -------------------------------------------------
        async def heartbeat_loop():
            try:
                while True:
                    await asyncio.sleep(HEARTBEAT_CHECK_INTERVAL_SECONDS)

                    age = couple_manager.heartbeat_age(websocket)
                    if age is not None and age > HEARTBEAT_TIMEOUT_SECONDS:
                        logger.warning(
                            "Couple WS heartbeat timeout: user=%s",
                            current_user.id,
                        )
                        try:
                            await websocket.close(
                                code=1001,
                                reason="Heartbeat timeout",
                            )
                        except Exception:
                            pass
                        return

                    try:
                        await couple_manager.touch(
                            websocket,
                            user_id=current_user.id,
                        )
                    except Exception:
                        pass
            except asyncio.CancelledError:
                return
            except Exception:
                logger.exception("heartbeat_loop crashed")

        heartbeat_task = asyncio.create_task(heartbeat_loop())

        # -------------------------------------------------
        # 11. MESSAGE LOOP
        # -------------------------------------------------
        try:
            while True:
                raw = await websocket.receive_text()

                try:
                    payload = json.loads(raw)
                except json.JSONDecodeError:
                    continue

                if not isinstance(payload, dict):
                    continue

                event_type = payload.get("type")

                if event_type == "ping":
                    try:
                        await websocket.send_json({"type": "pong"})
                    except Exception:
                        pass
                    continue

                if event_type in ("typing", "typing_start", "typing_stop"):
                    is_typing = (
                        event_type == "typing_start" or payload.get("typing") is True
                    )
                    try:
                        await couple_manager.send_typing(
                            sender_id=current_user.id,
                            receiver_id=partner_id,
                            is_typing=is_typing,
                        )
                    except Exception:
                        pass
                    continue

                if event_type == "message_read":
                    message_id = payload.get("message_id")
                    if not message_id:
                        continue
                    try:
                        message_id_int = int(message_id)
                    except (TypeError, ValueError):
                        continue

                    try:
                        await asyncio.to_thread(
                            _mark_seen_sync,
                            message_id_int,
                            current_user.id,
                        )
                    except Exception:
                        logger.exception("mark_message_seen failed")

                    try:
                        await couple_manager.send_to_user(
                            partner_id,
                            {
                                "type": "message_receipt",
                                "message_id": message_id_int,
                                "status": "seen",
                            },
                        )
                    except Exception:
                        pass
                    continue

                if event_type == "message":
                    await _handle_incoming_message(
                        websocket=websocket,
                        db=db,
                        current_user=current_user,
                        partner_id=partner_id,
                        room=room,
                        payload=payload,
                    )
                    continue

        finally:
            heartbeat_task.cancel()
            try:
                await heartbeat_task
            except (asyncio.CancelledError, Exception):
                pass

    except WebSocketDisconnect:
        pass
    except Exception:
        logger.exception(
            "Couple WebSocket crashed: user=%s",
            getattr(current_user, "id", None),
        )
        try:
            await websocket.close(code=1011, reason="Server error")
        except Exception:
            pass

    finally:
        if registered and current_user is not None:
            try:
                went_offline = await couple_manager.disconnect(
                    current_user.id,
                    websocket,
                )
            except Exception:
                went_offline = False

            if went_offline:
                try:
                    save_user_offline(db, current_user.id)
                except Exception:
                    pass

                last_seen = None
                try:
                    p = (
                        db.query(CouplePresence)
                        .filter(CouplePresence.user_id == current_user.id)
                        .first()
                    )
                    if p is not None and p.last_seen_at is not None:
                        last_seen = to_utc_iso(p.last_seen_at)
                except Exception:
                    pass

                if partner_id is not None:
                    try:
                        await couple_manager.send_presence(
                            receiver_id=partner_id,
                            user_id=current_user.id,
                            is_online=False,
                            last_seen=last_seen,
                        )
                    except Exception:
                        pass

        try:
            db.close()
        except Exception:
            pass
