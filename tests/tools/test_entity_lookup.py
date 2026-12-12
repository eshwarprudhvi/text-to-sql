"""Tests for app/tools/entity_lookup.py.

Entities are built by hand (no LLM); lookups run against the real read-only DB.
They rely on these facts about the sample data:

  unique customer names:  Ananya, Aditya, Neha, Rohit, Pooja, Vikram
  repeated names:         Rahul (3 customers), Priya (3), ...
  unique products:        Tablet, Webcam, Smart Watch, External SSD, Gaming Mouse
  repeated products:      Laptop (3 rows), Headphones (3), ...
  "board" matches:        Keyboard, Mechanical Keyboard
  several customers live in Hyderabad

Run:  uv run pytest tests/tools/test_entity_lookup.py -v
"""

import pytest

from app.agents.entity_extractor import ExtractedEntity
from app.tools import entity_lookup
from app.tools.entity_lookup import MatchedValue, lookup_entities, lookup_entity


def entity(value: str, attribute: str, entity_type: str = "customer") -> ExtractedEntity:
    return ExtractedEntity(value=value, entity_type=entity_type, attribute=attribute)


# --- Matching stages ---

@pytest.mark.parametrize("value", ["Ananya", "ananya", "ANANYA", "  ananya "])
def test_exact_match_ignores_case_and_spaces(value):
    r = lookup_entity(entity(value, "customers.name"))

    assert r.status == "resolved"
    assert r.match_type == "exact"
    assert r.matches[0].value == "Ananya"
    assert r.matches[0].row_count == 1


@pytest.mark.parametrize("value, expected", [("tablets", "Tablet"), ("Webcams", "Webcam")])
def test_plural_matches_singular(value, expected):
    r = lookup_entity(entity(value, "products.product_name", "product"))

    assert r.status == "resolved"
    assert r.match_type == "plural"
    assert r.matches[0].value == expected


def test_headphones_is_exact_not_plural():
    # stored value already ends in "s": must not be stripped to "headphone"
    r = lookup_entity(entity("headphones", "products.product_name", "product"))

    assert r.match_type == "exact"
    assert r.matches[0].value == "Headphones"


def test_partial_match():
    r = lookup_entity(entity("watch", "products.product_name", "product"))

    assert r.status == "resolved"
    assert r.match_type == "partial"
    assert r.matches[0].value == "Smart Watch"


def test_fuzzy_match_handles_typos():
    r = lookup_entity(entity("Adtya", "customers.name"))

    assert r.status == "resolved"
    assert r.match_type == "fuzzy"
    assert r.matches[0].value == "Aditya"
    assert r.matches[0].similarity is not None


# --- Statuses ---

def test_several_values_is_ambiguous():
    r = lookup_entity(entity("board", "products.product_name", "product"))

    assert r.status == "ambiguous"
    assert {m.value for m in r.matches} == {"Keyboard", "Mechanical Keyboard"}


def test_several_customers_with_same_name_is_ambiguous():
    r = lookup_entity(entity("rahul", "customers.name"))

    assert r.status == "ambiguous"
    assert len(r.matches) == 1                 # one value...
    assert r.matches[0].row_count > 1          # ...shared by several customers
    assert "customers named 'Rahul'" in r.message


def test_city_shared_by_many_rows_is_still_resolved():
    # several customers live in Hyderabad: normal for a city, not ambiguous
    r = lookup_entity(entity("hyderabad", "customers.city", "city"))

    assert r.status == "resolved"
    assert r.matches[0].value == "Hyderabad"
    assert r.matches[0].row_count > 1


def test_unknown_value_is_not_found():
    r = lookup_entity(entity("Zebra", "customers.name"))

    assert r.status == "not_found"
    assert r.matches == []
    assert "or in any other text column" in r.message


@pytest.mark.parametrize("attribute", ["customer_name", "customers.salary", "employees.name"])
def test_invalid_attribute_with_unknown_value(attribute):
    r = lookup_entity(entity("Zebra", attribute))

    assert r.status == "invalid_attribute"
    assert r.matches == []


# --- Fallback search ---

def test_fallback_finds_value_in_other_column():
    # extractor guessed the wrong column for "board"
    r = lookup_entity(entity("board", "customers.city", "city"))

    assert r.used_fallback is True
    assert r.status == "ambiguous"
    assert {m.value for m in r.matches} == {"Keyboard", "Mechanical Keyboard"}
    assert {m.attribute for m in r.matches} == {"products.product_name"}
    assert "No match for 'board' in customers.city" in r.message


def test_fallback_resolves_single_value():
    r = lookup_entity(entity("tablets", "customers.name"))

    assert r.used_fallback is True
    assert r.status == "resolved"
    assert r.match_type == "plural"
    assert r.matches[0].value == "Tablet"
    assert r.matches[0].attribute == "products.product_name"


@pytest.mark.parametrize("attribute", ["customer_name", "customers.salary", "employees.name"])
def test_fallback_after_invalid_attribute(attribute):
    r = lookup_entity(entity("Ananya", attribute))

    assert r.used_fallback is True
    assert r.status == "resolved"
    assert r.matches[0].attribute == "customers.name"
    assert "is not a column in the database" in r.message


def test_no_fallback_when_original_column_matches():
    r = lookup_entity(entity("Ananya", "customers.name"))

    assert r.used_fallback is False
    assert r.matches[0].attribute == "customers.name"


def test_exact_in_other_column_beats_partial():
    # "Chennai" is an exact city; the fallback must not stop at a partial hit elsewhere
    r = lookup_entity(entity("chennai", "products.product_name", "product"))

    assert r.match_type == "exact"
    assert r.matches[0].attribute == "customers.city"


def test_fallback_skips_email_columns():
    # "gmail" appears only inside email addresses, which the fallback ignores
    r = lookup_entity(entity("gmail", "customers.name"))

    assert r.status == "not_found"


def test_non_text_column_is_skipped():
    r = lookup_entity(entity("2024-01-15", "orders.order_date", "date"))

    assert r.status == "skipped"


def test_lookup_entities_handles_a_list():
    results = lookup_entities([
        entity("ananya", "customers.name"),
        entity("tablets", "products.product_name", "product"),
    ])

    assert [r.matches[0].value for r in results] == ["Ananya", "Tablet"]


# --- Safety: values and names from the LLM can't inject SQL ---

def test_sql_in_value_is_treated_as_text():
    r = lookup_entity(entity("x' OR '1'='1", "customers.name"))

    assert r.status == "not_found"


def test_like_wildcards_in_value_are_literal():
    # "%" must not match everything, in the chosen column or the fallback
    r = lookup_entity(entity("%%", "customers.name"))

    assert r.status == "not_found"


def test_sql_in_attribute_is_never_used():
    # the bad attribute is rejected; the value is then found safely by the fallback
    r = lookup_entity(entity("Ananya", "customers.name; DROP TABLE customers"))

    assert r.used_fallback is True
    assert r.matches[0].attribute == "customers.name"
    assert "is not a column in the database" in r.message


# --- Decision logic in isolation ---

def test_same_name_decision_message():
    r = entity_lookup._decide(
        entity("Rahul", "customers.name"),
        "exact",
        [MatchedValue(value="Rahul", row_count=2)],
    )

    assert r.status == "ambiguous"
    assert "2 customers named 'Rahul'" in r.message


def test_singular_forms():
    f = entity_lookup._singular_forms
    assert f("laptops") == ["laptop"]
    assert "battery" in f("batteries")
    assert "box" in f("boxes")
    assert f("glass") == []        # "ss" is not a plural
    assert f("Laptop") == []
