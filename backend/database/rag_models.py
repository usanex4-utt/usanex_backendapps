# backend/database/rag_models.py
"""
RAG knowledge base — stored in PostgreSQL via pgvector.
No more file-based JSON/JSONL knowledge.
"""

from datetime import datetime

from sqlalchemy import Column, DateTime, Integer, String, Text
from pgvector.sqlalchemy import Vector

from .database import Base


def utcnow():
    return datetime.utcnow()


class KnowledgeChunk(Base):
    __tablename__ = "knowledge_chunks"

    id = Column(Integer, primary_key=True, index=True)
    content = Column(Text, nullable=False)
    source = Column(String(255), nullable=False, index=True)
    embedding = Column(Vector(768), nullable=False)
    created_at = Column(DateTime, nullable=False, default=utcnow)
