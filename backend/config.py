# backend/config.py
import os
import logging
from pathlib import Path
from dotenv import load_dotenv

logger = logging.getLogger(__name__)


# =========================================================
# BASE DIRECTORY & ENVIRONMENT
# =========================================================

BASE_DIR = Path(__file__).resolve().parents[1]

ENV_FILE = BASE_DIR / ".env"

load_dotenv(ENV_FILE)


# =========================================================
# SETTINGS CLASS
# =========================================================

class Settings:

    def __init__(self):

        # -------------------------------------------------
        # APPLICATION SETTINGS
        # -------------------------------------------------

        self.app_name = os.getenv("APP_NAME", "Usanex")
        self.environment = os.getenv("ENVIRONMENT", "development")
        self.secret_key = os.getenv("SECRET_KEY", "change-me")

        # -------------------------------------------------
        # DATABASE SETTINGS
        # -------------------------------------------------

        self.database_url = os.getenv("DATABASE_URL", "")

        # -------------------------------------------------
        # CORS SETTINGS
        # -------------------------------------------------

        self.cors_origins = os.getenv("CORS_ORIGINS", "*")

        # -------------------------------------------------
        # SESSION SETTINGS
        # -------------------------------------------------

        self.session_cookie_name = os.getenv(
            "SESSION_COOKIE_NAME", "usanex_session"
        )
        self.session_duration_days = int(
            os.getenv("SESSION_DURATION_DAYS", "30")
        )

        # -------------------------------------------------
        # CLOUDINARY SETTINGS
        # -------------------------------------------------

        self.cloudinary_url = os.getenv("CLOUDINARY_URL", "")
        self.cloudinary_cloud_name = os.getenv(
            "CLOUDINARY_CLOUD_NAME", ""
        )
        self.cloudinary_api_key = os.getenv(
            "CLOUDINARY_API_KEY", ""
        )
        self.cloudinary_api_secret = os.getenv(
            "CLOUDINARY_API_SECRET", ""
        )

        # -------------------------------------------------
        # UPSTASH REDIS SETTINGS
        # -------------------------------------------------

        self.redis_url = os.getenv("REDIS_URL", "").strip()

        if self.redis_url:
            if not self.redis_url.startswith(
                ("rediss://", "redis://")
            ):
                raise ValueError(
                    "Invalid REDIS_URL. "
                    "Use rediss:// for Upstash Redis."
                )
            if self.redis_url.startswith("redis://"):
                logger.warning(
                    "REDIS_URL is using redis:// without TLS. "
                    "For Upstash production, use rediss://."
                )

        # -------------------------------------------------
        # GEMINI / RAG SETTINGS
        # -------------------------------------------------

        self.gemini_api_key = os.getenv("GEMINI_API_KEY", "")

        # Valid generation model.
        # FIXED: gemini-2.0-flash was retired on 2026-06-01.
        # gemini-3.8-flash is the current stable Flash model.
        self.llm_model = (
            os.getenv("LLM_MODEL") or "gemini-3.8-flash"
        )

        # Valid embedding model.
        # FIXED: models/text-embedding-004 retired on 2026-01-14.
        # gemini-embedding-001 is the current stable embedding model.
        self.embedding_model = (
            os.getenv("EMBEDDING_MODEL")
            or "gemini-embedding-001"
        )

        self.embedding_dimensions = int(
            os.getenv("EMBEDDING_DIMENSIONS") or "768"
        )

        # -------------------------------------------------
        # RAG CHUNK SETTINGS
        # -------------------------------------------------

        self.chunk_size = int(os.getenv("CHUNK_SIZE", "500"))
        self.chunk_overlap = int(os.getenv("CHUNK_OVERLAP", "50"))
        self.top_k = int(os.getenv("TOP_K", "3"))

        # -------------------------------------------------
        # FILE UPLOAD SETTINGS
        # -------------------------------------------------

        self.max_upload_bytes = int(
            os.getenv(
                "MAX_UPLOAD_BYTES",
                str(20 * 1024 * 1024)
            )
        )

    # =====================================================
    # CORS ORIGINS LIST
    # =====================================================

    @property
    def cors_origins_list(self) -> list[str]:

        raw = self.cors_origins.strip()

        if raw == "*":
            return ["*"]

        return [
            item.strip()
            for item in raw.split(",")
            if item.strip()
        ]


# =========================================================
# GLOBAL SETTINGS INSTANCE
# =========================================================

settings = Settings()