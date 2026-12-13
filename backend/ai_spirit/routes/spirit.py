from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from backend.database.database import get_db
from backend.database.models import User, UserConnection
from backend.routes.auth import get_current_user_from_request
from backend.ai_spirit.services.profile import refresh_style_profile

from backend.ai_spirit.models import (
    AiSpirit,
    AiSpiritConsent,
    AiSpiritConversation,
    AiSpiritMemory,
    AiSpiritMessage,
    AiSpiritProfile,
)

from backend.ai_spirit.schemas.spirit import (
    ConsentRequest,
    LearnRequest,
    MemorySharingUpdate,
    SpiritChatRequest,
    SpiritSettingsUpdate,
)

from backend.ai_spirit.services.learning import learn_own_messages
from backend.ai_spirit.services.memory import retrieve_memories
from backend.ai_spirit.services.generator import AiSpiritGenerator

import logging

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/ai-spirit", tags=["AI Spirit"])


# --------------------------------------------------
# AUTHENTICATION
# --------------------------------------------------

async def authenticated_user(
    request: Request,
    db: Session = Depends(get_db),
):
    user = await get_current_user_from_request(request, db)

    if user is None:
        raise HTTPException(
            status_code=401,
            detail="Not authenticated.",
        )

    return user


# --------------------------------------------------
# CONNECTION CHECK
# --------------------------------------------------

def require_connection(db: Session, a: int, b: int):
    if a == b:
        raise HTTPException(
            status_code=400,
            detail="You cannot chat with your own AI Spirit.",
        )

    connection = db.query(UserConnection).filter(
        UserConnection.status == "connected",
        or_(
            and_(
                UserConnection.user_one_id == a,
                UserConnection.user_two_id == b,
            ),
            and_(
                UserConnection.user_one_id == b,
                UserConnection.user_two_id == a,
            ),
        ),
    ).first()

    if not connection:
        raise HTTPException(
            status_code=403,
            detail="An accepted USANEX connection is required.",
        )

    return connection


# --------------------------------------------------
# CONSENT / REVOKE CONSENT
# --------------------------------------------------

@router.post("/consent")
async def set_consent(
    body: ConsentRequest,
    user=Depends(authenticated_user),
    db: Session = Depends(get_db),
):
    row = db.query(AiSpiritConsent).filter(
        AiSpiritConsent.owner_id == user.id
    ).first()

    if not row:
        row = AiSpiritConsent(owner_id=user.id)
        db.add(row)

    row.learning_enabled = body.learning_enabled
    row.allow_connected_users = (
        body.allow_connected_users if body.learning_enabled else False
    )

    if body.learning_enabled:
        row.accepted_at = datetime.utcnow()
        row.revoked_at = None
    else:
        row.revoked_at = datetime.utcnow()

        # Immediately disable access to connected users.
        spirit = db.query(AiSpirit).filter(
            AiSpirit.owner_id == user.id
        ).first()

        if spirit:
            spirit.enabled = False
            spirit.manually_available = False

    db.commit()

    return {
        "success": True,
        "learning_enabled": row.learning_enabled,
        "allow_connected_users": row.allow_connected_users,
        "revoked_at": row.revoked_at,
    }


# --------------------------------------------------
# ENABLE AI SPIRIT
# --------------------------------------------------

@router.post("/enable")
async def enable_spirit(
    user=Depends(authenticated_user),
    db: Session = Depends(get_db),
):
    consent = db.query(AiSpiritConsent).filter(
        AiSpiritConsent.owner_id == user.id,
        AiSpiritConsent.learning_enabled.is_(True),
        AiSpiritConsent.revoked_at.is_(None),
    ).first()

    if not consent:
        raise HTTPException(
            status_code=400,
            detail="Give AI Spirit learning consent first.",
        )

    spirit = db.query(AiSpirit).filter(
        AiSpirit.owner_id == user.id
    ).first()

    if not spirit:
        spirit = AiSpirit(owner_id=user.id)
        db.add(spirit)

    spirit.enabled = True

    db.commit()

    return {
        "success": True,
        "enabled": True,
        "availability_mode": spirit.availability_mode,
    }


