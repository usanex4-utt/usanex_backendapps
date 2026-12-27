from sqlalchemy import (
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
# REEL REPORT
# =========================================================


class ReelReport(Base):
    __tablename__ = "reel_reports"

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

    reason = Column(
        String(100),
        nullable=False,
    )

    description = Column(
        Text,
        nullable=True,
    )

    created_at = Column(
        DateTime,
        index=True,
        nullable=False,
        default=utcnow,
    )

    __table_args__ = (
        Index(
            "ix_reel_reports_reel_created",
            "reel_id",
            "created_at",
        ),
    )


# =========================================================
# USER REEL INTEREST
# =========================================================


class UserReelInterest(Base):
    __tablename__ = "user_reel_interests"

    id = Column(Integer, primary_key=True, index=True)

    user_id = Column(
        Integer,
        index=True,
        nullable=False,
    )

    category = Column(
        String(100),
        index=True,
        nullable=False,
    )

    subcategory = Column(
        String(100),
        index=True,
        nullable=True,
    )

    interest_score = Column(
        Float,
        default=0,
        nullable=False,
    )

    positive_score = Column(
        Float,
        default=0,
        nullable=False,
    )

    negative_score = Column(
        Float,
        default=0,
        nullable=False,
    )

    videos_seen = Column(
        Integer,
        default=0,
        nullable=False,
    )

    videos_completed = Column(
        Integer,
        default=0,
        nullable=False,
    )

    total_watch_time = Column(
        Float,
        default=0,
        nullable=False,
    )

    average_watch_percentage = Column(
        Float,
        default=0,
        nullable=False,
    )

    total_replays = Column(
        Integer,
        default=0,
        nullable=False,
    )

    total_saves = Column(
        Integer,
        default=0,
        nullable=False,
    )

    total_shares = Column(
        Integer,
        default=0,
        nullable=False,
    )

    total_downloads = Column(
        Integer,
        default=0,
        nullable=False,
    )

    total_one_star = Column(
        Integer,
        default=0,
        nullable=False,
    )

    total_two_star = Column(
        Integer,
        default=0,
        nullable=False,
    )

    total_three_star = Column(
        Integer,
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

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "category",
            "subcategory",
            name="uq_user_reel_interest",
        ),
        Index(
            "ix_user_reel_interest_score",
            "user_id",
            "interest_score",
        ),
    )


# =========================================================
# USER REEL HISTORY
# =========================================================


class UserReelHistory(Base):
    __tablename__ = "user_reel_history"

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

    first_seen_at = Column(
        DateTime,
        nullable=False,
        default=utcnow,
    )

    last_seen_at = Column(
        DateTime,
        index=True,
        nullable=False,
        default=utcnow,
    )

    times_seen = Column(
        Integer,
        default=1,
        nullable=False,
    )

    total_watch_time = Column(
        Float,
        default=0,
        nullable=False,
    )

    max_watch_percentage = Column(
        Float,
        default=0,
        nullable=False,
    )

    completed_count = Column(
        Integer,
        default=0,
        nullable=False,
    )

    replay_count = Column(
        Integer,
        default=0,
        nullable=False,
    )

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "reel_id",
            name="uq_user_reel_history",
        ),
        Index(
            "ix_user_reel_history_last_seen",
            "user_id",
            "last_seen_at",
        ),
    )
