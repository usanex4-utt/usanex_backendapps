from __future__ import annotations
import asyncio
import logging
from datetime import datetime, timezone
from fastapi import (
    APIRouter,
)
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session
from ...database.database import SessionLocal
from ...database.models import User
from ...database.couple_models import (
    CouplePresence,
    utcnow,
)
from ...routes.auth import (
    get_valid_session,
)
from ...services.redis import (
    presence_service,
)
from ...services.couple_message_service import (
    mark_message_delivered,
    mark_message_seen,
)


# =========================================================
# OPTIONAL AI MOOD MODEL
# =========================================================

_MOOD_MODEL_AVAILABLE = False


try:
    from ...ml.mood_model import (
        MoodClassifier,
        tokenize,
    )

    _MOOD_MODEL_AVAILABLE = True

except Exception as exc:
    logging.warning(
        "AI Mood Model could not be loaded: %s",
        exc,
    )

    class MoodClassifier:
        pass

    def tokenize(text: str):
        return set()


# =========================================================
# ROUTER
# =========================================================

router = APIRouter(tags=["Couple Realtime"])


logger = logging.getLogger(__package__)


# =========================================================
# CONSTANTS
# =========================================================

MAX_MESSAGE_LENGTH = 4000


HEARTBEAT_TIMEOUT_SECONDS = 75


HEARTBEAT_CHECK_INTERVAL_SECONDS = 15


MOOD_TTL_SECONDS = 86400


ALLOWED_MOODS = {
    "romantic",
    "deep_love",
    "happy",
    "funny",
    "sad",
    "emotional",
    "angry",
    "frustrated",
    "caring",
    "comfort",
    "flirty",
    "passionate",
    "good_night",
    "good_morning",
    "memory",
    "celebration",
    "birthday",
    "future_marriage",
    "missing_you",
    "apology",
    "appreciation",
    "game",
    "photo_memory",
    "serious_talk",
    "deep_conversation",
    "calm",
}


# =========================================================
# MOOD STATE
# =========================================================

_room_moods: dict[int, str] = {}


_mood_ai: MoodClassifier | None = None


_mood_ai_disabled = not _MOOD_MODEL_AVAILABLE


# =========================================================
# DATE HELPERS
# =========================================================


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def to_utc_iso(value):
    if value is None:
        return None

    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    else:
        value = value.astimezone(timezone.utc)

    return value.isoformat()


# =========================================================
# DATABASE HELPERS
# =========================================================


def get_user(db: Session, user_id: int):
    return db.query(User).filter(User.id == user_id).first()


def get_user_by_public_id(db: Session, public_user_id: str):
    if not public_user_id:
        return None

    return db.query(User).filter(User.user_id == public_user_id).first()


def _mark_delivered_sync(message_id: int, receiver_id: int):
    session = SessionLocal()
    try:
        return mark_message_delivered(session, message_id, receiver_id)
    finally:
        session.close()


def _mark_seen_sync(message_id: int, receiver_id: int):
    session = SessionLocal()
    try:
        return mark_message_seen(session, message_id, receiver_id)
    finally:
        session.close()


# =========================================================
# AUTH
# =========================================================


async def _authenticate_ws(
    db: Session,
    session_token: str,
):
    """Return User or None. Uses the same session path as HTTP routes."""
    if not session_token:
        return None

    try:
        session = await get_valid_session(db, session_token)
    except Exception:
        logger.exception("get_valid_session failed in couple WS")
        return None

    if session is None:
        return None

    # get_valid_session returns a small dict on both Redis and DB paths.
    user_id = session.get("user_id") if isinstance(session, dict) else session.user_id
    user = await run_in_threadpool(
        lambda: db.query(User).filter(User.id == user_id).first()
    )

    if user is None:
        return None

    if not getattr(user, "is_active", True):
        return None

    return user


# =========================================================
# PRESENCE DATABASE HELPERS
# =========================================================


def get_or_create_presence(db: Session, user_id: int):
    presence = (
        db.query(CouplePresence).filter(CouplePresence.user_id == user_id).first()
    )

    if presence is not None:
        return presence

    presence = CouplePresence(user_id=user_id, is_online=False)
    db.add(presence)

    try:
        db.commit()
        db.refresh(presence)
        return presence
    except Exception:
        db.rollback()
        logger.exception("Could not create presence for user %s", user_id)
        return (
            db.query(CouplePresence).filter(CouplePresence.user_id == user_id).first()
        )


def save_user_online(db: Session, user_id: int, room_id: int):
    presence = get_or_create_presence(db, user_id)
    if presence is None:
        return

    try:
        presence.is_online = True
        presence.last_online_at = utcnow()
        presence.current_room_id = room_id
        presence.updated_at = utcnow()
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Failed to save user online status: %s", user_id)


def save_user_offline(db: Session, user_id: int):
    presence = get_or_create_presence(db, user_id)
    if presence is None:
        return

    try:
        presence.is_online = False
        presence.last_seen_at = utcnow()
        presence.current_room_id = None
        presence.updated_at = utcnow()
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Failed to save user offline status: %s", user_id)


async def get_presence_payload(db: Session, user_id: int):
    presence = (
        db.query(CouplePresence).filter(CouplePresence.user_id == user_id).first()
    )

    try:
        is_online = await presence_service.is_online(user_id)
    except Exception:
        logger.warning(
            "Redis presence lookup failed for user %s",
            user_id,
            exc_info=True,
        )
        is_online = bool(presence and presence.is_online)

    if is_online:
        return {"is_online": True, "last_seen": None}

    return {
        "is_online": False,
        "last_seen": (to_utc_iso(presence.last_seen_at) if presence else None),
    }


# =========================================================
# MOOD AI
# =========================================================


def _get_mood_ai():
    global _mood_ai
    global _mood_ai_disabled

    if _mood_ai_disabled:
        return None

    if _mood_ai is not None:
        return _mood_ai

    try:
        _mood_ai = MoodClassifier()
        logger.info("Couple WS mood model loaded")
        return _mood_ai
    except Exception as exc:
        logger.warning(
            "Could not instantiate MoodClassifier: %s",
            exc,
        )
        _mood_ai_disabled = True
        return None


async def _predict_mood_async(text: str) -> str | None:
    ai = _get_mood_ai()
    if ai is None:
        return None

    try:
        return await asyncio.to_thread(ai.predict, text)
    except Exception:
        logger.exception("mood prediction failed")
        return None
