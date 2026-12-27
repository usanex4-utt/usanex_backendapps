from sqlalchemy import (
    BigInteger,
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
# USER INTEREST PROFILE
# =========================================================


class UserInterestProfile(Base):
    __tablename__ = "user_interest_profiles"

    id = Column(Integer, primary_key=True, index=True)

    user_id = Column(
        Integer,
        unique=True,
        index=True,
        nullable=False,
    )

    topic_scores = Column(
        Text,
        nullable=True,
    )

    category_scores = Column(
        Text,
        nullable=True,
    )

    creator_scores = Column(
        Text,
        nullable=True,
    )

    language_scores = Column(
        Text,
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

    total_reels_watched = Column(
        Integer,
        default=0,
        nullable=False,
    )

    total_watch_seconds = Column(
        Float,
        default=0,
        nullable=False,
    )

    average_completion = Column(
        Float,
        default=0,
        nullable=False,
    )

    last_updated = Column(
        DateTime,
        index=True,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )


# =========================================================
# RECOMMENDATION LOG
# =========================================================


class ReelRecommendationLog(Base):
    __tablename__ = "reel_recommendation_logs"

    id = Column(Integer, primary_key=True, index=True)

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

    position = Column(
        Integer,
        nullable=True,
    )

    recommendation_score = Column(
        Float,
        nullable=True,
    )

    interest_score = Column(
        Float,
        nullable=True,
    )

    content_score = Column(
        Float,
        nullable=True,
    )

    creator_score = Column(
        Float,
        nullable=True,
    )

    popularity_score = Column(
        Float,
        nullable=True,
    )

    freshness_score = Column(
        Float,
        nullable=True,
    )

    exploration_score = Column(
        Float,
        nullable=True,
    )

    diversity_score = Column(
        Float,
        nullable=True,
    )

    reason = Column(
        String(100),
        nullable=True,
    )

    was_shown = Column(
        Boolean,
        default=False,
        nullable=False,
    )

    was_watched = Column(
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

    __table_args__ = (
        Index(
            "ix_recommendation_user_created",
            "user_id",
            "created_at",
        ),
        Index(
            "ix_recommendation_reel_created",
            "reel_id",
            "created_at",
        ),
    )


# =========================================================
# REEL AGGREGATE ANALYTICS
# =========================================================


class ReelAnalytics(Base):
    __tablename__ = "reel_analytics"

    id = Column(Integer, primary_key=True, index=True)

    reel_id = Column(
        Integer,
        unique=True,
        index=True,
        nullable=False,
    )

    view_count = Column(
        BigInteger,
        default=0,
        nullable=False,
    )

    unique_viewers = Column(
        BigInteger,
        default=0,
        nullable=False,
    )

    total_watch_seconds = Column(
        Float,
        default=0,
        nullable=False,
    )

    average_watch_seconds = Column(
        Float,
        default=0,
        nullable=False,
    )

    average_completion = Column(
        Float,
        default=0,
        nullable=False,
    )

    replay_count = Column(
        BigInteger,
        default=0,
        nullable=False,
    )

    one_star_count = Column(
        BigInteger,
        default=0,
        nullable=False,
    )

    two_star_count = Column(
        BigInteger,
        default=0,
        nullable=False,
    )

    three_star_count = Column(
        BigInteger,
        default=0,
        nullable=False,
    )

    save_count = Column(
        BigInteger,
        default=0,
        nullable=False,
    )

    download_count = Column(
        BigInteger,
        default=0,
        nullable=False,
    )

    share_count = Column(
        BigInteger,
        default=0,
        nullable=False,
    )

    interested_count = Column(
        BigInteger,
        default=0,
        nullable=False,
    )

    not_interested_count = Column(
        BigInteger,
        default=0,
        nullable=False,
    )

    comment_count = Column(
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
