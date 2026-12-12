"""Tests for the LangGraph workflow.

The LLM is replaced with scripted replies (no Groq calls); SQL still runs
against the real read-only database.

Run:  uv run pytest tests/graph/test_workflow.py -v
"""

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda

from app.agents import answer_generator, sql_generator
from app.graph.nodes import MAX_ATTEMPTS
from app.graph.workflow import run


@pytest.fixture
def fake_llm(monkeypatch):
    """Script the SQL replies (in order) and the final answer reply."""

    def _set(sql_replies: list[str], answer: str = "FAKE ANSWER"):
        monkeypatch.setattr(sql_generator, "llm", FakeListChatModel(responses=sql_replies))
        monkeypatch.setattr(answer_generator, "llm", FakeListChatModel(responses=[answer]))

    return _set


def test_happy_path(fake_llm):
    fake_llm(["SELECT name FROM customers WHERE city = 'Hyderabad'"], answer="Rahul lives in Hyderabad.")

    state = run("Which customers live in Hyderabad?")

    assert state["status"] == "success"
    assert state["is_valid"] is True
    assert state["attempts"] == 1
    assert state["error"] is None
    assert state["result"]["success"] is True
    assert state["answer"] == "Rahul lives in Hyderabad."


def test_unanswerable_question_stops_early(fake_llm):
    fake_llm(["CANNOT_ANSWER: I can only answer questions about customers, orders and products."])

    state = run("What's the weather today?")

    assert state["status"] == "unanswerable"
    assert state["is_valid"] is False
    assert state["sql"] is None
    assert "result" not in state  # never reached execute_sql
    assert state["answer"].startswith("I can only answer")


def test_invalid_sql_is_retried(fake_llm):
    fake_llm(["DELETE FROM customers", "SELECT count(*) AS n FROM customers"])

    state = run("How many customers are there?")

    assert state["status"] == "success"
    assert state["is_valid"] is True
    assert state["attempts"] == 2
    assert state["sql"] == "SELECT count(*) AS n FROM customers"


def test_database_error_is_retried(fake_llm):
    fake_llm(["SELECT salary FROM customers", "SELECT name FROM customers"])

    state = run("List customer names")

    assert state["status"] == "success"
    assert state["attempts"] == 2
    assert state["result"]["columns"] == ["name"]


def test_gives_up_after_max_attempts(fake_llm):
    fake_llm(["SELECT salary FROM customers"] * MAX_ATTEMPTS)

    state = run("Show customer salaries")

    assert state["status"] == "failed"
    assert state["attempts"] == MAX_ATTEMPTS
    assert 'column "salary" does not exist' in state["answer"]


def test_invalid_sql_every_time_fails_with_is_valid_false(fake_llm):
    fake_llm(["DROP TABLE customers"] * MAX_ATTEMPTS)

    state = run("Remove the customers table")

    assert state["status"] == "failed"
    assert state["is_valid"] is False
    assert "Only SELECT queries are allowed" in state["answer"]


# --- Entity resolution ---

def recording_llm(reply: str, prompts: list[str]):
    """A fake LLM that records the full prompt text it receives."""

    def _invoke(prompt_value):
        prompts.append("\n".join(m.content for m in prompt_value.to_messages()))
        return AIMessage(content=reply)

    return RunnableLambda(_invoke)


def test_resolved_values_reach_sql_and_answer_prompts(monkeypatch, fake_entities):
    fake_entities(("tablets", "products.product_name", "product"),
                  ("adtya", "customers.name", "customer"))
    sql_prompts, answer_prompts = [], []
    monkeypatch.setattr(sql_generator, "llm", recording_llm(
        "SELECT p.product_name FROM products p WHERE p.product_name = 'Tablet'", sql_prompts))
    monkeypatch.setattr(answer_generator, "llm", recording_llm("ok", answer_prompts))

    state = run("did adtya buy tablets?")

    assert state["status"] == "success"
    assert [e["matches"][0]["value"] for e in state["entities"]] == ["Tablet", "Aditya"]
    assert "'tablets' means products.product_name = 'Tablet'" in sql_prompts[0]
    assert "'adtya' means customers.name = 'Aditya'" in sql_prompts[0]
    assert "'adtya' was interpreted as 'Aditya'" in answer_prompts[0]


