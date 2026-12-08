
import os
import base64
import json
import logging
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)

API_URL = "https://api.uploadthing.com"


def _get_uploadthing_config():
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


def get_media_url(file_key):
    app_id, _ = _get_uploadthing_config()

    if not file_key:
        raise ValueError("file_key is required")

    return f"https://{app_id}.ufs.sh/f/{file_key}"


async def upload_media(file, filename, content_type):
    """Upload a server-side file to UploadThing."""

    app_id, api_key = _get_uploadthing_config()

    file_path = Path(file)

    if not file_path.is_file():
        raise FileNotFoundError(f"Media file not found: {file_path}")

    file_size = file_path.stat().st_size

    if file_size <= 0:
        raise ValueError("Cannot upload an empty file")

    headers = {
        "Content-Type": "application/json",
        "x-uploadthing-api-key": api_key,
    }

    payload = {
        "fileName": filename,
        "fileSize": file_size,
        "fileType": content_type,
    }

    timeout = httpx.Timeout(
        connect=30.0,
        read=900.0,
        write=900.0,
        pool=30.0,
    )

    async with httpx.AsyncClient(timeout=timeout) as client:

        # Step 1: Request UploadThing upload URL
        response = await client.post(
            f"{API_URL}/v7/prepareUpload",
            headers=headers,
            json=payload,
        )

        response.raise_for_status()
        prepared = response.json()

        # Handle possible response wrappers
        if isinstance(prepared, dict):
            prepared = prepared.get("data", prepared)

        if isinstance(prepared, list):
            prepared = prepared[0] if prepared else {}

        if not isinstance(prepared, dict):
            raise RuntimeError("Invalid UploadThing prepareUpload response")

        upload_url = prepared.get("url")
        file_key = prepared.get("key") or prepared.get("fileKey")

        if not upload_url or not file_key:
            raise RuntimeError(
                "UploadThing did not return upload URL or file key"
            )

        # Step 2: Upload the actual file
        with file_path.open("rb") as media_file:
            upload_response = await client.put(
                upload_url,
                files={
                    "file": (
                        filename,
                        media_file,
                        content_type,
                    )
                },
            )

        upload_response.raise_for_status()

    public_url = get_media_url(file_key)

    logger.info(
        "[UploadThing] Uploaded successfully: %s",
        filename,
    )

    return {
        "success": True,
        "url": public_url,
        "ufsUrl": public_url,
        "fileKey": file_key,
        "name": filename,
        "size": file_size,
        "mimeType": content_type,
    }


async def delete_media_batch(file_keys):
    """Delete multiple files from UploadThing."""

    _, api_key = _get_uploadthing_config()

    # Remove empty and duplicate keys
    keys = list(dict.fromkeys(
        str(key).strip()
        for key in file_keys
        if key and str(key).strip()
    ))

    if not keys:
        return True

    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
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
                    result.get("error"),
                )
                return False

        logger.info(
            "[UploadThing] Delete request completed for %s file(s)",
            len(keys),
        )
        return True

    except Exception:
        logger.exception("[UploadThing] Batch delete failed")
        return False


async def delete_media(file_key):
    """Backward-compatible single-file deletion."""
    if not file_key:
        return False

    return await delete_media_batch([file_key])