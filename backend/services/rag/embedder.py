
"""
NEXA — Gemini Text Embedder
Google GenAI SDK
Supports:
- Document embeddings
- Query embeddings
- Async FastAPI execution
- API key validation
- Error handling
"""

import asyncio
import logging

from fastapi.concurrency import run_in_threadpool
from google import genai
from google.genai import types
from google.genai import errors

from backend.config import settings


logger = logging.getLogger(__name__)

RATE_LIMIT_DELAY = 0.1


class Embedder:

    def __init__(self):

        # ----------------------------------
        # API KEY
        # ----------------------------------

        api_key = str(
            settings.gemini_api_key or ""
        ).strip()

        if not api_key:
            raise RuntimeError(
                "GEMINI_API_KEY missing in .env"
            )

        # Do not print the API key in logs.
        if api_key.lower().startswith("bearer "):
            raise RuntimeError(
                "Invalid GEMINI_API_KEY: "
                "Use a Google AI Studio API key, "
                "not an OAuth Bearer token."
            )

        # ----------------------------------
        # GEMINI CLIENT
        # ----------------------------------

        self.client = genai.Client(
            api_key=api_key
        )

        # ----------------------------------
        # EMBEDDING CONFIGURATION
        # ----------------------------------

        self.model = str(
            settings.embedding_model or
            "gemini-embedding-001"
        ).strip()

        self.dimensions = int(
            settings.embedding_dimensions or 768
        )

        if not self.model:
            raise RuntimeError(
                "Embedding model is missing."
            )

        if self.dimensions not in (768, 1536, 3072):
            raise RuntimeError(
                "Invalid embedding dimensions. "
                "Use 768, 1536 or 3072."
            )

        logger.info(
            "NEXA Embedder initialized | "
            "Model: %s | Dimensions: %s",
            self.model,
            self.dimensions
        )

    # ==================================
    # SYNCHRONOUS EMBEDDING
    # ==================================

    def _embed_sync(
        self,
        text: str,
        task_type: str
    ) -> list[float]:

        if not text or not text.strip():
            raise ValueError(
                "Embedding text cannot be empty."
            )

        try:

            response = self.client.models.embed_content(
                model=self.model,
                contents=text.strip(),
                config=types.EmbedContentConfig(
                    task_type=task_type,
                    output_dimensionality=self.dimensions
                )
            )

            if not response.embeddings:
                raise RuntimeError(
                    "Gemini returned empty embeddings."
                )

            values = response.embeddings[0].values

            if values is None:
                raise RuntimeError(
                    "Gemini returned an empty vector."
                )

            vector = list(values)

            if len(vector) != self.dimensions:
                raise ValueError(
                    f"Dimension mismatch: expected "
                    f"{self.dimensions}, got {len(vector)}"
                )

            return vector

        except errors.ClientError as exc:

            logger.error(
                "Gemini API client error: %s",
                exc
            )

            if exc.code == 401:
                raise RuntimeError(
                    "Gemini authentication failed. "
                    "Check GEMINI_API_KEY in .env. "
                    "Use a valid Google AI Studio API key."
                ) from exc

            if exc.code == 403:
                raise RuntimeError(
                    "Gemini access denied. "
                    "Check API key restrictions and API access."
                ) from exc

            if exc.code == 429:
                raise RuntimeError(
                    "Gemini rate limit exceeded. "
                    "Please retry later."
                ) from exc

            raise

        except errors.ServerError as exc:

            logger.exception(
                "Gemini server error"
            )

            raise RuntimeError(
                "Gemini server temporarily unavailable."
            ) from exc

        except Exception:

            logger.exception(
                "Embedding failed | Task: %s",
                task_type
            )

            raise

    # ==================================
    # EMBED DOCUMENTS
    # ==================================

    async def embed_texts(
        self,
        texts: list[str]
    ) -> list[list[float]]:

        if not texts:
            return []

        embeddings = []

        for index, text in enumerate(texts):

            vector = await run_in_threadpool(
                self._embed_sync,
                text,
                "RETRIEVAL_DOCUMENT"
            )

            embeddings.append(vector)

            if index < len(texts) - 1:
                await asyncio.sleep(
                    RATE_LIMIT_DELAY
                )

        return embeddings

    # ==================================
    # EMBED USER QUERY
    # ==================================

    async def embed_query(
        self,
        text: str
    ) -> list[float]:

        return await run_in_threadpool(
            self._embed_sync,
            text,
            "RETRIEVAL_QUERY"
        )

    # ==================================
    # CLOSE CLIENT
    # ==================================

    def close(self):

        if getattr(self, "client", None):

            self.client.close()

            logger.info(
                "NEXA Embedder client closed."
            )
