
import logging
import re
import time
from contextlib import contextmanager

from sqlalchemy import (
    inspect,
    text,
    Boolean,
    Integer,
)

from .database import engine
from . import models


logger = logging.getLogger("usanex.migrations")

# All backend instances must use the same PostgreSQL advisory-lock key.
MIGRATION_LOCK_KEY = 74201920261222

MIGRATION_LOCK_TIMEOUT = "10s"
MIGRATION_STATEMENT_TIMEOUT = "300s"
MIGRATION_ADVISORY_WAIT_SECONDS = 60


# =========================================================
# TRANSACTION HELPERS
# =========================================================

@contextmanager
def migration_transaction():
    """
    Run one migration transaction with transaction-local timeouts.
    SET LOCAL is automatically reset when the transaction ends.
    """
    with engine.begin() as connection:
        connection.execute(
            text(
                f"SET LOCAL lock_timeout = "
                f"'{MIGRATION_LOCK_TIMEOUT}'"
            )
        )
        connection.execute(
            text(
                f"SET LOCAL statement_timeout = "
                f"'{MIGRATION_STATEMENT_TIMEOUT}'"
            )
        )
        yield connection


def get_inspector():
    """Return a fresh SQLAlchemy inspector."""
    return inspect(engine)


def get_table_columns(table_name):
    """Return table columns, or None if the table does not exist."""
    inspector = get_inspector()

    if not inspector.has_table(table_name):
        return None

    return {
        column["name"]: column
        for column in inspector.get_columns(table_name)
    }


def normalize_default(value):
    """
    Normalize common PostgreSQL default expressions.

    Examples:
        'pending'::character varying -> pending
        'pending'::varchar(20)       -> pending
        0::bigint                    -> 0
        false                        -> false
    """
    if value is None:
        return None

    result = str(value).strip()

    # Remove enclosing parentheses.
    while result.startswith("(") and result.endswith(")"):
        result = result[1:-1].strip()

    # Remove common PostgreSQL type casts at the end.
    result = re.sub(
        r"""
        ::\s*
        (?:
            character\s+varying
            | varchar
            | character
            | char
            | text
            | bigint
            | integer
            | int
            | smallint
            | boolean
            | numeric
            | decimal
            | real
            | double\s+precision
        )
        (?:\s*\(\s*\d+(?:\s*,\s*\d+)?\s*\))?
        (?:\[\])?
        \s*$
        """,
        "",
        result,
        flags=re.IGNORECASE | re.VERBOSE,
    ).strip()

    # Remove surrounding SQL quotes.
    if (
        len(result) >= 2
        and result.startswith("'")
        and result.endswith("'")
    ):
        result = result[1:-1].replace("''", "'")

    return result.strip().lower()


def default_matches(column_info, expected):
    actual = normalize_default(column_info.get("default"))
    expected = normalize_default(expected)

    return actual == expected


# =========================================================
# BOOLEAN / INTEGER COLUMN INITIALIZATION
# =========================================================

def get_zero_false_values(column):
    """
    INTEGER / BIGINT / SMALLINT -> 0
    BOOLEAN                    -> FALSE
    """
    column_type = column["type"]
    affinity = getattr(column_type, "_type_affinity", None)

    if affinity is Boolean:
        return {
            "value": "FALSE",
            "default": "FALSE",
        }

    if affinity is Integer:
        return {
            "value": "0",
            "default": "0",
        }

    raise RuntimeError(
        f"Unsupported datatype for column: {column_type}. "
        "Manual migration required."
    )


def initialize_boolean_column(table_name, column_name):
    """
    Initialize a Boolean/Integer column only when required.

    Existing non-NULL values are preserved.
    Already-correct defaults and NOT NULL constraints are skipped.
    """
    columns = get_table_columns(table_name)

    if columns is None:
        print(
            f"[Usanex Migration] {table_name} not found. Skipping.",
            flush=True,
        )
        return

    column_info = columns.get(column_name)

    if column_info is None:
        print(
            f"[Usanex Migration] "
            f"{table_name}.{column_name} not found. Skipping.",
            flush=True,
        )
        return

    values = get_zero_false_values(column_info)

    is_nullable = column_info.get("nullable", True)

    has_correct_default = default_matches(
        column_info,
        values["default"],
    )

    if not is_nullable and has_correct_default:
        print(
            f"[Usanex Migration] "
            f"{table_name}.{column_name} already initialized. "
            "Skipping.",
            flush=True,
        )
        return

    with migration_transaction() as connection:

        if is_nullable:
            connection.execute(
                text(
                    f'''
                    UPDATE "{table_name}"
                    SET "{column_name}" = {values["value"]}
                    WHERE "{column_name}" IS NULL
                    '''
                )
            )

        if not has_correct_default:
            connection.execute(
                text(
                    f'''
                    ALTER TABLE "{table_name}"
                    ALTER COLUMN "{column_name}"
                    SET DEFAULT {values["default"]}
                    '''
                )
            )

        if is_nullable:
            connection.execute(
                text(
                    f'''
                    ALTER TABLE "{table_name}"
                    ALTER COLUMN "{column_name}"
                    SET NOT NULL
                    '''
                )
            )

    print(
        f"[Usanex Migration] "
        f"{table_name}.{column_name} initialized.",
        flush=True,
    )


