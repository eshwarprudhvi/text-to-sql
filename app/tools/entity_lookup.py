"""Look up extracted entities in PostgreSQL.

Takes entities from entity_extractor (e.g. value="laptops",
attribute="products.product_name") and finds the real values stored in the
database (e.g. "Laptop").

Matching stops at the first stage that finds something:

  1. exact     lower(column) = lower(value)            "rahul"   -> "Rahul"
  2. plural    singular forms of the value             "laptops" -> "Laptop"
  3. partial   column ILIKE '%value%'                  "board"   -> "Keyboard"
  4. fuzzy     typo-tolerant similarity                "Rahl"    -> "Rahul"
               (pg_trgm if installed, else Python difflib)

Fallback search: if nothing matches in the column the extractor chose (or that
column doesn't exist), the same stages run over every other text column.
E.g. "mo" guessed as customers.city -> found in products.product_name.
Each match records the column it was found in (MatchedValue.attribute).

Result status per entity:
  resolved           exactly one match
  ambiguous          several matches (e.g. "mo" -> Mobile, Monitor), or one
                     name shared by several customers/products
  not_found          nothing matched
  invalid_attribute  the attribute isn't a real table.column
  skipped            not a text column (dates, numbers): nothing to look up
"""

import difflib
from collections.abc import Callable
from functools import lru_cache
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import text

from app.agents.entity_extractor import ExtractedEntity
from app.database.readonly_connection import readonly_engine
from app.database.schema_cache import get_schema  # cached: called for every entity

MAX_MATCHES = 10           # distinct values returned per entity
MIN_PARTIAL_LENGTH = 2     # "a" would match almost everything
FUZZY_CUTOFF = 0.75        # difflib: 0..1, higher = stricter
TRGM_CUTOFF = 0.3          # pg_trgm similarity threshold
MAX_FUZZY_VALUES = 5000    # difflib fallback reads at most this many distinct values
TIMEOUT_MS = 3000

# For these, one value shared by several rows means several different things
# (two customers called "Rahul"). For e.g. cities, many rows is normal.
IDENTITY_TYPES = {"customer", "product"}

TEXT_TYPES = ("CHAR", "TEXT", "CITEXT")

# Text columns the fallback never searches: noisy for partial/fuzzy matching
# ("mo" would match many emails) or sensitive.
FALLBACK_EXCLUDE = ("email", "password", "token", "secret")

MatchType = Literal["exact", "plural", "partial", "fuzzy"]


class MatchedValue(BaseModel):
    value: str
    row_count: int                   # rows in the table with this value
    similarity: float | None = None  # only for fuzzy matches
    attribute: str | None = None     # table.column the value was found in


class EntityLookup(BaseModel):
    entity: ExtractedEntity
    status: Literal["resolved", "ambiguous", "not_found", "invalid_attribute", "skipped"]
    match_type: MatchType | None = None
    matches: list[MatchedValue] = []
    used_fallback: bool = False      # True if found outside entity.attribute
    message: str


# --- Helpers ---

def _quote(name: str) -> str:
    """Quote a table/column name safely (they come from the LLM)."""
    return readonly_engine.dialect.identifier_preparer.quote(name)


def _resolve_column(attribute: str) -> tuple[str, str, str] | None:
    """Return (table, column, type) if attribute is a real table.column, else None."""
    if "." not in attribute:
        return None
    table, column = attribute.strip().split(".", 1)
    for col in get_schema().get(table, {}).get("columns", []):
        if col["name"] == column:
            return table, column, col["type"].upper()
    return None


def _singular_forms(value: str) -> list[str]:
    """'laptops' -> ['laptop'], 'batteries' -> ['battery'], 'boxes' -> ['boxe', 'box']."""
    v = value.lower()
    forms = []
    if v.endswith("ies") and len(v) > 4:
        forms.append(v[:-3] + "y")
    if v.endswith("es") and len(v) > 3:
        forms.append(v[:-2])
    if v.endswith("s") and not v.endswith("ss") and len(v) > 2:
        forms.append(v[:-1])
    return [f for f in dict.fromkeys(forms) if f != v]


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _query(sql: str, params: dict) -> list[MatchedValue]:
    """Run a lookup query read-only, returning value/row_count(/similarity) rows."""
    with readonly_engine.connect() as conn:
        with conn.begin() as trans:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            conn.execute(text(f"SET LOCAL statement_timeout = {TIMEOUT_MS}"))
            rows = conn.execute(text(sql), params).mappings().all()
            trans.rollback()
    return [MatchedValue(**row) for row in rows]


@lru_cache
def _has_pg_trgm() -> bool:
    with readonly_engine.connect() as conn:
        return bool(conn.execute(
            text("SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm'")
        ).scalar())


# --- Matching stages ---

def _match_exact(t: str, c: str, values: list[str]) -> list[MatchedValue]:
    return _query(
        f"SELECT {c} AS value, count(*) AS row_count FROM {t} "
        f"WHERE lower({c}) = ANY(:values) GROUP BY {c} ORDER BY row_count DESC LIMIT {MAX_MATCHES}",
        {"values": [v.lower() for v in values]},
    )


def _match_partial(t: str, c: str, values: list[str]) -> list[MatchedValue]:
    patterns = [f"%{_escape_like(v)}%" for v in values if len(v) >= MIN_PARTIAL_LENGTH]
    if not patterns:
        return []
    return _query(
        f"SELECT {c} AS value, count(*) AS row_count FROM {t} "
        f"WHERE {c} ILIKE ANY(:patterns) GROUP BY {c} ORDER BY row_count DESC LIMIT {MAX_MATCHES}",
        {"patterns": patterns},
    )