# --------------------------------------------------
# DISABLE AI SPIRIT
# --------------------------------------------------

@router.post("/disable")
async def disable_spirit(
    user=Depends(authenticated_user),
    db: Session = Depends(get_db),
):
    spirit = db.query(AiSpirit).filter(
        AiSpirit.owner_id == user.id
    ).first()

    if spirit:
        spirit.enabled = False
        spirit.manually_available = False
        db.commit()

    return {
        "success": True,
        "enabled": False,
    }


# --------------------------------------------------
# GET SETTINGS
# --------------------------------------------------

@router.get("/settings")
async def get_settings(
    user=Depends(authenticated_user),
    db: Session = Depends(get_db),
):
    spirit = db.query(AiSpirit).filter(
        AiSpirit.owner_id == user.id
    ).first()

    consent = db.query(AiSpiritConsent).filter(
        AiSpiritConsent.owner_id == user.id
    ).first()

    return {
        "enabled": bool(spirit and spirit.enabled),
        "availability_mode": (
            spirit.availability_mode if spirit else "offline_only"
        ),
        "manually_available": bool(
            spirit and spirit.manually_available
        ),
        "learning_enabled": bool(
            consent
            and consent.learning_enabled
            and not consent.revoked_at
        ),
        "allow_connected_users": bool(
            consent
            and consent.learning_enabled
            and not consent.revoked_at
            and consent.allow_connected_users
        ),
    }


# --------------------------------------------------
# UPDATE SETTINGS
# --------------------------------------------------

@router.put("/settings")
async def update_settings(
    body: SpiritSettingsUpdate,
    user=Depends(authenticated_user),
    db: Session = Depends(get_db),
):
    spirit = db.query(AiSpirit).filter(
        AiSpirit.owner_id == user.id
    ).first()

    if not spirit:
        spirit = AiSpirit(owner_id=user.id)
        db.add(spirit)

    if body.enabled is True:
        consent = db.query(AiSpiritConsent).filter(
            AiSpiritConsent.owner_id == user.id,
            AiSpiritConsent.learning_enabled.is_(True),
            AiSpiritConsent.revoked_at.is_(None),
        ).first()

        if not consent:
            raise HTTPException(
                status_code=400,
                detail="Learning consent is required.",
            )

    if body.enabled is not None:
        spirit.enabled = body.enabled

        if not body.enabled:
            spirit.manually_available = False

    if body.availability_mode is not None:
        spirit.availability_mode = body.availability_mode

    if body.manually_available is not None:
        if body.manually_available and not spirit.enabled:
            raise HTTPException(
                status_code=400,
                detail="Enable AI Spirit before making it manually available.",
            )

        if body.manually_available:
            consent = db.query(AiSpiritConsent).filter(
                AiSpiritConsent.owner_id == user.id,
                AiSpiritConsent.learning_enabled.is_(True),
                AiSpiritConsent.revoked_at.is_(None),
            ).first()

            if not consent:
                raise HTTPException(
                    status_code=400,
                    detail="Learning consent is required.",
                )

        spirit.manually_available = body.manually_available

    db.commit()

    return {
        "success": True,
        "enabled": spirit.enabled,
        "availability_mode": spirit.availability_mode,
        "manually_available": spirit.manually_available,
    }


# --------------------------------------------------
# GET OWNER PROFILE
# --------------------------------------------------

@router.get("/profile")
async def get_profile(
    user=Depends(authenticated_user),
    db: Session = Depends(get_db),
):
    profile = db.query(AiSpiritProfile).filter(
        AiSpiritProfile.owner_id == user.id
    ).first()

    return {
        "language": profile.language if profile else None,
        "tone": profile.tone if profile else None,
        "style_summary": profile.style_summary if profile else None,
        "profile_data": profile.profile_data if profile else {},
        "source_message_count": (
            profile.source_message_count if profile else 0
        ),
    }


# --------------------------------------------------
# LIST OWNER MEMORIES
# --------------------------------------------------

