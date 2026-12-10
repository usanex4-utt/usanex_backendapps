"""
SQLAlchemy engine, session factory, and declarative base.

Picks up `.env` from the repo root before reading `DATABASE_URL`, then
normalises Render's `postgres://` / `postgresql://` URLs to the psycopg3
dialect. Connection pool parameters are tuned for the current deploy
(multi-worker uvicorn on Render).
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker

# Load .env from the repo root (Usanex-main/.env).
load_dotenv(Path(__file__).resolve().parents[2] / ".env")


# =========================================================
# DATABASE URL
# =========================================================

DATABASE_URL = os.getenv("DATABASE_URL")

if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL environment variable is not set")


# =========================================================
# POSTGRESQL / RENDER COMPATIBILITY
# =========================================================

if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace(
        "postgres://", "postgresql+psycopg://", 1
    )
elif DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace(
        "postgresql://", "postgresql+psycopg://", 1
    )


# =========================================================
# ENGINE
# =========================================================

engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    pool_recycle=1800,
    pool_size=5,
    max_overflow=10,
    pool_timeout=30,
    connect_args={"connect_timeout": 10},
)


# =========================================================
# SESSION FACTORY
# =========================================================

SessionLocal = sessionmaker(
    bind=engine,
    autocommit=False,
    autoflush=False,
    expire_on_commit=False,
)


# =========================================================
# DECLARATIVE BASE
# =========================================================

Base = declarative_base()


# =========================================================
# REQUEST DEPENDENCY
# =========================================================

def get_db():
    """
    Yield a session for one request and close it on exit.

    Rolls back on any exception so a partially-written transaction does
    not leak into the next request that reuses the session.
    """
    db = SessionLocal()
    try:
        yield db
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()