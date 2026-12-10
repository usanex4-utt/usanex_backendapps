"""
Application configuration.

Reads every setting from environment variables (or `.env` at the repo
root) exactly once at import time. Every module imports the shared
`settings` instance — do not construct `Settings()` elsewhere.

The Redis URL is validated here *and* in `core.redis_client.get_redis_url()`.
That duplication is intentional: this module fails fast at boot, while
`get_redis_url()` provides a second check with a different error message
that some tests rely on.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parents[1]
ENV_FILE = BASE_DIR / ".env"

load_dotenv(dotenv_path=ENV_FILE, override=False)

logger.info("Usanex environment loaded from: %s", ENV_FILE)


class Settings:
    """Static snapshot of environment configuration."""

    def __init__(self) -> None:
        # -------------------------------------------------
        # Application
        # -------------------------------------------------
        self.app_name = os.getenv("APP_NAME", "Usanex")
        self.environment = os.getenv("ENVIRONMENT", "development").strip().lower()
        self.secret_key = os.getenv("SECRET_KEY", "change-me")

        # -------------------------------------------------
        # Database
        # -------------------------------------------------
        self.database_url = os.getenv("DATABASE_URL", "").strip()

        # -------------------------------------------------
        # CORS
        # -------------------------------------------------
        self.cors_origins = os.getenv("CORS_ORIGINS", "*")

        # -------------------------------------------------
        # Session
        # -------------------------------------------------
        self.session_cookie_name = os.getenv(
            "SESSION_COOKIE_NAME", "usanex_session"
        )
        self.session_duration_days = int(
            os.getenv("SESSION_DURATION_DAYS", "30")
        )

        # -------------------------------------------------
        # Cloudinary
        # -------------------------------------------------
        self.cloudinary_url = os.getenv("CLOUDINARY_URL", "")
        self.cloudinary_cloud_name = os.getenv("CLOUDINARY_CLOUD_NAME", "")
        self.cloudinary_api_key = os.getenv("CLOUDINARY_API_KEY", "")
        self.cloudinary_api_secret = os.getenv("CLOUDINARY_API_SECRET", "")

        # -------------------------------------------------
        # Redis (validated immediately)
        # -------------------------------------------------
        self.redis_url = os.getenv("REDIS_URL", "").strip()
        self._validate_redis_url()

        # -------------------------------------------------
        # Gemini / RAG
        # -------------------------------------------------
        self.gemini_api_key = os.getenv("GEMINI_API_KEY", "")
        self.llm_model = os.getenv("LLM_MODEL") or "gemini-3.8-flash"
        self.embedding_model = (
            os.getenv("EMBEDDING_MODEL") or "gemini-embedding-001"
        )
        self.embedding_dimensions = int(
            os.getenv("EMBEDDING_DIMENSIONS", "768")
        )

        # -------------------------------------------------
        # Chunking
        # -------------------------------------------------
        self.chunk_size = int(os.getenv("CHUNK_SIZE", "500"))
        self.chunk_overlap = int(os.getenv("CHUNK_OVERLAP", "50"))
        self.top_k = int(os.getenv("TOP_K", "3"))

        # -------------------------------------------------
        # Uploads
        # -------------------------------------------------
        self.max_upload_bytes = int(
            os.getenv("MAX_UPLOAD_BYTES", str(20 * 1024 * 1024))
        )

    # =====================================================
    # Redis URL validation
    # =====================================================

    def _validate_redis_url(self) -> None:
        """
        Fail fast at boot on a misconfigured REDIS_URL.

        Dev:  redis:// allowed only to localhost / 127.0.0.1 / ::1; rediss://
              allowed with any port; rediss:// requires a password.
        Prod: rediss:// only, port must be 6379, password required.
        """
        if not self.redis_url:
            logger.warning(
                "REDIS_URL is missing. Redis features will be unavailable."
            )
            return

        try:
            parsed = urlsplit(self.redis_url)
            scheme = parsed.scheme.lower()
            hostname = parsed.hostname
            port = parsed.port

            if scheme not in ("redis", "rediss"):
                raise ValueError(
                    "Redis URL must use redis:// or rediss://."
                )

            if not hostname:
                raise ValueError("Redis hostname is missing.")

            if self.environment in ("development", "dev", "local"):
                if scheme == "redis":
                    allowed_hosts = ("localhost", "127.0.0.1", "::1")
                    if hostname.lower() not in allowed_hosts:
                        raise ValueError(
                            "Non-TLS Redis is allowed only "
                            "for localhost in development."
                        )
                    if port not in (None, 6379):
                        raise ValueError(
                            "Local Redis must use port 6379."
                        )

                elif scheme == "rediss":
                    if port not in (None, 6379):
                        raise ValueError(
                            "Redis TLS must use port 6379."
                        )
                    if not parsed.password:
                        raise ValueError(
                            "Redis password is missing."
                        )

            elif self.environment == "production":
                if scheme != "rediss":
                    raise ValueError(
                        "Production requires Upstash Redis TLS. "
                        "Use a rediss:// URL, not redis://."
                    )
                if port != 6379:
                    raise ValueError(
                        "Production Upstash Redis must use port 6379."
                    )
                if not parsed.password:
                    raise ValueError(
                        "Production Redis password is missing."
                    )

            else:
                raise ValueError(
                    f"Unsupported ENVIRONMENT: {self.environment}"
                )

        except ValueError as exc:
            raise ValueError(
                f"Invalid REDIS_URL configuration: {exc}"
            ) from exc

        logger.info(
            "Redis configuration validated. "
            "Environment: %s | Scheme: %s | Host: %s",
            self.environment,
            scheme,
            hostname,
        )

    # =====================================================
    # Derived properties
    # =====================================================

    @property
    def redis_enabled(self) -> bool:
        return bool(self.redis_url)

    @property
    def cors_origins_list(self) -> list[str]:
        raw = self.cors_origins.strip()

        if raw == "*":
            return ["*"]

        return [item.strip() for item in raw.split(",") if item.strip()]


settings = Settings()

logger.info(
    "%s configuration initialized. Environment: %s",
    settings.app_name,
    settings.environment,
)