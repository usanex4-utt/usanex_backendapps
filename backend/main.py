# =========================================================
# USANEX — FASTAPI APPLICATION ENTRY POINT
# =========================================================
from .services.media_result_consumer import consume_media_results

import asyncio
import httpx
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from sqlalchemy import text as _sql_text

logger = logging.getLogger(__name__)


# =========================================================
# CONFIGURATION
# =========================================================

from .config import settings


# =========================================================
# DATABASE IMPORTS
# =========================================================

from .database.database import engine, Base

from .database import models          # noqa: F401
from .database import couple_models   # noqa: F401
from .database import rag_models      # noqa: F401

from .database.migrate import run_migrations
from .database.moment_migrate import run_moment_migrations


# =========================================================
# REDIS IMPORTS
# =========================================================

from .core.redis_client import (
    init_redis,
    close_redis,
    ping_redis,
)


# =========================================================
# WEBSOCKET REDIS MANAGER
# =========================================================

from .websocket.redis_manager import redis_ws_manager


# =========================================================
# FIREBASE IMPORT
# =========================================================

from .firebase_init import init_firebase


# =========================================================
# ROUTER IMPORTS
# =========================================================

from .routes import (
    auth,
    ai_assistant,
    chat,
    connections,
    couple_realtime,
    couple_chat,
    couple_heart_fusion,
    profile,
    reels,
    search,
    users,
    admin_moments,
    admin_media_migration,
    moment,
    admin_auth,
    admin_dashboard,
    admin_nexa,
    notifications,
    internal_push,
)


# =========================================================
# CATCH-ALL ERROR MIDDLEWARE
# =========================================================

class CatchAllErrorMiddleware:

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):

        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        response_started = False

        async def send_tracker(message):
            nonlocal response_started

            if message["type"] == "http.response.start":
                response_started = True

            await send(message)

        try:
            await self.app(scope, receive, send_tracker)

        except Exception as exc:

            import traceback

            print("[Usanex] Unhandled error:", repr(exc))
            traceback.print_exc()

            if response_started:
                raise

            response = JSONResponse(
                status_code=500,
                content={
                    "detail": "Internal server error"
                },
            )

            await response(scope, receive, send)


# =========================================================
# APPLICATION LIFESPAN
# =========================================================

@asynccontextmanager
async def lifespan(app: FastAPI):

    print("[Usanex] Starting application...")

    # -----------------------------------------------------
    # 0. FIREBASE ADMIN INITIALIZATION
    # -----------------------------------------------------

    init_firebase()
    print("[Usanex] Firebase Admin initialized")

    # -----------------------------------------------------
    # 1. ENABLE PGVECTOR EXTENSION
    # -----------------------------------------------------

    with engine.begin() as conn:
        conn.execute(
            _sql_text("CREATE EXTENSION IF NOT EXISTS vector")
        )

    print("[Usanex] pgvector extension ready")

    # -----------------------------------------------------
    # 2. DATABASE SETUP & MIGRATIONS
    # -----------------------------------------------------

    Base.metadata.create_all(bind=engine)
    print("[Usanex] Database tables created successfully")

    run_migrations()
    print("[Usanex] Database migrations completed")

    run_moment_migrations()
    print("[Usanex] Moment schema ready")

    # -----------------------------------------------------
    # 3. REDIS INITIALIZATION & HEALTH CHECK
    # -----------------------------------------------------

    init_redis()

    redis_ok = False
    try:
        redis_ok = await ping_redis()
    except Exception as exc:
        logger.warning("[Usanex] Redis ping raised error: %s", exc)

    media_result_task = None

    if redis_ok:
        print("[Usanex] Redis Connected successfully")

        try:
            await redis_ws_manager.start()
            print("[Usanex] WebSocket Redis Manager started")
        except Exception as exc:
            logger.warning(
                "[Usanex] WebSocket Redis Manager failed to start: %s", exc
            )

        media_result_task = asyncio.create_task(
            consume_media_results()
        )
        print("[Usanex] Media Result Consumer started")

    else:
        logger.warning(
            "[Usanex] Redis is not reachable at startup; "
            "continuing in degraded mode"
        )

    # -----------------------------------------------------
    # 4. SELF PING BACKGROUND TASK
    # -----------------------------------------------------

    async def self_ping():

        url = "https://usanex-backendapps.onrender.com/health"

        async with httpx.AsyncClient(timeout=20.0) as client:

            while True:

                try:
                    await asyncio.sleep(600)

                    response = await client.get(url)
                    response.raise_for_status()

                    print("[Usanex] Self-ping successful")

                except asyncio.CancelledError:
                    print("[Usanex] Self-ping task cancelled")
                    break

                except Exception as e:
                    print(f"[Usanex] Self-ping failed: {e}")

    ping_task = asyncio.create_task(self_ping())

    # -----------------------------------------------------
    # APPLICATION RUNNING
    # -----------------------------------------------------

    try:
        yield

    finally:
        if media_result_task:
            print("[Usanex] Stopping Media Result Consumer...")
            media_result_task.cancel()

            try:
                await media_result_task
            except asyncio.CancelledError:
                pass

        print("[Usanex] Stopping Self-ping task...")
        ping_task.cancel()
        try:
            await ping_task
        except asyncio.CancelledError:
            pass

        print("[Usanex] Stopping WebSocket Redis Manager...")
        try:
            await redis_ws_manager.stop()
        except Exception as exc:
            logger.warning(
                "[Usanex] Error stopping WebSocket Redis Manager: %s", exc
            )

        try:
            await close_redis()
        except Exception as exc:
            logger.warning("[Usanex] Error closing Redis: %s", exc)

        print("[Usanex] Redis Disconnected")
        print("[Usanex] Shutdown complete")


