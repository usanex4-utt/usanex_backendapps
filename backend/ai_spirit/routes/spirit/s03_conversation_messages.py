from fastapi import Depends, HTTPException
from sqlalchemy import or_
from sqlalchemy.orm import Session
from backend.database.database import get_db
from backend.ai_spirit.services.profile import refresh_style_profile
from backend.ai_spirit.models import (
    AiSpiritConversation,
    AiSpiritMemory,
    AiSpiritMessage,
)
from backend.ai_spirit.schemas.spirit import (
    LearnRequest,
    MemorySharingUpdate,
)
from backend.ai_spirit.services.learning import learn_own_messages
from .s01_authenticated_user import authenticated_user, router


# --------------------------------------------------
# CONVERSATION MESSAGES
# --------------------------------------------------


@router.get("/conversations/{conversation_id}/messages")
async def conversation_messages(
    conversation_id: int,
    user=Depends(authenticated_user),
    db: Session = Depends(get_db),
):
    conversation = (
        db.query(AiSpiritConversation)
        .filter(
            AiSpiritConversation.id == conversation_id,
            or_(
                AiSpiritConversation.owner_id == user.id,
                AiSpiritConversation.visitor_id == user.id,
            ),
        )
        .first()
    )

    if not conversation:
        raise HTTPException(
            status_code=404,
            detail="Conversation not found.",
        )

    rows = (
        db.query(AiSpiritMessage)
        .filter(AiSpiritMessage.conversation_id == conversation.id)
        .order_by(AiSpiritMessage.created_at.asc())
        .limit(500)
        .all()
    )

    return [
        {
            "id": row.id,
            "sender_id": row.sender_id,
            "sender_type": row.sender_type,
            "ai_label": ("AI Spirit" if row.sender_type == "ai_spirit" else None),
            "content": row.content,
            "created_at": row.created_at,
        }
        for row in rows
    ]


@router.post("/learn")
async def learn_messages(
    body: LearnRequest,
    user=Depends(authenticated_user),
    db: Session = Depends(get_db),
):
    try:
        # 1. Learn and index owner's messages
        result = await learn_own_messages(
            db,
            user.id,
            body.limit,
        )

        # 2. Generate or refresh writing-style profile
        try:
            profile_result = await refresh_style_profile(
                db,
                user.id,
            )

            result["profile"] = profile_result

        except Exception:
            # Memory indexing may already be committed.
            # Preserve its successful result if profile generation fails.
            result["profile"] = {
                "updated": False,
                "reason": "Profile generation failed. Check backend logs.",
            }

        return result

    except PermissionError as exc:
        raise HTTPException(
            status_code=403,
            detail=str(exc),
        )


# --------------------------------------------------
# UPDATE OWNER MEMORY SHARING
# --------------------------------------------------


@router.patch("/memories/{memory_id}/sharing")
async def update_memory_sharing(
    memory_id: int,
    body: MemorySharingUpdate,
    user=Depends(authenticated_user),
    db: Session = Depends(get_db),
):
    memory = (
        db.query(AiSpiritMemory)
        .filter(
            AiSpiritMemory.id == memory_id,
            AiSpiritMemory.owner_id == user.id,
        )
        .first()
    )

    if not memory:
        raise HTTPException(
            status_code=404,
            detail="Memory not found.",
        )

    memory.is_shareable = body.is_shareable
    db.commit()
    db.refresh(memory)

    return {
        "success": True,
        "memory_id": memory.id,
        "is_shareable": memory.is_shareable,
        "message": (
            "Memory is now shareable."
            if memory.is_shareable
            else "Memory is now private."
        ),
    }
