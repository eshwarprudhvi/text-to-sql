"""Tests for POST /query/stream (Server-Sent Events).

LLMs are scripted (no Groq calls); SQL runs on the real read-only database.
FakeListChatModel streams its reply one character at a time, so the answer
arrives as many `token` events, like a real model.

Run:  uv run pytest tests/test_api_stream.py -v
"""

import json

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from app.agents import answer_generator, sql_generator
from app.main import app

client = TestClient(app)


@pytest.fixture
def fake_llm(monkeypatch):
    def _set(sql_replies: list[str], answer: str = "FAKE ANSWER"):
        monkeypatch.setattr(sql_generator, "llm", FakeListChatModel(responses=sql_replies))
        monkeypatch.setattr(answer_generator, "llm", FakeListChatModel(responses=[answer]))

    return _set


def stream(payload: dict) -> list[tuple[str, dict]]:
    """POST to /query/stream and parse the SSE body into (event, data) pairs."""
    with client.stream("POST", "/query/stream", json=payload) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        body = "".join(response.iter_text())

    events = []
    for block in body.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        events.append((lines["event"], json.loads(lines["data"])))
    return events


def test_stream_order_and_content(fake_llm):
    fake_llm(["SELECT product_name, price FROM products ORDER BY product_id LIMIT 3"],
             answer="Here are three products.")

    events = stream({"question": "List three products"})
    names = [e for e, _ in events]

    # progress first, results before the answer text, done last
    assert names[0] == "progress"
    assert names[-1] == "done"
    assert names.index("result") < names.index("token")
    assert names.count("result") == 1

    result = dict(events)["result"]
    assert result["columns"] == ["product_name", "price"]
    assert result["row_count"] == 3
    assert result["sql"].startswith("SELECT product_name")

    # the streamed tokens add up to the final answer
    tokens = "".join(d["text"] for e, d in events if e == "token")
    done = events[-1][1]
    assert tokens == "Here are three products."
    assert done["answer"] == tokens
    assert done["status"] == "success"


def test_progress_labels(fake_llm):
    fake_llm(["SELECT 1 AS one"])

    steps = [d["step"] for e, d in stream({"question": "anything"}) if e == "progress"]

    assert steps[0] == "load_schema"
    assert {"rewrite_question", "resolve_entities"} <= set(steps)       # the parallel pair
    assert steps.index("generate_sql") < steps.index("execute_sql") < steps.index("generate_answer")


def test_only_answer_tokens_are_streamed(fake_llm):
    # the SQL model also "streams", but its tokens must never reach the user
    fake_llm(["SELECT 1 AS one"], answer="ok")

    tokens = "".join(d["text"] for e, d in stream({"question": "q"}) if e == "token")

    assert tokens == "ok"
    assert "SELECT" not in tokens


def test_done_matches_query_endpoint(fake_llm):
    fake_llm(["SELECT 1 AS one"], answer="same")
    done = stream({"question": "q"})[-1][1]

    fake_llm(["SELECT 1 AS one"], answer="same")
    regular = client.post("/query", json={"question": "q"}).json()

    assert done == regular


def test_clarification_streams_no_tokens(fake_llm, fake_entities):
    fake_entities(("board", "products.product_name", "product"))
    fake_llm(["SELECT 1"])

    events = stream({"question": "orders for board"})
    names = [e for e, _ in events]

    assert "token" not in names and "result" not in names
    done = events[-1][1]
    assert done["status"] == "needs_clarification"
    assert "Keyboard" in done["clarification"]["options"]


def test_failure_ends_with_done_error(monkeypatch):
    from app.graph import run_agent as run_agent_module

    class Broken:
        def stream(self, *args, **kwargs):
            raise ConnectionError("Groq unreachable")

    monkeypatch.setattr(run_agent_module, "workflow", Broken())

    events = stream({"question": "anything"})

    assert [e for e, _ in events] == ["done"]
    assert events[0][1]["status"] == "error"
    assert "Groq unreachable" in events[0][1]["answer"]


def test_empty_question_rejected():
    response = client.post("/query/stream", json={"question": ""})
    assert response.status_code == 422
