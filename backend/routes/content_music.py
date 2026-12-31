"""Music attached to posts, reels and moments.

Tracks live in music_tracks (managed by the admin dashboard); this router only
reads them and links one track to one piece of content.
"""

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..database.database import get_db
from .auth import get_current_user_from_request

router = APIRouter(prefix="/api/content-music", tags=["content-music"])

# Length of the song part a post plays. Must match CLIP_SECONDS in the app.
CLIP_SECONDS = 45

# kind -> (table, user attribute that the table's user_id column stores)
OWNERS = {
    "post": ("posts", "id"),
    "reel": ("reels", "id"),
    "moment": ("nex_moments", "user_id"),
}

FIELDS = "t.id, t.title, t.artist, t.language, t.audio_url, t.cover_url, t.duration_seconds"


class AttachBody(BaseModel):
    track_id: int
    start_seconds: int = Field(default=0, ge=0)


async def current_user(request: Request, db: Session = Depends(get_db)):
    user = await get_current_user_from_request(request=request, db=db)
    if user is None:
        raise HTTPException(status_code=401, detail="Login required")
    return user


def check_kind(kind: str):
    if kind not in OWNERS:
        raise HTTPException(status_code=404, detail="Unknown content type")
    return OWNERS[kind]


@router.get("/tracks")
def search_tracks(
    q: str = Query(default="", max_length=100),
    db: Session = Depends(get_db),
    user=Depends(current_user),
):
    """Most used in the last 72 hours first, then newest."""
    rows = db.execute(
        text(f"""
            SELECT {FIELDS} FROM music_tracks t
            WHERE t.is_active
              AND (:q = '' OR STRPOS(LOWER(t.title), LOWER(:q)) > 0
                           OR STRPOS(LOWER(t.artist), LOWER(:q)) > 0)
            ORDER BY (SELECT COUNT(*) FROM music_events e
                      WHERE e.track_id = t.id
                        AND e.created_at > NOW() - INTERVAL '72 hours') DESC,
                     t.created_at DESC
            LIMIT 50
        """),
        {"q": q.strip()},
    ).mappings().all()
    return {"success": True, "tracks": [dict(row) for row in rows]}


@router.get("/{kind}")
def attached_music(
    kind: str,
    ids: str = Query(max_length=2000),
    db: Session = Depends(get_db),
    user=Depends(current_user),
):
    check_kind(kind)
    wanted = [int(value) for value in ids.split(",") if value.isdigit()][:100]
    if not wanted:
        return {"success": True, "items": {}}
    rows = db.execute(
        text(f"""
            SELECT c.content_id, c.start_seconds, {FIELDS}
            FROM content_music c JOIN music_tracks t ON t.id = c.track_id
            WHERE c.kind = :kind AND c.content_id = ANY(:ids) AND t.is_active
        """),
        {"kind": kind, "ids": wanted},
    ).mappings().all()
    items = {}
    for row in rows:
        track = dict(row)
        items[str(track.pop("content_id"))] = track
    return {"success": True, "items": items}


@router.put("/{kind}/{content_id}")
def attach_music(
    kind: str,
    content_id: int,
    body: AttachBody,
    db: Session = Depends(get_db),
    user=Depends(current_user),
):
    table, attribute = check_kind(kind)
    owner = db.execute(
        text(f"SELECT user_id FROM {table} WHERE id = :id"), {"id": content_id}
    ).scalar()
    if owner is None:
        raise HTTPException(status_code=404, detail="Content not found")
    if str(owner) != str(getattr(user, attribute)):
        raise HTTPException(status_code=403, detail="You can only add music to your own content")

    duration = db.execute(
        text("SELECT duration_seconds FROM music_tracks WHERE id = :id AND is_active"),
        {"id": body.track_id},
    ).scalar()
    if duration is None:
        raise HTTPException(status_code=404, detail="Song not found")

    db.execute(
        text("""
            INSERT INTO content_music (kind, content_id, track_id, start_seconds)
            VALUES (:kind, :content_id, :track_id, :start_seconds)
            ON CONFLICT (kind, content_id) DO UPDATE
            SET track_id = EXCLUDED.track_id, start_seconds = EXCLUDED.start_seconds
        """),
        {
            "kind": kind,
            "content_id": content_id,
            "track_id": body.track_id,
            # Keep the whole clip inside the song.
            "start_seconds": min(body.start_seconds, max(0, duration - CLIP_SECONDS)),
        },
    )
    db.execute(
        text("""
            INSERT INTO music_events (track_id, user_id, event_type)
            VALUES (:track_id, :user_id, 'use')
            ON CONFLICT (track_id, user_id, event_type, event_date) DO NOTHING
        """),
        {"track_id": body.track_id, "user_id": user.id},
    )
    db.commit()
    return {"success": True}
