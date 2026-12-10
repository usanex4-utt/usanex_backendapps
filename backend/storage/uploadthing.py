"""
UploadThing: large reel uploads and batch deletion.

The `UPLOADTHING_TOKEN` is a base64-encoded JSON blob holding
`{appId, apiKey}` — decoded once per call (the token is small, and caching
it would hide misconfiguration at boot).
"""

from __future__ import annotations

import base64
import json
import logging
import os
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)

API_URL = "https://api.uploadthing.com"

_UPLOAD_TIMEOUT = httpx.Timeout(
    connect=30.0,
    read=900.0,
    write=900.0,
    pool=30.0,
)
_DELETE_TIMEOUT = httpx.Timeout(60.0)


def _get_uploadthing_config() -> tuple[str, str]:
    """Decode `UPLOADTHING_TOKEN` into (app_id, api_key)."""
    token = os.getenv("UPLOADTHING_TOKEN")
    if not token:
        raise RuntimeError("UPLOADTHING_TOKEN is not configured")

    try:
        padded = token + "=" * (-len(token) % 4)
        decoded = base64.b64decode(padded).decode("utf-8")
        config = json.loads(decoded)

        app_id = config.get("appId")
        api_key = config.get("apiKey")

        if not app_id or not api_key:
            raise ValueError("Missing appId or apiKey")

        return app_id, api_key

    except Exception as exc:
        raise RuntimeError(
            "Invalid UPLOADTHING_TOKEN configuration"
        ) from exc


def get_media_url(file_key: str) -> str:
    """Public URL for a stored file key."""
    app_id, _ = _get_uploadthing_config()

    if not file_key:
        raise ValueError("file_key is required")

    return f"https://{app_id}.ufs.sh/f/{file_key}"


async def upload_media(
    file: str | Path,
    filename: str,
    content_type: str,
) -> dict:
    """
    Upload a server-side file to UploadThing.

    Two-step protocol:
        1. POST /v7/prepareUpload  -> {url, key}
        2. PUT file to that URL
    """
    app_id, api_key = _get_uploadthing_config()

    file_path = Path(file)
    if not file_path.is_file():
        raise FileNotFoundError(f"Media file not found: {file_path}")

    file_size = file_path.stat().st_size
    if file_size <= 0:
        raise ValueError("Cannot upload an empty file")

    async with httpx.AsyncClient(timeout=_UPLOAD_TIMEOUT) as client:
        prepared = await _prepare_upload(
            client, api_key, filename, file_size, content_type
        )

        upload_url = prepared.get("url")
        file_key = prepared.get("key") or prepared.get("fileKey")

        if not upload_url or not file_key:
            raise RuntimeError(
                "UploadThing did not return upload URL or file key"
            )

        with file_path.open("rb") as media_file:
            upload_response = await client.put(
                upload_url,
                files={"file": (filename, media_file, content_type)},
            )
        upload_response.raise_for_status()

    public_url = get_media_url(file_key)

    logger.info("[UploadThing] Uploaded successfully: %s", filename)

    return {
        "success": True,
        "url": public_url,
        "ufsUrl": public_url,
        "fileKey": file_key,
        "name": filename,
        "size": file_size,
        "mimeType": content_type,
    }


async def _prepare_upload(
    client: httpx.AsyncClient,
    api_key: str,
    filename: str,
    file_size: int,
    content_type: str,
) -> dict:
    response = await client.post(
        f"{API_URL}/v7/prepareUpload",
        headers={
            "Content-Type": "application/json",
            "x-uploadthing-api-key": api_key,
        },
        json={
            "fileName": filename,
            "fileSize": file_size,
            "fileType": content_type,
        },
    )
    response.raise_for_status()

    prepared = response.json()

    if isinstance(prepared, dict):
        prepared = prepared.get("data", prepared)

    if isinstance(prepared, list):
        prepared = prepared[0] if prepared else {}

    if not isinstance(prepared, dict):
        raise RuntimeError("Invalid UploadThing prepareUpload response")

    return prepared


async def delete_media_batch(file_keys: list[str]) -> bool:
    """Delete up to 500 files in one request. Returns True on success."""
    _, api_key = _get_uploadthing_config()

    keys = list(dict.fromkeys(
        str(key).strip()
        for key in file_keys
        if key and str(key).strip()
    ))

    if not keys:
        return True

    try:
        async with httpx.AsyncClient(timeout=_DELETE_TIMEOUT) as client:
            response = await client.post(
                f"{API_URL}/v6/deleteFiles",
                headers={
                    "Content-Type": "application/json",
                    "x-uploadthing-api-key": api_key,
                },
                json={"fileKeys": keys},
            )
            response.raise_for_status()

            result = response.json()
            if isinstance(result, dict) and result.get("error"):
                logger.error(
                    "[UploadThing] Delete API returned an error: %s",
                    result["error"],
                )
                return False

        logger.info(
            "[UploadThing] Delete completed for %d file(s)", len(keys)
        )
        return True

    except Exception:
        logger.exception("[UploadThing] Batch delete failed")
        return False


async def delete_media(file_key: str) -> bool:
    """Single-file convenience wrapper."""
    if not file_key:
        return False
    return await delete_media_batch([file_key])