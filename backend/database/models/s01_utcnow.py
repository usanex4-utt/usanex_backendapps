from datetime import datetime
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Index,
    Integer,
    String,
    CheckConstraint,
)
from ..database import Base


# =========================================================
# COMMON
# =========================================================


def utcnow():
    return datetime.utcnow()


# =========================================================
# USERS
# =========================================================


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)

    username = Column(
        String(100),
        unique=True,
        index=True,
        nullable=False,
    )

    user_id = Column(
        String(30),
        unique=True,
        index=True,
        nullable=False,
    )

    name = Column(
        String(100),
        nullable=False,
    )

    mobile = Column(
        String(20),
        unique=True,
        index=True,
        nullable=False,
    )

    password_hash = Column(
        String(255),
        nullable=False,
    )

    profile_photo = Column(
        String(1000),
        nullable=True,
    )

    bio = Column(
        String(500),
        nullable=True,
    )

    website = Column(
        String(500),
        nullable=True,
    )

    instagram = Column(
        String(500),
        nullable=True,
    )

    social_link = Column(
        String(500),
        nullable=True,
    )

    district = Column(String(100), nullable=True)
    state = Column(String(100), nullable=True)
    country = Column(String(100), nullable=True)
    gender = Column(String(30), nullable=True)
    account_type = Column(
        String(20),
        nullable=False,
        default="Personal",
        server_default="Personal",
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

    last_seen_at = Column(
        DateTime,
        nullable=True,
        index=True,
    )

    is_active = Column(
        Boolean,
        nullable=False,
        default=True,
    )

    is_verified = Column(
        Boolean,
        nullable=False,
        default=False,
    )
    # Admin permission
    is_admin = Column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )

    # Account privacy: False = public, True = private
    is_private = Column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )
    # Reel privacy and download preferences
    hide_reel_counts = Column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )

    disable_reel_downloads = Column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )

    __table_args__ = (
        Index(
            "ix_users_name",
            "name",
        ),
    )


# =========================================================
# OTP VERIFICATION
# =========================================================


class OTPVerification(Base):
    __tablename__ = "otp_verifications"

    id = Column(Integer, primary_key=True, index=True)

    identifier = Column(
        String(100),
        index=True,
        nullable=False,
    )

    otp_hash = Column(
        String(255),
        nullable=False,
    )

    purpose = Column(
        String(30),
        index=True,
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

    is_used = Column(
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
            "ix_otp_identifier_purpose",
            "identifier",
            "purpose",
        ),
    )


# =========================================================
# USER SESSION
# =========================================================


class UserSession(Base):
    __tablename__ = "user_sessions"

    id = Column(Integer, primary_key=True, index=True)

    session_token = Column(
        String(128),
        unique=True,
        index=True,
        nullable=False,
    )

    user_id = Column(
        Integer,
        index=True,
        nullable=False,
    )

    expires_at = Column(
        DateTime,
        index=True,
        nullable=False,
    )

    created_at = Column(
        DateTime,
        index=True,
        nullable=False,
        default=utcnow,
    )

    last_used_at = Column(
        DateTime,
        nullable=True,
    )

    is_active = Column(
        Boolean,
        nullable=False,
        default=True,
    )


# =========================================================
# CONNECTION REQUEST
# =========================================================


class ConnectionRequest(Base):
    __tablename__ = "connection_requests"

    id = Column(Integer, primary_key=True, index=True)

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

    updated_at = Column(
        DateTime,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )

    __table_args__ = (
        CheckConstraint(
            "sender_id <> receiver_id",
            name="ck_connection_request_different_users",
        ),
        Index(
            "ix_connection_request_sender_status",
            "sender_id",
            "status",
        ),
        Index(
            "ix_connection_request_receiver_status",
            "receiver_id",
            "status",
        ),
    )
