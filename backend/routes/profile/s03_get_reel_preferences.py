import os
import tempfile
from urllib.parse import urlparse
from uuid import uuid4
from fastapi import (
    Depends,
    HTTPException,
    Request,
    UploadFile,
    File,
)
from sqlalchemy.orm import Session
from ...services.uploadthing_service import (
    upload_media,
    delete_media,
)
from ...database.database import get_db
from ...database.models import (
    User,
)
from ..auth import get_current_user_from_request
from .s01_update_profile_request import (
    ALLOWED_IMAGE_TYPES,
    MAX_PROFILE_PHOTO_SIZE,
    ReelPreferencesBody,
    can_view_user_content,
    logger,
    router,
)
from .s02_check_ai_spirit_availability import build_profile_response


# =========================================================
# GET REEL PREFERENCES
# =========================================================


@router.get("/me/reel-preferences")
async def get_reel_preferences(
    request: Request,
    db: Session = Depends(get_db),
):

    user = await get_current_user_from_request(
        request=request,
        db=db,
    )

    if user is None:
        raise HTTPException(
            status_code=401,
            detail="Login required",
        )

    return {
        "success": True,
        "hide_reel_counts": bool(user.hide_reel_counts),
        "disable_reel_downloads": bool(user.disable_reel_downloads),
    }


# =========================================================
# UPDATE REEL PREFERENCES
# =========================================================


@router.patch("/me/reel-preferences")
async def update_reel_preferences(
    body: ReelPreferencesBody,
    request: Request,
    db: Session = Depends(get_db),
):

    user = await get_current_user_from_request(
        request=request,
        db=db,
    )

    if user is None:
        raise HTTPException(
            status_code=401,
            detail="Login required",
        )

    if body.hide_reel_counts is None and body.disable_reel_downloads is None:
        raise HTTPException(
            status_code=400,
            detail="At least one preference is required",
        )

    try:
        if body.hide_reel_counts is not None:
            user.hide_reel_counts = body.hide_reel_counts

        if body.disable_reel_downloads is not None:
            user.disable_reel_downloads = body.disable_reel_downloads

        db.add(user)
        db.commit()
        db.refresh(user)

    except Exception:
        db.rollback()

        logger.exception("Reel preferences update failed")

        raise HTTPException(
            status_code=500,
            detail="Unable to update Reel preferences",
        )

    # Invalidate feed caches.
    try:
        from ..reels import invalidate_feed_cache

        await invalidate_feed_cache()

    except Exception:
        logger.exception("Unable to invalidate Reel feed cache")

    return {
        "success": True,
        "hide_reel_counts": bool(user.hide_reel_counts),
        "disable_reel_downloads": bool(user.disable_reel_downloads),
        "message": "Reel preferences updated successfully",
    }


# =========================================================
# UPLOAD PROFILE PHOTO (UPLOADTHING)
# =========================================================


@router.post("/me/photo")
async def upload_profile_photo(
    request: Request,
    photo: UploadFile = File(...),
    db: Session = Depends(get_db),
):

    current_user = await get_current_user_from_request(
        request=request,
        db=db,
    )

    if current_user is None:
        raise HTTPException(
            status_code=401,
            detail="Authentication required",
        )

    content_type = (photo.content_type or "").lower()

    if content_type not in ALLOWED_IMAGE_TYPES:
        raise HTTPException(
            status_code=400,
            detail="Only JPG, PNG, WEBP or GIF images are allowed.",
        )

    file_data = await photo.read()

    if not file_data:
        raise HTTPException(
            status_code=400,
            detail="Empty image file.",
        )

    if len(file_data) > MAX_PROFILE_PHOTO_SIZE:
        raise HTTPException(
            status_code=400,
            detail="Profile photo must be 10 MB or smaller.",
        )

    extensions = {
        "image/jpeg": ".jpg",
        "image/png": ".png",
        "image/webp": ".webp",
        "image/gif": ".gif",
    }

    extension = extensions[content_type]

    filename = f"user_{current_user.id}_{uuid4().hex}{extension}"

    temp_path = None
    file_key = None
    database_saved = False

    try:
        # Create temporary file.
        with tempfile.NamedTemporaryFile(
            delete=False,
            suffix=extension,
        ) as temp_file:
            temp_path = temp_file.name
            temp_file.write(file_data)

        # Upload to UploadThing.
        result = await upload_media(
            temp_path,
            filename,
            content_type,
        )

        photo_url = result.get("url")
        file_key = result.get("fileKey")

        if not photo_url or not file_key:
            raise RuntimeError("UploadThing did not return photo URL or file key")

        # Update database.
        current_user.profile_photo = photo_url

        db.add(current_user)
        db.commit()

        database_saved = True

        db.refresh(current_user)

        return {
            "success": True,
            "message": "Profile photo updated successfully",
            "profile_photo": current_user.profile_photo,
            "user": {
                "id": current_user.id,
                "user_id": current_user.user_id,
                "username": current_user.username,
                "name": current_user.name,
                "profile_photo": current_user.profile_photo,
                "is_private": bool(current_user.is_private),
            },
        }

    except HTTPException:
        db.rollback()
        raise

    except Exception:
        db.rollback()

        logger.exception("UploadThing profile photo upload failed")

        # Delete uploaded file only if DB save did not succeed.
        if file_key and not database_saved:
            try:
                await delete_media(file_key)
            except Exception:
                logger.exception("Failed to cleanup uploaded profile photo")

        raise HTTPException(
            status_code=500,
            detail="Unable to upload profile photo.",
        )

    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                logger.warning("Unable to remove temporary profile photo")

        await photo.close()


