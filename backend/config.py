
# =========================================================
# USANEX - APPLICATION CONFIGURATION
# backend/config.py
#
# Features:
# - Environment variable management
# - Upstash Redis TLS validation
# - Database configuration
# - Session configuration
# - Cloudinary configuration
# - Gemini / RAG configuration
# - File upload configuration
# =========================================================

import os
import logging
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

logger = logging.getLogger(__name__)


# =========================================================
# BASE DIRECTORY & ENVIRONMENT
# =========================================================

BASE_DIR = Path(__file__).resolve().parents[1]

ENV_FILE = BASE_DIR / ".env"

# Load project root .env
load_dotenv(
    dotenv_path=ENV_FILE,
    override=False,
)

logger.info(
    "Usanex environment loaded from: %s",
    ENV_FILE
)


# =========================================================
# SETTINGS CLASS
# =========================================================

class Settings:

    def __init__(self):

        # -------------------------------------------------
        # APPLICATION SETTINGS
        # -------------------------------------------------

        self.app_name = os.getenv(
            "APP_NAME",
            "Usanex"
        )

        self.environment = os.getenv(
            "ENVIRONMENT",
            "development"
        )

        self.secret_key = os.getenv(
            "SECRET_KEY",
            "change-me"
        )

        # -------------------------------------------------
        # DATABASE SETTINGS
        # -------------------------------------------------

        self.database_url = os.getenv(
            "DATABASE_URL",
            ""
        ).strip()

        # -------------------------------------------------
        # CORS SETTINGS
        # -------------------------------------------------

        self.cors_origins = os.getenv(
            "CORS_ORIGINS",
            "*"
        )

        # -------------------------------------------------
        # SESSION SETTINGS
        # -------------------------------------------------

        self.session_cookie_name = os.getenv(
            "SESSION_COOKIE_NAME",
            "usanex_session"
        )

        self.session_duration_days = int(
            os.getenv(
                "SESSION_DURATION_DAYS",
                "30"
            )
        )

        # -------------------------------------------------
        # CLOUDINARY SETTINGS
        # -------------------------------------------------

        self.cloudinary_url = os.getenv(
            "CLOUDINARY_URL",
            ""
        )

        self.cloudinary_cloud_name = os.getenv(
            "CLOUDINARY_CLOUD_NAME",
            ""
        )

        self.cloudinary_api_key = os.getenv(
            "CLOUDINARY_API_KEY",
            ""
        )

        self.cloudinary_api_secret = os.getenv(
            "CLOUDINARY_API_SECRET",
            ""
        )

        # -------------------------------------------------
        # UPSTASH REDIS SETTINGS
        # -------------------------------------------------

        self.redis_url = os.getenv(
            "REDIS_URL",
            ""
        ).strip()

        self._validate_redis_url()

        # -------------------------------------------------
        # GEMINI / RAG SETTINGS
        # -------------------------------------------------

        self.gemini_api_key = os.getenv(
            "GEMINI_API_KEY",
            ""
        )

        self.llm_model = (
            os.getenv("LLM_MODEL")
            or "gemini-3.8-flash"
        )

        self.embedding_model = (
            os.getenv("EMBEDDING_MODEL")
            or "gemini-embedding-001"
        )

        self.embedding_dimensions = int(
            os.getenv(
                "EMBEDDING_DIMENSIONS",
                "768"
            )
        )

        # -------------------------------------------------
        # RAG CHUNK SETTINGS
        # -------------------------------------------------

        self.chunk_size = int(
            os.getenv("CHUNK_SIZE", "500")
        )

        self.chunk_overlap = int(
            os.getenv("CHUNK_OVERLAP", "50")
        )

        self.top_k = int(
            os.getenv("TOP_K", "3")
        )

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
    # REDIS URL VALIDATION
    # =====================================================

    def _validate_redis_url(self):

        if not self.redis_url:

            logger.warning(
                "REDIS_URL is missing. "
                "Redis features will be unavailable."
            )

            return

        # Upstash requires TLS.
        if not self.redis_url.startswith("rediss://"):

            raise ValueError(
                "Invalid REDIS_URL scheme. "
                "Upstash Redis requires rediss://. "
                "Do not use redis:// or localhost."
            )

        try:

            parsed = urlsplit(self.redis_url)

            if not parsed.hostname:

                raise ValueError(
                    "Redis hostname is missing."
                )

            if parsed.port != 6379:

                raise ValueError(
                    "Upstash Redis URL must use port 6379."
                )

            if not parsed.password:

                raise ValueError(
                    "Redis password is missing."
                )

        except ValueError as exc:

            raise ValueError(
                f"Invalid Upstash Redis configuration: {exc}"
            ) from exc

        logger.info(
            "Upstash Redis TLS configuration validated. Host: %s",
            parsed.hostname
        )

    # =====================================================
    # REDIS STATUS
    # =====================================================

    @property
    def redis_enabled(self) -> bool:

        return bool(self.redis_url)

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

logger.info(
    "%s configuration initialized. Environment: %s",
    settings.app_name,
    settings.environment
)
