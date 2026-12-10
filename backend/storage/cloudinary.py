"""
Cloudinary: watermarked video URLs and logo management.

Cloudinary is used *only* for read-time transformations. Actual uploads
go to UploadThing (reels) or Supabase (moments, chat). This module keeps
that split explicit.
"""

from __future__ import annotations

import logging
import os
import urllib.parse
from functools import lru_cache

import cloudinary
import cloudinary.uploader
import cloudinary.utils

logger = logging.getLogger(__name__)

LOGO_PUBLIC_ID = os.getenv("CLOUDINARY_LOGO_PUBLIC_ID", "utanexa_logo")

LOGO_SOURCE_URL = (
    "https://res.cloudinary.com/xqbosxje/image/upload/"
    "v1794860442/utanexa_logo.png"
)

_USERNAME_FONT = "Arial_14_bold"
_USERNAME_COLOR = "white"
_USERNAME_SHADOW = "80,2,2"
_USERNAME_X = 20
_USERNAME_Y = 36

_LOGO_SIZE = 34
_LOGO_RADIUS = 11
_LOGO_BORDER = "1.5px_solid_rgb:FFFFFF"
_LOGO_X = 160
_LOGO_Y = 24


@lru_cache(maxsize=1)
def _init_cloudinary():
    """Initialise the SDK once. Fails loudly if credentials are absent."""
    cloudinary_url = os.getenv("CLOUDINARY_URL")

    if cloudinary_url:
        return cloudinary.config(cloudinary_url=cloudinary_url, secure=True)

    cloud_name = os.getenv("CLOUDINARY_CLOUD_NAME")
    api_key = os.getenv("CLOUDINARY_API_KEY")
    api_secret = os.getenv("CLOUDINARY_API_SECRET")

    if not all([cloud_name, api_key, api_secret]):
        raise RuntimeError(
            "Cloudinary configuration missing. Set CLOUDINARY_URL or "
            "CLOUDINARY_CLOUD_NAME / CLOUDINARY_API_KEY / CLOUDINARY_API_SECRET."
        )

    return cloudinary.config(
        cloud_name=cloud_name,
        api_key=api_key,
        api_secret=api_secret,
        secure=True,
    )


def upload_utanexa_logo() -> dict:
    """One-off: copy the source logo into the destination account."""
    _init_cloudinary()

    result = cloudinary.uploader.upload(
        LOGO_SOURCE_URL,
        public_id=LOGO_PUBLIC_ID,
        resource_type="image",
        overwrite=True,
        invalidate=True,
    )

    return {
        "success": True,
        "public_id": result.get("public_id"),
        "secure_url": result.get("secure_url"),
    }


def build_watermarked_video_url(public_id: str, username: str) -> str:
    """
    Build the transformation URL used by the reel download endpoint.

    Layout (top-right corner):
        [username text]                [logo]
        white + shadow                 white 1.5px border, 11px radius
    """
    if not public_id or not public_id.strip():
        raise ValueError("Video public_id is required")

    if not username or not username.strip():
        raise ValueError("Username is required")

    _init_cloudinary()

    safe_username = urllib.parse.quote(username.strip(), safe="")

    transformation = [
        {
            "overlay": f"text:{_USERNAME_FONT}:{safe_username}",
            "color": _USERNAME_COLOR,
            "shadow": _USERNAME_SHADOW,
        },
        {
            "flags": "layer_apply",
            "gravity": "north_east",
            "x": _USERNAME_X,
            "y": _USERNAME_Y,
        },
        {"overlay": LOGO_PUBLIC_ID},
        {
            "width": _LOGO_SIZE,
            "height": _LOGO_SIZE,
            "crop": "fit",
            "radius": _LOGO_RADIUS,
            "border": _LOGO_BORDER,
            "flags": "layer_apply",
            "gravity": "north_east",
            "x": _LOGO_X,
            "y": _LOGO_Y,
        },
        {"quality": "auto:good", "fetch_format": "auto"},
    ]

    video_url, _ = cloudinary.utils.cloudinary_url(
        public_id,
        resource_type="video",
        type="upload",
        transformation=transformation,
        secure=True,
    )

    return video_url