def _match_fuzzy(t: str, c: str, value: str) -> list[MatchedValue]:
    if _has_pg_trgm():
        return _query(
            f"SELECT {c} AS value, count(*) AS row_count, "
            f"round(similarity({c}, :v)::numeric, 2)::float AS similarity FROM {t} "
            f"WHERE similarity({c}, :v) >= :cutoff GROUP BY {c} "
            f"ORDER BY similarity DESC LIMIT {MAX_MATCHES}",
            {"v": value, "cutoff": TRGM_CUTOFF},
        )

    # Fallback: compare in Python against the column's distinct values
    candidates = _query(
        f"SELECT {c} AS value, count(*) AS row_count FROM {t} "
        f"WHERE {c} IS NOT NULL GROUP BY {c} LIMIT {MAX_FUZZY_VALUES}",
        {},
    )
    by_lower = {m.value.lower(): m for m in candidates}
    close = difflib.get_close_matches(value.lower(), by_lower, n=MAX_MATCHES, cutoff=FUZZY_CUTOFF)
    return [
        by_lower[v].model_copy(update={
            "similarity": round(difflib.SequenceMatcher(None, value.lower(), v).ratio(), 2)
        })
        for v in close
    ]


def _search(attributes: list[str], value: str) -> tuple[MatchType | None, list[MatchedValue]]:
    """Run the stages over the given table.column names.

    Each stage checks ALL columns before moving to the next stage, so an exact
    match in any column beats a partial match in another.
    """
    singulars = _singular_forms(value)
    stages: list[tuple[MatchType, Callable[[str, str], list[MatchedValue]]]] = [
        ("exact",   lambda t, c: _match_exact(t, c, [value])),
        ("plural",  lambda t, c: _match_exact(t, c, singulars) if singulars else []),
        ("partial", lambda t, c: _match_partial(t, c, [value, *singulars])),
        ("fuzzy",   lambda t, c: _match_fuzzy(t, c, value)),
    ]

    for match_type, run_stage in stages:
        found = []
        for attribute in attributes:
            table, column = attribute.split(".", 1)
            for m in run_stage(_quote(table), _quote(column)):
                found.append(m.model_copy(update={"attribute": attribute}))
        if found:
            return match_type, found[:MAX_MATCHES]

    return None, []


def _fallback_columns(exclude: str | None) -> list[str]:
    """Every text column as table.column, minus `exclude` and noisy/sensitive ones."""
    columns = []
    for table, info in get_schema().items():
        for col in info["columns"]:
            attribute = f"{table}.{col['name']}"
            is_text = any(t in col["type"].upper() for t in TEXT_TYPES)
            is_excluded = any(word in col["name"].lower() for word in FALLBACK_EXCLUDE)
            if is_text and not is_excluded and attribute != exclude:
                columns.append(attribute)
    return columns


# --- Public API ---

def _decide(
    entity: ExtractedEntity,
    match_type: MatchType | None,
    matches: list[MatchedValue],
    fallback_reason: str | None = None,
) -> EntityLookup:
    """Turn the matches into a status + human-readable message.

    fallback_reason: set when the matches came from the fallback search;
    explains why the original column wasn't used.
    """
    v = entity.value
    used_fallback = fallback_reason is not None
    prefix = f"{fallback_reason}; searched other columns. " if used_fallback else ""

    def label(m: MatchedValue) -> str:
        # show where each value lives when it's not the column the extractor chose
        return f"'{m.value}' ({m.attribute})" if used_fallback and m.attribute else f"'{m.value}'"

    common = {"entity": entity, "match_type": match_type, "matches": matches,
              "used_fallback": used_fallback}

    if len(matches) > 1:
        names = ", ".join(label(m) for m in matches)
        return EntityLookup(**common, status="ambiguous",
                            message=f"{prefix}'{v}' matches several values: {names}.")

    match = matches[0]
    if match.row_count > 1 and entity.entity_type.lower() in IDENTITY_TYPES:
        return EntityLookup(**common, status="ambiguous",
                            message=f"{prefix}There are {match.row_count} "
                                    f"{entity.entity_type}s named '{match.value}'.")

    return EntityLookup(**common, status="resolved",
                        message=f"{prefix}'{v}' -> {label(match)} ({match_type} match).")


def lookup_entity(entity: ExtractedEntity) -> EntityLookup:
    """Find the database value(s) that an extracted entity refers to."""
    value = entity.value.strip()
    column_info = _resolve_column(entity.attribute)

    if column_info is not None:
        table, column, col_type = column_info
        attribute = f"{table}.{column}"

        if not any(t in col_type for t in TEXT_TYPES):
            return EntityLookup(entity=entity, status="skipped",
                                message=f"{attribute} is {col_type}, not text: no lookup needed.")

        # 1. search the column the extractor chose
        match_type, matches = _search([attribute], value)
        if matches:
            return _decide(entity, match_type, matches)

        reason = f"No match for '{value}' in {attribute}"
        status_if_nothing = "not_found"
    else:
        attribute = None
        reason = f"'{entity.attribute}' is not a column in the database"
        status_if_nothing = "invalid_attribute"

    # 2. fallback: search every other text column
    match_type, matches = _search(_fallback_columns(exclude=attribute), value)
    if matches:
        return _decide(entity, match_type, matches, fallback_reason=reason)

    return EntityLookup(entity=entity, status=status_if_nothing,
                        message=f"{reason}, or in any other text column.")


def lookup_entities(entities: list[ExtractedEntity]) -> list[EntityLookup]:
    return [lookup_entity(e) for e in entities]