def test_entities_are_resolved_once_even_with_retries(monkeypatch, fake_entities):
    calls = []
    fake_entities(("rahul", "customers.name", "customer"))
    from app.agents import entity_resolver
    original = entity_resolver.resolve_entities
    monkeypatch.setattr(entity_resolver, "resolve_entities",
                        lambda *a, **kw: calls.append(1) or original(*a, **kw))
    monkeypatch.setattr(sql_generator, "llm", FakeListChatModel(
        responses=["SELECT salary FROM customers", "SELECT name FROM customers"]))
    monkeypatch.setattr(answer_generator, "llm", FakeListChatModel(responses=["ok"]))

    state = run("rahul's details")

    assert state["attempts"] == 2
    assert len(calls) == 1


def test_no_entities_means_no_context(fake_llm):
    fake_llm(["SELECT count(*) AS n FROM products"])

    state = run("How many products are there?")

    assert state["entities"] == []
    assert state["entity_context"] == "(none)"
    assert state["status"] == "success"


# --- Query rewriting + clarification ---

def test_rewritten_question_is_used_for_sql(monkeypatch, fake_rewrite):
    fake_rewrite({"status": "rewritten",
                  "rewritten_question": "Top 5 customers by total revenue",
                  "assumptions": ["Ranked by revenue", "Top 5"]})
    sql_prompts, answer_prompts = [], []
    monkeypatch.setattr(sql_generator, "llm", recording_llm(
        "SELECT name FROM customers LIMIT 5", sql_prompts))
    monkeypatch.setattr(answer_generator, "llm", recording_llm("ok", answer_prompts))

    state = run("Top customers")

    assert state["status"] == "success"
    assert state["rewritten_question"] == "Top 5 customers by total revenue"
    assert "Top 5 customers by total revenue" in sql_prompts[0]
    # the answer is for the ORIGINAL question, with the assumptions as notes
    assert "Top customers" in answer_prompts[0]
    assert "Assumed: Ranked by revenue" in answer_prompts[0]


def test_vague_question_stops_to_ask(fake_llm, fake_rewrite):
    fake_rewrite({"status": "needs_clarification",
                  "clarification_question": "What would you like to see?",
                  "options": ["All customers", "All orders"]})
    fake_llm(["SELECT 1"])  # must never be used

    state = run("Show me everything")

    assert state["status"] == "needs_clarification"
    assert state["clarification_question"] == "What would you like to see?"
    assert state["clarification_options"] == ["All customers", "All orders"]
    assert state["answer"] == "What would you like to see?"
    # entities ran in parallel with the rewriter, but no SQL was ever generated
    assert "sql" not in state and "result" not in state


def test_ambiguous_value_stops_to_ask(fake_llm, fake_entities):
    fake_entities(("board", "products.product_name", "product"))
    fake_llm(["SELECT 1"])  # must never be used

    state = run("show orders for board")

    assert state["status"] == "needs_clarification"
    assert "'board'" in state["clarification_question"]
    assert set(state["clarification_options"]) == {"Keyboard", "Mechanical Keyboard", "All of them"}
    assert "sql" not in state


def test_answering_a_clarification_continues(monkeypatch, fake_llm, fake_entities):
    rewriter_prompts = []
    from app.agents import query_rewriter
    monkeypatch.setattr(query_rewriter, "llm", recording_llm(
        '{"status": "rewritten", "rewritten_question": "show orders for Keyboard", '
        '"assumptions": [], "clarification_question": null, "options": []}', rewriter_prompts))
    # even if extraction still sees an ambiguous value, the agent must not ask twice
    fake_entities(("board", "products.product_name", "product"))
    fake_llm(["SELECT order_id FROM orders"])

    state = run("show orders for board", clarification={
        "question": "By 'board', did you mean Keyboard or Mechanical Keyboard?",
        "answer": "Keyboard",
    })

    assert state["status"] == "success"
    assert state["rewritten_question"] == "show orders for Keyboard"
    assert "The user answered: Keyboard" in rewriter_prompts[0]


