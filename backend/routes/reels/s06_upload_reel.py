from __future__ import annotations
import os
import tempfile
from pathlib import Path
from typing import Optional
from fastapi import (
    Depends,
    File,
    Form,
    HTTPException,
    UploadFile,
)
from sqlalchemy.orm import Session
from sqlalchemy import text
from ...database.database import get_db
from ...database.models import (
    User,
    Reel,
)
from ...services.uploadthing_service import (
    upload_media,
    delete_media,
)
from ...services.job_producer import (
    enqueue_thumbnail_batch,
    enqueue_transcode,
)
from ...services.feed_cache import invalidate_profile_feeds, invalidate_search_feeds
from .s01_configure_cloudinary import (
    ALLOWED_VIDEO_EXTENSIONS,
    ALLOWED_VIDEO_TYPES,
    MAX_CAPTION_LENGTH,
    MAX_HASHTAGS_LENGTH,
    MAX_VIDEO_SIZE,
    get_current_user,
    invalidate_feed_cache,
    logger,
    router,
    serialize_reel,
    utc_now,
)
from .s03_update_reel_history import normalize_optional_text


# =========================================================
# UPLOAD
# =========================================================


@router.post("/upload")
async def upload_reel(
    video: UploadFile = File(...),
    caption: Optional[str] = Form(default=None),
    hashtags: Optional[str] = Form(default=None),
    language: Optional[str] = Form(default=None),
    category: Optional[str] = Form(default=None),
    moment_id: Optional[str] = Form(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    moment_id = (moment_id or "").strip() or None
    if moment_id and len(moment_id) > 100:
        raise HTTPException(status_code=400, detail="Invalid Moment ID")

    filename = video.filename or "video.mp4"
    extension = Path(filename).suffix.lower()
    content_type = (video.content_type or "").lower()

    if (
        content_type not in ALLOWED_VIDEO_TYPES
        and extension not in ALLOWED_VIDEO_EXTENSIONS
    ):
        raise HTTPException(
            status_code=400,
            detail="Unsupported video format",
        )

    caption_value = normalize_optional_text(caption, MAX_CAPTION_LENGTH)
    hashtags_value = normalize_optional_text(hashtags, MAX_HASHTAGS_LENGTH)
    language_value = normalize_optional_text(language, 50)
    category_value = normalize_optional_text(category, 100) or "reels"

    temp_path = None
    total_size = 0
    uploadthing_file_key = None
    db_committed = False
    moment_claimed = False

    try:
        if moment_id:
            # A permanent, database-enforced one-Reel-per-Moment claim.
            # The unique key also prevents simultaneous taps/devices from racing.
            db.execute(
                text("""
                CREATE TABLE IF NOT EXISTS public.moment_reel_uploads (
                    id BIGSERIAL PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    moment_id VARCHAR(100) NOT NULL,
                    reel_id INTEGER NULL,
                    status VARCHAR(20) NOT NULL DEFAULT 'uploading',
                    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW(),
                    CONSTRAINT uq_moment_reel_upload_user_moment UNIQUE (user_id, moment_id)
                )
            """)
            )
            moment_owner = (
                db.execute(
                    text("""
                SELECT id, user_id, moment_type, media_url, deleted_at
                FROM public.nex_moments
                WHERE id::text = :moment_id
                LIMIT 1
            """),
                    {"moment_id": moment_id},
                )
                .mappings()
                .first()
            )
            if not moment_owner:
                raise HTTPException(status_code=404, detail="Moment not found")
            if str(moment_owner["user_id"]) != str(current_user.user_id):
                raise HTTPException(
                    status_code=403, detail="You can only convert your own Moment"
                )
            if (
                str(moment_owner["moment_type"]).lower() != "video"
                or not moment_owner["media_url"]
            ):
                raise HTTPException(
                    status_code=400, detail="Only video Moments can be added as a Reel"
                )
            if moment_owner["deleted_at"] is not None:
                raise HTTPException(
                    status_code=410, detail="Moment is no longer available"
                )

            claimed = db.execute(
                text("""
                INSERT INTO public.moment_reel_uploads (user_id, moment_id, status)
                VALUES (:user_id, :moment_id, 'uploading')
                ON CONFLICT (user_id, moment_id) DO NOTHING
                RETURNING id
            """),
                {"user_id": current_user.id, "moment_id": moment_id},
            ).scalar()
            if not claimed:
                existing_claim = (
                    db.execute(
                        text("""
                    SELECT reel_id, status FROM public.moment_reel_uploads
                    WHERE user_id = :user_id AND moment_id = :moment_id
                """),
                        {"user_id": current_user.id, "moment_id": moment_id},
                    )
                    .mappings()
                    .first()
                )
                db.rollback()
                raise HTTPException(
                    status_code=409,
                    detail="This Moment has already been uploaded as a Reel"
                    if existing_claim and existing_claim["reel_id"]
                    else "This Moment is already being uploaded. Please wait.",
                )
            db.commit()
            moment_claimed = True

        suffix = extension if extension else ".mp4"

        with tempfile.NamedTemporaryFile(
            delete=False,
            suffix=suffix,
        ) as temp_file:
            temp_path = temp_file.name

            while True:
                chunk = await video.read(1024 * 1024)

                if not chunk:
                    break

                total_size += len(chunk)

                if total_size > MAX_VIDEO_SIZE:
                    raise HTTPException(
                        status_code=413,
                        detail="Video size exceeds 2 GB limit",
                    )

                temp_file.write(chunk)

        if total_size <= 0:
            raise HTTPException(
                status_code=400,
                detail="Video file is empty",
            )

        # Upload original video to UploadThing
        upload_result = await upload_media(
            temp_path,
            filename,
            content_type or "video/mp4",
        )

        video_url = upload_result.get("url")
        uploadthing_file_key = upload_result.get("fileKey")

        if not video_url or not uploadthing_file_key:
            raise RuntimeError("UploadThing did not return video URL or file key")

        now = utc_now()

        reel = Reel(
            user_id=current_user.id,
            video_url=video_url,
            thumbnail_url=None,
            duration=0,
            file_size=total_size,
            caption=caption_value,
            hashtags=hashtags_value,
            language=language_value,
            category=category_value,
            visibility="public",
            status="published",
            views_count=0,
            unique_views_count=0,
            completed_views_count=0,
            replay_count=0,
            share_count=0,
            save_count=0,
            download_count=0,
            comment_count=0,
            interested_count=0,
            not_interested_count=0,
            ai_processed=False,
            ai_processing_status="pending",
            is_safe=True,
            created_at=now,
            updated_at=now,
        )

        reel.uploadthing_file_key = uploadthing_file_key
        reel.media_processing_status = "pending"

        db.add(reel)
        db.flush()
        if moment_id:
            db.execute(
                text("""
                UPDATE public.moment_reel_uploads
                SET reel_id = :reel_id, status = 'uploaded'
                WHERE user_id = :user_id AND moment_id = :moment_id
            """),
                {
                    "reel_id": reel.id,
                    "user_id": current_user.id,
                    "moment_id": moment_id,
                },
            )
        db.commit()
        db_committed = True
        db.refresh(reel)

        await invalidate_feed_cache()

        # Existing C++ media worker pipeline
        await enqueue_thumbnail_batch(
            reel.id,
            reel.video_url,
        )

        await enqueue_transcode(
            reel.id,
            reel.video_url,
        )

        await invalidate_profile_feeds(current_user.id)
        await invalidate_search_feeds()

        return {
            "success": True,
            "message": "Reel uploaded successfully",
            "storage": "uploadthing",
            "uploadthing_file_key": uploadthing_file_key,
            "reel": serialize_reel(reel, current_user),
        }

    except HTTPException:
        db.rollback()
        if moment_claimed and not db_committed and moment_id:
            try:
                db.execute(
                    text(
                        "DELETE FROM public.moment_reel_uploads WHERE user_id = :user_id AND moment_id = :moment_id AND reel_id IS NULL"
                    ),
                    {"user_id": current_user.id, "moment_id": moment_id},
                )
                db.commit()
            except Exception:
                db.rollback()
                logger.exception("Moment Reel upload claim cleanup failed")

        if uploadthing_file_key and not db_committed:
            try:
                await delete_media(uploadthing_file_key)
            except Exception:
                logger.exception("UploadThing cleanup failed")

        raise

    except Exception as exc:
        logger.exception("Reel upload failed with unexpected error")

        db.rollback()
        if moment_claimed and not db_committed and moment_id:
            try:
                db.execute(
                    text(
                        "DELETE FROM public.moment_reel_uploads WHERE user_id = :user_id AND moment_id = :moment_id AND reel_id IS NULL"
                    ),
                    {"user_id": current_user.id, "moment_id": moment_id},
                )
                db.commit()
            except Exception:
                db.rollback()
                logger.exception("Moment Reel upload claim cleanup failed")

        if uploadthing_file_key and not db_committed:
            try:
                await delete_media(uploadthing_file_key)
            except Exception:
                logger.exception("UploadThing cleanup failed")

        raise HTTPException(
            status_code=500,
            detail=f"Reel upload failed: {exc}",
        )

    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except Exception:
                logger.exception("Temporary video cleanup failed")

        try:
            await video.close()
        except Exception:
            pass
