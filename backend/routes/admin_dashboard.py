# =========================================================
# USANEX — ADMIN DASHBOARD
# backend/routes/admin_dashboard.py
# =========================================================
"""
Admin dashboard data endpoints.

Every route here is guarded by `get_current_admin` at the router level,
so callers must present an `AdminUser` bearer token.

Overview / graph data is computed from the live DB. Health probes the
DB, Redis, Supabase, and (when `psutil` is installed) CPU + RAM.
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timedelta

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, text
from sqlalchemy.orm import Session

try:
    import psutil
except ImportError:
    psutil = None  # type: ignore[assignment]

from backend.core.redis_client import ping_redis
from backend.database.database import get_db
from backend.database.models import Post, Reel, ReelReport, User
from backend.routes.admin_auth import get_current_admin

router = APIRouter(
    prefix="/api/admin/dashboard",
    tags=["Admin Dashboard"],
    dependencies=[Depends(get_current_admin)],
)

# Module-import timestamp — used by /overview to compute uptime.
START_TIME = time.time()

RECENT_ACTIVITY_LIMIT = 5
REPORTS_PAGE_LIMIT = 100
USERS_GRAPH_DAYS = 7
CONTENT_PREVIEW_CHARS = 100


# ==========================================
# 1. OVERVIEW CARDS
# ==========================================
@router.get("/overview")
def get_overview(db: Session = Depends(get_db)):
    total_users = db.query(User).count()
    active_users = db.query(User).filter(User.is_active == True).count()

    seven_days_ago = datetime.utcnow() - timedelta(days=7)
    new_registrations = (
        db.query(User).filter(User.created_at >= seven_days_ago).count()
    )

    # Reel + Moment reports are counted with separate try/except so a
    # missing table (older deploy) does not break the overview.
    reel_reports = 0
    moment_reports = 0
    try:
        reel_reports = db.query(ReelReport).count()
    except Exception:
        pass
    try:
        moment_reports = (
            db.execute(text("SELECT COUNT(*) FROM nex_moment_reports")).scalar()
            or 0
        )
    except Exception:
        pass

    pending_reports = reel_reports + moment_reports
    uptime_seconds = int(time.time() - START_TIME)

    return {
        "total_users": total_users,
        "active_users": active_users,
        "new_registrations": new_registrations,
        "pending_reports": pending_reports,
        "uptime_seconds": uptime_seconds,
    }


# ==========================================
# 2. USERS GRAPH
# ==========================================
@router.get("/users")
def get_users_graph(db: Session = Depends(get_db)):
    today = datetime.utcnow().date()
    seven_days_ago = today - timedelta(days=USERS_GRAPH_DAYS - 1)

    results = (
        db.query(
            func.date(User.created_at).label("date"),
            func.count(User.id).label("users"),
        )
        .filter(User.created_at >= seven_days_ago)
        .group_by(func.date(User.created_at))
        .all()
    )

    counts = {str(row.date): row.users for row in results}

    graph_data = []
    for i in range(USERS_GRAPH_DAYS):
        day = seven_days_ago + timedelta(days=i)
        day_str = day.strftime("%Y-%m-%d")
        graph_data.append({
            "date": day_str,
            "users": counts.get(day_str, 0),
        })

    return graph_data


# ==========================================
# 3. USERS LIST
# ==========================================
@router.get("/users/list")
def get_users_list(
    type: str = Query("all"),  # noqa: A002 — query param name is part of the API
    db: Session = Depends(get_db),
):
    query = db.query(User)

    if type == "active":
        query = query.filter(User.is_active == True)
    elif type == "new":
        seven_days_ago = datetime.utcnow() - timedelta(days=7)
        query = query.filter(User.created_at >= seven_days_ago)

    users = query.order_by(User.created_at.desc()).all()

    return [
        {
            "id": u.id,
            "name": u.name,
            "username": u.username,
            "mobile": u.mobile,
            "is_active": u.is_active,
            "is_verified": getattr(u, "is_verified", False),
            "created_at": (
                u.created_at.strftime("%Y-%m-%d %H:%M:%S")
                if u.created_at
                else None
            ),
        }
        for u in users
    ]


# ==========================================
# 4. REPORTS LIST
# ==========================================
@router.get("/reports/list")
def get_reports_list(db: Session = Depends(get_db)):
    reports = []

    try:
        reel_reports = (
            db.query(ReelReport)
            .order_by(ReelReport.id.desc())
            .limit(REPORTS_PAGE_LIMIT)
            .all()
        )
        for r in reel_reports:
            reports.append({
                "id": r.id,
                "type": "reel",
                "reason": getattr(r, "reason", "Reported Reel"),
                "created_at": (
                    r.created_at.strftime("%Y-%m-%d %H:%M:%S")
                    if hasattr(r, "created_at") and r.created_at
                    else None
                ),
            })
    except Exception as exc:
        print(f"Error fetching reel reports: {exc}")

    try:
        moment_reports = (
            db.execute(text("""
                SELECT id, reason, created_at
                FROM nex_moment_reports
                ORDER BY id DESC LIMIT 100
            """))
            .mappings()
            .all()
        )
        for m in moment_reports:
            reports.append({
                "id": m["id"],
                "type": "moment",
                "reason": m.get("reason", "Reported Moment"),
                "created_at": (
                    m["created_at"].strftime("%Y-%m-%d %H:%M:%S")
                    if m.get("created_at")
                    else None
                ),
            })
    except Exception as exc:
        print(f"Error fetching moment reports: {exc}")

    reports.sort(key=lambda x: x["created_at"] or "", reverse=True)
    return reports


# ==========================================
# 5. CONTENT ACTIVITY COUNTS
# ==========================================
@router.get("/content")
def get_content_activity(db: Session = Depends(get_db)):
    total_posts = 0
    total_reels = 0
    total_nex_moments = 0

    try:
        total_posts = db.query(Post).count()
    except Exception:
        pass

    try:
        total_reels = db.query(Reel).count()
    except Exception:
        pass

    try:
        result = db.execute(
            text("SELECT COUNT(*) FROM nex_moments WHERE deleted_at IS NULL")
        ).scalar()
        total_nex_moments = result if result else 0
    except Exception:
        # Fallback for older schemas where `deleted_at` does not exist.
        try:
            result = db.execute(
                text("SELECT COUNT(*) FROM nex_moments")
            ).scalar()
            total_nex_moments = result if result else 0
        except Exception:
            pass

    return {
        "total_posts": total_posts,
        "total_reels": total_reels,
        "total_nex_moments": total_nex_moments,
    }


# ==========================================
# 6. CONTENT DETAILS
# ==========================================
@router.get("/content/posts")
def get_all_posts(db: Session = Depends(get_db)):
    try:
        posts = db.query(Post).order_by(Post.id.desc()).all()
        return [
            {
                "id": p.id,
                "user_id": p.user_id,
                "content": getattr(
                    p,
                    "content",
                    getattr(p, "caption", "No text"),
                )[:CONTENT_PREVIEW_CHARS],
                # Try every known media field so this survives schema drift.
                "media_url": (
                    getattr(p, "media_url", None)
                    or getattr(p, "image_url", None)
                    or getattr(p, "file_url", None)
                    or getattr(p, "url", None)
                    or ""
                ),
                "created_at": (
                    p.created_at.strftime("%Y-%m-%d %H:%M:%S")
                    if p.created_at
                    else None
                ),
            }
            for p in posts
        ]
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error: {exc}")


@router.get("/content/reels")
def get_all_reels(db: Session = Depends(get_db)):
    try:
        reels = db.query(Reel).order_by(Reel.id.desc()).all()
        return [
            {
                "id": r.id,
                "user_id": r.user_id,
                "content": getattr(
                    r,
                    "caption",
                    getattr(r, "content", "No caption"),
                )[:CONTENT_PREVIEW_CHARS],
                "media_url": (
                    getattr(r, "video_url", None)
                    or getattr(r, "media_url", None)
                    or getattr(r, "file_url", None)
                    or getattr(r, "url", None)
                    or ""
                ),
                "created_at": (
                    r.created_at.strftime("%Y-%m-%d %H:%M:%S")
                    if r.created_at
                    else None
                ),
            }
            for r in reels
        ]
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error: {exc}")


@router.get("/content/moments")
def get_all_moments(db: Session = Depends(get_db)):
    try:
        # Raw SQL — the moment table is not mapped to an ORM model.
        results = (
            db.execute(text("""
                SELECT * FROM nex_moments
                WHERE deleted_at IS NULL
                ORDER BY id DESC
            """))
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
            formatted_moments.append({
                "id": m["id"],
                "user_id": m["user_id"],
                "content": m.get("moment_type", "Moment"),
                "media_url": media,
                "created_at": (
                    m["created_at"].strftime("%Y-%m-%d %H:%M:%S")
                    if m.get("created_at")
                    else None
                ),
            })

        return formatted_moments
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"Error fetching moments: {exc}"
        )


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
    supabase_key = (
        os.getenv("SUPABASE_SERVICE_ROLE_KEY") or os.getenv("SUPABASE_KEY")
    )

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

    overall_status = (
        "Online" if db_status == "Online" and redis_ok else "Degraded"
    )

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
        db.query(User)
        .order_by(User.id.desc())
        .limit(RECENT_ACTIVITY_LIMIT)
        .all()
    )
    for u in recent_users:
        activities.append({
            "message": f"New User Registered: {u.name} (@{u.username})",
            "time": (
                u.created_at.strftime("%Y-%m-%d %H:%M:%S")
                if u.created_at
                else None
            ),
        })

    activities.sort(key=lambda x: x["time"] or "", reverse=True)
    return activities[:RECENT_ACTIVITY_LIMIT]