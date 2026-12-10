import logging
import os
import time
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, event
from sqlalchemy.orm import declarative_base, sessionmaker

logger = logging.getLogger("usanex.db")

# Slow-query / connection-lease warning threshold.
#
# Cold-start tuning: the first few DB queries after boot (fresh pool,
# serverless DB waking up) can take 250-600ms even for indexed PK
# lookups. Warn only past 1000ms so boot noise doesn't drown the logs.
SLOW_QUERY_THRESHOLD_MS = 1000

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
    pool_size=10,
    max_overflow=10,
    pool_timeout=15,
    pool_use_lifo=True,
    connect_args={
        "connect_timeout": 10,
        "application_name": "usanex-backend",
    },
)

# Diagnostic-only SQL timing. Does not log query parameters or change query behavior.
# Diagnostic-only connection lease timing. This measures how long a checked-out
# connection stays in use; SQLAlchemy's public pool events do not expose the
# time spent waiting before checkout completes.
@event.listens_for(engine, "checkout")
def _record_connection_checkout(dbapi_connection, connection_record, connection_proxy):
    connection_record.info["_usanex_checkout_started"] = time.perf_counter()


@event.listens_for(engine, "checkin")
def _log_connection_checkin(dbapi_connection, connection_record):
    started = connection_record.info.pop("_usanex_checkout_started", None)
    if started is None:
        return

    duration_ms = (time.perf_counter() - started) * 1000
    if duration_ms >= SLOW_QUERY_THRESHOLD_MS:
        logger.warning(
            "DB_CONNECTION_LEASE %.0fms pool=%s",
            duration_ms,
            engine.pool.status(),
        )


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