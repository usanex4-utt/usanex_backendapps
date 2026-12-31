"""
USANEX — FastAPI application entry point.

The lifespan defers to `core.lifecycle.startup` / `shutdown`. This file
should stay a thin wiring layer: app config, middleware, routers, and
the tiny root + health endpoints.

Side-effect imports of `models`, `couple_models`, `rag_models` register
the SQLAlchemy tables on `Base.metadata` before `create_all()` runs
inside `core.lifecycle.startup()`. Removing them will cause `create_all`
to see an empty schema on a fresh database.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

# Side-effect: register tables on `Base.metadata`.
from .database import couple_models  # noqa: F401
from .database import models  # noqa: F401
from .database import rag_models  # noqa: F401

from .core.lifecycle import shutdown, startup
from .middleware import (
    ErrorHandlerMiddleware,
    RequestIDMiddleware,
    TimingMiddleware,
)
from .routes import (
    admin_auth,
    admin_dashboard,
    admin_media_migration,
    admin_moments,
    admin_nexa,
    ai_assistant,
    auth,
    chat,
    connections,
    content_music,
    couple_chat,
    couple_realtime,
    internal_push,
    moment,
    notifications,
    profile,
    posts,
    reels,
    search,
    users,
)

from .ai_spirit.routes import spirit as ai_spirit


logger = logging.getLogger(__name__)

_STATIC_DIR = Path(__file__).resolve().parent / "static"

_ALLOWED_ORIGINS = [
    "http://localhost:3000",
    "http://localhost:5173",
    "http://127.0.0.1:3000",
    "http://localhost:8081",
    "http://127.0.0.1:8081",
    "https://uxanexapps.vercel.app",
    "https://usanex-dashboard.vercel.app",
    "https://usanex-backendapps.onrender.com"
    "https://uxanex-apps.usanex4.workers.dev",
]


# =========================================================
# LIFESPAN
# =========================================================


@asynccontextmanager
async def lifespan(app: FastAPI):
    handles = await startup(app)
    try:
        yield
    finally:
        await shutdown(handles)


# =========================================================
# APP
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
# VALIDATION ERROR HANDLER
# =========================================================


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(
    request: Request,
    exc: RequestValidationError,
):
    safe_errors = [
        {
            "loc": error.get("loc"),
            "msg": error.get("msg"),
            "type": error.get("type"),
        }
        for error in exc.errors()
    ]

    logger.warning(
        "Request validation error: %s %s -> %s",
        request.method,
        request.url.path,
        safe_errors,
    )

    return JSONResponse(
        status_code=422,
        content={"detail": safe_errors},
    )


# =========================================================
# STATIC MEDIA
# =========================================================

if _STATIC_DIR.exists():
    app.mount(
        "/static",
        StaticFiles(directory=str(_STATIC_DIR)),
        name="static",
    )
    logger.info("Static media served from %s", _STATIC_DIR)
else:
    logger.info("Static folder not found — local media serving disabled")


# =========================================================
# MIDDLEWARE
# Order (last added = outermost):
#   CORS -> RequestID -> Timing -> ErrorHandler -> app
# =========================================================

app.add_middleware(ErrorHandlerMiddleware)
app.add_middleware(TimingMiddleware)
app.add_middleware(RequestIDMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Request-ID", "X-Response-Time"],
)


# =========================================================
# ROUTERS
# =========================================================

app.include_router(auth.router)
app.include_router(ai_assistant.router)
app.include_router(chat.router)
app.include_router(connections.router)
app.include_router(couple_realtime.router)
app.include_router(couple_chat.router)
app.include_router(profile.router)
app.include_router(posts.router)
app.include_router(content_music.router)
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
app.include_router(ai_spirit.router)

# =========================================================
# ROOT + HEALTH
# =========================================================


@app.get("/", tags=["Root"])
def root():
    return {
        "app": "Usanex API",
        "status": "online",
        "docs": "/docs",
        "openapi": "/openapi.json",
    }


@app.get("/health", tags=["Health"])
async def health():
    return {"status": "ok"}
