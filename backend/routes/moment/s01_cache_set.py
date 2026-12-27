import logging
from typing import Optional
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
)
from sqlalchemy.orm import Session
from ...database.moment_migrate import run_moment_migrations
from ...services.supabase_storage import (
    get_supabase_client,
)
from ..auth import get_current_user_from_request


logger = logging.getLogger(__package__)


# =========================================================
# REDIS CACHE HELPERS
# =========================================================


async def _cache_set(surface: str, user_id: str, payload: dict):
    """
    Cache writes must never break the API response.
    """
    try:
        from ...services.moment_cache import set_cache

        await set_cache(surface, str(user_id), payload)
    except Exception:
        logger.warning(
            "Moment cache set failed: surface=%s user=%s",
            surface,
            user_id,
            exc_info=True,
        )


async def _cache_get(surface: str, user_id: str):
    """
    Cache reads must never break the API response.
    """
    try:
        from ...services.moment_cache import get_cache

        return await get_cache(surface, str(user_id))
    except Exception:
        logger.warning(
            "Moment cache get failed: surface=%s user=%s",
            surface,
            user_id,
            exc_info=True,
        )
        return None


async def _invalidate_viewer_cache(user_id: str):
    """
    Invalidate a viewer's story row and feed after viewing a moment.
    """
    try:
        from ...services.moment_cache import invalidate_viewer_storyrow

        await invalidate_viewer_storyrow(str(user_id))
    except Exception:
        logger.warning(
            "Moment viewer cache invalidation failed: user=%s",
            user_id,
            exc_info=True,
        )


async def _invalidate_author_cache(author_id: str):
    """
    Invalidate the author's mine/archive cache and shared feed/story-row caches.
    """
    try:
        from ...services.moment_cache import invalidate_author_moments

        await invalidate_author_moments(str(author_id))
    except Exception:
        logger.warning(
            "Moment author cache invalidation failed: author=%s",
            author_id,
            exc_info=True,
        )


# =========================================================
# SCHEMA GUARD
# =========================================================


def ensure_moment_schema():
    try:
        run_moment_migrations()
    except Exception:
        logger.exception("[Usanex Moments] Schema check failed")
        raise HTTPException(
            status_code=500,
            detail="Moment schema unavailable",
        )


router = APIRouter(
    prefix="/api/moments",
    tags=["Nex Moments"],
    dependencies=[Depends(ensure_moment_schema)],
)


# =========================================================
# CONSTANTS
# =========================================================

VALID_TYPES = {
    "text",
    "image",
    "video",
    "gif",
    "countdown",
    "emoji_slider",
}


VALID_AUDIENCE = {
    "connections",
    "following",
    "followers",
    "selected_people",
    "only_me",
}


VALID_REACTIONS = {
    "❤️",
    "😂",
    "😮",
    "😢",
    "🔥",
    "👍",
    "🙏",
    "🎉",
}


ALLOWED_MEDIA = {
    "image/jpeg": ("image", ".jpg"),
    "image/png": ("image", ".png"),
    "image/webp": ("image", ".webp"),
    "image/gif": ("image", ".gif"),
    "video/mp4": ("video", ".mp4"),
    "video/webm": ("video", ".webm"),
}


MAX_MEDIA = 50 * 1024 * 1024


# =========================================================
# AUTHENTICATION
# =========================================================


async def get_authenticated_user(request: Request, db: Session):
    user = await get_current_user_from_request(request, db)

    if not user:
        raise HTTPException(
            status_code=401,
            detail="Login required",
        )

    return user


# =========================================================
# GENERAL HELPERS
# =========================================================


def _signed(
    path: Optional[str],
    expires: int = 3600,
) -> Optional[str]:

    if not path:
        return None

    # Local storage or already absolute URL.
    if path.startswith(("http://", "https://", "/")):
        return path

    # Supabase storage key.
    try:
        sb = get_supabase_client()

        result = sb.storage.from_("nex-moments").create_signed_url(
            path,
            expires,
        )

        return (
            result.get("signedURL")
            or result.get("signed_url")
            or result.get("signedUrl")
        )

    except Exception:
        logger.warning(
            "Signed URL failed for %s",
            path,
            exc_info=True,
        )
        return None


def _signed_many(paths, expires: int = 3600):
    """Generate signed URLs for multiple Supabase storage paths."""

    result = {}

    unique_paths = list(
        dict.fromkeys(path for path in paths if isinstance(path, str) and path)
    )

    sb_paths = []

    for path in unique_paths:
        if path.startswith(("http://", "https://", "/")):
            result[path] = path
        else:
            sb_paths.append(path)

    if not sb_paths:
        return result

    try:
        sb = get_supabase_client()

        items = sb.storage.from_("nex-moments").create_signed_urls(
            sb_paths,
            expires,
        )

        for item in items:
            path = item.get("path")
            signed_url = (
                item.get("signedURL") or item.get("signedUrl") or item.get("signed_url")
            )

            if path and signed_url and not item.get("error"):
                result[path] = signed_url

    except Exception:
        logger.warning(
            "Batch signed URL generation failed",
            exc_info=True,
        )

    # Fallback for missing or failed URLs
    for path in sb_paths:
        if path not in result:
            result[path] = _signed(path, expires)

    return result


def _norm_ids(ids):
    return list(
        dict.fromkeys(value.strip() for value in (ids or []) if value and value.strip())
    )


def _validate_audience(audience, scope, selected):

    selected = _norm_ids(selected)

    if scope == "couple":
        if audience != "only_me" or selected:
            raise HTTPException(
                status_code=400,
                detail="Couple moment must use only_me",
            )

        return selected

    if scope != "normal":
        raise HTTPException(
            status_code=400,
            detail="Invalid moment scope",
        )

    if audience not in VALID_AUDIENCE:
        raise HTTPException(
            status_code=400,
            detail="Invalid audience",
        )

    if audience == "selected_people" and not selected:
        raise HTTPException(
            status_code=400,
            detail="Select at least one person",
        )

    if audience != "selected_people" and selected:
        raise HTTPException(
            status_code=400,
            detail="selected_user_ids only for selected_people",
        )

    return selected
