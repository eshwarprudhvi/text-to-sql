"""Tests for logging: node timing, request timing middleware, request ids.

LLMs are scripted (no Groq calls); SQL runs on the real read-only database.

Run:  uv run pytest tests/core/test_logging.py -v
"""

import logging

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from app.agents import answer_generator, sql_generator
from app.core.logging_config import RequestIdFilter
from app.core.timing import track_time
from app.main import app

client = TestClient(app)


@pytest.fixture
def logs(caplog):
    """Capture INFO+ logs, with the request id added the same way as in production."""
    caplog.set_level(logging.INFO)
    caplog.handler.addFilter(RequestIdFilter())
    return caplog


@pytest.fixture
def fake_llm(monkeypatch):
    monkeypatch.setattr(sql_generator, "llm", FakeListChatModel(responses=["SELECT 1 AS one"]))
    monkeypatch.setattr(answer_generator, "llm", FakeListChatModel(responses=["ok"]))


def messages(caplog, logger_name: str) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == logger_name]


# --- track_time ---

def test_track_time_logs_duration(logs):
    @track_time("my_node")
    def node(state):
        return {"x": 1}

    assert node({}) == {"x": 1}

    [line] = messages(logs, "app.core.timing")
    assert line.startswith("node=my_node duration_ms=")


def test_track_time_logs_failure_and_reraises(logs):
    @track_time("broken_node")
    def node(state):
        raise ValueError("boom")

    with pytest.raises(ValueError):
        node({})

    [record] = [r for r in logs.records if r.name == "app.core.timing"]
    assert record.levelno == logging.ERROR
    assert "node=broken_node failed" in record.getMessage()


def test_track_time_keeps_function_name():
    @track_time("n")
    def generate_sql(state):
        return {}

    assert generate_sql.__name__ == "generate_sql"


# --- request middleware ---

def test_request_is_logged_with_status_and_duration(logs):
    client.get("/schema")

    [line] = [m for m in messages(logs, "app.main") if m.startswith("GET /schema")]
    assert "status=200" in line and "duration_ms=" in line


def test_health_checks_are_not_logged_at_info(logs):
    client.get("/health")

    assert not any(m.startswith("GET /health") for m in messages(logs, "app.main"))


def test_response_has_request_id_header():
    response = client.get("/schema")

    assert len(response.headers["X-Request-ID"]) == 8


def test_safe_incoming_request_id_is_reused():
    response = client.get("/schema", headers={"X-Request-ID": "abc-123"})

    assert response.headers["X-Request-ID"] == "abc-123"


def test_unsafe_incoming_request_id_is_replaced():
    response = client.get("/schema", headers={"X-Request-ID": "x\nFAKE LOG LINE"})

    assert response.headers["X-Request-ID"] != "x\nFAKE LOG LINE"
    assert "\n" not in response.headers["X-Request-ID"]


# --- whole question ---

def test_node_logs_carry_the_request_id(logs, fake_llm):
    """The id is set in the middleware; nodes run in worker threads. It must still arrive."""
    client.post("/query", json={"question": "How many products?"},
                headers={"X-Request-ID": "trace-42"})

    node_records = [r for r in logs.records if r.name == "app.core.timing"]
    nodes = {r.getMessage().split()[0] for r in node_records}

    assert {"node=load_schema", "node=generate_sql", "node=execute_sql",
            "node=generate_answer"} <= nodes
    assert {r.request_id for r in node_records} == {"trace-42"}


def test_agent_outcome_logged_without_question_text(logs, fake_llm):
    client.post("/query", json={"question": "SECRET-QUESTION-TEXT"})

    outcome = [m for m in messages(logs, "app.main") if m.startswith("agent ")]
    assert outcome and "status=success" in outcome[0]
    assert all("SECRET-QUESTION-TEXT" not in r.getMessage() for r in logs.records)


def test_failed_agent_run_is_a_warning(logs, monkeypatch):
    monkeypatch.setattr(sql_generator, "llm",
                        FakeListChatModel(responses=["SELECT salary FROM customers"]))

    client.post("/query", json={"question": "salaries"})

    [record] = [r for r in logs.records if r.getMessage().startswith("agent status=failed")]
    assert record.levelno == logging.WARNING
    assert any("SQL execution failed" in r.getMessage() for r in logs.records)