# =========================================================
# DELETE MY PROFILE PHOTO
# =========================================================


@router.delete("/me/photo")
async def delete_profile_photo(
    request: Request,
    db: Session = Depends(get_db),
):
    current_user = await get_current_user_from_request(
        request=request,
        db=db,
    )

    if current_user is None:
        raise HTTPException(
            status_code=401,
            detail="Authentication required",
        )

    old_photo_url = current_user.profile_photo
    if not old_photo_url:
        return {
            "success": True,
            "profile_photo": None,
            "message": "Profile picture is already empty.",
        }

    # Clear the user's profile first. Legacy Cloudinary URLs are not deleted
    # here; only files hosted by this app's UploadThing endpoint are eligible.
    try:
        current_user.profile_photo = None
        db.add(current_user)
        db.commit()
        db.refresh(current_user)
    except Exception:
        db.rollback()
        logger.exception("Profile photo database removal failed")
        raise HTTPException(
            status_code=500,
            detail="Unable to remove profile picture.",
        )

    parsed = urlparse(str(old_photo_url))
    host = (parsed.hostname or "").lower()
    parts = [part for part in parsed.path.split("/") if part]
    if host.endswith(".ufs.sh") and len(parts) >= 2 and parts[-2] == "f":
        file_key = parts[-1]
        try:
            deleted = await delete_media(file_key)
            if not deleted:
                logger.warning("Profile photo cleared but UploadThing file deletion failed")
        except Exception:
            logger.exception("Profile photo cleared but UploadThing cleanup failed")

    return {
        "success": True,
        "profile_photo": None,
        "message": "Profile picture removed successfully.",
        "user": {
            "id": current_user.id,
            "user_id": current_user.user_id,
            "username": current_user.username,
            "profile_photo": None,
        },
    }


# =========================================================
# GET OTHER USER PROFILE
# =========================================================


@router.get("/{user_id}")
async def get_profile(
    user_id: str,
    request: Request,
    db: Session = Depends(get_db),
):

    # Authenticate.
    current_user = await get_current_user_from_request(
        request=request,
        db=db,
    )

    if current_user is None:
        raise HTTPException(
            status_code=401,
            detail="Authentication required",
        )

    # Find target user.
    target_user = db.query(User).filter(User.user_id == user_id).first()

    if target_user is None:
        raise HTTPException(
            status_code=404,
            detail="User not found",
        )

    # Check whether the profile belongs to current user.
    is_self = current_user.id == target_user.id

    # Check private account permissions.
    if not can_view_user_content(
        db=db,
        current_user=current_user,
        target_user=target_user,
    ):
        raise HTTPException(
            status_code=403,
            detail=(
                "This account is private. Connect with this user to view their profile."
            ),
        )

    # Build profile response.
    return build_profile_response(
        db=db,
        current_user=current_user,
        target_user=target_user,
        is_self=is_self,
    )
