
import logging
import os
import time
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, event
from sqlalchemy.orm import declarative_base, sessionmaker

logger = logging.getLogger("usanex.db")
SLOW_QUERY_THRESHOLD_MS = 250

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

DATABASE_URL = os.getenv("DATABASE_URL")

if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL environment variable is not set")

if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace(
        "postgres://", "postgresql+psycopg://", 1
    )
elif DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace(
        "postgresql://", "postgresql+psycopg://", 1
    )

engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    pool_recycle=300,
    # Keep enough connections for concurrent API requests without
    # exhausting the hosted Postgres connection budget.
    pool_size=5,
    max_overflow=5,
    pool_timeout=15,
    pool_use_lifo=True,
    connect_args={
        "connect_timeout": 5,
        "application_name": "usanex-backend",
    },
)

# Diagnostic-only SQL timing. Does not log query parameters or change query behavior.
@event.listens_for(engine, "before_cursor_execute")
def _record_query_start(conn, cursor, statement, parameters, context, executemany):
    conn.info.setdefault("_usanex_query_started", []).append(time.perf_counter())


@event.listens_for(engine, "after_cursor_execute")
def _log_slow_query(conn, cursor, statement, parameters, context, executemany):
    starts = conn.info.get("_usanex_query_started", [])
    started = starts.pop() if starts else None
    if started is None:
        return

    duration_ms = (time.perf_counter() - started) * 1000
    if duration_ms >= SLOW_QUERY_THRESHOLD_MS:
        compact_sql = " ".join(statement.split())[:240]
        logger.warning(
            "SLOW_SQL %.0fms pool=%s sql=%s",
            duration_ms,
            engine.pool.status(),
            compact_sql,
        )


SessionLocal = sessionmaker(
    bind=engine,
    autocommit=False,
    autoflush=False,
    expire_on_commit=False,
)

Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
