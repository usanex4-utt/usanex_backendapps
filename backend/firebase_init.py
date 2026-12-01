# backend/firebase_init.py
import os
import logging
from pathlib import Path

import firebase_admin
from firebase_admin import credentials

logger = logging.getLogger(__name__)


def init_firebase():
    """
    Firebase Admin SDK initialize karta hai (idempotent).

    Credentials 3 jagah se dhoondhta hai:
      1. GOOGLE_APPLICATION_CREDENTIALS env var (path to JSON)
      2. backend/firebase-service-account.json
      3. project-root/firebase-service-account.json

    Agar nahi mile to WARN karta hai aur return karta hai — app crash nahi hoti.
    Push notifications skip ho jaate hain, baaki app normal chalti rehti hai.
    """
    if firebase_admin._apps:
        logger.info("[firebase] Already initialized")
        return True

    # ── Candidate paths ─────────────────────────────────
    candidates = []

    # 1. Env var
    env_path = os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    if env_path:
        candidates.append(Path(env_path))

    # 2. backend/firebase-service-account.json
    backend_dir = Path(__file__).resolve().parent
    candidates.append(backend_dir / "firebase-service-account.json")

    # 3. project-root/firebase-service-account.json
    project_root = backend_dir.parent
    candidates.append(project_root / "firebase-service-account.json")

    # ── Find first valid file ──────────────────────────
    cred_path = None
    for c in candidates:
        if c.exists() and c.is_file():
            cred_path = c
            break

    if cred_path is None:
        logger.warning(
            "[firebase] Service account JSON not found in any of:\n"
            + "\n".join(f"   - {c}" for c in candidates)
            + "\n[firebase] Push notifications DISABLED. "
            "Download the JSON from Firebase Console → Project Settings → "
            "Service Accounts → Generate new private key, and place it at "
            "backend/firebase-service-account.json"
        )
        return False

    # ── Try to initialize ──────────────────────────────
    try:
        cred = credentials.Certificate(str(cred_path))
        firebase_admin.initialize_app(cred)
        logger.info(f"[firebase] Initialized with {cred_path}")
        return True
    except Exception as e:
        logger.error(f"[firebase] Init failed with {cred_path}: {e!r}")
        logger.error("[firebase] Push notifications DISABLED")
        return False