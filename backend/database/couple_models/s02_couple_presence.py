from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    Text,
)
from ..database import Base
from .s01_utcnow import utcnow


# =========================================================
# COUPLE PRESENCE
# =========================================================


class CouplePresence(Base):
    __tablename__ = "couple_presence"

    id = Column(
        Integer,
        primary_key=True,
        index=True,
    )

    user_id = Column(
        Integer,
        nullable=False,
        unique=True,
        index=True,
    )

    is_online = Column(
        Boolean,
        default=False,
        nullable=False,
    )

    last_seen_at = Column(
        DateTime,
        nullable=True,
    )

    last_online_at = Column(
        DateTime,
        nullable=True,
    )

    current_room_id = Column(
        Integer,
        nullable=True,
        index=True,
    )

    updated_at = Column(
        DateTime,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )


# =========================================================
# COUPLE MEMORY
# =========================================================


class CoupleMemory(Base):
    __tablename__ = "couple_memories"

    id = Column(
        Integer,
        primary_key=True,
        index=True,
    )

    room_id = Column(
        Integer,
        nullable=False,
        index=True,
    )

    created_by_user_id = Column(
        Integer,
        nullable=False,
        index=True,
    )

    memory_type = Column(
        String(50),
        nullable=False,
        default="general",
    )

    title = Column(
        String(255),
        nullable=True,
    )

    content = Column(
        Text,
        nullable=False,
    )

    importance = Column(
        Float,
        default=0.5,
        nullable=False,
    )

    ai_generated = Column(
        Boolean,
        default=False,
        nullable=False,
    )

    is_active = Column(
        Boolean,
        default=True,
        nullable=False,
    )

    created_at = Column(
        DateTime,
        nullable=False,
        default=utcnow,
    )

    updated_at = Column(
        DateTime,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )

    __table_args__ = (
        Index(
            "ix_couple_memory_room_active",
            "room_id",
            "is_active",
        ),
    )


# =========================================================
# COUPLE AI EVENT
# =========================================================


class CoupleAIEvent(Base):
    __tablename__ = "couple_ai_events"

    id = Column(
        Integer,
        primary_key=True,
        index=True,
    )

    room_id = Column(
        Integer,
        nullable=False,
        index=True,
    )

    message_id = Column(
        Integer,
        nullable=True,
        index=True,
    )

    user_id = Column(
        Integer,
        nullable=False,
        index=True,
    )

    # -----------------------------------------------------
    # AI analysis
    # -----------------------------------------------------

    mode = Column(
        String(50),
        nullable=True,
    )

    secondary_mode = Column(
        String(50),
        nullable=True,
    )

    emotion = Column(
        String(50),
        nullable=True,
    )

    intent = Column(
        String(50),
        nullable=True,
    )

    intensity = Column(
        Float,
        nullable=True,
    )

    # -----------------------------------------------------
    # UI decision
    # -----------------------------------------------------

    theme = Column(
        String(50),
        nullable=True,
    )

    animation = Column(
        String(50),
        nullable=True,
    )

    response_style = Column(
        String(50),
        nullable=True,
    )

    # -----------------------------------------------------
    # AI response
    # -----------------------------------------------------

    ai_response = Column(
        Text,
        nullable=True,
    )

    # -----------------------------------------------------
    # Provider metadata
    # -----------------------------------------------------

    provider = Column(
        String(50),
        nullable=True,
    )

    model = Column(
        String(100),
        nullable=True,
    )

    processing_time_ms = Column(
        Integer,
        nullable=True,
    )

    # -----------------------------------------------------
    # Result
    # -----------------------------------------------------

    success = Column(
        Boolean,
        default=True,
        nullable=False,
    )

    error_message = Column(
        Text,
        nullable=True,
    )

    # -----------------------------------------------------
    # Timestamp
    # -----------------------------------------------------

    created_at = Column(
        DateTime,
        nullable=False,
        default=utcnow,
        index=True,
    )

    __table_args__ = (
        Index(
            "ix_couple_ai_event_room_created",
            "room_id",
            "created_at",
        ),
        Index(
            "ix_couple_ai_event_message",
            "message_id",
        ),
        Index(
            "ix_couple_ai_event_user_created",
            "user_id",
            "created_at",
        ),
    )
