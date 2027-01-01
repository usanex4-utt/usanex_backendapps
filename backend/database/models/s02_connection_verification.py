from sqlalchemy import (
    Column,
    DateTime,
    Index,
    Integer,
    String,
    UniqueConstraint,
    CheckConstraint,
)
from ..database import Base
from .s01_utcnow import utcnow


# =========================================================
# CONNECTION VERIFICATION
# =========================================================


class ConnectionVerification(Base):
    __tablename__ = "connection_verifications"

    id = Column(Integer, primary_key=True, index=True)

    connection_request_id = Column(
        Integer,
        index=True,
        nullable=False,
    )

    requester_id = Column(
        Integer,
        index=True,
        nullable=False,
    )

    receiver_id = Column(
        Integer,
        index=True,
        nullable=False,
    )

    code_hash = Column(
        String(255),
        nullable=False,
    )

    expires_at = Column(
        DateTime,
        index=True,
        nullable=False,
    )

    attempts = Column(
        Integer,
        default=0,
        nullable=False,
    )

    status = Column(
        String(20),
        index=True,
        nullable=False,
        default="pending",
    )

    created_at = Column(
        DateTime,
        index=True,
        nullable=False,
        default=utcnow,
    )

    verified_at = Column(
        DateTime,
        nullable=True,
    )


# =========================================================
# CONNECTION NOTIFICATION
# =========================================================


class ConnectionNotification(Base):
    __tablename__ = "connection_notifications"

    id = Column(Integer, primary_key=True, index=True)

    receiver_id = Column(
        Integer,
        index=True,
        nullable=False,
    )

    sender_id = Column(
        Integer,
        index=True,
        nullable=False,
    )

    # ✅ nullable=True — kyunki "follow" notifications ke liye
    # connection_request_id ki zaroorat nahi hoti
    connection_request_id = Column(
        Integer,
        index=True,
        nullable=True,
    )

    verification_id = Column(
        Integer,
        index=True,
        nullable=True,
    )

    notification_type = Column(
        String(50),
        index=True,
        nullable=False,
    )

    encrypted_code = Column(
        String(500),
        nullable=True,
    )

    is_read = Column(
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

    __table_args__ = (
        Index(
            "ix_conn_notif_receiver_created",
            "receiver_id",
            "created_at",
        ),
    )


# =========================================================
# USER CONNECTION
# =========================================================


class UserConnection(Base):
    __tablename__ = "user_connections"

    id = Column(Integer, primary_key=True, index=True)

    user_one_id = Column(
        Integer,
        index=True,
        nullable=False,
    )

    user_two_id = Column(
        Integer,
        index=True,
        nullable=False,
    )

    status = Column(
        String(20),
        index=True,
        nullable=False,
        default="connected",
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
            "user_one_id <> user_two_id",
            name="ck_connection_different_users",
        ),
        UniqueConstraint(
            "user_one_id",
            "user_two_id",
            name="uq_user_connection_pair",
        ),
        Index(
            "ix_user_connection_one_status",
            "user_one_id",
            "status",
        ),
        Index(
            "ix_user_connection_two_status",
            "user_two_id",
            "status",
        ),
    )


# =========================================================
# PERSONAL CONNECTION CATEGORY
# =========================================================


class UserConnectionCategory(Base):
    __tablename__ = "user_connection_categories"

    id = Column(Integer, primary_key=True, index=True)

    user_id = Column(
        Integer,
        index=True,
        nullable=False,
    )

    connected_user_id = Column(
        Integer,
        index=True,
        nullable=False,
    )

    category = Column(
        String(20),
        index=True,
        nullable=False,
        default="friend",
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
        CheckConstraint(
            "user_id <> connected_user_id",
            name="ck_category_different_users",
        ),
        UniqueConstraint(
            "user_id",
            "connected_user_id",
            name="uq_user_connection_category",
        ),
    )


# =========================================================
# USER FOLLOWS
# =========================================================


class UserFollow(Base):
    __tablename__ = "user_follows"

    id = Column(Integer, primary_key=True, index=True)

    follower_id = Column(
        Integer,
        index=True,
        nullable=False,
    )

    following_id = Column(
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
        CheckConstraint(
            "follower_id <> following_id",
            name="ck_follow_different_users",
        ),
        UniqueConstraint(
            "follower_id",
            "following_id",
            name="uq_user_follow",
        ),
        Index(
            "ix_user_follow_follower",
            "follower_id",
            "created_at",
        ),
        Index(
            "ix_user_follow_following",
            "following_id",
            "created_at",
        ),
    )


# =========================================================
# PER-USER CONNECTION ARCHIVE
# =========================================================

class UserConnectionArchive(Base):
    __tablename__ = "user_connection_archives"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, index=True, nullable=False)
    connected_user_id = Column(Integer, index=True, nullable=False)
    archived_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        CheckConstraint("user_id <> connected_user_id", name="ck_archive_different_users"),
        UniqueConstraint("user_id", "connected_user_id", name="uq_user_connection_archive"),
        Index("ix_connection_archive_user", "user_id", "archived_at"),
    )
