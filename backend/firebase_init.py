"""
Firebase Admin SDK bootstrap.

Looks for a service account JSON in three places, in order:

    1. GOOGLE_APPLICATION_CREDENTIALS env var (path to JSON)
    2. backend/firebase-service-account.json
    3. <repo-root>/firebase-service-account.json

If none exists, or if initialisation fails, this function logs and
returns False — the app continues without push notifications. Every
caller already treats push as best-effort, so this is the intended
degraded mode.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import firebase_admin
from firebase_admin import credentials

logger = logging.getLogger(__name__)

SERVICE_ACCOUNT_FILENAME = "firebase-service-account.json"


def init_firebase() -> bool:
    """
    Initialise Firebase Admin (idempotent).

    Returns:
        True  — Firebase is ready (or was already initialised).
        False — no credentials found, or initialisation failed.
    """
    if firebase_admin._apps:
        logger.info("[firebase] Already initialized")
        return True

    candidates: list[Path] = []

    env_path = os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    if env_path:
        candidates.append(Path(env_path))

    backend_dir = Path(__file__).resolve().parent
    candidates.append(backend_dir / SERVICE_ACCOUNT_FILENAME)

    project_root = backend_dir.parent
    candidates.append(project_root / SERVICE_ACCOUNT_FILENAME)

    cred_path: Path | None = None
    for candidate in candidates:
        if candidate.exists() and candidate.is_file():
            cred_path = candidate
            break

    if cred_path is None:
        logger.warning(
            "[firebase] Service account JSON not found in any of:\n"
            + "\n".join(f"   - {c}" for c in candidates)
            + "\n[firebase] Push notifications DISABLED. "
            "Download the JSON from Firebase Console → Project Settings → "
            "Service Accounts → Generate new private key, and place it at "
            f"backend/{SERVICE_ACCOUNT_FILENAME}"
        )
        return False

    try:
        cred = credentials.Certificate(str(cred_path))
        firebase_admin.initialize_app(cred)
        logger.info("[firebase] Initialized with %s", cred_path)
        return True

    except Exception as exc:
        logger.error(
            "[firebase] Init failed with %s: %r", cred_path, exc
        )
        logger.error("[firebase] Push notifications DISABLED")
        return False