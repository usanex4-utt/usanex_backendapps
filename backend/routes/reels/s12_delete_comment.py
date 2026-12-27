from __future__ import annotations
import cloudinary
import cloudinary.uploader
import cloudinary.api
import cloudinary.exceptions
import cloudinary.utils
from fastapi import (
    Depends,
    HTTPException,
)
from sqlalchemy.orm import Session
from ...database.database import get_db
from ...database.models import (
    User,
    Reel,
    ReelComment,
    ReelReport,
)
from ...services.uploadthing_service import (
    delete_media_batch,
)
from ...services.feed_cache import invalidate_profile_feeds, invalidate_search_feeds
from .s02_serialize_reel_for_viewer import (
    ReportRequest,
    create_interaction,
    ensure_reel_access,
    get_reel_or_404,
)
from .s01_configure_cloudinary import (
    cloudinary_ready,
    get_current_user,
    invalidate_feed_cache,
    logger,
    router,
    utc_now,
)


@router.delete("/{reel_id}/comments/{comment_id}")
def delete_comment(
    reel_id: int,
    comment_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    reel = get_reel_or_404(db, reel_id)
    ensure_reel_access(db, reel, current_user)
    comment = (
        db.query(ReelComment)
        .filter(
            ReelComment.id == comment_id,
            ReelComment.reel_id == reel_id,
        )
        .first()
    )

    if comment is None:
        raise HTTPException(status_code=404, detail="Comment not found")
    if comment.user_id != current_user.id:
        raise HTTPException(
            status_code=403, detail="You can delete only your own comment"
        )
    if comment.is_deleted:
        return {"success": True, "message": "Comment already deleted"}

    comment.is_deleted = True
    reel.comment_count = max(0, (reel.comment_count or 0) - 1)
    interaction = create_interaction(
        db,
        user_id=current_user.id,
        reel=reel,
        event_type="comment_delete",
    )
    db.commit()
    return {
        "success": True,
        "message": "Comment deleted successfully",
        "comment_id": comment.id,
        "comment_count": reel.comment_count,
        "interaction_id": interaction.id,
    }


# =========================================================
# REPORT & DELETE
# =========================================================


@router.post("/{reel_id}/report")
def report_reel(
    reel_id: int,
    payload: ReportRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    reel = get_reel_or_404(db, reel_id)
    ensure_reel_access(db, reel, current_user)

    reason = payload.reason.strip()
    if not reason:
        raise HTTPException(status_code=400, detail="Report reason is required")
    description = payload.description.strip() if payload.description else None
    report = ReelReport(
        user_id=current_user.id,
        reel_id=reel_id,
        reason=reason,
        description=description,
        created_at=utc_now(),
    )
    db.add(report)
    interaction = create_interaction(
        db,
        user_id=current_user.id,
        reel=reel,
        event_type="report",
    )
    db.commit()

    return {
        "success": True,
        "message": "Reel reported successfully",
        "report_id": report.id,
        "interaction_id": interaction.id,
    }


@router.delete("/{reel_id}")
async def delete_my_reel(
    reel_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    reel = db.query(Reel).filter(Reel.id == reel_id).with_for_update().first()

    if reel is None:
        raise HTTPException(status_code=404, detail="Reel not found")

    if reel.status in {"deleting", "deleted"} or reel.visibility in {
        "deleting",
        "deleted",
    }:
        raise HTTPException(status_code=404, detail="Reel not found")

    if reel.user_id != current_user.id:
        raise HTTPException(
            status_code=403,
            detail="You can delete only your own reel",
        )

    # Collect UploadThing media keys.
    uploadthing_keys = list(
        dict.fromkeys(
            key
            for key in [
                getattr(reel, "uploadthing_file_key", None),
                getattr(reel, "uploadthing_processed_file_key", None),
                getattr(reel, "thumbnail_file_key", None),
            ]
            if key
        )
    )

    cloudinary_public_id = getattr(
        reel,
        "cloudinary_public_id",
        None,
    )

    # Mixed storage needs manual review to avoid partial deletion.
    if uploadthing_keys and cloudinary_public_id:
        raise HTTPException(
            status_code=409,
            detail="Reel has both UploadThing and Cloudinary assets. Admin review required.",
        )

    if not uploadthing_keys and not cloudinary_public_id:
        raise HTTPException(
            status_code=409,
            detail="No media storage identifiers found. Reel was not deleted.",
        )

    is_uploadthing = bool(uploadthing_keys)

    if not is_uploadthing and not cloudinary_ready():
        raise HTTPException(
            status_code=503,
            detail="Cloudinary is not configured. Reel was not deleted.",
        )

    previous_status = reel.status
    previous_visibility = reel.visibility

    # Phase 1: Hide the Reel before deleting media.
    reel.status = "deleting"
    reel.visibility = "deleting"
    reel.updated_at = utc_now()

    try:
        db.commit()
    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Could not hide Reel. Media was not deleted.",
        )

    await invalidate_feed_cache()

    # Phase 2: Delete media from the correct storage provider.
    if is_uploadthing:
        try:
            deleted = await delete_media_batch(uploadthing_keys)
        except Exception:
            logger.exception(
                "[Reels] UploadThing deletion failed for reel %s",
                reel_id,
            )
            deleted = False

        if not deleted:
            # Keep the Reel hidden. Some files may already have been deleted.
            await invalidate_feed_cache()
            raise HTTPException(
                status_code=502,
                detail="UploadThing deletion failed. Reel remains hidden for admin review.",
            )

    else:
        try:
            result = cloudinary.uploader.destroy(
                cloudinary_public_id,
                resource_type="video",
                invalidate=True,
            )

            result_status = result.get("result") if isinstance(result, dict) else None

            if result_status == "not found":
                try:
                    cloudinary.api.resource(
                        cloudinary_public_id,
                        resource_type="video",
                    )
                except cloudinary.exceptions.NotFound:
                    pass
                else:
                    raise RuntimeError("Cloudinary asset still exists")

            elif result_status != "ok":
                raise RuntimeError("Cloudinary deletion was not confirmed")

        except Exception:
            logger.exception(
                "[Reels] Cloudinary deletion failed for reel %s",
                reel_id,
            )

            # Restore only for legacy Cloudinary deletion failure.
            try:
                db.rollback()
                current_reel = (
                    db.query(Reel).filter(Reel.id == reel_id).with_for_update().first()
                )

                if (
                    current_reel
                    and current_reel.status == "deleting"
                    and current_reel.visibility == "deleting"
                ):
                    current_reel.status = previous_status
                    current_reel.visibility = previous_visibility
                    current_reel.updated_at = utc_now()
                    db.commit()

            except Exception:
                db.rollback()
                # Keep hidden for admin review.

            await invalidate_feed_cache()

            raise HTTPException(
                status_code=502,
                detail="Cloudinary deletion failed. Please retry or contact admin.",
            )

    # Phase 3: Mark the Reel as deleted.
    try:
        current_reel = (
            db.query(Reel).filter(Reel.id == reel_id).with_for_update().first()
        )

        if current_reel is None:
            raise RuntimeError("Reel record disappeared")

        current_reel.status = "deleted"
        current_reel.visibility = "deleted"
        current_reel.updated_at = utc_now()

        db.commit()

    except Exception:
        db.rollback()
        await invalidate_feed_cache()

        raise HTTPException(
            status_code=500,
            detail="Media deleted. Reel remains hidden for admin review.",
        )

    await invalidate_feed_cache()
    await invalidate_profile_feeds(current_user.id)
    await invalidate_search_feeds()

    return {
        "success": True,
        "message": "Reel permanently deleted",
        "storage_deleted": ("uploadthing" if is_uploadthing else "cloudinary"),
        "deleted_file_count": (len(uploadthing_keys) if is_uploadthing else 1),
        "record_preserved": True,
    }
