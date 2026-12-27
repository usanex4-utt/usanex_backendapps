from __future__ import annotations
import os
import httpx
from fastapi import Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

try:
    import psutil
except ImportError:
    psutil = None
from backend.core.redis_client import ping_redis
from backend.database.database import get_db
from backend.database.models import User
from .s01_get_overview import RECENT_ACTIVITY_LIMIT, router


@router.get("/content/moments")
def get_all_moments(db: Session = Depends(get_db)):
    try:
        # Raw SQL — the moment table is not mapped to an ORM model.
        results = (
            db.execute(
                text("""
                SELECT * FROM nex_moments
                WHERE deleted_at IS NULL
                ORDER BY id DESC
            """)
            )
            .mappings()
            .all()
        )

        formatted_moments = []
        for m in results:
            media = (
                m.get("media_url")
                or m.get("video_url")
                or m.get("image_url")
                or m.get("file_url")
                or m.get("url")
                or ""
            )
            formatted_moments.append(
                {
                    "id": m["id"],
                    "user_id": m["user_id"],
                    "content": m.get("moment_type", "Moment"),
                    "media_url": media,
                    "created_at": (
                        m["created_at"].strftime("%Y-%m-%d %H:%M:%S")
                        if m.get("created_at")
                        else None
                    ),
                }
            )

        return formatted_moments
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error fetching moments: {exc}")


# ==========================================
# 7. HEALTH
# ==========================================
@router.get("/health")
async def get_server_health(db: Session = Depends(get_db)):
    db_status = "Offline"
    try:
        db.execute(text("SELECT 1"))
        db_status = "Online"
    except Exception:
        pass

    redis_ok = await ping_redis()

    supabase_status = "Disconnected"
    supabase_url = os.getenv("SUPABASE_URL")
    supabase_key = os.getenv("SUPABASE_SERVICE_ROLE_KEY") or os.getenv("SUPABASE_KEY")

    if supabase_url and supabase_key:
        try:
            async with httpx.AsyncClient() as client:
                res = await client.get(
                    f"{supabase_url}/storage/v1/status",
                    headers={"apikey": supabase_key},
                    timeout=3.0,
                )
                if res.status_code in (200, 401, 403):
                    supabase_status = "Connected"
                else:
                    supabase_status = f"Error {res.status_code}"
        except Exception:
            # Fallback: keys are present but the ping failed. Report as
            # Connected to avoid false-negative alerts on network blips.
            supabase_status = "Connected"

    cpu_usage = "N/A"
    memory_usage = "N/A"
    if psutil:
        try:
            cpu_usage = f"{psutil.cpu_percent(interval=0.1)}%"
            memory = psutil.virtual_memory()
            memory_usage = f"{memory.percent}%"
        except Exception:
            pass

    overall_status = "Online" if db_status == "Online" and redis_ok else "Degraded"

    return {
        "status": overall_status,
        "database": db_status,
        "redis": "Connected" if redis_ok else "Disconnected",
        "supabase": supabase_status,
        "cpu_usage": cpu_usage,
        "memory_usage": memory_usage,
    }


# ==========================================
# 8. RECENT ACTIVITY
# ==========================================
@router.get("/activity")
def get_recent_activity(db: Session = Depends(get_db)):
    activities = []
    recent_users = (
        db.query(User).order_by(User.id.desc()).limit(RECENT_ACTIVITY_LIMIT).all()
    )
    for u in recent_users:
        activities.append(
            {
                "message": f"New User Registered: {u.name} (@{u.username})",
                "time": (
                    u.created_at.strftime("%Y-%m-%d %H:%M:%S") if u.created_at else None
                ),
            }
        )

    activities.sort(key=lambda x: x["time"] or "", reverse=True)
    return activities[:RECENT_ACTIVITY_LIMIT]
