# backend/services/rag/agent.py
"""
Orchestrates embed → retrieve → generate.
"""

import logging

from sqlalchemy.orm import Session

from backend.config import settings
from . import vector_store
from .embedder import Embedder
from .generator import LLMGenerator
from .loader import DocumentLoader

logger = logging.getLogger(__name__)


class RAGAgent:
    def __init__(self):
        self.loader = DocumentLoader()
        self.embedder = Embedder()
        self.llm = LLMGenerator()

    # ----------------------------------------
    # Ingestion
    # ----------------------------------------
    async def ingest_document(
        self,
        db: Session,
        data: bytes,
        filename: str,
    ) -> dict:
        chunks = self.loader.load_and_chunk(data, filename)

        if not chunks:
            raise ValueError(
                "No extractable text was found in this document. "
                "Scanned PDFs and binary-only files are not supported."
            )

        embeddings = await self.embedder.embed_texts(chunks)

        source_name = (filename or "unknown").split("/")[-1].split("\\")[-1]
        count = vector_store.add_documents(
            db, chunks, embeddings, source_name
        )

        return {
            "filename": source_name,
            "chunks_count": count,
        }

    # ----------------------------------------
    # Query
    # ----------------------------------------
    async def ask(
        self,
        db: Session,
        query: str,
        history: list[dict] | None = None,
    ) -> dict:
        query_vector = await self.embedder.embed_query(query)

        context_chunks = vector_store.search(
            db, query_vector, settings.top_k
        )

        answer = await self.llm.generate_answer(
            query, context_chunks, history
        )

        return {
            "answer": answer,
            "sources": context_chunks,
        }