from sqlalchemy import (
    Column,
    DateTime,
    Index,
    Integer,
    String,
    Text,
)
from ..database import Base
from .s01_utcnow import utcnow


# =========================================================
# POSTS
# =========================================================


class Post(Base):
    __tablename__ = "posts"

    id = Column(Integer, primary_key=True, index=True)

    user_id = Column(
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
        nullable=False,
        default="text",
    )

    visibility = Column(
        String(30),
        index=True,
        nullable=False,
        default="public",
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
            "ix_posts_user_created",
            "user_id",
            "created_at",
        ),
    )
