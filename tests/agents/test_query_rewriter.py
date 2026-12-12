"""Tests for app/agents/query_rewriter.py (scripted LLM replies, no Groq calls).

Run:  uv run pytest tests/agents/test_query_rewriter.py -v
"""

import json

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.runnables import RunnableLambda

from app.agents import query_rewriter
from app.agents.query_rewriter import rewrite_question

SCHEMA = "customers(customer_id INTEGER PRIMARY KEY, name VARCHAR, city VARCHAR)"


@pytest.fixture
def reply(monkeypatch):
    """Make the LLM return the given reply (dict -> JSON, str -> as is)."""

    def _set(value):
        text = json.dumps(value) if isinstance(value, dict) else value
        monkeypatch.setattr(query_rewriter, "llm", FakeListChatModel(responses=[text]))

    return _set


# --- The three cases ---

def test_clear_question_is_unchanged(reply):
    reply({"status": "clear", "rewritten_question": "something else",
           "assumptions": [], "clarification_question": None, "options": []})

    r = rewrite_question("List all customers", SCHEMA)

    assert r.status == "clear"
    assert r.rewritten_question == "List all customers"  # original kept, not model's text
    assert r.assumptions == []


def test_ambiguous_question_is_rewritten_with_assumptions(reply):
    reply({
        "status": "rewritten",
        "rewritten_question": "Top 5 customers by total revenue (price * quantity)",
        "assumptions": ["Ranked by revenue", "Limited to top 5"],
        "clarification_question": None,
        "options": [],
    })

    r = rewrite_question("Top customers", SCHEMA)

    assert r.status == "rewritten"
    assert r.rewritten_question == "Top 5 customers by total revenue (price * quantity)"
    assert r.assumptions == ["Ranked by revenue", "Limited to top 5"]


def test_vague_question_asks_for_clarification(reply):
    reply({
        "status": "needs_clarification",
        "rewritten_question": "",
        "assumptions": [],
        "clarification_question": "What would you like to see?",
        "options": ["All customers", "All orders", "Sales summary"],
    })

    r = rewrite_question("Show me everything", SCHEMA)

    assert r.status == "needs_clarification"
    assert r.clarification_question == "What would you like to see?"
    assert r.options == ["All customers", "All orders", "Sales summary"]
    assert r.rewritten_question == "Show me everything"


# --- Answering a clarifying question ---

def test_clarification_answer_produces_rewritten_question(reply):
    reply({
        "status": "rewritten",
        "rewritten_question": "Total revenue per product",
        "assumptions": ["Sales means revenue (price * quantity)"],
        "clarification_question": None,
        "options": [],
    })

    r = rewrite_question(
        "Sales by product", SCHEMA,
        clarification_question="Revenue or units?",
        clarification_answer="Revenue",
    )

    assert r.status == "rewritten"
    assert r.rewritten_question == "Total revenue per product"


def test_never_asks_twice_after_user_answered(reply):
    # model ignores the rule and asks again -> we combine question + answer instead
    reply({
        "status": "needs_clarification",
        "rewritten_question": "",
        "assumptions": [],
        "clarification_question": "Revenue or units?",
        "options": ["Revenue", "Units"],
    })

    r = rewrite_question(
        "Sales by product", SCHEMA,
        clarification_question="Revenue or units?",
        clarification_answer="Units",
    )

    assert r.status == "rewritten"
    assert r.rewritten_question == "Sales by product (Units)"
    assert r.clarification_question is None


# --- Robustness: never block the question ---

def test_json_inside_code_fence_is_parsed(reply):
    reply('```json\n{"status": "rewritten", "rewritten_question": "Q2", '
          '"assumptions": ["a"], "clarification_question": null, "options": []}\n```')

    assert rewrite_question("Q", SCHEMA).rewritten_question == "Q2"


@pytest.mark.parametrize("bad_reply", [
    "Sure! The question is clear.",                 # no JSON at all
    '{"status": "maybe", "rewritten_question": "x"}',  # unknown status
    '{"status": "rewritten"',                         # broken JSON
])
def test_bad_reply_falls_back_to_original(reply, bad_reply):
    reply(bad_reply)

    r = rewrite_question("Top customers", SCHEMA)

    assert r.status == "clear"
    assert r.rewritten_question == "Top customers"


def test_rewritten_with_empty_text_falls_back(reply):
    reply({"status": "rewritten", "rewritten_question": "  ",
           "assumptions": [], "clarification_question": None, "options": []})

    assert rewrite_question("Top customers", SCHEMA).status == "clear"


def test_clarification_without_question_falls_back(reply):
    reply({"status": "needs_clarification", "rewritten_question": "",
           "assumptions": [], "clarification_question": None, "options": []})

    assert rewrite_question("Top customers", SCHEMA).status == "clear"


def test_llm_failure_falls_back(monkeypatch):
    def broken_llm(_prompt):
        raise ConnectionError("Groq unreachable")

    monkeypatch.setattr(query_rewriter, "llm", RunnableLambda(broken_llm))

    r = rewrite_question("Top customers", SCHEMA)

    assert r.status == "clear"
    assert r.rewritten_question == "Top customers"