# =========================================================
# FASTAPI APPLICATION
# =========================================================

app = FastAPI(
    title="Usanex API",
    version="1.0.0",
    description=(
        "Usanex backend — Auth, Chat, Connections, "
        "Couple Chat, Reels, Search, Users and NEXA AI assistant."
    ),
    lifespan=lifespan,
)


# =========================================================
# REQUEST VALIDATION ERROR HANDLER
# =========================================================

@app.exception_handler(RequestValidationError)
async def validation_exception_handler(
    request: Request,
    exc: RequestValidationError
):

    safe_errors = [
        {
            "loc": error.get("loc"),
            "msg": error.get("msg"),
            "type": error.get("type"),
        }
        for error in exc.errors()
    ]

    print(
        f"[REQUEST VALIDATION ERROR] "
        f"{request.method} {request.url.path}: {safe_errors}"
    )

    return JSONResponse(
        status_code=422,
        content={
            "detail": safe_errors
        },
    )


# =========================================================
# STATIC FILES (MOMENTS & CHAT UPLOADS)
# =========================================================

_STATIC_DIR = Path(__file__).resolve().parent / "static"

if _STATIC_DIR.exists():

    app.mount(
        "/static",
        StaticFiles(directory=str(_STATIC_DIR)),
        name="static",
    )

    print(f"[Usanex] Static media served from {_STATIC_DIR}")

else:

    print(
        "[Usanex] Static folder not found — "
        "local media serving disabled"
    )


# =========================================================
# MIDDLEWARE
# Order matters: adding CORSMiddleware after CatchAllErrorMiddleware
# ensures CORS headers are present even on unhandled 500 errors.
# =========================================================

app.add_middleware(CatchAllErrorMiddleware)

app.add_middleware(
    CORSMiddleware,

    allow_origins=[
        "http://localhost:3000",
        "http://localhost:5173",
        "http://127.0.0.1:3000",
        "http://localhost:8081",
        "http://127.0.0.1:8081",

        "https://uxanexapps.vercel.app",
        "https://usanex-dashboard.vercel.app",
        "https://usanex-backendapps.onrender.com",
    ],

    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# =========================================================
# ROUTER REGISTRATION
# =========================================================

app.include_router(auth.router)
app.include_router(ai_assistant.router)
app.include_router(chat.router)
app.include_router(connections.router)
app.include_router(couple_realtime.router)
app.include_router(couple_chat.router)
app.include_router(couple_heart_fusion.router)
app.include_router(profile.router)
app.include_router(reels.router)
app.include_router(search.router)
app.include_router(users.router)
app.include_router(admin_moments.router)
app.include_router(admin_media_migration.router)
app.include_router(moment.router)
app.include_router(admin_auth.router)
app.include_router(admin_dashboard.router)
app.include_router(admin_nexa.router)
app.include_router(notifications.router)
app.include_router(internal_push.router)


# =========================================================
# ROOT ENDPOINT
# =========================================================

@app.get("/", tags=["Root"])
def root():

    return {
        "app": "Usanex API",
        "status": "online",
        "docs": "/docs",
        "openapi": "/openapi.json",
    }


# =========================================================
# HEALTH ENDPOINT
# =========================================================

@app.get("/health", tags=["Health"])
async def health():

    return {
        "status": "ok"
    }