# =========================================================
# STRING COLUMN INITIALIZATION
# =========================================================

def initialize_string_column(
    table_name,
    column_name,
    default_value,
):
    """
    Initialize a String column only when required.

    Existing non-NULL values are preserved.
    Already-correct defaults and NOT NULL constraints are skipped.
    """
    columns = get_table_columns(table_name)

    if columns is None:
        print(
            f"[Usanex Migration] {table_name} not found. Skipping.",
            flush=True,
        )
        return

    column_info = columns.get(column_name)

    if column_info is None:
        print(
            f"[Usanex Migration] "
            f"{table_name}.{column_name} not found. Skipping.",
            flush=True,
        )
        return

    is_nullable = column_info.get("nullable", True)

    has_correct_default = default_matches(
        column_info,
        default_value,
    )

    if not is_nullable and has_correct_default:
        print(
            f"[Usanex Migration] "
            f"{table_name}.{column_name} already initialized. "
            "Skipping ALTER TABLE.",
            flush=True,
        )
        return

    safe_default = str(default_value).replace("'", "''")

    with migration_transaction() as connection:

        if is_nullable:
            connection.execute(
                text(
                    f'''
                    UPDATE "{table_name}"
                    SET "{column_name}" = :default_value
                    WHERE "{column_name}" IS NULL
                    '''
                ),
                {"default_value": default_value},
            )

        if not has_correct_default:
            connection.execute(
                text(
                    f'''
                    ALTER TABLE "{table_name}"
                    ALTER COLUMN "{column_name}"
                    SET DEFAULT '{safe_default}'
                    '''
                )
            )

        if is_nullable:
            connection.execute(
                text(
                    f'''
                    ALTER TABLE "{table_name}"
                    ALTER COLUMN "{column_name}"
                    SET NOT NULL
                    '''
                )
            )

    print(
        f"[Usanex Migration] "
        f"{table_name}.{column_name} initialized.",
        flush=True,
    )


# =========================================================
# MAIN MIGRATION BODY
# =========================================================

