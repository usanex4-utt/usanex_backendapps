"""Compatibility shim — implementation moved to backend.storage.uploadthing."""

from backend.storage.uploadthing import (  # noqa: F401
    API_URL,
    _get_uploadthing_config,
    delete_media,
    delete_media_batch,
    get_media_url,
    upload_media,
)
