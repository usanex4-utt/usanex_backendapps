# backend/services/rag/loader.py
"""
PDF / TXT text extraction + overlap chunking.
Accepts raw bytes so no temp files are written to disk.
"""

import io

from pypdf import PdfReader

from backend.config import settings


class DocumentLoader:
    def __init__(self):
        self.chunk_size = settings.chunk_size
        self.overlap = settings.chunk_overlap

    def load_and_chunk(self, data: bytes, filename: str) -> list[str]:
        text = self._extract_text(data, filename)
        return self._chunk(text)

    def _extract_text(self, data: bytes, filename: str) -> str:
        name = (filename or "").lower()

        if name.endswith(".pdf"):
            reader = PdfReader(io.BytesIO(data))
            parts = []
            for page in reader.pages:
                parts.append(page.extract_text() or "")
            return "\n".join(parts)

        if name.endswith(".txt"):
            return data.decode("utf-8", errors="ignore")

        raise ValueError("Only .pdf and .txt files are supported")

    def _chunk(self, text: str) -> list[str]:
        text = (text or "").strip()
        if not text:
            return []

        chunks: list[str] = []
        start = 0
        n = len(text)

        while start < n:
            end = min(start + self.chunk_size, n)

            if end < n:
                # Prefer a paragraph / sentence / word boundary.
                for sep in ("\n\n", "\n", ". ", " "):
                    idx = text.rfind(sep, start, end)
                    if idx > start + self.chunk_size // 2:
                        end = idx + len(sep)
                        break

            chunk = text[start:end].strip()
            if chunk:
                chunks.append(chunk)

            if end >= n:
                break

            start = max(end - self.overlap, start + 1)

        return chunks
