"""Read the database schema with SQLAlchemy's inspector.

- get_schema():      tables, columns, primary keys, foreign keys as plain dicts
- get_schema_text(): compact text version to drop into an LLM prompt
"""

from typing import Any

from sqlalchemy import inspect

from app.database.connection import get_engine


def get_schema(schema: str = "public") -> dict[str, dict[str, Any]]:
    """Return {table_name: {columns, primary_key, foreign_keys}}."""
    inspector = inspect(get_engine())
    result: dict[str, dict[str, Any]] = {}

    for table_name in inspector.get_table_names(schema=schema):
        pk_columns = inspector.get_pk_constraint(table_name, schema=schema).get(
            "constrained_columns", []
        )

        columns = [
            {
                "name": col["name"],
                "type": str(col["type"]),
                "nullable": col["nullable"],
                "primary_key": col["name"] in pk_columns,
            }
            for col in inspector.get_columns(table_name, schema=schema)
        ]

        foreign_keys = []
        for fk in inspector.get_foreign_keys(table_name, schema=schema):
            # an FK can span several columns; pair each local column with its target
            for local_col, ref_col in zip(
                fk["constrained_columns"], fk["referred_columns"]
            ):
                foreign_keys.append(
                    {
                        "column": local_col,
                        "references": f"{fk['referred_table']}.{ref_col}",
                    }
                )

        result[table_name] = {
            "columns": columns,
            "primary_key": pk_columns,
            "foreign_keys": foreign_keys,
        }

    return result


def get_schema_text(schema: str = "public") -> str:
    """Return the schema as compact text for an LLM prompt, e.g.

    customers(
        customer_id INTEGER PRIMARY KEY,
        name VARCHAR NOT NULL,
        city VARCHAR
    )
    """
    return format_schema_text(get_schema(schema))


def format_schema_text(tables: dict[str, dict[str, Any]]) -> str:
    """Turn a get_schema() dict into prompt text (no database access)."""
    blocks = []

    for table_name, info in tables.items():
        fk_map = {fk["column"]: fk["references"] for fk in info["foreign_keys"]}
        lines = []
        for col in info["columns"]:
            parts = [col["name"], col["type"]]
            if col["primary_key"]:
                parts.append("PRIMARY KEY")
            elif not col["nullable"]:
                parts.append("NOT NULL")
            if col["name"] in fk_map:
                parts.append(f"REFERENCES {fk_map[col['name']]}")
            lines.append("    " + " ".join(parts))
        blocks.append(f"{table_name}(\n" + ",\n".join(lines) + "\n)")

    return "\n\n".join(blocks)


if __name__ == "__main__":
    print(get_schema_text() or "(no tables found)")
