import json
import logging
import re

from backend.database.database import SessionLocal
from fastapi.concurrency import run_in_threadpool
from google import genai
from google.genai import types

from backend.config import settings
from backend.database.models import ChatMessage
from backend.ai_spirit.models import (
    AiSpiritConsent,
    AiSpiritProfile,
)

logger = logging.getLogger(__name__)


def _build_profile_sync(messages: list[str]) -> dict:
    """
    Build an AI Spirit writing-style profile using
    only messages authored by the owner.
    """

    api_key = str(settings.gemini_api_key or "").strip()

    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY is not configured."
        )

    client = genai.Client(api_key=api_key)

    try:
        # Build prompt using owner-authored messages only.
        prompt = """
Analyze only the writing style in these user-authored
chat examples.

Do not infer sensitive traits, identity, health,
religion, politics, or private facts.

Return valid JSON with these fields:
- language
- tone
- style_summary
- common_patterns

Rules:
- Do not quote long message passages.
- Keep style_summary under 120 words.
- common_patterns must be a JSON array.
- Return only valid JSON.
- Keep language under 5 words.
- Keep tone under 5 words.
- Keep style_summary under 25 words.
- Return at most 3 common_patterns.
- Each common_pattern must be under 8 words.
- Return exactly one complete JSON object.
- All JSON strings must be short and properly closed.
- Do not include markdown or explanations.
Examples:
""" + "\n".join(
            f"- {message[:700]}"
            for message in messages[:40]
        )

        response = client.models.generate_content(
            model=settings.llm_model,
            contents=prompt,
            config=types.GenerateContentConfig(
                temperature=0.2,
                max_output_tokens=2500,
                response_mime_type="application/json",
            ),
        )

        response_text = (response.text or "").strip()

        if not response_text:
            raise ValueError(
                "Gemini returned an empty response."
            )

        # Safely extract JSON.
        decoder = json.JSONDecoder()
        data = None

        for match in re.finditer(r"\{", response_text):
            try:
                parsed, _ = decoder.raw_decode(
                    response_text[match.start():]
                )

                if isinstance(parsed, dict):
                    data = parsed
                    break

            except json.JSONDecodeError:
                continue

        if data is None:
            logger.error(
                "Gemini returned invalid profile JSON. "
                "Finish reason: %s",
                getattr(
                    getattr(response, "candidates", [None])[0],
                    "finish_reason",
                    None,
                ) if getattr(response, "candidates", None) else None,
            )
            raise ValueError(
                "Gemini did not return a complete valid JSON profile."
            )

        data = {
            "language": str(data.get("language") or "").strip(),
            "tone": str(data.get("tone") or "").strip(),
            "style_summary": str(
                data.get("style_summary") or ""
            ).strip(),
            "common_patterns": (
                data.get("common_patterns")
                if isinstance(data.get("common_patterns"), list)
                else []
            ),
        }

        return data

    finally:
        client.close()


async def refresh_style_profile(
    db,
    owner_id: int,
) -> dict:
    """
    Refresh the owner's AI Spirit writing-style profile.
    Releases the read DB session before calling Gemini.
    Uses a fresh session to save the generated profile.
    """

    write_db = None

    try:
        # 1. Verify consent.
        consent = (
            db.query(AiSpiritConsent)
            .filter(
                AiSpiritConsent.owner_id == owner_id,
                AiSpiritConsent.learning_enabled.is_(True),
                AiSpiritConsent.revoked_at.is_(None),
            )
            .first()
        )

        if not consent:
            raise PermissionError(
                "AI Spirit learning consent is not enabled."
            )

        # 2. Fetch only owner-authored messages.
        examples = (
            db.query(ChatMessage.content)
            .filter(
                ChatMessage.sender_id == owner_id,
                ChatMessage.content.isnot(None),
                ChatMessage.content != "",
                ChatMessage.is_deleted == 0,
            )
            .order_by(ChatMessage.created_at.desc())
            .limit(40)
            .all()
        )

        texts = [
            item[0].strip()
            for item in examples
            if item[0] and item[0].strip()
        ]

        if not texts:
            return {
                "updated": False,
                "reason": "No authored text examples.",
            }

        # 3. Release the read session before the slow Gemini call.
        db.rollback()
        db.close()

        # 4. Generate profile without holding a DB connection.
        data = await run_in_threadpool(
            _build_profile_sync,
            texts,
        )

        # 5. Open a fresh session for writing.
        write_db = SessionLocal()

        profile = (
            write_db.query(AiSpiritProfile)
            .filter(
                AiSpiritProfile.owner_id == owner_id
            )
            .first()
        )

        if not profile:
            profile = AiSpiritProfile(
                owner_id=owner_id
            )
            write_db.add(profile)

        # 6. Update profile fields.
        profile.language = data["language"] or None
        profile.tone = data["tone"] or None
        profile.style_summary = (
            data["style_summary"] or None
        )

        patterns = data.get("common_patterns", [])

        if not isinstance(patterns, list):
            patterns = []

        profile.profile_data = {
            "common_patterns": patterns[:20]
        }

        profile.source_message_count = len(texts)

        write_db.commit()

        return {
            "updated": True,
            "source_message_count": len(texts),
            "language": profile.language,
            "tone": profile.tone,
        }

    except Exception:
        if write_db is not None:
            write_db.rollback()

        logger.exception(
            "Failed to refresh AI Spirit style profile "
            "for owner_id=%s",
            owner_id,
        )
        raise

    finally:
        if write_db is not None:
            write_db.close()