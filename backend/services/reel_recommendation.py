"""
Personalised reel recommendation.

Scoring model (weights deliberately split across two axes):

    freshness   ~= 20 pts max, exponential decay over 168h
    popularity  ~= 45 pts max, log-scaled views + engagement + completion
    personal    ~= [-25, 40] pts, watch history + per-reel interactions
    following   ~= +10 pts if the creator is followed
    seen        ~= -15 pts for already-watched reels

Then a greedy re-rank enforces creator diversity (no creator appears
twice within a 2-item window) and offset pagination is applied.

The recommended slice is cached asynchronously — cache failures never
affect the return value.
"""

from __future__ import annotations

import asyncio
import logging
import math
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from ..database.models import (
    Reel,
    ReelInteraction,
    UserFollow,
    UserReelHistory,
)

logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 10
MAX_LIMIT = 50
MAX_CANDIDATES = 500

# --- scoring constants ------------------------------------------------
FRESHNESS_MAX_POINTS = 20.0
FRESHNESS_HALF_LIFE_HOURS = 168.0

POPULARITY_MAX_POINTS = 45.0
REACH_MAX_POINTS = 15.0
ENGAGEMENT_MAX_POINTS = 20.0
COMPLETION_MAX_POINTS = 10.0

PERSONAL_SCORE_MIN = -25.0
PERSONAL_SCORE_MAX = 40.0

FOLLOWED_CREATOR_BONUS = 10.0
SEEN_REEL_PENALTY = -15.0


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _safe_number(value) -> float:
    """Coerce anything to a non-negative float; zero on garbage input."""
    try:
        return max(0.0, float(value or 0))
    except (TypeError, ValueError):
        return 0.0


def _freshness_score(created_at: Optional[datetime]) -> float:
    """Exponentially decayed freshness; older content scores lower."""
    if not created_at:
        return 0.0

    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)

    age_hours = max(
        0.0,
        (datetime.now(timezone.utc) - created_at).total_seconds() / 3600,
    )

    return FRESHNESS_MAX_POINTS * math.exp(
        -age_hours / FRESHNESS_HALF_LIFE_HOURS
    )


def _popularity_score(reel: Reel) -> float:
    """
    Blend of reach, engagement, and completion rate, capped at
    POPULARITY_MAX_POINTS.
    """
    views = _safe_number(reel.views_count)
    completed = _safe_number(reel.completed_views_count)
    replays = _safe_number(reel.replay_count)

    saves = _safe_number(reel.save_count)
    shares = _safe_number(reel.share_count)
    comments = _safe_number(reel.comment_count)

    interested = _safe_number(reel.interested_count)
    not_interested = _safe_number(reel.not_interested_count)

    reach_score = min(REACH_MAX_POINTS, math.log1p(views) * 2.0)

    engagement = (
        saves * 3.0
        + shares * 3.5
        + comments * 2.0
        + interested * 2.0
        + replays * 0.5
        - not_interested * 3.0
    )
    engagement_score = min(
        ENGAGEMENT_MAX_POINTS,
        max(0.0, math.log1p(max(0.0, engagement)) * 4.0),
    )

    completion_rate = (min(1.0, completed / views) if views else 0.0)
    completion_score = completion_rate * COMPLETION_MAX_POINTS

    return min(
        POPULARITY_MAX_POINTS,
        reach_score + engagement_score + completion_score,
    )


def _personal_score(reel_id: int, history, interactions) -> float:
    """
    Clamp personal contribution so a single reel's history cannot
    dominate the total score.
    """
    score = 0.0

    if history:
        watch_time = _safe_number(history.total_watch_time)
        watch_percentage = _safe_number(history.max_watch_percentage)
        completed_count = _safe_number(history.completed_count)
        replay_count = _safe_number(history.replay_count)

        score += min(8.0, math.log1p(watch_time) * 1.5)
        score += min(8.0, watch_percentage / 100.0 * 8.0)
        score += min(6.0, completed_count * 2.0)
        score += min(6.0, replay_count * 2.0)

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

    return max(PERSONAL_SCORE_MIN, min(PERSONAL_SCORE_MAX, score))


def _reel_score(reel, seen=False, history=None, interactions=None) -> float:
    """Total score for one reel before diversity re-ranking."""
    score = 0.0
    score += _freshness_score(reel.created_at)
    score += _popularity_score(reel)
    score += _personal_score(reel.id, history, interactions or [])

    if seen:
        score += SEEN_REEL_PENALTY

    return score


# ---------------------------------------------------------------------------
# Diversity re-ranking
# ---------------------------------------------------------------------------

