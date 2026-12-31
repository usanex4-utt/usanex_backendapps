import time
from sqlalchemy import (
    text,
)
from ..database import engine
from .s01_migration_transaction import (
    MIGRATION_ADVISORY_WAIT_SECONDS,
    MIGRATION_LOCK_KEY,
    get_table_columns,
    logger,
    migration_transaction,
)
from .s02_run_migrations_locked import _run_migrations_locked


def _ensure_content_music():
    """Create/upgrade the post music link table (needs the music_tracks table)."""
    if get_table_columns("music_tracks") is None:
        logger.warning("music_tracks table is missing; skipping content_music.")
        return

    with migration_transaction() as connection:
        connection.execute(
            text("""
            CREATE TABLE IF NOT EXISTS content_music (
                kind VARCHAR(8) NOT NULL CHECK (kind IN ('post', 'reel', 'moment')),
                content_id BIGINT NOT NULL,
                track_id BIGINT NOT NULL REFERENCES music_tracks(id) ON DELETE CASCADE,
                PRIMARY KEY (kind, content_id)
            )
        """)
        )
        connection.execute(text("ALTER TABLE content_music ENABLE ROW LEVEL SECURITY"))

    columns = get_table_columns("content_music")
    if "start_seconds" not in columns:
        with migration_transaction() as connection:
            connection.execute(
                text("""
                ALTER TABLE content_music
                ADD COLUMN IF NOT EXISTS start_seconds INTEGER NOT NULL DEFAULT 0
                CHECK (start_seconds >= 0)
            """)
            )


# =========================================================
# PUBLIC MIGRATION ENTRY POINT
# =========================================================


def run_migrations():
    """
    Acquire a PostgreSQL session-level advisory lock before
    running migrations.

    Waits for a maximum of 60 seconds.
    The lock is held for the complete migration run.
    """

    print(
        "[Usanex Migration] Waiting for migration lock...",
        flush=True,
    )

    lock_connection = engine.connect()
    lock_acquired = False

    try:
        deadline = time.monotonic() + MIGRATION_ADVISORY_WAIT_SECONDS

        while True:
            acquired = lock_connection.execute(
                text("SELECT pg_try_advisory_lock(:lock_key)"),
                {"lock_key": MIGRATION_LOCK_KEY},
            ).scalar_one()

            if acquired:
                lock_acquired = True

                # Session-level advisory locks survive COMMIT.
                lock_connection.commit()
                break

            # End the transaction before waiting again.
            lock_connection.commit()

            if time.monotonic() >= deadline:
                raise TimeoutError(
                    "Could not acquire database migration lock "
                    f"within {MIGRATION_ADVISORY_WAIT_SECONDS} seconds."
                )

            time.sleep(1)

        print(
            "[Usanex Migration] Migration lock acquired.",
            flush=True,
        )

        _run_migrations_locked()
        _ensure_content_music()

    except Exception:
        logger.exception("USANEX database migration failed.")
        raise

    finally:
        if lock_acquired:
            try:
                unlocked = lock_connection.execute(
                    text("SELECT pg_advisory_unlock(:lock_key)"),
                    {"lock_key": MIGRATION_LOCK_KEY},
                ).scalar_one()

                lock_connection.commit()

                if unlocked:
                    print(
                        "[Usanex Migration] Migration lock released.",
                        flush=True,
                    )
                else:
                    logger.error(
                        "PostgreSQL reported migration lock was not held during unlock."
                    )

            except Exception:
                logger.exception("Failed to release migration advisory lock.")

                # Do not return a possibly lock-holding connection
                # to the SQLAlchemy pool.
                lock_connection.invalidate()

        lock_connection.close()
