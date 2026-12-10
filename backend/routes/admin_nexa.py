# =========================================================
# USANEX — ADMIN NEXA DOCUMENT MANAGEMENT
# backend/routes/admin_nexa.py
# =========================================================
"""
Admin endpoints for the RAG knowledge base.

`/api/admin/nexa/documents` supports listing, uploading, and deleting
sources. Only `.pdf` and `.txt` files are accepted; each upload is
chunked and embedded before the response returns.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy.orm import Session

from backend.config import settings
from backend.database.admin_models import AdminUser
from backend.database.database import get_db
from backend.routes.admin_auth import get_current_admin
from backend.services.rag import RAGAgent, vector_store

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/admin/nexa", tags=["Admin NEXA"])

# Module-scoped agent — its constructor is stateless.
_agent = RAGAgent()

_ALLOWED_EXTENSIONS = (".pdf", ".txt")


@router.get("/documents")
def list_documents(
    db: Session = Depends(get_db),
    _: AdminUser = Depends(get_current_admin),
):
    return {
        "success": True,
        "documents": vector_store.list_sources(db),
        "chunks": vector_store.count(db),
    }


@router.post("/documents/upload")
async def upload_document(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    _: AdminUser = Depends(get_current_admin),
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
            detail=f"Max {settings.max_upload_bytes // (1024 * 1024)} MB.",
        )

    try:
        result = await _agent.ingest_document(
            db=db, data=data, filename=file.filename
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception:
        logger.exception("[Admin NEXA] Ingestion failed")
        raise HTTPException(status_code=500, detail="Ingestion failed")

    return {
        "success": True,
        "message": "Document indexed successfully",
        "filename": result["filename"],
        "chunks_count": result["chunks_count"],
    }


@router.delete("/documents/{source_name:path}")
def delete_document(
    source_name: str,
    db: Session = Depends(get_db),
    _: AdminUser = Depends(get_current_admin),
):
    count = vector_store.delete_source(db, source_name)
    if count == 0:
        raise HTTPException(status_code=404, detail="Document not found")
    return {
        "success": True,
        "deleted_chunks": count,
        "source": source_name,
    }