from datetime import datetime, timedelta
from fastapi import Depends, HTTPException
from sqlalchemy import or_
from sqlalchemy.orm import Session
from backend.database.database import get_db
from backend.database.models import User
from backend.ai_spirit.models import (
    AiSpirit,
    AiSpiritConsent,
    AiSpiritConversation,
    AiSpiritMemory,
    AiSpiritMessage,
    AiSpiritProfile,
)
from backend.ai_spirit.schemas.spirit import (
    SpiritChatRequest,
)
from backend.ai_spirit.services.memory import retrieve_memories
from backend.ai_spirit.services.generator import AiSpiritGenerator
from .s01_authenticated_user import (
    authenticated_user,
    logger,
    require_connection,
    router,
)


# --------------------------------------------------
# LIST OWNER MEMORIES
# --------------------------------------------------


@router.get("/memories")
async def list_memories(
    user=Depends(authenticated_user),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(AiSpiritMemory)
        .filter(AiSpiritMemory.owner_id == user.id)
        .order_by(AiSpiritMemory.created_at.desc())
        .limit(200)
        .all()
    )

    return [
        {
            "id": x.id,
            "content": x.content,
            "memory_type": x.memory_type,
            "is_shareable": x.is_shareable,
            "created_at": x.created_at,
        }
        for x in rows
    ]


# --------------------------------------------------
# DELETE OWNER MEMORIES
# --------------------------------------------------


@router.delete("/memories")
async def delete_memories(
    user=Depends(authenticated_user),
    db: Session = Depends(get_db),
):
    db.query(AiSpiritMemory).filter(AiSpiritMemory.owner_id == user.id).delete(
        synchronize_session=False
    )

    profile = (
        db.query(AiSpiritProfile).filter(AiSpiritProfile.owner_id == user.id).first()
    )

    if profile:
        profile.source_message_count = 0
        profile.style_summary = None
        profile.profile_data = {}

    db.commit()

    return {
        "success": True,
        "message": "Your AI Spirit memories were deleted.",
    }


# --------------------------------------------------
# CHAT WITH AI SPIRIT
# --------------------------------------------------


@router.post("/chat")
async def chat_with_spirit(
    body: SpiritChatRequest,
    visitor=Depends(authenticated_user),
    db: Session = Depends(get_db),
):
    owner_id = body.spirit_owner_id

    require_connection(db, visitor.id, owner_id)

    spirit = (
        db.query(AiSpirit)
        .filter(
            AiSpirit.owner_id == owner_id,
            AiSpirit.enabled.is_(True),
        )
        .first()
    )

    if not spirit:
        raise HTTPException(
            status_code=404,
            detail="This AI Spirit is not enabled.",
        )

    consent = (
        db.query(AiSpiritConsent)
        .filter(
            AiSpiritConsent.owner_id == owner_id,
            AiSpiritConsent.learning_enabled.is_(True),
            AiSpiritConsent.allow_connected_users.is_(True),
            AiSpiritConsent.revoked_at.is_(None),
        )
        .first()
    )

    if not consent:
        raise HTTPException(
            status_code=403,
            detail="The owner has not allowed connected users to chat.",
        )

    if spirit.availability_mode == "manual":
        if not spirit.manually_available:
            raise HTTPException(
                status_code=409,
                detail="AI Spirit is currently unavailable.",
            )

    elif spirit.availability_mode == "offline_only":
        owner = db.query(User).filter(User.id == owner_id).first()

        if not owner or not owner.last_seen_at:
            raise HTTPException(
                status_code=409,
                detail="Owner availability could not be verified.",
            )

        if owner.last_seen_at >= datetime.utcnow() - timedelta(minutes=5):
            raise HTTPException(
                status_code=409,
                detail="AI Spirit is available only while its owner is offline.",
            )

    elif spirit.availability_mode != "always":
        raise HTTPException(
            status_code=500,
            detail="Invalid AI Spirit availability setting.",
        )

    conversation = (
        db.query(AiSpiritConversation)
        .filter(
            AiSpiritConversation.owner_id == owner_id,
            AiSpiritConversation.visitor_id == visitor.id,
        )
        .first()
    )

    if not conversation:
        conversation = AiSpiritConversation(
            owner_id=owner_id,
            visitor_id=visitor.id,
        )
        db.add(conversation)
        db.flush()

    history_rows = (
        db.query(AiSpiritMessage)
        .filter(AiSpiritMessage.conversation_id == conversation.id)
        .order_by(AiSpiritMessage.created_at.desc())
        .limit(8)
        .all()
    )

    history_rows.reverse()

    history = [
        {
            "role": ("assistant" if x.sender_type == "ai_spirit" else "user"),
            "content": x.content,
        }
        for x in history_rows
    ]

    db.add(
        AiSpiritMessage(
            conversation_id=conversation.id,
            sender_id=visitor.id,
            sender_type="user",
            content=body.message,
        )
    )

    db.flush()

    profile = (
        db.query(AiSpiritProfile).filter(AiSpiritProfile.owner_id == owner_id).first()
    )

    memories = await retrieve_memories(
        db,
        owner_id,
        body.message,
        top_k=6,
        shareable_only=True,
    )

    generator = AiSpiritGenerator()

    try:
        answer = await generator.generate(
            owner_name=(
                db.query(User.name).filter(User.id == owner_id).scalar()
                or "the account owner"
            ),
            style_summary="",
            memories=memories,
            history=history,
            message=body.message,
        )
    except Exception:
        logger.exception("AI SPIRIT GEMINI GENERATION FAILED")
        db.rollback()
        raise HTTPException(
            status_code=502,
            detail="AI Spirit could not generate a response.",
        )
    finally:
        generator.client.close()

    db.add(
        AiSpiritMessage(
            conversation_id=conversation.id,
            sender_id=owner_id,
            sender_type="ai_spirit",
            content=answer,
        )
    )

    conversation.updated_at = datetime.utcnow()

    db.commit()

    return {
        "success": True,
        "conversation_id": conversation.id,
        "sender_type": "ai_spirit",
        "ai_label": "AI Spirit",
        "message": answer,
    }


# --------------------------------------------------
# LIST CONVERSATIONS
# --------------------------------------------------


@router.get("/conversations")
async def list_conversations(
    user=Depends(authenticated_user),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(AiSpiritConversation)
        .filter(
            or_(
                AiSpiritConversation.owner_id == user.id,
                AiSpiritConversation.visitor_id == user.id,
            )
        )
        .order_by(AiSpiritConversation.updated_at.desc())
        .limit(100)
        .all()
    )

    return [
        {
            "id": row.id,
            "owner_id": row.owner_id,
            "visitor_id": row.visitor_id,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }
        for row in rows
    ]
