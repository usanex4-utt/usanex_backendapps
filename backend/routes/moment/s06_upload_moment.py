import json
import uuid
from pathlib import Path
from typing import Literal
from fastapi import (
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
)
from sqlalchemy import text
from sqlalchemy.orm import Session
from ...database.database import get_db
from ...services.supabase_storage import (
    upload_moment_media,
    delete_moment_media,
)
from .s01_cache_set import (
    ALLOWED_MEDIA,
    MAX_MEDIA,
    _cache_get,
    _cache_set,
    _invalidate_author_cache,
    _validate_audience,
    get_authenticated_user,
    logger,
    router,
)
from .s02_save_audience import _audit, _get_moment_row, _save_audience
from .s03_serialize_moment import (
    _detect_mime,
    _serialize_moment,
    _serialize_moments_bulk,
)


# =========================================================
# UPLOAD MOMENT
# =========================================================


@router.post("/upload")
async def upload_moment(
    request: Request,
    file: UploadFile = File(...),
    caption: str = Form(""),
    audience: Literal[
        "connections",
        "following",
        "followers",
        "selected_people",
        "only_me",
    ] = Form("connections"),
    moment_scope: Literal["normal"] = Form("normal"),
    selected_user_ids: list[str] = Form(default=[]),
    metadata: str = Form("{}"),
    db: Session = Depends(get_db),
):

    user = await get_authenticated_user(request, db)

    selected = _validate_audience(
        audience,
        moment_scope,
        selected_user_ids,
    )

    storage_uploaded = False
    storage_path = None

    try:
        if len(caption) > 2000:
            raise HTTPException(
                status_code=400,
                detail="Caption exceeds 2000 chars",
            )

        try:
            moment_metadata = json.loads(metadata or "{}")
            if not isinstance(moment_metadata, dict):
                raise ValueError("metadata must be an object")
        except (TypeError, ValueError, json.JSONDecodeError):
            raise HTTPException(status_code=400, detail="Invalid moment metadata")

        data = await file.read(MAX_MEDIA + 1)

        if not data:
            raise HTTPException(
                status_code=400,
                detail="Empty file",
            )

        if len(data) > MAX_MEDIA:
            raise HTTPException(
                status_code=413,
                detail="Max 50 MB",
            )

        mime = _detect_mime(data)

        if mime is None or mime not in ALLOWED_MEDIA:
            raise HTTPException(
                status_code=415,
                detail="Unsupported media",
            )

        media_type, extension = ALLOWED_MEDIA[mime]

        storage_path = f"{user.user_id}/{uuid.uuid4().hex}{extension}"

        media_url = upload_moment_media(
            file_bytes=data,
            file_path=storage_path,
            content_type=mime,
        )

        storage_uploaded = True

        row = (
            db.execute(
                text("""
                INSERT INTO nex_moments
                    (
                        user_id,
                        moment_type,
                        caption,
                        media_url,
                        audience,
                        moment_scope,
                        moderation_status,
                        metadata,
                        created_at,
                        expires_at
                    )
                VALUES (
                    :u,
                    :t,
                    :c,
                    :m,
                    :a,
                    'normal',
                    'active',
                    CAST(:meta AS jsonb),
                    NOW(),
                    NOW() + INTERVAL '24 hours'
                )
                RETURNING id
            """),
                {
                    "u": user.user_id,
                    "t": media_type,
                    "c": caption.strip(),
                    "m": media_url,
                    "a": audience,
                    "meta": json.dumps(moment_metadata),
                },
            )
            .mappings()
            .first()
        )

        if not row:
            raise RuntimeError("Moment upload insert failed")

        moment_id = row["id"]

        db.execute(
            text("""
                INSERT INTO nex_moment_media
                    (
                        moment_id,
                        uploader_user_id,
                        media_type,
                        storage_path,
                        original_file_name,
                        mime_type,
                        file_size_bytes
                    )
                VALUES (
                    :m,
                    :u,
                    :t,
                    :p,
                    :n,
                    :mt,
                    :sz
                )
            """),
            {
                "m": moment_id,
                "u": user.user_id,
                "t": media_type,
                "p": storage_path,
                "n": Path((file.filename or "upload").replace("\\", "/")).name[:255],
                "mt": mime,
                "sz": len(data),
            },
        )

        _save_audience(
            db,
            moment_id,
            selected,
            user.user_id,
        )

        _audit(
            db,
            moment_id,
            user.user_id,
            "moment_uploaded",
        )

        db.commit()

        fresh = _get_moment_row(db, moment_id)

        result = {
            "success": True,
            "moment": _serialize_moment(
                db,
                fresh,
                user.user_id,
            ),
        }

        await _invalidate_author_cache(user.user_id)

        return result

    except HTTPException:
        db.rollback()

        if storage_uploaded and storage_path:
            try:
                delete_moment_media(storage_path)
            except Exception:
                logger.warning(
                    "Uploaded media cleanup failed: %s",
                    storage_path,
                    exc_info=True,
                )

        raise

    except Exception:
        db.rollback()
        logger.exception("Upload moment failed")

        if storage_uploaded and storage_path:
            try:
                delete_moment_media(storage_path)
            except Exception:
                logger.warning(
                    "Uploaded media cleanup failed: %s",
                    storage_path,
                    exc_info=True,
                )

        raise HTTPException(
            status_code=500,
            detail="Moment upload failed",
        )

    finally:
        await file.close()


# =========================================================
# FEED
# =========================================================


@router.get("/feed")
async def feed(
    request: Request,
    limit: int = 50,
    db: Session = Depends(get_db),
):
    user = await get_authenticated_user(request, db)

    if limit < 1 or limit > 100:
        raise HTTPException(
            status_code=400,
            detail="Limit 1-100",
        )

    # Check Redis cache first
    cache_key = f"feed:{limit}"
    cached = await _cache_get(cache_key, user.user_id)

    if cached is not None:
        return cached

    try:
        rows = (
            db.execute(
                text("""
                SELECT *
                FROM nex_moments
                WHERE expires_at > NOW()
                  AND archived_at IS NULL
                  AND deleted_at IS NULL
                  AND moderation_status = 'active'
                  AND NOT EXISTS (
                    SELECT 1 FROM nex_moment_hidden h
                    WHERE h.viewer_user_id = :v AND h.moment_id = nex_moments.id
                  )
                  AND (
                    user_id = :v
                    OR (
                        moment_scope = 'normal'
                        AND can_view_normal_moment(id, :v)
                    )
                    OR (
                        moment_scope = 'couple'
                        AND can_view_couple_moment(id, :v)
                    )
                  )
                ORDER BY created_at DESC
                LIMIT :l
            """),
                {
                    "v": user.user_id,
                    "l": limit,
                },
            )
            .mappings()
            .all()
        )

        result = {
            "success": True,
            "count": len(rows),
            "moments": _serialize_moments_bulk(
                db,
                rows,
                user.user_id,
            ),
        }

        await _cache_set(
            cache_key,
            user.user_id,
            result,
        )

        return result

    except Exception:
        logger.exception("Moment feed failed")
        raise HTTPException(
            status_code=500,
            detail="Unable to fetch moments",
        )
