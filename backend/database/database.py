import logging
import os
import time
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, event
from sqlalchemy.orm import declarative_base, sessionmaker


logger = logging.getLogger("usanex.db")

# =========================================================
# DATABASE CONFIGURATION
# =========================================================

SLOW_QUERY_THRESHOLD_MS = 1000

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

DATABASE_URL = os.getenv("DATABASE_URL")

if not DATABASE_URL:
    raise RuntimeError(
        "DATABASE_URL environment variable is not set"
    )

# Normalize PostgreSQL driver.
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace(
        "postgres://",
        "postgresql+psycopg://",
        1,
    )
elif DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace(
        "postgresql://",
        "postgresql+psycopg://",
        1,
    )

# =========================================================
# CONNECTION POOL
# =========================================================

POOL_SIZE = int(os.getenv("DB_POOL_SIZE", "5"))
MAX_OVERFLOW = int(os.getenv("DB_MAX_OVERFLOW", "2"))
POOL_TIMEOUT = int(os.getenv("DB_POOL_TIMEOUT", "20"))
POOL_RECYCLE = int(os.getenv("DB_POOL_RECYCLE", "300"))

if POOL_SIZE < 1:
    raise RuntimeError("DB_POOL_SIZE must be at least 1")

if MAX_OVERFLOW < 0:
    raise RuntimeError("DB_MAX_OVERFLOW cannot be negative")

engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    pool_recycle=POOL_RECYCLE,
    pool_size=POOL_SIZE,
    max_overflow=MAX_OVERFLOW,
    pool_timeout=POOL_TIMEOUT,
    pool_use_lifo=True,
    pool_reset_on_return="rollback",
    connect_args={
        "connect_timeout": 10,
        "application_name": "usanex-backend",
    },
)

logger.info(
    "DB_POOL_CONFIG size=%s overflow=%s maximum=%s timeout=%s",
    POOL_SIZE,
    MAX_OVERFLOW,
    POOL_SIZE + MAX_OVERFLOW,
    POOL_TIMEOUT,
)

# =========================================================
# CONNECTION HOLD DIAGNOSTICS
# =========================================================

@event.listens_for(engine, "checkout")
def _record_connection_checkout(
    dbapi_connection,
    connection_record,
    connection_proxy,
):
    connection_record.info[
        "_usanex_checkout_started"
    ] = time.perf_counter()


@event.listens_for(engine, "checkin")
def _log_connection_checkin(
    dbapi_connection,
    connection_record,
):
    started = connection_record.info.pop(
        "_usanex_checkout_started",
        None,
    )

    if started is None:
        return

    duration_ms = (
        time.perf_counter() - started
    ) * 1000

    if duration_ms >= SLOW_QUERY_THRESHOLD_MS:
        logger.warning(
            "DB_CONNECTION_HOLD %.0fms pool=%s",
            duration_ms,
            engine.pool.status(),
        )


@event.listens_for(engine.pool, "checkout")
def _log_pool_checkout(
    dbapi_connection,
    connection_record,
    connection_proxy,
):
    checked_out = engine.pool.checkedout()

    if checked_out >= POOL_SIZE:
        logger.warning(
            "DB_POOL_HIGH_USAGE checked_out=%s configured_size=%s overflow=%s status=%s",
            checked_out,
            POOL_SIZE,
            MAX_OVERFLOW,
            engine.pool.status(),
        )


# =========================================================
# SQL QUERY TIMING
# =========================================================

@event.listens_for(engine, "before_cursor_execute")
def _record_query_start(
    conn,
    cursor,
    statement,
    parameters,
    context,
    executemany,
):
    conn.info.setdefault(
        "_usanex_query_started",
        [],
    ).append(time.perf_counter())


@event.listens_for(engine, "after_cursor_execute")
def _log_slow_query(
    conn,
    cursor,
    statement,
    parameters,
    context,
    executemany,
):
    starts = conn.info.get(
        "_usanex_query_started",
        [],
    )

    started = starts.pop() if starts else None

    if started is None:
        return

    duration_ms = (
        time.perf_counter() - started
    ) * 1000

    if duration_ms >= SLOW_QUERY_THRESHOLD_MS:
        compact_sql = " ".join(
            statement.split()
        )[:240]

        logger.warning(
            "SLOW_SQL %.0fms pool=%s sql=%s",
            duration_ms,
            engine.pool.status(),
            compact_sql,
        )


@event.listens_for(engine, "handle_error")
def _cleanup_failed_query_timing(exception_context):
    connection = exception_context.connection

    if connection is None:
        return

    starts = connection.info.get(
        "_usanex_query_started",
        [],
    )

    if starts:
        starts.pop()


# =========================================================
# SESSION FACTORY
# =========================================================

SessionLocal = sessionmaker(
    bind=engine,
    autocommit=False,
    autoflush=False,
    expire_on_commit=False,
)


Base = declarative_base()


# =========================================================
# FASTAPI DATABASE DEPENDENCY
# =========================================================

def get_db():
    db = SessionLocal()

    try:
        yield db

    except Exception:
        db.rollback()
        raise

    finally:
        db.close()
