
from __future__ import annotations

import inspect
import logging

from sqlalchemy.orm import Session

from backend.ai_spirit.models import AiSpiritMemory
from backend.services.rag.embedder import Embedder

logger = logging.getLogger(__name__)


async def retrieve_memories(
    db: Session,
    owner_id: int,
    query: str,
    top_k: int = 6,
    shareable_only: bool = False,
) -> list[str]:
    """Retrieve memories scoped to one AI Spirit owner."""

    if owner_id is None:
        raise ValueError("owner_id is required.")

    if not query or not query.strip() or top_k <= 0:
        return []

    embedder = Embedder()

    try:
        vector = await embedder.embed_query(query)
    finally:
        close_result = embedder.close()
        if inspect.isawaitable(close_result):
            await close_result

    if vector is None:
        logger.warning("No embedding returned for owner_id=%s", owner_id)
        return []

    # Use the SQLAlchemy session in its current thread.
    q = db.query(AiSpiritMemory).filter(
        AiSpiritMemory.owner_id == owner_id,
        AiSpiritMemory.embedding.isnot(None),
    )

    if shareable_only:
        q = q.filter(
            AiSpiritMemory.is_shareable.is_(True)
        )

    rows = (
        q.order_by(
            AiSpiritMemory.embedding.cosine_distance(vector)
        )
        .limit(min(top_k, 20))
        .all()
    )

    return [row.content for row in rows if row.content]
