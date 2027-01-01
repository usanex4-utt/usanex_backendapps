import logging
import re
from contextlib import contextmanager
from sqlalchemy import (
    inspect,
    text,
    Boolean,
    Integer,
)
from ..database import engine


logger = logging.getLogger("usanex.migrations")


# All backend instances must use the same PostgreSQL advisory-lock key.
MIGRATION_LOCK_KEY = 74201920261222


MIGRATION_LOCK_TIMEOUT = "10s"


MIGRATION_STATEMENT_TIMEOUT = "300s"


MIGRATION_ADVISORY_WAIT_SECONDS = 300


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
        connection.execute(text(f"SET LOCAL lock_timeout = '{MIGRATION_LOCK_TIMEOUT}'"))
        connection.execute(
            text(f"SET LOCAL statement_timeout = '{MIGRATION_STATEMENT_TIMEOUT}'")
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

    return {column["name"]: column for column in inspector.get_columns(table_name)}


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
    if len(result) >= 2 and result.startswith("'") and result.endswith("'"):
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
        f"Unsupported datatype for column: {column_type}. Manual migration required."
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
            f"[Usanex Migration] {table_name}.{column_name} not found. Skipping.",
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
        f"[Usanex Migration] {table_name}.{column_name} initialized.",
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
            f"[Usanex Migration] {table_name}.{column_name} not found. Skipping.",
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
        f"[Usanex Migration] {table_name}.{column_name} initialized.",
        flush=True,
    )
