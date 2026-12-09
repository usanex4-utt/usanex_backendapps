from sqlalchemy import (
    inspect,
    text,
    Boolean,
    Integer,
)

from .database import engine
from . import models


# =========================================================
# USANEX DATABASE MIGRATIONS
# =========================================================

def get_zero_false_values(column):
    """
    Return database-compatible values based on actual
    PostgreSQL column datatype.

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
        f"Unsupported datatype for boolean-like column: "
        f"{column_type}. Manual migration required."
    )


def initialize_boolean_column(table_name, column_name):
    """
    Safely initialize a Boolean/Integer status column.

    - Supports existing INTEGER and BOOLEAN columns.
    - Does not convert existing column datatypes.
    - Preserves existing non-NULL values.
    - Initializes only NULL values.
    """

    inspector = inspect(engine)

    if not inspector.has_table(table_name):
        print(
            f"[Usanex Migration] "
            f"{table_name} table not found. Skipping."
        )
        return

    columns = {
        column["name"]: column
        for column in inspector.get_columns(table_name)
    }

    if column_name not in columns:
        print(
            f"[Usanex Migration] "
            f"{table_name}.{column_name} not found. Skipping."
        )
        return

    values = get_zero_false_values(columns[column_name])

    # Table and column names are internal constants supplied
    # by the migration code, not user input.

    with engine.begin() as connection:

        connection.execute(
            text(
                f'''
                UPDATE "{table_name}"
                SET "{column_name}" = {values["value"]}
                WHERE "{column_name}" IS NULL
                '''
            )
        )

        connection.execute(
            text(
                f'''
                ALTER TABLE "{table_name}"
                ALTER COLUMN "{column_name}"
                SET DEFAULT {values["default"]}
                '''
            )
        )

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
        f"{table_name}.{column_name} initialized "
        f"(datatype: {columns[column_name]['type']})."
    )


def initialize_string_column(
    table_name: str,
    column_name: str,
    default_value: str,
):
    """
    Safely initialize a String status column.
    Preserves existing non-NULL values.
    """

    inspector = inspect(engine)

    if not inspector.has_table(table_name):
        print(
            f"[Usanex Migration] {table_name} not found. Skipping."
        )
        return

    columns = {
        column["name"]: column
        for column in inspector.get_columns(table_name)
    }

    if column_name not in columns:
        print(
            f"[Usanex Migration] "
            f"{table_name}.{column_name} not found. Skipping."
        )
        return

    # ALTER COLUMN ... SET DEFAULT does not accept bind
    # parameters, so quote the literal safely.
    safe_default = str(default_value).replace("'", "''")

    with engine.begin() as connection:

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

        connection.execute(
            text(
                f'''
                ALTER TABLE "{table_name}"
                ALTER COLUMN "{column_name}"
                SET DEFAULT '{safe_default}'
                '''
            )
        )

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
        f"{table_name}.{column_name} initialized."
    )


def run_migrations():
    """
    USANEX database migrations.

    - Enable pgvector.
    - Add missing model columns.
    - Preserve existing data.
    - Initialize safe defaults.
    - Support INTEGER and BOOLEAN status columns.
    - Initialize UploadThing file key columns.
    - Ensure Reel Like uniqueness.
    - Make connection_request_id nullable.
    """

    print("[Usanex Migration] Starting migrations...")

    # -----------------------------------------------------
    # 1. Enable pgvector extension
    # -----------------------------------------------------

    with engine.begin() as connection:

        connection.execute(
            text("CREATE EXTENSION IF NOT EXISTS vector")
        )

    print("[Usanex Migration] pgvector extension checked.")

    # -----------------------------------------------------
    # 2. Add missing columns from SQLAlchemy models
    # -----------------------------------------------------

    inspector = inspect(engine)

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
                ADD COLUMN "{column.name}" {column_type}
            '''

            print(
                f"[Usanex Migration] Adding "
                f"{table_name}.{column.name}"
            )

            with engine.begin() as connection:

                connection.execute(text(sql))

    print(
        "[Usanex Migration] Missing columns checked."
    )

    # -----------------------------------------------------
    # 3. Initialize Reel media processing status
    # -----------------------------------------------------

    initialize_string_column(
        table_name="reels",
        column_name="media_processing_status",
        default_value="pending",
    )

    # -----------------------------------------------------
    # 4. Initialize UploadThing file keys
    # -----------------------------------------------------

    with engine.begin() as connection:

        connection.execute(
            text("""
                ALTER TABLE IF EXISTS reels
                ADD COLUMN IF NOT EXISTS uploadthing_file_key VARCHAR(500)
            """)
        )

        connection.execute(
            text("""
                ALTER TABLE IF EXISTS reels
                ADD COLUMN IF NOT EXISTS uploadthing_processed_file_key VARCHAR(500)
            """)
        )

        connection.execute(
            text("""
                ALTER TABLE IF EXISTS reels
                ADD COLUMN IF NOT EXISTS uploadthing_processed_url VARCHAR(1000)
            """)
        )

        connection.execute(
            text("""
                ALTER TABLE IF EXISTS reels
                ADD COLUMN IF NOT EXISTS thumbnail_file_key VARCHAR(500)
            """)
        )

        connection.execute(
    text("""
        ALTER TABLE IF EXISTS reels
        ADD COLUMN IF NOT EXISTS cloudinary_original_url VARCHAR(1000)
    """)
)

    print(
        "[Usanex Migration] UploadThing columns checked."
    )

    # -----------------------------------------------------
    # 5. Initialize Chat delivered status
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
    # 6. Initialize Reel download preference
    # -----------------------------------------------------

    initialize_boolean_column(
        table_name="reels",
        column_name="disable_download",
    )

    # -----------------------------------------------------
    # 7. Initialize Reel likes_count
    # -----------------------------------------------------

    inspector = inspect(engine)

    if inspector.has_table("reels"):

        reel_columns = {
            column["name"]
            for column in inspector.get_columns("reels")
        }

        if "likes_count" in reel_columns:

            with engine.begin() as connection:

                # Step 1: NULL values ko 0 se replace karo
                connection.execute(
                    text("""
                        UPDATE reels
                        SET likes_count = 0
                        WHERE likes_count IS NULL
                    """)
                )

                # Step 2: Default value 0 set karo
                connection.execute(
                    text("""
                        ALTER TABLE reels
                        ALTER COLUMN likes_count
                        SET DEFAULT 0
                    """)
                )

                # Step 3: NULL values prevent karo
                connection.execute(
                    text("""
                        ALTER TABLE reels
                        ALTER COLUMN likes_count
                        SET NOT NULL
                    """)
                )

            print(
                "[Usanex Migration] "
                "Reel likes_count initialized."
            )

        else:
            print(
                "[Usanex Migration] "
                "likes_count column does not exist. Skipping."
            )

    else:
        print(
            "[Usanex Migration] "
            "reels table does not exist. Skipping."
        )

    # -----------------------------------------------------
    # 8. Ensure unique Like per user and Reel
    # -----------------------------------------------------

    inspector = inspect(engine)

    if inspector.has_table("reel_likes"):

        like_columns = {
            column["name"]
            for column in inspector.get_columns("reel_likes")
        }

        required_columns = {
            "user_id",
            "reel_id",
        }

        if required_columns.issubset(like_columns):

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

            if named and set(
                named.get("column_names") or []
            ) != required_columns:

                raise RuntimeError(
                    "Existing Reel Like constraint has "
                    "unexpected columns. Manual review required."
                )

            if not has_unique:

                with engine.begin() as connection:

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
                            "No data was deleted. "
                            "Resolve duplicates manually."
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
                    "Unique Reel Like constraint ensured."
                )

            # Lookup indexes

            with engine.begin() as connection:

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
                "[Usanex Migration] "
                "Reel Like indexes checked."
            )

    # -----------------------------------------------------
    # 9. Make connection_request_id nullable
    # -----------------------------------------------------

    inspector = inspect(engine)

    if inspector.has_table("connection_notifications"):

        notification_columns = {
            column["name"]: column
            for column in inspector.get_columns(
                "connection_notifications"
            )
        }

        if "connection_request_id" in notification_columns:

            is_nullable = notification_columns[
                "connection_request_id"
            ]["nullable"]

            if not is_nullable:

                with engine.begin() as connection:

                    connection.execute(text("""
                        ALTER TABLE connection_notifications
                        ALTER COLUMN connection_request_id
                        DROP NOT NULL
                    """))

                print(
                    "[Usanex Migration] "
                    "connection_notifications."
                    "connection_request_id -> nullable."
                )

            else:

                print(
                    "[Usanex Migration] "
                    "connection_request_id already nullable."
                )

        else:

            print(
                "[Usanex Migration] "
                "connection_request_id column not found."
            )

    else:

        print(
            "[Usanex Migration] "
            "connection_notifications table not found."
        )

    # -----------------------------------------------------
    # 10. Migration completed
    # -----------------------------------------------------

    print(
        "[Usanex Migration] Completed successfully."
    )

        # -----------------------------------------------------
    # Reel download watermark job migrations
    # -----------------------------------------------------

    with engine.begin() as connection:
        connection.execute(text("""
            ALTER TABLE IF EXISTS reel_downloads
            ADD COLUMN IF NOT EXISTS status
            VARCHAR(30) NOT NULL DEFAULT 'pending'
        """))

        connection.execute(text("""
            ALTER TABLE IF EXISTS reel_downloads
            ADD COLUMN IF NOT EXISTS download_url VARCHAR(1000)
        """))

        connection.execute(text("""
            ALTER TABLE IF EXISTS reel_downloads
            ADD COLUMN IF NOT EXISTS uploadthing_file_key VARCHAR(500)
        """))

        connection.execute(text("""
            ALTER TABLE IF EXISTS reel_downloads
            ADD COLUMN IF NOT EXISTS error TEXT
        """))

    print("[Usanex Migration] Reel download columns checked.")