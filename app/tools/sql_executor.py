from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from app.database.readonly_connection import readonly_engine
from app.tools.sql_validator import validate_sql

MAX_ROWS = 100              # rows returned to the caller
STATEMENT_TIMEOUT_MS = 10_000  # Postgres cancels queries running longer than this


def execute_sql(
    query: str,
    max_rows: int = MAX_ROWS,
    timeout_ms: int = STATEMENT_TIMEOUT_MS,
) -> dict[str, Any]:
    """Run a read-only SELECT on the database and return the results.

    Safety layers:
      1. validate_sql()   - only a single SELECT is accepted
      2. readonly_engine  - the DB user has SELECT permission only
      3. READ ONLY transaction + statement_timeout, always rolled back

    Returns:
        {
            "success":   bool,
            "columns":   list[str],
            "rows":      list[dict],   # at most max_rows
            "row_count": int,          # rows returned
            "truncated": bool,         # True if more rows existed
            "error":     str | None,
        }
    """
    result: dict[str, Any] = {
        "success": False,
        "columns": [],
        "rows": [],
        "row_count": 0,
        "truncated": False,
        "error": None,
    }

    is_valid, message = validate_sql(query)
    if not is_valid:
        result["error"] = message
        return result

    try:
        with readonly_engine.connect() as conn:
            with conn.begin() as trans:
                conn.execute(text("SET TRANSACTION READ ONLY"))
                # SET LOCAL only lasts for this transaction
                conn.execute(text(f"SET LOCAL statement_timeout = {int(timeout_ms)}"))

                cursor = conn.execute(text(query))
                columns = list(cursor.keys())
                # fetch one extra row to know whether results were cut off
                fetched = cursor.fetchmany(max_rows + 1)

                trans.rollback()  # nothing to commit; never keep changes

        truncated = len(fetched) > max_rows
        rows = [dict(zip(columns, row)) for row in fetched[:max_rows]]

        result.update(
            success=True,
            columns=columns,
            rows=rows,
            row_count=len(rows),
            truncated=truncated,
        )

    except DBAPIError as error:
        # error.orig is the psycopg error: first line is the readable message
        result["error"] = str(error.orig).splitlines()[0] if error.orig else str(error)
    except SQLAlchemyError as error:
        result["error"] = f"Database error: {error}"

    return result


if __name__ == "__main__":
    import sys
    from pprint import pprint

    sql = " ".join(sys.argv[1:]) or "SELECT * FROM customers"
    pprint(execute_sql(sql), sort_dicts=False)
