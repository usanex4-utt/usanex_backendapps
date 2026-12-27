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
# REELS
# =========================================================


class Reel(Base):
    __tablename__ = "reels"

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

    video_url = Column(
        String(1000),
        nullable=False,
    )

    cloudinary_public_id = Column(
        String(500),
        unique=True,
        index=True,
        nullable=True,
    )

    cloudinary_original_url = Column(
        String(1000),
        nullable=True,
    )

    # -----------------------------
    # MEDIA STORAGE
    # -----------------------------

    uploadthing_file_key = Column(
        String(500),
        nullable=True,
        index=True,
    )

    uploadthing_processed_file_key = Column(
        String(500),
        nullable=True,
        index=True,
    )

    uploadthing_processed_url = Column(String(1000), nullable=True)

    media_processing_status = Column(
        String(30),
        nullable=False,
        default="pending",
        server_default="pending",
        index=True,
    )

    media_processing_error = Column(
        Text,
        nullable=True,
    )

    thumbnail_url = Column(
        String(1000),
        nullable=True,
    )

    thumbnail_file_key = Column(
        String(500),
        nullable=True,
        index=True,
    )

    duration = Column(
        Float,
        nullable=False,
        default=0,
    )

    file_size = Column(
        BigInteger,
        nullable=True,
    )

    caption = Column(
        Text,
        nullable=True,
    )

    hashtags = Column(
        Text,
        nullable=True,
    )

    language = Column(
        String(50),
        index=True,
        nullable=True,
    )

    category = Column(
        String(100),
        index=True,
        nullable=True,
    )

    visibility = Column(
        String(30),
        index=True,
        nullable=False,
        default="public",
    )

    status = Column(
        String(30),
        index=True,
        nullable=False,
        default="published",
    )
    disable_download = Column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )

    # -----------------------------
    # ANALYTICS
    # -----------------------------

    views_count = Column(
        BigInteger,
        default=0,
        nullable=False,
    )

    unique_views_count = Column(
        BigInteger,
        default=0,
        nullable=False,
    )

    completed_views_count = Column(
        BigInteger,
        default=0,
        nullable=False,
    )

    replay_count = Column(
        BigInteger,
        default=0,
        nullable=False,
    )

    share_count = Column(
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

    comment_count = Column(
        BigInteger,
        default=0,
        nullable=False,
    )

    likes_count = Column(
        BigInteger,
        default=0,
        nullable=False,
    )

    # -----------------------------
    # STAR SYSTEM
    # -----------------------------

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

    # -----------------------------
    # INTEREST
    # -----------------------------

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

    # -----------------------------
    # AI
    # -----------------------------

    ai_processed = Column(
        Boolean,
        default=False,
        nullable=False,
    )

    ai_processing_status = Column(
        String(30),
        index=True,
        default="pending",
        nullable=False,
    )

    ai_category = Column(
        String(100),
        index=True,
        nullable=True,
    )

    ai_confidence = Column(
        Float,
        nullable=True,
    )

    is_safe = Column(
        Boolean,
        default=True,
        nullable=False,
    )

    # -----------------------------
    # TIMESTAMPS
    # -----------------------------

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
            "ix_reels_user_created",
            "user_id",
            "created_at",
        ),
        Index(
            "ix_reels_category_created",
            "category",
            "created_at",
        ),
        Index(
            "ix_reels_status_created",
            "status",
            "created_at",
        ),
        Index(
            "ix_reels_visibility_status",
            "visibility",
            "status",
        ),
    )
