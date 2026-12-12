import sqlglot
from sqlglot import exp

# Statements that change data or structure. PostgreSQL lets these hide inside a
# SELECT via a CTE, e.g. WITH d AS (DELETE FROM t RETURNING *) SELECT * FROM d
WRITE_OPERATIONS = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Merge,
    exp.Drop,
    exp.Alter,
    exp.Create,
    exp.TruncateTable,
)


def validate_sql(query: str) -> tuple[bool, str]:
    """Check that query is a single, read-only PostgreSQL SELECT.

    Returns (is_valid, message).
    """
    try:
        # Parse SQL using PostgreSQL dialect
        parsed_queries = sqlglot.parse(query, read="postgres")

        # Reject empty queries
        if not parsed_queries:
            return False, "Empty SQL query"

        # Allow only one SQL statement
        if len(parsed_queries) != 1:
            return False, "Multiple SQL statements are not allowed"

        parsed = parsed_queries[0]

        if parsed is None:
            return False, "Invalid SQL query"

        # Allow only SELECT statements (also UNION / WITH ... SELECT)
        if not isinstance(parsed, exp.Query):
            return False, "Only SELECT queries are allowed"

        # Reject SELECT INTO (creates a new table)
        if parsed.find(exp.Into):
            return False, "SELECT INTO is not allowed"

        # Reject write operations hidden inside the query (e.g. in a CTE)
        if parsed.find(*WRITE_OPERATIONS):
            return False, "Write operations are not allowed"

        return True, "SQL query is valid"

    except Exception as error:
        return False, f"Invalid SQL: {error}"
