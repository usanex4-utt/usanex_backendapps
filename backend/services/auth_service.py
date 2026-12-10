"""
User auth helpers: password hashing, ID and username generation.

Password hashing uses Argon2 (argon2-cffi) with library defaults. All
verify failures return False — callers treat any non-True as "wrong
password" without needing to inspect the exception type.
"""

from __future__ import annotations

import secrets
import string

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError, VerifyMismatchError
from sqlalchemy.orm import Session

from ..database.models import User

_hasher = PasswordHasher()

USER_ID_DIGITS = 10
USERNAME_SUFFIX_DIGITS = 5
USERNAME_ATTEMPTS = 25
USERNAME_TAG = "@usa"


def hash_password(password: str) -> str:
    """Argon2 hash of a plaintext password."""
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """
    Check a plaintext password against a stored Argon2 hash.

    Returns False for mismatches, malformed hashes, and any other
    verification error — the caller cannot distinguish.
    """
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError):
        return False
    except Exception:
        return False


def generate_user_id() -> str:
    """10-digit numeric public user ID."""
    return "".join(
        secrets.choice(string.digits) for _ in range(USER_ID_DIGITS)
    )


def _sanitize_name(name: str) -> str:
    """First alphabetic word of the name, title-cased. Defaults to 'User'."""
    first = name.strip().split()[0] if name.strip() else "User"
    return "".join(ch for ch in first.title() if ch.isalpha()) or "User"


def generate_username(name: str, db: Session) -> str:
    """
    Generate a unique username of the form `<FirstName><5 digits>@usa`.

    Retries up to USERNAME_ATTEMPTS times; raises RuntimeError if every
    candidate collides.
    """
    base = _sanitize_name(name)

    for _ in range(USERNAME_ATTEMPTS):
        suffix = "".join(
            secrets.choice(string.digits)
            for _ in range(USERNAME_SUFFIX_DIGITS)
        )
        candidate = f"{base}{suffix}{USERNAME_TAG}"

        exists = (
            db.query(User.id)
            .filter(User.username == candidate)
            .first()
        )
        if exists is None:
            return candidate

    raise RuntimeError("Unable to generate a unique username.")