"""Compatibility shim — implementation moved to backend.storage.cloudinary."""

from backend.storage.cloudinary import (  # noqa: F401
    LOGO_PUBLIC_ID,
    LOGO_SOURCE_URL,
    _init_cloudinary,
    build_watermarked_video_url,
    upload_utanexa_logo,
)
