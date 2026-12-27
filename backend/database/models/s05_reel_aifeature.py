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
from .s01_utcnow import utcnow


# =========================================================
# REEL AI FEATURES
# =========================================================


class ReelAIFeature(Base):
    __tablename__ = "reel_ai_features"

    id = Column(
        Integer,
        primary_key=True,
        index=True,
    )

    reel_id = Column(
        Integer,
        unique=True,
        index=True,
        nullable=False,
    )

    category = Column(
        String(100),
        index=True,
        nullable=True,
    )

    subcategory = Column(
        String(100),
        index=True,
        nullable=True,
    )

    topics = Column(
        Text,
        nullable=True,
    )

    keywords = Column(
        Text,
        nullable=True,
    )

    detected_objects = Column(
        Text,
        nullable=True,
    )

    detected_scenes = Column(
        Text,
        nullable=True,
    )

    transcript = Column(
        Text,
        nullable=True,
    )

    detected_language = Column(
        String(50),
        nullable=True,
    )

    audio_name = Column(
        String(300),
        nullable=True,
    )

    audio_type = Column(
        String(100),
        nullable=True,
    )

    embedding_reference = Column(
        Text,
        nullable=True,
    )

    embedding_model = Column(
        String(100),
        nullable=True,
    )

    ai_model_version = Column(
        String(100),
        nullable=True,
    )

    content_quality_score = Column(
        Float,
        nullable=True,
    )

    safety_score = Column(
        Float,
        nullable=True,
    )

    ai_confidence = Column(
        Float,
        nullable=True,
    )

    analyzed_at = Column(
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


# =========================================================
# REEL INTERACTION EVENTS
# =========================================================


class ReelInteraction(Base):
    __tablename__ = "reel_interactions"

    id = Column(
        Integer,
        primary_key=True,
        index=True,
    )

    user_id = Column(
        Integer,
        index=True,
        nullable=False,
    )

    reel_id = Column(
        Integer,
        index=True,
        nullable=False,
    )

    creator_id = Column(
        Integer,
        index=True,
        nullable=False,
    )

    session_id = Column(
        String(100),
        index=True,
        nullable=True,
    )

    feed_position = Column(
        Integer,
        nullable=True,
    )

    source = Column(
        String(50),
        nullable=True,
    )

    event_type = Column(
        String(50),
        index=True,
        nullable=False,
    )

    watch_time = Column(
        Float,
        default=0,
        nullable=False,
    )

    watch_percentage = Column(
        Float,
        default=0,
        nullable=False,
    )

    completed = Column(
        Boolean,
        default=False,
        nullable=False,
    )

    replayed = Column(
        Boolean,
        default=False,
        nullable=False,
    )

    replay_count = Column(
        Integer,
        default=0,
        nullable=False,
    )

    star_rating = Column(
        Integer,
        default=0,
        nullable=False,
    )

    interested = Column(
        Boolean,
        default=False,
        nullable=False,
    )

    not_interested = Column(
        Boolean,
        default=False,
        nullable=False,
    )

    saved = Column(
        Boolean,
        default=False,
        nullable=False,
    )

    downloaded = Column(
        Boolean,
        default=False,
        nullable=False,
    )

    shared = Column(
        Boolean,
        default=False,
        nullable=False,
    )

    commented = Column(
        Boolean,
        default=False,
        nullable=False,
    )

    muted = Column(
        Boolean,
        default=False,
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
        Index(
            "ix_reel_interactions_user_reel",
            "user_id",
            "reel_id",
        ),
        Index(
            "ix_reel_interactions_user_created",
            "user_id",
            "created_at",
        ),
        Index(
            "ix_reel_interactions_reel_created",
            "reel_id",
            "created_at",
        ),
        Index(
            "ix_reel_interactions_event_created",
            "event_type",
            "created_at",
        ),
    )


# =========================================================
# REEL LIKE
# =========================================================


class ReelLike(Base):
    __tablename__ = "reel_likes"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, nullable=False, index=True)
    reel_id = Column(Integer, nullable=False, index=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "reel_id",
            name="uq_reel_like_user_reel",
        ),
        Index("ix_reel_likes_reel_created", "reel_id", "created_at"),
        Index("ix_reel_likes_user_created", "user_id", "created_at"),
    )
