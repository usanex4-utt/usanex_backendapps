
import logging

from sqlalchemy.orm import Session

from backend.database.models import ChatMessage
from backend.ai_spirit.models import (
    AiSpiritConsent,
    AiSpiritMemory,
    AiSpiritProfile,
)
from backend.services.rag.embedder import Embedder

logger = logging.getLogger(__name__)


async def learn_own_messages(
    db: Session,
    owner_id: int,
    limit: int = 50,
) -> dict:
    """
    Index only messages authored by the Spirit owner.

    Requirements:
    - Explicit learning consent must be enabled.
    - Only owner's own messages are indexed.
    - Deleted, empty and short messages are excluded.
    - Already indexed messages are skipped.
    """

    if limit <= 0:
        return {
            "indexed": 0,
            "message": "Limit must be greater than zero.",
        }

    try:
        # 1. Verify learning consent
        consent = (
            db.query(AiSpiritConsent)
            .filter(
                AiSpiritConsent.owner_id == owner_id,
                AiSpiritConsent.learning_enabled.is_(True),
                AiSpiritConsent.revoked_at.is_(None),
            )
            .first()
        )

        if not consent:
            raise PermissionError(
                "AI Spirit learning consent is not enabled."
            )

        # 2. Find already indexed message IDs
        existing_ids = (
            db.query(AiSpiritMemory.source_message_id)
            .filter(
                AiSpiritMemory.owner_id == owner_id,
                AiSpiritMemory.source_message_id.isnot(None),
            )
            .subquery()
        )

        # 3. Fetch only owner's new messages
        messages = (
            db.query(ChatMessage)
            .filter(
                ChatMessage.sender_id == owner_id,
                ChatMessage.content.isnot(None),
                ChatMessage.content != "",
                ChatMessage.is_deleted == 0,
                ~ChatMessage.id.in_(
                    db.query(existing_ids.c.source_message_id)
                ),
            )
            .order_by(ChatMessage.created_at.desc())
            .limit(limit)
            .all()
        )

        # 4. Keep meaningful text messages
        selected = [
            msg
            for msg in messages
            if msg.content
            and len(msg.content.strip()) >= 3
        ]

        if not selected:
            return {
                "indexed": 0,
                "message": "No new text messages to learn.",
            }

        # 5. Generate embeddings
        embedder = Embedder()

        try:
            texts = [
                msg.content.strip()[:4000]
                for msg in selected
            ]

            vectors = await embedder.embed_texts(texts)

        finally:
            embedder.close()

        # Validate embedding response
        if not vectors or len(vectors) != len(selected):
            raise ValueError(
                "Embedding count does not match message count."
            )

        # 6. Save messages and embeddings
        for msg, vector in zip(selected, vectors):

            memory = AiSpiritMemory(
                owner_id=owner_id,
                source_message_id=msg.id,
                memory_type="message_example",
                content=msg.content.strip()[:4000],
                embedding=vector,
            )

            db.add(memory)

        # 7. Create or update AI Spirit profile
        profile = (
            db.query(AiSpiritProfile)
            .filter(
                AiSpiritProfile.owner_id == owner_id
            )
            .first()
        )

        if not profile:
            profile = AiSpiritProfile(
                owner_id=owner_id
            )
            db.add(profile)

        # 8. Update indexed message count
        db.flush()

        total_count = (
            db.query(AiSpiritMemory)
            .filter(
                AiSpiritMemory.owner_id == owner_id
            )
            .count()
        )

        profile.source_message_count = total_count

        # 9. Commit transaction
        db.commit()

        logger.info(
            "AI Spirit indexed %s authored messages for owner=%s",
            len(selected),
            owner_id,
        )

        return {
            "indexed": len(selected),
            "total_memories": total_count,
            "message": "Learning completed.",
        }

    except PermissionError:
        db.rollback()
        raise

    except Exception:
        db.rollback()

        logger.exception(
            "AI Spirit learning failed for owner=%s",
            owner_id,
        )

        raise