def _rank_with_creator_diversity(scored_reels):
    """
    Greedy pick that avoids back-to-back reels from the same creator.

    Only the previous 2 creators are checked — more distance than that
    produces visibly repetitive feeds without meaningfully improving
    variety.
    """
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

        _, reel = remaining.pop(selected_index)
        ranked.append(reel)
        recent_creators.append(reel.user_id)

    return ranked


# ---------------------------------------------------------------------------
# Cache warming
# ---------------------------------------------------------------------------

def _cache_recommended_feed(user_id: int, reels: list[Reel]) -> None:
    """
    Fire-and-forget write of the recommended slice to Redis.

    Called synchronously from a sync code path, so we schedule the async
    write on the running loop and never await it. Errors are logged from
    the done-callback.
    """
    if not reels:
        return

    try:
        from ..schemas.reel import serialize_reel_for_feed
        from ..services.feed_cache import set_feed

        payload = [serialize_reel_for_feed(reel) for reel in reels]
        loop = asyncio.get_running_loop()

        task = loop.create_task(set_feed("home", user_id, payload))

        def _handle(task: asyncio.Task) -> None:
            if task.cancelled():
                return
            error = task.exception()
            if error:
                logger.warning(
                    "Redis feed cache update failed for user %s: %s",
                    user_id,
                    error,
                )

        task.add_done_callback(_handle)

    except RuntimeError:
        logger.debug("Skipping Redis feed cache: no running event loop")

    except Exception:
        logger.exception(
            "Unable to prepare Redis feed cache for user %s", user_id
        )


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def get_recommended_reels(
    db: Session,
    user_id: int,
    limit: int = DEFAULT_LIMIT,
    exclude_reel_ids: Optional[list[int]] = None,
    offset: int = 0,
) -> list[Reel]:
    """
    Return the next page of recommended reels for `user_id`.

    Filters applied before scoring:
        - public + published + is_safe
        - own reels excluded
        - "not interested" reels excluded
        - caller-provided `exclude_reel_ids` excluded

    The returned list is the final page after diversity re-ranking and
    offset pagination, and its payload is scheduled for Redis caching.
    """
    limit = max(1, min(int(limit), MAX_LIMIT))
    offset = max(0, int(offset))
    excluded_ids = set(exclude_reel_ids or [])

    query = db.query(Reel).filter(
        Reel.visibility == "public",
        Reel.status == "published",
        Reel.is_safe.is_(True),
        Reel.user_id != user_id,
    )

    not_interested_ids = (
        db.query(ReelInteraction.reel_id)
        .filter(
            ReelInteraction.user_id == user_id,
            ReelInteraction.not_interested.is_(True),
        )
    )
    query = query.filter(~Reel.id.in_(not_interested_ids))

    if excluded_ids:
        query = query.filter(~Reel.id.in_(excluded_ids))

    candidates = (
        query.order_by(Reel.id.desc()).limit(MAX_CANDIDATES).all()
    )
    if not candidates:
        return []

    candidate_ids = [reel.id for reel in candidates]

    # Watch history -------------------------------------------------
    history_rows = (
        db.query(UserReelHistory)
        .filter(
            UserReelHistory.user_id == user_id,
            UserReelHistory.reel_id.in_(candidate_ids),
        )
        .all()
    )
    history_map = {item.reel_id: item for item in history_rows}
    seen_ids = set(history_map.keys())

    # Per-reel interactions ----------------------------------------
    interactions = (
        db.query(ReelInteraction)
        .filter(
            ReelInteraction.user_id == user_id,
            ReelInteraction.reel_id.in_(candidate_ids),
        )
        .order_by(ReelInteraction.created_at.desc())
        .all()
    )
    interaction_map: dict[int, list] = {}
    for item in interactions:
        interaction_map.setdefault(item.reel_id, []).append(item)

    # Followed creators --------------------------------------------
    creator_ids = list({reel.user_id for reel in candidates})
    followed_rows = (
        db.query(UserFollow.following_id)
        .filter(
            UserFollow.follower_id == user_id,
            UserFollow.following_id.in_(creator_ids),
        )
        .all()
    )
    followed_ids = {row[0] for row in followed_rows}

    # Score --------------------------------------------------------
    scored = []
    for reel in candidates:
        score = _reel_score(
            reel,
            seen=reel.id in seen_ids,
            history=history_map.get(reel.id),
            interactions=interaction_map.get(reel.id, []),
        )
        if reel.user_id in followed_ids:
            score += FOLLOWED_CREATOR_BONUS
        scored.append((score, reel))

    scored.sort(key=lambda item: (item[0], item[1].id), reverse=True)

    ranked = _rank_with_creator_diversity(scored)
    ranked_slice = ranked[offset:offset + limit]

    _cache_recommended_feed(user_id, ranked_slice)
    return ranked_slice