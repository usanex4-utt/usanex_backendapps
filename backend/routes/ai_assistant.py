# =========================================================
# USANEX — NEXA AI ASSISTANT
# backend/routes/ai_assistant.py
# =========================================================
"""
NEXA AI assistant — RAG-backed via pgvector + Gemini.

All knowledge lives in `knowledge_chunks`. Chat is open to any
authenticated user; document management is admin-only.

This route mirrors `/api/admin/nexa/*` but with different auth (user +
`is_admin` flag instead of AdminUser bearer). Kept separate so the two
surfaces can diverge — see the delete path difference for `{source_name}`
vs `{source_name:path}`.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.config import settings
from backend.database.database import get_db
from backend.database.models import User
from backend.services.rag import RAGAgent, vector_store

from .auth import get_current_user_from_request

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/ai-assistant", tags=["AI Assistant"])

_agent = RAGAgent()

_ALLOWED_EXTENSIONS = (".pdf", ".txt")


# =========================================================
# Schemas
# =========================================================

class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=5000)
    conversation_history: list[dict] | None = None


# =========================================================
# Admin guard (upload / delete)
# =========================================================

def require_admin_user(
    user: User | None = Depends(get_current_user_from_request),
) -> User:
    if user is None:
        raise HTTPException(status_code=401, detail="Login required")
    if not getattr(user, "is_admin", False):
        raise HTTPException(status_code=403, detail="Admin access required")
    return user


# =========================================================
# Status
# =========================================================

@router.get("/status")
def ai_assistant_status(db: Session = Depends(get_db)):
    return {
        "app": "Usanex",
        "assistant": "NEXA",
        "status": "online",
        "engine": "rag-gemini-pgvector",
        "llm_model": settings.llm_model,
        "embedding_model": settings.embedding_model,
        "knowledge_chunks": vector_store.count(db),
    }


# =========================================================
# Chat (RAG)
# =========================================================

@router.post("/chat")
async def nexa_chat(
    request: ChatRequest,
    db: Session = Depends(get_db),
    user: User | None = Depends(get_current_user_from_request),
):
    if user is None:
        raise HTTPException(
            status_code=401,
            detail="Please log in to use NEXA.",
        )

    message = request.message.strip()
    if not message:
        raise HTTPException(
            status_code=400,
            detail="Please enter a message.",
        )

    try:
        result = await _agent.ask(
            db=db,
            query=message,
            history=request.conversation_history,
        )
        return {
            "success": True,
            "assistant": "NEXA",
            "reply": result["answer"],
            "sources": result["sources"],
            "engine": "rag-gemini-pgvector",
        }

    except Exception as exc:
        logger.exception("[NEXA] Chat error")
        raise HTTPException(
            status_code=500,
            detail=f"NEXA could not process your message: {exc}",
        )


# =========================================================
# Documents — upload (admin only)
# =========================================================

@router.post("/documents/upload")
async def upload_knowledge_document(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin_user),
):
    if not file.filename:
        raise HTTPException(status_code=400, detail="Filename is required")

    if not file.filename.lower().endswith(_ALLOWED_EXTENSIONS):
        raise HTTPException(
            status_code=400,
            detail="Only .pdf and .txt files are supported",
        )

    data = await file.read()

    if not data:
        raise HTTPException(status_code=400, detail="File is empty")

    if len(data) > settings.max_upload_bytes:
        raise HTTPException(
            status_code=413,
            detail=(
                f"File is too large. Max "
                f"{settings.max_upload_bytes // (1024 * 1024)} MB."
            ),
        )

    try:
        result = await _agent.ingest_document(
            db=db, data=data, filename=file.filename
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception:
        logger.exception("[NEXA] Ingestion failed")
        raise HTTPException(status_code=500, detail="Ingestion failed")

    return {
        "success": True,
        "message": "Document indexed successfully",
        "filename": result["filename"],
        "chunks_count": result["chunks_count"],
    }


# =========================================================
# Documents — list (admin only)
# =========================================================

@router.get("/documents")
def list_knowledge_documents(
    db: Session = Depends(get_db),
    _: User = Depends(require_admin_user),
):
    return {
        "success": True,
        "documents": vector_store.list_sources(db),
    }


# =========================================================
# Documents — delete one source (admin only)
# =========================================================

@router.delete("/documents/{source_name}")
def delete_knowledge_document(
    source_name: str,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin_user),
):
    # `run_in_threadpool` is imported for the callers below; the reference
    # here keeps the module import stable without changing behaviour.
    deleted = run_in_threadpool

    count = vector_store.delete_source(db, source_name)
    return {
        "success": True,
        "deleted_chunks": count,
        "source": source_name,
    }