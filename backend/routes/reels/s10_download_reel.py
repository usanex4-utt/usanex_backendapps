from __future__ import annotations
from fastapi import (
    Depends,
    HTTPException,
)
from sqlalchemy.orm import Session
from ...database.database import get_db
from ...database.models import (
    User,
    Reel,
    ReelDownload,
    ReelShare,
)
from ...services.cloudinary_service import build_watermarked_video_url
from ...services.job_producer import (
    enqueue_watermark_download,
)
from .s02_serialize_reel_for_viewer import (
    ShareRequest,
    create_interaction,
    ensure_reel_access,
    get_reel_or_404,
)
from .s01_configure_cloudinary import (
    get_current_user,
    invalidate_feed_cache,
    router,
    utc_now,
)


# =========================================================
# DOWNLOAD  (watermarked, single canonical endpoint)
# =========================================================


@router.post("/{reel_id}/download")
async def download_reel(
    reel_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        reel = get_reel_or_404(db, reel_id)
        ensure_reel_access(db, reel, current_user)

        if bool(getattr(reel, "disable_download", False)):
            raise HTTPException(
                status_code=403,
                detail="The creator has turned off downloading for this Reel",
            )

        owner = db.query(User).filter(User.id == reel.user_id).first()
        owner_username = owner.username if owner else "UtaNexa"

        # -------------------------------------------------
        # LEGACY CLOUDINARY REELS
        # -------------------------------------------------
        public_id = getattr(reel, "cloudinary_public_id", None)

        if public_id:
            watermarked_url = build_watermarked_video_url(
                public_id,
                owner_username,
            )

            download_record = ReelDownload(
                user_id=current_user.id,
                reel_id=reel.id,
                created_at=utc_now(),
                status="completed",
                download_url=watermarked_url,
            )
            db.add(download_record)

            reel.download_count = (reel.download_count or 0) + 1

            interaction = create_interaction(
                db,
                user_id=current_user.id,
                reel=reel,
                event_type="download",
                downloaded=True,
            )

            db.commit()

            return {
                "success": True,
                "status": "completed",
                "download_url": watermarked_url,
                "filename": f"utanexa-reel-{reel.id}.mp4",
                "download_count": reel.download_count,
                "interaction_id": interaction.id,
            }

        # -------------------------------------------------
        # UPLOADTHING REELS
        # -------------------------------------------------
        if not getattr(reel, "uploadthing_file_key", None):
            raise HTTPException(
                status_code=400,
                detail="Reel has no supported media asset",
            )

        if reel.media_processing_status != "completed":
            raise HTTPException(
                status_code=409,
                detail="Reel video is not ready for download yet",
            )

        source_url = reel.video_url

        if not source_url:
            raise HTTPException(
                status_code=400,
                detail="Reel video URL is missing",
            )

        download_record = ReelDownload(
            user_id=current_user.id,
            reel_id=reel.id,
            created_at=utc_now(),
            status="pending",
        )
        db.add(download_record)
        db.flush()

        reel.download_count = (reel.download_count or 0) + 1

        interaction = create_interaction(
            db,
            user_id=current_user.id,
            reel=reel,
            event_type="download",
            downloaded=True,
        )

        db.commit()

        try:
            queued = await enqueue_watermark_download(
                reel_id=reel.id,
                download_id=download_record.id,
                video_url=source_url,
                username=owner_username,
            )

            if not queued:
                raise RuntimeError("Could not enqueue watermark job")

        except Exception as queue_error:
            download_record.status = "failed"
            download_record.error = str(queue_error)[:2000]
            db.commit()

            raise HTTPException(
                status_code=503,
                detail="Could not start Reel download processing",
            )

        return {
            "success": True,
            "status": "pending",
            "download_id": download_record.id,
            "download_url": None,
            "filename": f"utanexa-reel-{reel.id}.mp4",
            "download_count": reel.download_count,
            "interaction_id": interaction.id,
            "message": "Your watermarked download is being prepared",
        }

    except HTTPException:
        db.rollback()
        raise

    except Exception as e:
        db.rollback()
        import traceback

        traceback.print_exc()
        raise HTTPException(
            status_code=500,
            detail=f"Server error: {str(e)}",
        )


@router.get("/downloads/{download_id}")
def get_reel_download_status(
    download_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    download = (
        db.query(ReelDownload)
        .filter(
            ReelDownload.id == download_id,
            ReelDownload.user_id == current_user.id,
        )
        .first()
    )

    if not download:
        raise HTTPException(
            status_code=404,
            detail="Download record not found",
        )

    return {
        "success": True,
        "download_id": download.id,
        "reel_id": download.reel_id,
        "status": download.status,
        "download_url": download.download_url,
        "error": download.error,
        "filename": f"utanexa-reel-{download.reel_id}.mp4",
    }


# =========================================================
# SHARE
# =========================================================


@router.post("/{reel_id}/share")
async def share_reel(
    reel_id: int,
    payload: ShareRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    # Lock this Reel row so simultaneous share requests for the same Reel
    # are processed one at a time (including repeated taps from one account).
    reel = db.query(Reel).filter(Reel.id == reel_id).with_for_update().first()
    if reel is None:
        raise HTTPException(status_code=404, detail="Reel not found")
    ensure_reel_access(db, reel, current_user)

    # Instagram-style total share events: every completed share action counts,
    # including repeated shares by the same account.
    share_type = payload.share_type.strip() if payload.share_type else None
    db.add(
        ReelShare(
            user_id=current_user.id,
            reel_id=reel_id,
            share_type=share_type,
            created_at=utc_now(),
        )
    )
    interaction = create_interaction(
        db,
        user_id=current_user.id,
        reel=reel,
        event_type="share",
        shared=True,
    )
    reel.share_count = (reel.share_count or 0) + 1
    db.commit()

    await invalidate_feed_cache()

    return {
        "success": True,
        "share_count": reel.share_count,
        "interaction_id": interaction.id,
    }
