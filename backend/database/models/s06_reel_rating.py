from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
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
# CURRENT REEL RATING
# =========================================================


class ReelRating(Base):
    __tablename__ = "reel_ratings"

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

    rating = Column(
        Integer,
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
        UniqueConstraint(
            "user_id",
            "reel_id",
            name="uq_reel_rating_user_reel",
        ),
        CheckConstraint(
            "rating >= 1 AND rating <= 3",
            name="ck_reel_rating_1_3",
        ),
    )


# =========================================================
# REEL SAVE
# =========================================================


class ReelSave(Base):
    __tablename__ = "reel_saves"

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

    created_at = Column(
        DateTime,
        index=True,
        nullable=False,
        default=utcnow,
    )

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "reel_id",
            name="uq_reel_save_user_reel",
        ),
        Index(
            "ix_reel_saves_user_created",
            "user_id",
            "created_at",
        ),
    )


# =========================================================
# REEL REPOST
# =========================================================


class ReelRepost(Base):
    __tablename__ = "reel_reposts"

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

    created_at = Column(
        DateTime,
        index=True,
        nullable=False,
        default=utcnow,
    )

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "reel_id",
            name="uq_reel_repost_user_reel",
        ),
        Index(
            "ix_reel_reposts_reel_created",
            "reel_id",
            "created_at",
        ),
    )


# =========================================================
# REEL DOWNLOAD
# =========================================================


class ReelDownload(Base):
    __tablename__ = "reel_downloads"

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

    created_at = Column(
        DateTime,
        index=True,
        nullable=False,
        default=utcnow,
    )

    status = Column(
        String(30),
        nullable=False,
        default="pending",
        server_default="pending",
        index=True,
    )

    download_url = Column(
        String(1000),
        nullable=True,
    )

    uploadthing_file_key = Column(
        String(500),
        nullable=True,
        index=True,
    )

    error = Column(
        Text,
        nullable=True,
    )

    __table_args__ = (
        Index(
            "ix_reel_downloads_reel_created",
            "reel_id",
            "created_at",
        ),
        Index(
            "ix_reel_downloads_user_created",
            "user_id",
            "created_at",
        ),
    )


# =========================================================
# REEL SHARE
# =========================================================


class ReelShare(Base):
    __tablename__ = "reel_shares"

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

    share_type = Column(
        String(50),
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
            "ix_reel_shares_reel_created",
            "reel_id",
            "created_at",
        ),
    )


# =========================================================
# REEL COMMENT
# =========================================================


class ReelComment(Base):
    __tablename__ = "reel_comments"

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

    parent_comment_id = Column(Integer, nullable=True, index=True)

    content = Column(
        Text,
        nullable=False,
    )

    is_deleted = Column(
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
            "ix_reel_comments_reel_created",
            "reel_id",
            "created_at",
        ),
    )


class ReelCommentLike(Base):
    __tablename__ = "reel_comment_likes"

    id = Column(Integer, primary_key=True, index=True)
    comment_id = Column(Integer, nullable=False, index=True)
    user_id = Column(Integer, nullable=False, index=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        UniqueConstraint("comment_id", "user_id", name="uq_reel_comment_like_user"),
    )