def _run_migrations_locked():
    """
    Migration body. Called only after the PostgreSQL advisory
    lock has been acquired.
    """

    # -----------------------------------------------------
    # 1. Enable pgvector
    # -----------------------------------------------------

    with migration_transaction() as connection:
        connection.execute(
            text("CREATE EXTENSION IF NOT EXISTS vector")
        )

    print(
        "[Usanex Migration] pgvector extension checked.",
        flush=True,
    )

    # -----------------------------------------------------
    # 2. Add missing SQLAlchemy model columns
    # -----------------------------------------------------

    inspector = get_inspector()

    for table_name, table in models.Base.metadata.tables.items():

        if not inspector.has_table(table_name):
            continue

        existing_columns = {
            column["name"]
            for column in inspector.get_columns(table_name)
        }

        for column in table.columns:

            if column.name in existing_columns:
                continue

            column_type = column.type.compile(
                dialect=engine.dialect
            )

            sql = f'''
                ALTER TABLE "{table_name}"
                ADD COLUMN IF NOT EXISTS "{column.name}" {column_type}
            '''

            print(
                f"[Usanex Migration] Adding "
                f"{table_name}.{column.name}",
                flush=True,
            )

            with migration_transaction() as connection:
                connection.execute(text(sql))

            existing_columns.add(column.name)

    print(
        "[Usanex Migration] Missing model columns checked.",
        flush=True,
    )

    # -----------------------------------------------------
    # 3. Reel media processing status
    # -----------------------------------------------------

    initialize_string_column(
        table_name="reels",
        column_name="media_processing_status",
        default_value="pending",
    )

    # -----------------------------------------------------
    # 4. UploadThing columns
    # -----------------------------------------------------

    with migration_transaction() as connection:

        connection.execute(text("""
            ALTER TABLE IF EXISTS reels
            ADD COLUMN IF NOT EXISTS uploadthing_file_key
            VARCHAR(500)
        """))

        connection.execute(text("""
            ALTER TABLE IF EXISTS reels
            ADD COLUMN IF NOT EXISTS uploadthing_processed_file_key
            VARCHAR(500)
        """))

        connection.execute(text("""
            ALTER TABLE IF EXISTS reels
            ADD COLUMN IF NOT EXISTS uploadthing_processed_url
            VARCHAR(1000)
        """))

        connection.execute(text("""
            ALTER TABLE IF EXISTS reels
            ADD COLUMN IF NOT EXISTS thumbnail_file_key
            VARCHAR(500)
        """))

        connection.execute(text("""
            ALTER TABLE IF EXISTS reels
            ADD COLUMN IF NOT EXISTS cloudinary_original_url
            VARCHAR(1000)
        """))

    print(
        "[Usanex Migration] UploadThing columns checked.",
        flush=True,
    )

    # -----------------------------------------------------
    # 5. Chat message status columns
    # -----------------------------------------------------

    initialize_boolean_column(
        table_name="chat_messages",
        column_name="is_delivered",
    )

    initialize_boolean_column(
        table_name="chat_messages",
        column_name="is_edited",
    )

    # -----------------------------------------------------
    # 5.1. Chat client message idempotency
    # -----------------------------------------------------

    chat_message_columns = get_table_columns("chat_messages")

    if chat_message_columns is not None:

        with migration_transaction() as connection:

            connection.execute(text("""
                ALTER TABLE public.chat_messages
                ADD COLUMN IF NOT EXISTS client_message_id TEXT
            """))

            connection.execute(text("""
                CREATE UNIQUE INDEX IF NOT EXISTS
                uq_chat_messages_sender_client_message_id
                ON public.chat_messages (sender_id, client_message_id)
                WHERE client_message_id IS NOT NULL
            """))

        print(
            "[Usanex Migration] Chat message idempotency checked.",
            flush=True,
        )

    else:
        print(
            "[Usanex Migration] chat_messages table not found; "
            "idempotency migration skipped.",
            flush=True,
        )
    # -----------------------------------------------------
    # 6. Reel download preference
    # -----------------------------------------------------

    initialize_boolean_column(
        table_name="reels",
        column_name="disable_download",
    )

    # -----------------------------------------------------
    # 7. Reel likes_count
    # -----------------------------------------------------

    reel_columns = get_table_columns("reels")

    if reel_columns is not None and "likes_count" in reel_columns:

        column_info = reel_columns["likes_count"]

        is_nullable = column_info.get("nullable", True)

        has_correct_default = default_matches(
            column_info,
            "0",
        )

        if not is_nullable and has_correct_default:
            print(
                "[Usanex Migration] "
                "reels.likes_count already initialized. Skipping.",
                flush=True,
            )
        else:
            with migration_transaction() as connection:

                if is_nullable:
                    connection.execute(text("""
                        UPDATE reels
                        SET likes_count = 0
                        WHERE likes_count IS NULL
                    """))

                if not has_correct_default:
                    connection.execute(text("""
                        ALTER TABLE reels
                        ALTER COLUMN likes_count
                        SET DEFAULT 0
                    """))

                if is_nullable:
                    connection.execute(text("""
                        ALTER TABLE reels
                        ALTER COLUMN likes_count
                        SET NOT NULL
                    """))

            print(
                "[Usanex Migration] "
                "reels.likes_count initialized.",
                flush=True,
            )

    # -----------------------------------------------------
    # 8. Reel Like uniqueness and indexes
    # -----------------------------------------------------

    like_columns = get_table_columns("reel_likes")

    if like_columns is not None:

        required_columns = {"user_id", "reel_id"}

        if required_columns.issubset(like_columns):

            inspector = get_inspector()

            constraints = inspector.get_unique_constraints(
                "reel_likes"
            )

            has_unique = any(
                set(item.get("column_names") or [])
                == required_columns
                for item in constraints
            )

            named = next(
                (
                    item
                    for item in constraints
                    if item.get("name")
                    == "uq_reel_like_user_reel"
                ),
                None,
            )

            if (
                named
                and set(named.get("column_names") or [])
                != required_columns
            ):
                raise RuntimeError(
                    "Existing Reel Like constraint has unexpected "
                    "columns. Manual review required."
                )

            if not has_unique:

                with migration_transaction() as connection:

                    duplicate = connection.execute(text("""
                        SELECT
                            user_id,
                            reel_id,
                            COUNT(*) AS row_count
                        FROM reel_likes
                        GROUP BY user_id, reel_id
                        HAVING COUNT(*) > 1
                        LIMIT 1
                    """)).first()

                    if duplicate:
                        raise RuntimeError(
                            "Duplicate Reel Likes found: "
                            f"user_id={duplicate[0]}, "
                            f"reel_id={duplicate[1]}. "
                            "No data was deleted. Resolve manually."
                        )

                    connection.execute(text("""
                        DO $$
                        BEGIN
                            ALTER TABLE reel_likes
                            ADD CONSTRAINT uq_reel_like_user_reel
                            UNIQUE (user_id, reel_id);

                        EXCEPTION
                            WHEN duplicate_object THEN
                                NULL;
                        END
                        $$;
                    """))

                print(
                    "[Usanex Migration] "
                    "Unique Reel Like constraint ensured.",
                    flush=True,
                )

            with migration_transaction() as connection:

                connection.execute(text("""
                    CREATE INDEX IF NOT EXISTS
                    ix_reel_likes_reel_created
                    ON reel_likes (reel_id, created_at)
                """))

                connection.execute(text("""
                    CREATE INDEX IF NOT EXISTS
                    ix_reel_likes_user_created
                    ON reel_likes (user_id, created_at)
                """))

            print(
                "[Usanex Migration] Reel Like indexes checked.",
                flush=True,
            )

    # -----------------------------------------------------
    # 9. connection_request_id nullable
    # -----------------------------------------------------

    notification_columns = get_table_columns(
        "connection_notifications"
    )

    if (
        notification_columns is not None
        and "connection_request_id" in notification_columns
    ):

        is_nullable = notification_columns[
            "connection_request_id"
        ].get("nullable", True)

        if is_nullable:
            print(
                "[Usanex Migration] "
                "connection_request_id already nullable. Skipping.",
                flush=True,
            )
        else:
            with migration_transaction() as connection:
                connection.execute(text("""
                    ALTER TABLE connection_notifications
                    ALTER COLUMN connection_request_id
                    DROP NOT NULL
                """))

            print(
                "[Usanex Migration] "
                "connection_request_id made nullable.",
                flush=True,
            )

    # -----------------------------------------------------
    # 10. Reel download columns
    # -----------------------------------------------------

    with migration_transaction() as connection:

        connection.execute(text("""
            ALTER TABLE IF EXISTS reel_downloads
            ADD COLUMN IF NOT EXISTS status
            VARCHAR(30) NOT NULL DEFAULT 'pending'
        """))

        connection.execute(text("""
            ALTER TABLE IF EXISTS reel_downloads
            ADD COLUMN IF NOT EXISTS download_url
            VARCHAR(1000)
        """))

        connection.execute(text("""
            ALTER TABLE IF EXISTS reel_downloads
            ADD COLUMN IF NOT EXISTS uploadthing_file_key
            VARCHAR(500)
        """))

        connection.execute(text("""
            ALTER TABLE IF EXISTS reel_downloads
            ADD COLUMN IF NOT EXISTS error TEXT
        """))

    print(
        "[Usanex Migration] Reel download columns checked.",
        flush=True,
    )

    # -----------------------------------------------------
    # 11. AI Spirit memory sharing
    # -----------------------------------------------------

    with migration_transaction() as connection:
        connection.execute(text("""
            ALTER TABLE IF EXISTS ai_spirit_memories
            ADD COLUMN IF NOT EXISTS is_shareable
            BOOLEAN NOT NULL DEFAULT FALSE
        """))

    print(
        "[Usanex Migration] AI Spirit memory sharing checked.",
        flush=True,
    )

    print(
        "[Usanex Migration] Completed successfully.",
        flush=True,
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
        deadline = (
            time.monotonic()
            + MIGRATION_ADVISORY_WAIT_SECONDS
        )

        while True:

            acquired = lock_connection.execute(
                text(
                    "SELECT pg_try_advisory_lock(:lock_key)"
                ),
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

    except Exception:
        logger.exception(
            "USANEX database migration failed."
        )
        raise

    finally:

        if lock_acquired:
            try:
                unlocked = lock_connection.execute(
                    text(
                        "SELECT pg_advisory_unlock(:lock_key)"
                    ),
                    {"lock_key": MIGRATION_LOCK_KEY},
                ).scalar_one()

                lock_connection.commit()

                if unlocked:
                    print(
                        "[Usanex Migration] "
                        "Migration lock released.",
                        flush=True,
                    )
                else:
                    logger.error(
                        "PostgreSQL reported migration lock "
                        "was not held during unlock."
                    )

            except Exception:
                logger.exception(
                    "Failed to release migration advisory lock."
                )

                # Do not return a possibly lock-holding connection
                # to the SQLAlchemy pool.
                lock_connection.invalidate()

        lock_connection.close()