def test_rewriting_can_be_disabled(monkeypatch, fake_llm, fake_rewrite):
    monkeypatch.setenv("REWRITE_ENABLED", "false")
    fake_rewrite({"status": "needs_clarification",  # would stop the run if called
                  "clarification_question": "?", "options": ["a", "b"]})
    fake_llm(["SELECT 1 AS one"])

    state = run("Show me everything")

    assert state["status"] == "success"
    assert state["rewritten_question"] == "Show me everything"


# --- Parallel rewrite + entity resolution ---

def test_rewrite_and_entities_run_in_parallel(monkeypatch, fake_llm):
    """Each step takes 0.4 s; in parallel the pair takes ~0.4 s, not ~0.8 s."""
    import time as _time

    from app.agents import entity_extractor, query_rewriter
    from app.agents.entity_extractor import EntityExtraction

    def slow_rewrite(_prompt):
        _time.sleep(0.4)
        return AIMessage(content='{"status": "clear", "rewritten_question": "", '
                                 '"assumptions": [], "clarification_question": null, "options": []}')

    def slow_extract(_prompt):
        _time.sleep(0.4)
        return EntityExtraction(entities=[])

    monkeypatch.setattr(query_rewriter, "llm", RunnableLambda(slow_rewrite))
    monkeypatch.setattr(entity_extractor, "structured_llm", RunnableLambda(slow_extract))
    fake_llm(["SELECT 1 AS one"])

    start = _time.perf_counter()
    state = run("How many products are there?")
    elapsed = _time.perf_counter() - start

    assert state["status"] == "success"
    assert elapsed < 0.7, f"took {elapsed:.2f}s: steps ran one after another"


def test_entities_not_resolved_twice_when_question_unchanged(monkeypatch, fake_llm, fake_entities):
    from app.agents import entity_resolver
    calls = []
    original = entity_resolver.resolve_entities
    monkeypatch.setattr(entity_resolver, "resolve_entities",
                        lambda q, s: calls.append(q) or original(q, s))
    fake_entities(("tablets", "products.product_name", "product"))
    fake_llm(["SELECT 1 AS one"])

    run("How many tablets were sold?")   # rewriter (conftest default) says "clear"

    assert calls == ["How many tablets were sold?"]


def test_entities_re_resolved_on_rewritten_question(monkeypatch, fake_llm, fake_rewrite):
    from app.agents import entity_resolver
    calls = []
    original = entity_resolver.resolve_entities
    monkeypatch.setattr(entity_resolver, "resolve_entities",
                        lambda q, s: calls.append(q) or original(q, s))
    fake_rewrite({"status": "rewritten", "rewritten_question": "Top 5 customers by revenue"})
    fake_llm(["SELECT 1 AS one"])

    run("top customers")

    # 1st: original question (in parallel); 2nd: the rewritten wording (in combine)
    assert calls == ["top customers", "Top 5 customers by revenue"]


def test_both_branches_wanting_to_ask_does_not_crash(fake_llm, fake_entities, fake_rewrite):
    # rewriter asks AND an entity is ambiguous: parallel nodes must not both write `status`
    fake_rewrite({"status": "needs_clarification",
                  "clarification_question": "What data?", "options": ["Orders", "Products"]})
    fake_entities(("board", "products.product_name", "product"))
    fake_llm(["SELECT 1"])

    state = run("show me board stuff")

    assert state["status"] == "needs_clarification"
    assert state["clarification_question"] == "What data?"   # the rewriter's question wins
