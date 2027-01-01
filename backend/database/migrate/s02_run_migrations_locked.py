from sqlalchemy import (
    text,
)
from ..database import engine
from .. import models
from .s01_migration_transaction import (
    default_matches,
    get_inspector,
    get_table_columns,
    initialize_boolean_column,
    initialize_string_column,
    migration_transaction,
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
    # 0. Ensure personal connection tables exist
    # -----------------------------------------------------

    # The column-upgrade loop below intentionally skips tables that do not
    # exist. Create these feature tables first so category/archive writes
    # and the Home connections read query have their backing tables.
    models.Base.metadata.create_all(
        bind=engine,
        tables=[
            models.UserConnectionCategory.__table__,
            models.UserConnectionArchive.__table__,
        ],
        checkfirst=True,
    )

    print(
        "[Usanex Migration] Connection category/archive tables checked.",
        flush=True,
    )

    # -----------------------------------------------------
    # 1. Enable pgvector
    # -----------------------------------------------------

    with migration_transaction() as connection:
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))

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
            column["name"] for column in inspector.get_columns(table_name)
        }

        for column in table.columns:
            if column.name in existing_columns:
                continue

            column_type = column.type.compile(dialect=engine.dialect)

            sql = f'''
                ALTER TABLE "{table_name}"
                ADD COLUMN IF NOT EXISTS "{column.name}" {column_type}
            '''

            print(
                f"[Usanex Migration] Adding {table_name}.{column.name}",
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
        connection.execute(
            text("""
            ALTER TABLE IF EXISTS reels
            ADD COLUMN IF NOT EXISTS uploadthing_file_key
            VARCHAR(500)
        """)
        )

        connection.execute(
            text("""
            ALTER TABLE IF EXISTS reels
            ADD COLUMN IF NOT EXISTS uploadthing_processed_file_key
            VARCHAR(500)
        """)
        )

        connection.execute(
            text("""
            ALTER TABLE IF EXISTS reels
            ADD COLUMN IF NOT EXISTS uploadthing_processed_url
            VARCHAR(1000)
        """)
        )

        connection.execute(
            text("""
            ALTER TABLE IF EXISTS reels
            ADD COLUMN IF NOT EXISTS thumbnail_file_key
            VARCHAR(500)
        """)
        )

        connection.execute(
            text("""
            ALTER TABLE IF EXISTS reels
            ADD COLUMN IF NOT EXISTS cloudinary_original_url
            VARCHAR(1000)
        """)
        )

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
    # 5a. Chat client message id + idempotency index
    # -----------------------------------------------------
    with migration_transaction() as connection:
        connection.execute(
            text("""
            ALTER TABLE IF EXISTS chat_messages
            ADD COLUMN IF NOT EXISTS client_message_id VARCHAR(128)
        """)
        )
        connection.execute(
            text("""
            CREATE UNIQUE INDEX IF NOT EXISTS
            uq_chat_messages_sender_client_message_id
            ON chat_messages (sender_id, client_message_id)
            WHERE client_message_id IS NOT NULL
        """)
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
                "[Usanex Migration] reels.likes_count already initialized. Skipping.",
                flush=True,
            )
        else:
            with migration_transaction() as connection:
                if is_nullable:
                    connection.execute(
                        text("""
                        UPDATE reels
                        SET likes_count = 0
                        WHERE likes_count IS NULL
                    """)
                    )

                if not has_correct_default:
                    connection.execute(
                        text("""
                        ALTER TABLE reels
                        ALTER COLUMN likes_count
                        SET DEFAULT 0
                    """)
                    )

                if is_nullable:
                    connection.execute(
                        text("""
                        ALTER TABLE reels
                        ALTER COLUMN likes_count
                        SET NOT NULL
                    """)
                    )

            print(
                "[Usanex Migration] reels.likes_count initialized.",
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

            constraints = inspector.get_unique_constraints("reel_likes")

            has_unique = any(
                set(item.get("column_names") or []) == required_columns
                for item in constraints
            )

            named = next(
                (
                    item
                    for item in constraints
                    if item.get("name") == "uq_reel_like_user_reel"
                ),
                None,
            )

            if named and set(named.get("column_names") or []) != required_columns:
                raise RuntimeError(
                    "Existing Reel Like constraint has unexpected "
                    "columns. Manual review required."
                )

            if not has_unique:
                with migration_transaction() as connection:
                    duplicate = connection.execute(
                        text("""
                        SELECT
                            user_id,
                            reel_id,
                            COUNT(*) AS row_count
                        FROM reel_likes
                        GROUP BY user_id, reel_id
                        HAVING COUNT(*) > 1
                        LIMIT 1
                    """)
                    ).first()

                    if duplicate:
                        raise RuntimeError(
                            "Duplicate Reel Likes found: "
                            f"user_id={duplicate[0]}, "
                            f"reel_id={duplicate[1]}. "
                            "No data was deleted. Resolve manually."
                        )

                    connection.execute(
                        text("""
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
                    """)
                    )

                print(
                    "[Usanex Migration] Unique Reel Like constraint ensured.",
                    flush=True,
                )

            with migration_transaction() as connection:
                connection.execute(
                    text("""
                    CREATE INDEX IF NOT EXISTS
                    ix_reel_likes_reel_created
                    ON reel_likes (reel_id, created_at)
                """)
                )

                connection.execute(
                    text("""
                    CREATE INDEX IF NOT EXISTS
                    ix_reel_likes_user_created
                    ON reel_likes (user_id, created_at)
                """)
                )

            print(
                "[Usanex Migration] Reel Like indexes checked.",
                flush=True,
            )

    # -----------------------------------------------------
    # 9. connection_request_id nullable
    # -----------------------------------------------------

    notification_columns = get_table_columns("connection_notifications")

    if (
        notification_columns is not None
        and "connection_request_id" in notification_columns
    ):
        is_nullable = notification_columns["connection_request_id"].get(
            "nullable", True
        )

        if is_nullable:
            print(
                "[Usanex Migration] connection_request_id already nullable. Skipping.",
                flush=True,
            )
        else:
            with migration_transaction() as connection:
                connection.execute(
                    text("""
                    ALTER TABLE connection_notifications
                    ALTER COLUMN connection_request_id
                    DROP NOT NULL
                """)
                )

            print(
                "[Usanex Migration] connection_request_id made nullable.",
                flush=True,
            )

    # -----------------------------------------------------
    # 10. Reel download columns
    # -----------------------------------------------------

    with migration_transaction() as connection:
        connection.execute(
            text("""
            ALTER TABLE IF EXISTS reel_downloads
            ADD COLUMN IF NOT EXISTS status
            VARCHAR(30) NOT NULL DEFAULT 'pending'
        """)
        )

        connection.execute(
            text("""
            ALTER TABLE IF EXISTS reel_downloads
            ADD COLUMN IF NOT EXISTS download_url
            VARCHAR(1000)
        """)
        )

        connection.execute(
            text("""
            ALTER TABLE IF EXISTS reel_downloads
            ADD COLUMN IF NOT EXISTS uploadthing_file_key
            VARCHAR(500)
        """)
        )

        connection.execute(
            text("""
            ALTER TABLE IF EXISTS reel_downloads
            ADD COLUMN IF NOT EXISTS error TEXT
        """)
        )

    print(
        "[Usanex Migration] Reel download columns checked.",
        flush=True,
    )

    # -----------------------------------------------------
    # 11. AI Spirit memory sharing
    # -----------------------------------------------------

    with migration_transaction() as connection:
        connection.execute(
            text("""
            ALTER TABLE IF EXISTS ai_spirit_memories
            ADD COLUMN IF NOT EXISTS is_shareable
            BOOLEAN NOT NULL DEFAULT FALSE
        """)
        )

    print(
        "[Usanex Migration] AI Spirit memory sharing checked.",
        flush=True,
    )

    print(
        "[Usanex Migration] Completed successfully.",
        flush=True,
    )
