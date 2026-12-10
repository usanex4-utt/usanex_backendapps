"""
Redis-backed OTP lifecycle (used by user auth flows).

Codes are stored hashed (SHA-256); the plaintext OTP is returned to the
caller so it can be delivered via the response body in development.

Attempts are tracked per (purpose, identifier) and burned after
MAX_ATTEMPTS wrong tries. Issuing a new OTP clears the attempt counter.
"""

from __future__ import annotations

import hashlib
import secrets

from backend.core.redis_client import get_redis
from . import keys

OTP_TTL_SECONDS = 600
MAX_ATTEMPTS = 3
OTP_DIGITS = 6


def _hash(otp: str) -> str:
    return hashlib.sha256(otp.encode("utf-8")).hexdigest()


async def generate_otp(purpose: str, identifier: str) -> str:
    """
    Issue a new 6-digit OTP, overwriting any previous code.

    Returns the plaintext OTP. The caller is responsible for delivery.
    """
    otp = f"{secrets.randbelow(10 ** OTP_DIGITS):0{OTP_DIGITS}d}"

    r = get_redis()
    await r.set(keys.otp(purpose, identifier), _hash(otp), ex=OTP_TTL_SECONDS)
    await r.delete(keys.otp_attempts(purpose, identifier))
    return otp


async def verify_otp(purpose: str, identifier: str, otp: str) -> bool:
    """
    Verify an OTP and consume it on success.

    Returns True only when a code exists, is under MAX_ATTEMPTS, and the
    supplied value hashes to the stored hash. On the (MAX_ATTEMPTS + 1)th
    call the code is deleted and the client must request a new one.
    """
    r = get_redis()
    otp_key = keys.otp(purpose, identifier)
    attempts_key = keys.otp_attempts(purpose, identifier)

    stored = await r.get(otp_key)
    if not stored:
        return False

    attempts = await r.incr(attempts_key)
    if attempts == 1:
        await r.expire(attempts_key, OTP_TTL_SECONDS)

    if attempts > MAX_ATTEMPTS:
        await r.delete(otp_key, attempts_key)
        return False

    if secrets.compare_digest(stored, _hash(otp)):
        await r.delete(otp_key, attempts_key)
        return True

    return False