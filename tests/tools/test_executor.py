"""Tests for app/tools/sql_executor.py (runs against the real read-only database).

Run:  uv run pytest tests/tools/test_executor.py -v
"""

from app.tools.sql_executor import execute_sql


# --- Successful queries ---

def test_simple_select_returns_rows():
    result = execute_sql("SELECT name, city FROM customers")

    assert result["success"] is True
    assert result["error"] is None
    assert result["columns"] == ["name", "city"]
    assert result["row_count"] > 0
    assert result["row_count"] == len(result["rows"])
    assert set(result["rows"][0]) == {"name", "city"}


def test_join_across_tables():
    result = execute_sql(
        "SELECT c.name, p.product_name, o.quantity "
        "FROM orders o "
        "JOIN customers c ON c.customer_id = o.customer_id "
        "JOIN products p ON p.product_id = o.product_id"
    )

    assert result["success"] is True
    assert result["columns"] == ["name", "product_name", "quantity"]


def test_empty_result_is_still_success():
    result = execute_sql("SELECT name FROM customers WHERE false")

    assert result["success"] is True
    assert result["rows"] == []
    assert result["row_count"] == 0
    assert result["truncated"] is False


# --- Row limit ---

def test_max_rows_truncates_results():
    result = execute_sql("SELECT generate_series(1, 10) AS n", max_rows=3)

    assert result["success"] is True
    assert result["row_count"] == 3
    assert result["truncated"] is True
    assert [r["n"] for r in result["rows"]] == [1, 2, 3]


def test_not_truncated_when_under_limit():
    result = execute_sql("SELECT generate_series(1, 3) AS n", max_rows=3)

    assert result["row_count"] == 3
    assert result["truncated"] is False


# --- Blocked by the validator (never reaches the database) ---

def test_delete_is_rejected():
    result = execute_sql("DELETE FROM customers")

    assert result["success"] is False
    assert result["error"] == "Only SELECT queries are allowed"


def test_multiple_statements_are_rejected():
    result = execute_sql("SELECT 1; DROP TABLE customers")

    assert result["success"] is False
    assert result["error"] == "Multiple SQL statements are not allowed"


def test_write_hidden_in_cte_is_rejected():
    result = execute_sql(
        "WITH d AS (DELETE FROM customers RETURNING *) SELECT * FROM d"
    )

    assert result["success"] is False
    assert result["error"] == "Write operations are not allowed"


# --- Database errors come back as messages, not exceptions ---

def test_unknown_column_returns_error():
    result = execute_sql("SELECT salary FROM customers")

    assert result["success"] is False
    assert 'column "salary" does not exist' in result["error"]


def test_unknown_table_returns_error():
    result = execute_sql("SELECT * FROM employees")

    assert result["success"] is False
    assert 'relation "employees" does not exist' in result["error"]


def test_slow_query_is_cancelled_by_timeout():
    result = execute_sql("SELECT pg_sleep(3)", timeout_ms=500)

    assert result["success"] is False
    assert "statement timeout" in result["error"]


# --- Writes hidden inside a valid SELECT are refused by the database ---

def test_sequence_write_inside_select_is_denied():
    # nextval() changes a sequence; the validator can't see that (it's a SELECT),
    # so the read-only DB user's permissions must stop it
    result = execute_sql("SELECT nextval('customers_customer_id_seq')")

    assert result["success"] is False
    assert "permission denied" in result["error"]
