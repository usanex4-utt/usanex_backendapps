
from __future__ import annotations

import asyncio
import math
import logging

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from ..database.models import (
    Reel,
    UserReelHistory,
    ReelInteraction,
    UserFollow,
)


logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 10
MAX_LIMIT = 50
MAX_CANDIDATES = 500


def _safe_number(value) -> float:
    try:
        return max(0.0, float(value or 0))
    except (TypeError, ValueError):
        return 0.0


def _freshness_score(
    created_at: Optional[datetime],
) -> float:

    if not created_at:
        return 0.0

    if created_at.tzinfo is None:
        created_at = created_at.replace(
            tzinfo=timezone.utc
        )

    age_hours = max(
        0.0,
        (
            datetime.now(timezone.utc) - created_at
        ).total_seconds() / 3600,
    )

    return 20.0 * math.exp(-age_hours / 168)


def _popularity_score(reel: Reel) -> float:

    views = _safe_number(reel.views_count)
    completed = _safe_number(reel.completed_views_count)
    replays = _safe_number(reel.replay_count)

    saves = _safe_number(reel.save_count)
    shares = _safe_number(reel.share_count)
    comments = _safe_number(reel.comment_count)

    interested = _safe_number(reel.interested_count)
    not_interested = _safe_number(reel.not_interested_count)

    reach_score = min(
        15.0,
        math.log1p(views) * 2.0,
    )

    engagement = (
        saves * 3.0
        + shares * 3.5
        + comments * 2.0
        + interested * 2.0
        + replays * 0.5
        - not_interested * 3.0
    )

    engagement_score = min(
        20.0,
        max(
            0.0,
            math.log1p(max(0.0, engagement)) * 4.0,
        ),
    )

    completion_rate = (
        min(1.0, completed / views)
        if views
        else 0.0
    )

    completion_score = completion_rate * 10.0

    return min(
        45.0,
        reach_score
        + engagement_score
        + completion_score,
    )


def _personal_score(
    reel_id: int,
    history,
    interactions,
) -> float:

    score = 0.0

    if history:

        watch_time = _safe_number(
            history.total_watch_time
        )

        watch_percentage = _safe_number(
            history.max_watch_percentage
        )

        completed_count = _safe_number(
            history.completed_count
        )

        replay_count = _safe_number(
            history.replay_count
        )

        score += min(
            8.0,
            math.log1p(watch_time) * 1.5,
        )

        score += min(
            8.0,
            watch_percentage / 100.0 * 8.0,
        )

        score += min(
            6.0,
            completed_count * 2.0,
        )

        score += min(
            6.0,
            replay_count * 2.0,
        )

    for interaction in interactions:

        if interaction.interested:
            score += 8.0

        elif interaction.not_interested:
            score -= 15.0

        if interaction.saved:
            score += 6.0

        if interaction.shared:
            score += 5.0

        if interaction.commented:
            score += 3.0

        if interaction.muted:
            score -= 2.0

    return max(
        -25.0,
        min(40.0, score),
    )


def _reel_score(
    reel: Reel,
    seen: bool = False,
    history=None,
    interactions=None,
) -> float:

    score = 0.0

    # Freshness
    score += _freshness_score(
        reel.created_at
    )

    # Popularity
    score += _popularity_score(reel)

    # Personal watch and interaction history
    score += _personal_score(
        reel.id,
        history,
        interactions or [],
    )

    # Already watched reels get lower priority
    if seen:
        score -= 15.0

    return score


def _rank_with_creator_diversity(scored_reels):

    remaining = list(scored_reels)

    ranked = []
    recent_creators = []

    while remaining:

        selected_index = None

        for index, item in enumerate(remaining):

            creator_id = item[1].user_id

            if creator_id not in recent_creators[-2:]:
                selected_index = index
                break

        if selected_index is None:
            selected_index = 0

        selected = remaining.pop(selected_index)

        ranked.append(selected[1])

        recent_creators.append(
            selected[1].user_id
        )

    return ranked


