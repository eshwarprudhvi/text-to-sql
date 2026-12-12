"""Tests for app/agents/entity_resolver.py.

Extraction is scripted (fake_entities, see tests/conftest.py); lookups run
against the real read-only database (see tests/tools/test_entity_lookup.py
for the sample-data facts these rely on).

Run:  uv run pytest tests/agents/test_entity_resolver.py -v
"""

from langchain_core.runnables import RunnableLambda

from app.agents import entity_extractor
from app.agents.entity_extractor import ExtractedEntity
from app.agents.entity_resolver import (
    ALL_OF_THEM,
    build_answer_notes,
    build_clarification,
    build_sql_context,
    resolve_entities,
)
from app.tools.entity_lookup import EntityLookup, MatchedValue

SCHEMA = "(schema not needed: extraction is scripted)"


def test_resolves_casual_names(fake_entities):
    fake_entities(("tablets", "products.product_name", "product"),
                  ("ananya", "customers.name", "customer"))

    lookups = resolve_entities("How many tablets did ananya order?", SCHEMA)

    assert [(r.status, r.matches[0].value) for r in lookups] == [
        ("resolved", "Tablet"), ("resolved", "Ananya")
    ]


def test_no_entities_gives_empty_list():
    # default from conftest: extraction returns nothing
    assert resolve_entities("List all products", SCHEMA) == []


def test_extraction_failure_returns_empty_list(monkeypatch):
    def broken(_prompt):
        raise ConnectionError("Groq unreachable")

    monkeypatch.setattr(entity_extractor, "structured_llm", RunnableLambda(broken))

    assert resolve_entities("anything", SCHEMA) == []


# --- SQL context ---

def test_sql_context_for_resolved_value(fake_entities):
    fake_entities(("tablets", "products.product_name", "product"))

    context = build_sql_context(resolve_entities("q", SCHEMA))

    assert "'tablets' means products.product_name = 'Tablet'" in context


def test_sql_context_for_ambiguous_value(fake_entities):
    fake_entities(("board", "products.product_name", "product"))

    context = build_sql_context(resolve_entities("q", SCHEMA))

    assert "products.product_name IN (" in context
    assert "'Keyboard'" in context and "'Mechanical Keyboard'" in context
    assert "Include all of them" in context


def test_sql_context_for_missing_value(fake_entities):
    fake_entities(("Zebra", "customers.name", "customer"))

    context = build_sql_context(resolve_entities("q", SCHEMA))

    assert "'Zebra' does not exist in the database" in context


def test_sql_context_escapes_quotes():
    lookup = EntityLookup(
        entity=ExtractedEntity(value="obrien", attribute="customers.name", entity_type="customer"),
        status="resolved", match_type="fuzzy",
        matches=[MatchedValue(value="O'Brien", row_count=1, attribute="customers.name")],
        message="",
    )

    assert "customers.name = 'O''Brien'" in build_sql_context([lookup])


def test_empty_context_is_none():
    assert build_sql_context([]) == "(none)"
    assert build_answer_notes([]) == "(none)"


# --- Answer notes ---

def test_notes_skip_obvious_matches(fake_entities):
    fake_entities(("ananya", "customers.name", "customer"),
                  ("tablets", "products.product_name", "product"))

    assert build_answer_notes(resolve_entities("q", SCHEMA)) == "(none)"


def test_notes_mention_guesses_and_missing_values(fake_entities):
    fake_entities(("adtya", "customers.name", "customer"),
                  ("Zebra", "customers.name", "customer"))

    notes = build_answer_notes(resolve_entities("q", SCHEMA))

    assert "'adtya' was interpreted as 'Aditya'" in notes
    assert "'Zebra' was not found" in notes


def test_notes_mention_shared_names(fake_entities):
    fake_entities(("rahul", "customers.name", "customer"))

    assert "customers named 'Rahul'" in build_answer_notes(resolve_entities("q", SCHEMA))


# --- Clarifying questions ---

def test_clarification_for_several_values(fake_entities):
    fake_entities(("board", "products.product_name", "product"))

    question, options = build_clarification(resolve_entities("q", SCHEMA))

    assert question.startswith("By 'board', did you mean ")
    assert set(options[:-1]) == {"Keyboard", "Mechanical Keyboard"}
    assert options[-1] == ALL_OF_THEM


def test_no_clarification_for_shared_name(fake_entities):
    # three customers called Rahul: the options would all read "Rahul"
    fake_entities(("rahul", "customers.name", "customer"))

    assert build_clarification(resolve_entities("q", SCHEMA)) is None


def test_no_clarification_when_resolved(fake_entities):
    fake_entities(("tablets", "products.product_name", "product"))

    assert build_clarification(resolve_entities("q", SCHEMA)) is None


def test_clarification_asks_about_first_ambiguous_value_only(fake_entities):
    fake_entities(("tablets", "products.product_name", "product"),
                  ("board", "products.product_name", "product"),
                  ("mo", "products.product_name", "product"))

    question, _ = build_clarification(resolve_entities("q", SCHEMA))

    assert "'board'" in question
