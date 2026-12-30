from fastapi import (
    Depends,
    HTTPException,
    Request,
)
from sqlalchemy.orm import Session
from ...database.database import get_db
from ...database.models import (
    User,
)
from ..auth import get_current_user_from_request
from backend.ai_spirit.models import (
    AiSpirit,
    AiSpiritConsent,
)
from .s01_update_profile_request import (
    PrivacyToggleBody,
    UpdateProfileRequest,
    clean_optional_text,
    get_connected_count,
    get_followers_count,
    get_following_count,
    get_user_posts,
    get_user_reel_video_counts,
    is_connected,
    logger,
    router,
    serialize_post,
)


# =========================================================
# AI SPIRIT AVAILABILITY
# =========================================================


def check_ai_spirit_availability(
    db: Session,
    current_user: User,
    target_user: User,
    connected: bool,
) -> bool:

    # Never expose AI Spirit to disconnected users.
    if current_user.id == target_user.id:
        return False

    if not connected:
        return False

    # Check whether owner has an enabled AI Spirit.
    spirit = (
        db.query(AiSpirit)
        .filter(
            AiSpirit.owner_id == target_user.id,
            AiSpirit.enabled.is_(True),
        )
        .first()
    )

    if spirit is None:
        return False

    # Check owner's consent for connected users.
    consent = (
        db.query(AiSpiritConsent)
        .filter(
            AiSpiritConsent.owner_id == target_user.id,
            AiSpiritConsent.learning_enabled.is_(True),
            AiSpiritConsent.allow_connected_users.is_(True),
            AiSpiritConsent.revoked_at.is_(None),
        )
        .first()
    )

    return consent is not None


# =========================================================
# PROFILE RESPONSE BUILDER
# =========================================================


def build_profile_response(
    db: Session,
    current_user: User,
    target_user: User,
    is_self: bool,
):

    # Connection status.
    connected = is_connected(
        db=db,
        user_one_id=current_user.id,
        user_two_id=target_user.id,
    )

    # AI Spirit availability.
    ai_spirit_available = check_ai_spirit_availability(
        db=db,
        current_user=current_user,
        target_user=target_user,
        connected=connected,
    )

    # Followers.
    followers_count = get_followers_count(
        db,
        target_user.id,
    )

    # Following.
    following_count = get_following_count(
        db,
        target_user.id,
    )

    # Connections.
    connected_count = get_connected_count(
        db,
        target_user.id,
    )

    # Posts.
    posts = get_user_posts(
        db,
        target_user.id,
    )

    # Reels and videos.
    reels_count, videos_count = get_user_reel_video_counts(
        db,
        target_user.id,
    )

    # Total content count includes regular posts, Reels, and videos.
    total_posts_count = len(posts) + reels_count + videos_count

    # Serialize posts.
    content = [serialize_post(post) for post in posts]

    # Final response.
    return {
        "success": True,
        "user": {
            "id": target_user.id,
            "user_id": target_user.user_id,
            "username": target_user.username,
            "name": target_user.name,
            "profile_photo": target_user.profile_photo,
            "bio": target_user.bio,
            "website": target_user.website,
            "instagram": target_user.instagram,
            "social_link": target_user.social_link,
            **(
                {
                    "district": target_user.district,
                    "state": target_user.state,
                    "country": target_user.country,
                    "gender": target_user.gender,
            "created_at": target_user.created_at.isoformat() if target_user.created_at else None,
            "account_type": target_user.account_type or "Personal",
                }
                if is_self
                else {}
            ),
            "is_private": bool(target_user.is_private),
        },
        "ai_spirit_available": ai_spirit_available,
        "relationship": {
            "is_self": is_self,
            "is_connected": connected,
        },
        "stats": {
            "followers": followers_count,
            "connected": connected_count,
            "following": following_count,
            "posts": total_posts_count,
            "reels": reels_count,
            "videos": videos_count,
        },
        "content": content,
    }


# =========================================================
# GET MY PROFILE
# =========================================================


@router.get("/me")
async def get_my_profile(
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

    return build_profile_response(
        db=db,
        current_user=current_user,
        target_user=current_user,
        is_self=True,
    )


# =========================================================
# UPDATE MY PROFILE
# =========================================================


@router.put("/me")
async def update_my_profile(
    data: UpdateProfileRequest,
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

    name = data.name.strip()

    if not name:
        raise HTTPException(
            status_code=400,
            detail="Name cannot be empty",
        )

    if len(name) > 100:
        raise HTTPException(
            status_code=400,
            detail="Name must be 100 characters or less.",
        )

    current_user.name = name
    current_user.bio = clean_optional_text(data.bio)
    current_user.website = clean_optional_text(data.website)
    current_user.instagram = clean_optional_text(data.instagram)
    current_user.social_link = clean_optional_text(data.social_link)
    current_user.district = clean_optional_text(data.district)
    current_user.state = clean_optional_text(data.state)
    current_user.country = clean_optional_text(data.country) or "India"

    gender = clean_optional_text(data.gender)
    allowed_genders = {"Male", "Female", "Other", "Prefer not to say"}
    if gender is not None and gender not in allowed_genders:
        raise HTTPException(
            status_code=400,
            detail="Invalid gender value.",
        )
    current_user.gender = gender

    account_type = clean_optional_text(data.account_type)
    if account_type is not None:
        normalized_account_type = account_type.strip().lower()
        if normalized_account_type not in {"personal", "business"}:
            raise HTTPException(status_code=400, detail="Invalid account type.")
        current_user.account_type = normalized_account_type.capitalize()

    try:
        db.add(current_user)
        db.commit()
        db.refresh(current_user)

    except Exception:
        db.rollback()

        logger.exception("Profile update failed")

        raise HTTPException(
            status_code=500,
            detail="Unable to update profile.",
        )

    return {
        "success": True,
        "message": "Profile updated successfully",
        "user": {
            "id": current_user.id,
            "user_id": current_user.user_id,
            "username": current_user.username,
            "name": current_user.name,
            "profile_photo": current_user.profile_photo,
            "bio": current_user.bio,
            "website": current_user.website,
            "instagram": current_user.instagram,
            "social_link": current_user.social_link,
            "district": current_user.district,
            "state": current_user.state,
            "country": current_user.country,
            "gender": current_user.gender,
            "created_at": current_user.created_at.isoformat() if current_user.created_at else None,
            "account_type": current_user.account_type or "Personal",
            "is_private": bool(current_user.is_private),
        },
    }


# =========================================================
# UPDATE MY PRIVACY
# =========================================================


@router.patch("/me/privacy")
async def update_my_privacy(
    body: PrivacyToggleBody,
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

    try:
        user.is_private = body.is_private

        db.add(user)
        db.commit()
        db.refresh(user)

    except Exception:
        db.rollback()

        logger.exception("Privacy update failed")

        raise HTTPException(
            status_code=500,
            detail="Unable to update privacy settings",
        )

    return {
        "success": True,
        "is_private": bool(user.is_private),
        "message": "Privacy settings updated successfully",
    }
