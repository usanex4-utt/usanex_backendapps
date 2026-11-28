# backend/services/rag/vector_store.py
"""
pgvector-backed store using SQLAlchemy.
All knowledge is persisted in the `knowledge_chunks` table.
"""

import logging

from sqlalchemy.orm import Session

from backend.database.rag_models import KnowledgeChunk

logger = logging.getLogger(__name__)


def add_documents(
    db: Session,
    chunks: list[str],
    embeddings: list[list[float]],
    source_name: str,
) -> int:
    if len(chunks) != len(embeddings):
        raise ValueError("Chunks and embeddings count mismatch")

    for chunk, embedding in zip(chunks, embeddings):
        db.add(
            KnowledgeChunk(
                content=chunk,
                source=source_name,
                embedding=embedding,
            )
        )

    db.commit()
    logger.info(
        "[RAG] Inserted %d chunks for source=%s", len(chunks), source_name
    )
    return len(chunks)


def search(
    db: Session,
    query_embedding: list[float],
    top_k: int,
) -> list[dict]:
    rows = (
        db.query(KnowledgeChunk)
        .order_by(KnowledgeChunk.embedding.cosine_distance(query_embedding))
        .limit(top_k)
        .all()
    )
    return [
        {"id": r.id, "content": r.content, "source": r.source}
        for r in rows
    ]


def count(db: Session) -> int:
    return db.query(KnowledgeChunk).count()


def list_sources(db: Session) -> list[str]:
    rows = (
        db.query(KnowledgeChunk.source)
        .distinct()
        .order_by(KnowledgeChunk.source)
        .all()
    )
    return [r[0] for r in rows]


def delete_source(db: Session, source_name: str) -> int:
    deleted = (
        db.query(KnowledgeChunk)
        .filter(KnowledgeChunk.source == source_name)
        .delete(synchronize_session=False)
    )
    db.commit()
    return int(deleted or 0)