def _cache_recommended_feed(
    user_id: int,
    reels: list[Reel],
) -> None:
    """
    Write recommended reels to Redis asynchronously.

    Cache failures must never break recommendation delivery.
    """

    if not reels:
        return

    try:
        from ..services.feed_cache import set_feed
        from ..schemas.reel import serialize_reel_for_feed

        payload = [
            serialize_reel_for_feed(reel)
            for reel in reels
        ]

        loop = asyncio.get_running_loop()

        task = loop.create_task(
            set_feed(
                "home",
                user_id,
                payload,
            )
        )

        def handle_cache_result(task):

            if task.cancelled():
                return

            error = task.exception()

            if error:
                logger.warning(
                    "Redis feed cache update failed for user %s: %s",
                    user_id,
                    error,
                )

        task.add_done_callback(
            handle_cache_result
        )

    except RuntimeError:
        # No running event loop.
        # Skip Redis caching safely.
        logger.debug(
            "Skipping Redis feed cache: no running event loop"
        )

    except Exception:
        logger.exception(
            "Unable to prepare Redis feed cache for user %s",
            user_id,
        )


def get_recommended_reels(
    db: Session,
    user_id: int,
    limit: int = DEFAULT_LIMIT,
    exclude_reel_ids: Optional[list[int]] = None,
    offset: int = 0,
) -> list[Reel]:

    """
    Personalized reel recommendation with:

    - Not Interested exclusion
    - Watch history
    - User interactions
    - Followed creator priority
    - Creator diversity
    - Offset pagination
    - Redis feed caching
    """

    limit = max(
        1,
        min(int(limit), MAX_LIMIT),
    )

    offset = max(
        0,
        int(offset),
    )

    excluded_ids = set(
        exclude_reel_ids or []
    )

    # Base public and safe reels
    query = db.query(Reel).filter(
        Reel.visibility == "public",
        Reel.status == "published",
        Reel.is_safe.is_(True),
        Reel.user_id != user_id,
    )

    # Exclude Not Interested reels
    not_interested_ids = (
        db.query(ReelInteraction.reel_id)
        .filter(
            ReelInteraction.user_id == user_id,
            ReelInteraction.not_interested.is_(True),
        )
    )

    query = query.filter(
        ~Reel.id.in_(not_interested_ids)
    )

    # Exclude already requested reels
    if excluded_ids:

        query = query.filter(
            ~Reel.id.in_(excluded_ids)
        )

    # Fetch candidates
    candidates = (
        query
        .order_by(Reel.id.desc())
        .limit(MAX_CANDIDATES)
        .all()
    )

    if not candidates:
        return []

    candidate_ids = [
        reel.id
        for reel in candidates
    ]

    # Watch history
    history_rows = (
        db.query(UserReelHistory)
        .filter(
            UserReelHistory.user_id == user_id,
            UserReelHistory.reel_id.in_(candidate_ids),
        )
        .all()
    )

    history_map = {
        item.reel_id: item
        for item in history_rows
    }

    seen_ids = set(
        history_map.keys()
    )

    # User interactions
    interactions = (
        db.query(ReelInteraction)
        .filter(
            ReelInteraction.user_id == user_id,
            ReelInteraction.reel_id.in_(candidate_ids),
        )
        .order_by(
            ReelInteraction.created_at.desc()
        )
        .all()
    )

    interaction_map = {}

    for item in interactions:

        interaction_map.setdefault(
            item.reel_id,
            [],
        ).append(item)

    # Followed creators
    creator_ids = list({
        reel.user_id
        for reel in candidates
    })

    followed_rows = (
        db.query(UserFollow.following_id)
        .filter(
            UserFollow.follower_id == user_id,
            UserFollow.following_id.in_(creator_ids),
        )
        .all()
    )

    followed_ids = {
        row[0]
        for row in followed_rows
    }

    # Score candidates
    scored = []

    for reel in candidates:

        seen = reel.id in seen_ids

        reel_history = history_map.get(
            reel.id
        )

        reel_interactions = interaction_map.get(
            reel.id,
            [],
        )

        score = _reel_score(
            reel,
            seen=seen,
            history=reel_history,
            interactions=reel_interactions,
        )

        # Followed creator priority
        if reel.user_id in followed_ids:
            score += 10.0

        scored.append(
            (score, reel)
        )

    # Highest score first
    scored.sort(
        key=lambda item: (
            item[0],
            item[1].id,
        ),
        reverse=True,
    )

    # Creator diversity
    ranked = _rank_with_creator_diversity(
        scored
    )

    # Offset pagination
    ranked_slice = ranked[
        offset:offset + limit
    ]

    # Redis cache write
    _cache_recommended_feed(
        user_id,
        ranked_slice,
    )

    return ranked_slice
