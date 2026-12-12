from datetime import datetime, timezone

from sqlalchemy import (
    Boolean, Column, DateTime, ForeignKey, Index, Integer, JSON,
    String, Text, UniqueConstraint,
)
from pgvector.sqlalchemy import Vector

from backend.database.database import Base


def utcnow():
    # tz-naive UTC, matching existing DB columns (kept for backward compat).
    # Prefer `datetime.now(timezone.utc)` if you later switch to timezone-aware
    # DateTime columns.
    return datetime.now(timezone.utc).replace(tzinfo=None)


class AiSpirit(Base):
    __tablename__ = "ai_spirits"

    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"),
                      nullable=False, unique=True, index=True)
    enabled = Column(Boolean, nullable=False, default=False, server_default="false")
    availability_mode = Column(String(20), nullable=False, default="offline_only",
                               server_default="offline_only")
    manually_available = Column(Boolean, nullable=False, default=False,
                                server_default="false")
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class AiSpiritConsent(Base):
    __tablename__ = "ai_spirit_consents"

    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"),
                      nullable=False, unique=True, index=True)
    learning_enabled = Column(Boolean, nullable=False, default=False,
                              server_default="false")
    allow_connected_users = Column(Boolean, nullable=False, default=False,
                                   server_default="false")
    consent_version = Column(String(30), nullable=False, default="1")
    accepted_at = Column(DateTime, nullable=True)
    revoked_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class AiSpiritProfile(Base):
    __tablename__ = "ai_spirit_profiles"

    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"),
                      nullable=False, unique=True, index=True)
    language = Column(String(80), nullable=True)
    tone = Column(String(120), nullable=True)
    style_summary = Column(Text, nullable=True)
    profile_data = Column(JSON, nullable=False, default=dict)
    source_message_count = Column(Integer, nullable=False, default=0)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class AiSpiritMemory(Base):
    __tablename__ = "ai_spirit_memories"

    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"),
                      nullable=False, index=True)
    source_message_id = Column(Integer, ForeignKey("chat_messages.id", ondelete="SET NULL"),
                               nullable=True)
    memory_type = Column(String(40), nullable=False, default="message_example")
    content = Column(Text, nullable=False)
    embedding = Column(Vector(768), nullable=False)

    is_shareable = Column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )

    created_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        UniqueConstraint("owner_id", "source_message_id",
                         name="uq_ai_spirit_owner_source_message"),
        Index("ix_ai_spirit_memory_owner_created", "owner_id", "created_at"),
    )


class AiSpiritConversation(Base):
    __tablename__ = "ai_spirit_conversations"

    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"),
                      nullable=False, index=True)
    visitor_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"),
                        nullable=False, index=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        Index("ix_ai_spirit_conversation_pair", "owner_id", "visitor_id"),
    )


class AiSpiritMessage(Base):
    __tablename__ = "ai_spirit_messages"

    id = Column(Integer, primary_key=True)
    conversation_id = Column(Integer, ForeignKey("ai_spirit_conversations.id",
                                                 ondelete="CASCADE"),
                             nullable=False, index=True)
    sender_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"),
                       nullable=False, index=True)
    sender_type = Column(String(20), nullable=False)  # user | ai_spirit
    content = Column(Text, nullable=False)
    created_at = Column(DateTime, nullable=False, default=utcnow, index=True)