from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    CheckConstraint,
)
from ..database import Base
from .s01_utcnow import utcnow


# =========================================================
# REEL AREA ANALYTICS
# =========================================================


class ReelAreaAnalytics(Base):
    __tablename__ = "reel_area_analytics"

    id = Column(Integer, primary_key=True, index=True)

    reel_id = Column(
        Integer,
        index=True,
        nullable=False,
    )

    country = Column(
        String(100),
        index=True,
        nullable=True,
    )

    state = Column(
        String(100),
        index=True,
        nullable=True,
    )

    city = Column(
        String(100),
        index=True,
        nullable=True,
    )

    category = Column(
        String(100),
        index=True,
        nullable=True,
    )

    views = Column(
        BigInteger,
        default=0,
        nullable=False,
    )

    completed_views = Column(
        BigInteger,
        default=0,
        nullable=False,
    )

    total_watch_seconds = Column(
        Float,
        default=0,
        nullable=False,
    )

    average_watch_percentage = Column(
        Float,
        default=0,
        nullable=False,
    )

    one_star = Column(
        BigInteger,
        default=0,
        nullable=False,
    )

    two_star = Column(
        BigInteger,
        default=0,
        nullable=False,
    )

    three_star = Column(
        BigInteger,
        default=0,
        nullable=False,
    )

    saves = Column(
        BigInteger,
        default=0,
        nullable=False,
    )

    shares = Column(
        BigInteger,
        default=0,
        nullable=False,
    )

    downloads = Column(
        BigInteger,
        default=0,
        nullable=False,
    )

    interested = Column(
        BigInteger,
        default=0,
        nullable=False,
    )

    not_interested = Column(
        BigInteger,
        default=0,
        nullable=False,
    )

    updated_at = Column(
        DateTime,
        index=True,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )

    __table_args__ = (
        UniqueConstraint(
            "reel_id",
            "country",
            "state",
            "city",
            name="uq_reel_area_analytics",
        ),
        Index(
            "ix_reel_area_location",
            "country",
            "state",
            "city",
        ),
    )


# =========================================================
# CHAT MESSAGE
# =========================================================


class ChatMessage(Base):
    __tablename__ = "chat_messages"

    id = Column(
        Integer,
        primary_key=True,
        index=True,
    )

    sender_id = Column(
        Integer,
        index=True,
        nullable=False,
    )

    receiver_id = Column(
        Integer,
        index=True,
        nullable=False,
    )

    content = Column(
        Text,
        nullable=True,
    )

    media_url = Column(
        String(1000),
        nullable=True,
    )

    media_type = Column(
        String(30),
        nullable=True,
    )

    # Stable client-generated ID used for idempotent message delivery.
    client_message_id = Column(
        String(128),
        nullable=True,
    )

    reply_to_message_id = Column(
        Integer,
        nullable=True,
        index=True,
    )

    is_read = Column(
        Integer,
        default=0,
        nullable=False,
    )
    is_delivered = Column(
        Integer,
        default=0,
        nullable=False,
    )

    is_deleted = Column(
        Integer,
        default=0,
        nullable=False,
    )
    is_edited = Column(
        Integer,
        default=0,
        nullable=False,
    )

    created_at = Column(
        DateTime,
        index=True,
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
        CheckConstraint(
            "sender_id <> receiver_id",
            name="ck_chat_different_users",
        ),
        Index(
            "ix_chat_sender_receiver_created",
            "sender_id",
            "receiver_id",
            "created_at",
        ),
        Index(
            "ix_chat_receiver_sender_created",
            "receiver_id",
            "sender_id",
            "created_at",
        ),
    )


class ChatPinnedMessage(Base):
    __tablename__ = "chat_pinned_messages"

    id = Column(Integer, primary_key=True, index=True)
    message_id = Column(Integer, unique=True, index=True, nullable=False)
    pinned_by = Column(Integer, index=True, nullable=False)
    pinned_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (Index("ix_chat_pinned_by_time", "pinned_by", "pinned_at"),)


class UserDeviceToken(Base):
    __tablename__ = "user_device_tokens"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, index=True, nullable=False)
    fcm_token = Column(String(512), unique=True, nullable=False, index=True)
    device_type = Column(
        String(20), nullable=False, default="web"
    )  # "web", "android", "ios"
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        UniqueConstraint("user_id", "fcm_token", name="uq_user_fcm_token"),
        Index("ix_device_tokens_user", "user_id"),
    )


# =========================================================


# =========================================================
# POST MEDIA / LIKES / COMMENTS
# New tables keep the existing posts table and old posts intact.
# =========================================================


class PostMedia(Base):
    __tablename__ = "post_media"

    id = Column(Integer, primary_key=True, index=True)
    post_id = Column(Integer, index=True, nullable=False)
    media_url = Column(String(2000), nullable=False)
    media_type = Column(String(30), nullable=False, default="image")
    file_key = Column(String(500), nullable=True)
    position = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (Index("ix_post_media_post_position", "post_id", "position"),)


class PostLike(Base):
    __tablename__ = "post_likes"

    id = Column(Integer, primary_key=True, index=True)
    post_id = Column(Integer, index=True, nullable=False)
    user_id = Column(Integer, index=True, nullable=False)
    created_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        UniqueConstraint("post_id", "user_id", name="uq_post_like_user"),
        Index("ix_post_likes_post_created", "post_id", "created_at"),
    )
