"""Entity resolution = extraction (fast LLM) + lookup (PostgreSQL).

    resolve_entities()     question -> list[EntityLookup]   (never raises)
    build_sql_context()    lookups  -> text for the SQL generator prompt
    build_answer_notes()   lookups  -> text for the answer generator prompt
    build_clarification()  lookups  -> question to ask when a value is ambiguous
"""

import logging

from app.agents import entity_extractor
from app.tools import entity_lookup
from app.tools.entity_lookup import EntityLookup

logger = logging.getLogger(__name__)


def resolve_entities(question: str, schema: str) -> list[EntityLookup]:
    """Extract entities from the question and find their real database values.

    Entity resolution only improves the SQL; it is never required. If
    extraction or lookup fails, return [] so the workflow continues as before.
    """
    try:
        extraction = entity_extractor.extract_entities(question, schema=schema)
        return entity_lookup.lookup_entities(extraction.entities)
    except Exception:
        logger.exception("Entity resolution failed; continuing without it")
        return []


def _sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def build_sql_context(lookups: list[EntityLookup]) -> str:
    """Tell the SQL generator which exact values to use in WHERE clauses."""
    lines = []
    for r in lookups:
        typed = r.entity.value

        if r.status == "resolved":
            m = r.matches[0]
            lines.append(f"- '{typed}' means {m.attribute} = {_sql_literal(m.value)}")

        elif r.status == "ambiguous":
            attributes = {m.attribute for m in r.matches}
            values = ", ".join(_sql_literal(m.value) for m in r.matches)
            if len(attributes) == 1:
                target = f"{attributes.pop()} IN ({values})"
            else:
                target = ", ".join(f"{m.attribute} = {_sql_literal(m.value)}" for m in r.matches)
            lines.append(
                f"- '{typed}' is ambiguous: it could be {target}. "
                f"Include all of them and return the matched value as a column."
            )

        elif r.status in ("not_found", "invalid_attribute"):
            lines.append(
                f"- '{typed}' does not exist in the database. Still write the query "
                f"(it will return no rows); do not substitute a different value."
            )
        # "skipped" (dates, numbers) needs no hint

    if not lines:
        return "(none)"
    return "Use these exact values (they were looked up in the database):\n" + "\n".join(lines)


ALL_OF_THEM = "All of them"


def build_clarification(lookups: list[EntityLookup]) -> tuple[str, list[str]] | None:
    """If a value matched several different things, return (question, options).

    Only the first ambiguous value is asked about: one question per round.
    "Several customers with the same name" isn't asked here: the options would
    all read the same (e.g. "Rahul", "Rahul").
    """
    for r in lookups:
        values = list(dict.fromkeys(m.value for m in r.matches))  # unique, in order
        if r.status == "ambiguous" and len(values) > 1:
            listed = ", ".join(values[:-1]) + f" or {values[-1]}"
            question = f"By '{r.entity.value}', did you mean {listed}?"
            return question, [*values, ALL_OF_THEM]
    return None


def build_answer_notes(lookups: list[EntityLookup]) -> str:
    """Notes the answer should mention: guesses, ambiguity, missing values."""
    notes = []
    for r in lookups:
        typed = r.entity.value

        if r.status == "resolved":
            m = r.matches[0]
            # exact/plural matches are obvious; only mention real guesses
            if r.match_type in ("partial", "fuzzy") or r.used_fallback:
                notes.append(f"'{typed}' was interpreted as '{m.value}'.")

        elif r.status == "ambiguous":
            if len(r.matches) == 1:
                notes.append(r.message)  # e.g. "There are 2 customers named 'Rahul'."
            else:
                values = ", ".join(f"'{m.value}'" for m in r.matches)
                notes.append(f"'{typed}' matched several values ({values}); results include all of them.")

        elif r.status in ("not_found", "invalid_attribute"):
            notes.append(f"'{typed}' was not found in the database.")

    return "\n".join(f"- {n}" for n in notes) if notes else "(none)"