@router.get("/memories")
async def list_memories(
    user=Depends(authenticated_user),
    db: Session = Depends(get_db),
):
    rows = db.query(AiSpiritMemory).filter(
        AiSpiritMemory.owner_id == user.id
    ).order_by(
        AiSpiritMemory.created_at.desc()
    ).limit(200).all()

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
    db.query(AiSpiritMemory).filter(
        AiSpiritMemory.owner_id == user.id
    ).delete(synchronize_session=False)

    profile = db.query(AiSpiritProfile).filter(
        AiSpiritProfile.owner_id == user.id
    ).first()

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

    spirit = db.query(AiSpirit).filter(
        AiSpirit.owner_id == owner_id,
        AiSpirit.enabled.is_(True),
    ).first()

    if not spirit:
        raise HTTPException(
            status_code=404,
            detail="This AI Spirit is not enabled.",
        )

    consent = db.query(AiSpiritConsent).filter(
        AiSpiritConsent.owner_id == owner_id,
        AiSpiritConsent.learning_enabled.is_(True),
        AiSpiritConsent.allow_connected_users.is_(True),
        AiSpiritConsent.revoked_at.is_(None),
    ).first()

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
        owner = db.query(User).filter(
            User.id == owner_id
        ).first()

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

    conversation = db.query(AiSpiritConversation).filter(
        AiSpiritConversation.owner_id == owner_id,
        AiSpiritConversation.visitor_id == visitor.id,
    ).first()

    if not conversation:
        conversation = AiSpiritConversation(
            owner_id=owner_id,
            visitor_id=visitor.id,
        )
        db.add(conversation)
        db.flush()

    history_rows = db.query(AiSpiritMessage).filter(
        AiSpiritMessage.conversation_id == conversation.id
    ).order_by(
        AiSpiritMessage.created_at.desc()
    ).limit(8).all()

    history_rows.reverse()

    history = [
        {
            "role": (
                "assistant"
                if x.sender_type == "ai_spirit"
                else "user"
            ),
            "content": x.content,
        }
        for x in history_rows
    ]

    db.add(AiSpiritMessage(
        conversation_id=conversation.id,
        sender_id=visitor.id,
        sender_type="user",
        content=body.message,
    ))

    db.flush()

    profile = db.query(AiSpiritProfile).filter(
        AiSpiritProfile.owner_id == owner_id
    ).first()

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
                db.query(User.name)
                .filter(User.id == owner_id)
                .scalar()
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

    db.add(AiSpiritMessage(
        conversation_id=conversation.id,
        sender_id=owner_id,
        sender_type="ai_spirit",
        content=answer,
    ))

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
    rows = db.query(AiSpiritConversation).filter(
        or_(
            AiSpiritConversation.owner_id == user.id,
            AiSpiritConversation.visitor_id == user.id,
        )
    ).order_by(
        AiSpiritConversation.updated_at.desc()
    ).limit(100).all()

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


# --------------------------------------------------
# CONVERSATION MESSAGES
# --------------------------------------------------

@router.get("/conversations/{conversation_id}/messages")
async def conversation_messages(
    conversation_id: int,
    user=Depends(authenticated_user),
    db: Session = Depends(get_db),
):
    conversation = db.query(AiSpiritConversation).filter(
        AiSpiritConversation.id == conversation_id,
        or_(
            AiSpiritConversation.owner_id == user.id,
            AiSpiritConversation.visitor_id == user.id,
        ),
    ).first()

    if not conversation:
        raise HTTPException(
            status_code=404,
            detail="Conversation not found.",
        )

    rows = db.query(AiSpiritMessage).filter(
        AiSpiritMessage.conversation_id == conversation.id
    ).order_by(
        AiSpiritMessage.created_at.asc()
    ).limit(500).all()

    return [
        {
            "id": row.id,
            "sender_id": row.sender_id,
            "sender_type": row.sender_type,
            "ai_label": (
                "AI Spirit"
                if row.sender_type == "ai_spirit"
                else None
            ),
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
    memory = db.query(AiSpiritMemory).filter(
        AiSpiritMemory.id == memory_id,
        AiSpiritMemory.owner_id == user.id,
    ).first()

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
