"""
Storage providers for Usanex.

Each provider is isolated and must not reach into another's SDK:

    supabase    -> user-generated media (moments, chat attachments)
    cloudinary  -> watermarked video URLs + logo assets
    uploadthing -> large reel uploads and batch deletion

Callers should depend on these modules, never on the SDKs directly.
"""

from . import cloudinary, supabase, uploadthing

__all__ = ["cloudinary", "supabase", "uploadthing"]
