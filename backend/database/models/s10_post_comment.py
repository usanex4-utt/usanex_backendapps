from sqlalchemy import (
    Column,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from ..database import Base
from .s01_utcnow import utcnow


class PostComment(Base):
    __tablename__ = "post_comments"

    id = Column(Integer, primary_key=True, index=True)
    post_id = Column(Integer, index=True, nullable=False)
    user_id = Column(Integer, index=True, nullable=False)
    parent_id = Column(Integer, index=True, nullable=True)
    content = Column(Text, nullable=False)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        Index("ix_post_comments_post_created", "post_id", "created_at"),
        Index("ix_post_comments_parent", "parent_id"),
    )


# =========================================================
# POST RECOMMENDATION INTERACTIONS
# =========================================================


class PostInteraction(Base):
    __tablename__ = "post_interactions"

    id = Column(Integer, primary_key=True, index=True)
    post_id = Column(Integer, index=True, nullable=False)
    user_id = Column(Integer, index=True, nullable=False)
    action = Column(String(20), index=True, nullable=False)
    created_at = Column(DateTime, index=True, nullable=False, default=utcnow)

    __table_args__ = (
        UniqueConstraint(
            "post_id", "user_id", "action", name="uq_post_interaction_user_action"
        ),
        Index("ix_post_interactions_user_action", "user_id", "action"),
        Index("ix_post_interactions_post_action", "post_id", "action"),
    )


# =========================================================
# POST RECOMMENDATION FEEDBACK
# =========================================================


class PostRecommendationFeedback(Base):
    __tablename__ = "post_recommendation_feedback"

    id = Column(Integer, primary_key=True, index=True)
    post_id = Column(Integer, index=True, nullable=False)
    user_id = Column(Integer, index=True, nullable=False)
    feedback = Column(String(20), nullable=False)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        UniqueConstraint(
            "post_id", "user_id", name="uq_post_recommendation_feedback_user"
        ),
        Index("ix_post_recommendation_feedback_user", "user_id", "feedback"),
    )


# =========================================================
# POST REPORTS
# =========================================================


class PostReport(Base):
    __tablename__ = "post_reports"

    id = Column(Integer, primary_key=True, index=True)
    post_id = Column(Integer, index=True, nullable=False)
    user_id = Column(Integer, index=True, nullable=False)
    reason = Column(String(100), nullable=False)
    description = Column(Text, nullable=True)
    created_at = Column(DateTime, index=True, nullable=False, default=utcnow)

    __table_args__ = (Index("ix_post_reports_post_created", "post_id", "created_at"),)
