from datetime import datetime
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from ..database import Base


# =========================================================
# TIME HELPER
# =========================================================


def utcnow():
    """
    Current UTC time as naive datetime.
    """
    return datetime.utcnow()


# =========================================================
# COUPLE ROOM
# =========================================================


class CoupleRoom(Base):
    __tablename__ = "couple_rooms"

    id = Column(
        Integer,
        primary_key=True,
        index=True,
    )

    user_one_id = Column(
        Integer,
        nullable=False,
        index=True,
    )

    user_two_id = Column(
        Integer,
        nullable=False,
        index=True,
    )

    is_active = Column(
        Boolean,
        default=True,
        nullable=False,
    )

    relationship_started_at = Column(
        DateTime,
        nullable=True,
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
        UniqueConstraint(
            "user_one_id",
            "user_two_id",
            name="uq_couple_room_users",
        ),
        Index(
            "ix_couple_room_user_one_two",
            "user_one_id",
            "user_two_id",
        ),
    )


# =========================================================
# COUPLE MESSAGE
# =========================================================


class CoupleMessage(Base):
    __tablename__ = "couple_messages"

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

    sender_id = Column(
        Integer,
        nullable=False,
        index=True,
    )

    receiver_id = Column(
        Integer,
        nullable=False,
        index=True,
    )

    # -----------------------------------------------------
    # Message content
    # -----------------------------------------------------

    content = Column(
        Text,
        nullable=True,
    )

    # -----------------------------------------------------
    # Media
    # -----------------------------------------------------

    media_url = Column(
        String(1000),
        nullable=True,
    )

    media_type = Column(
        String(30),
        nullable=True,
    )

    # -----------------------------------------------------
    # Message type
    # -----------------------------------------------------

    message_type = Column(
        String(30),
        nullable=False,
        default="text",
    )

    # -----------------------------------------------------
    # Reply
    # -----------------------------------------------------

    reply_to_message_id = Column(
        Integer,
        nullable=True,
        index=True,
    )

    # -----------------------------------------------------
    # Message state
    # -----------------------------------------------------

    is_deleted = Column(
        Boolean,
        default=False,
        nullable=False,
    )

    is_edited = Column(
        Boolean,
        default=False,
        nullable=False,
    )

    # -----------------------------------------------------
    # AI metadata
    # -----------------------------------------------------

    ai_mode = Column(
        String(50),
        nullable=True,
    )

    ai_emotion = Column(
        String(50),
        nullable=True,
    )

    ai_intent = Column(
        String(50),
        nullable=True,
    )

    ai_intensity = Column(
        Float,
        nullable=True,
    )

    ai_theme = Column(
        String(50),
        nullable=True,
    )

    # -----------------------------------------------------
    # Timestamps
    # -----------------------------------------------------

    created_at = Column(
        DateTime,
        nullable=False,
        default=utcnow,
        index=True,
    )

    updated_at = Column(
        DateTime,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )

    __table_args__ = (
        Index(
            "ix_couple_message_room_created",
            "room_id",
            "created_at",
        ),
        Index(
            "ix_couple_message_sender_created",
            "sender_id",
            "created_at",
        ),
        Index(
            "ix_couple_message_receiver_created",
            "receiver_id",
            "created_at",
        ),
    )


# =========================================================
# MESSAGE RECEIPT
# =========================================================


class CoupleMessageReceipt(Base):
    __tablename__ = "couple_message_receipts"

    id = Column(
        Integer,
        primary_key=True,
        index=True,
    )

    message_id = Column(
        Integer,
        nullable=False,
        index=True,
    )

    receiver_id = Column(
        Integer,
        nullable=False,
        index=True,
    )

    # -----------------------------------------------------
    # Delivered
    # -----------------------------------------------------

    delivered = Column(
        Boolean,
        default=False,
        nullable=False,
    )

    delivered_at = Column(
        DateTime,
        nullable=True,
    )

    # -----------------------------------------------------
    # Seen
    # -----------------------------------------------------

    seen = Column(
        Boolean,
        default=False,
        nullable=False,
    )

    seen_at = Column(
        DateTime,
        nullable=True,
    )

    # -----------------------------------------------------
    # Timestamps
    # -----------------------------------------------------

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
        UniqueConstraint(
            "message_id",
            "receiver_id",
            name="uq_couple_message_receipt",
        ),
        Index(
            "ix_couple_receipt_message_receiver",
            "message_id",
            "receiver_id",
        ),
    )
