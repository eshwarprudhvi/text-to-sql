"""Tests for the FastAPI app (app/main.py).

The LLM is replaced with scripted replies (no Groq calls); SQL still runs
against the real read-only database.

Run:  uv run pytest tests/test_api.py -v
"""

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


def test_root():
    response = client.get("/")
    assert response.status_code == 200
    assert "running" in response.json()["message"]


def test_health():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "connected"}


def test_schema():
    response = client.get("/schema")
    body = response.json()

    assert response.status_code == 200
    assert {"customers", "orders", "products"} <= set(body["tables"])
    assert "customers(" in body["schema_text"]


def test_startup_warms_schema_cache(monkeypatch):
    import app.main as main_module

    calls = []
    monkeypatch.setattr(main_module.schema_cache, "refresh_schema",
                        lambda: calls.append(1) or {"customers": {}})

    # `with` runs FastAPI's lifespan (startup + shutdown); plain TestClient(app) doesn't
    with TestClient(app):
        pass

    assert calls == [1]


def test_startup_survives_database_failure(monkeypatch):
    import app.main as main_module

    def broken():
        raise ConnectionError("database down")

    monkeypatch.setattr(main_module.schema_cache, "refresh_schema", broken)

    with TestClient(app) as c:          # must not raise
        assert c.get("/").status_code == 200


def test_schema_refresh_endpoint():
    response = client.post("/schema/refresh")
    body = response.json()

    assert response.status_code == 200
    assert {"customers", "orders", "products"} <= set(body["tables"])
    assert "customers(" in body["schema_text"]


def test_query_success(fake_llm):
    fake_llm(
        ["SELECT product_name, price FROM products ORDER BY product_id"],
        answer="Here are the products.",
    )

    response = client.post("/query", json={"question": "List all products"})
    body = response.json()

    assert response.status_code == 200
    assert body["status"] == "success"
    assert body["is_valid"] is True
    assert body["columns"] == ["product_name", "price"]
    assert body["row_count"] == len(body["rows"]) > 0
    assert body["answer"] == "Here are the products."


def test_query_returns_resolved_entities(fake_llm, fake_entities):
    fake_entities(("tablets", "products.product_name", "product"))
    fake_llm(["SELECT product_name FROM products WHERE product_name = 'Tablet'"])

    body = client.post("/query", json={"question": "show tablets"}).json()

    assert body["entities"] == [{
        "value": "tablets",
        "entity_type": "product",
        "status": "resolved",
        "match_type": "plural",
        "matches": [{"value": "Tablet", "attribute": "products.product_name"}],
        "message": "'tablets' -> 'Tablet' (plural match).",
    }]


def test_clarification_round_trip(fake_llm, fake_entities, fake_rewrite):
    # 1st call: "board" matches two products -> the API asks which one
    fake_entities(("board", "products.product_name", "product"))
    first = client.post("/query", json={"question": "orders for board"})
    body = first.json()

    assert first.status_code == 200
    assert body["status"] == "needs_clarification"
    assert body["sql"] is None
    assert body["answer"] == body["clarification"]["question"]
    assert "Keyboard" in body["clarification"]["options"]

    # 2nd call: same question + the user's answer -> a normal answer
    fake_rewrite({"status": "rewritten", "rewritten_question": "orders for Keyboard",
                  "assumptions": ["You chose Keyboard"]})
    fake_llm(["SELECT order_id FROM orders"], answer="Here are the Keyboard orders.")
    second = client.post("/query", json={
        "question": "orders for board",
        "clarification": {"question": body["clarification"]["question"], "answer": "Keyboard"},
    }).json()

    assert second["status"] == "success"
    assert second["clarification"] is None
    assert second["rewritten_question"] == "orders for Keyboard"
    assert second["assumptions"] == ["You chose Keyboard"]
    assert second["answer"] == "Here are the Keyboard orders."


def test_rewritten_question_omitted_when_unchanged(fake_llm):
    fake_llm(["SELECT 1 AS one"])

    body = client.post("/query", json={"question": "List all products"}).json()

    assert body["rewritten_question"] is None
    assert body["assumptions"] == []


def test_clarification_answer_must_not_be_empty():
    response = client.post("/query", json={
        "question": "orders for board",
        "clarification": {"question": "Which?", "answer": ""},
    })
    assert response.status_code == 422


def test_query_unanswerable(fake_llm):
    fake_llm(["CANNOT_ANSWER: I can only answer questions about this database."])

    response = client.post("/query", json={"question": "What's the weather?"})
    body = response.json()

    assert response.status_code == 200
    assert body["status"] == "unanswerable"
    assert body["sql"] is None
    assert body["rows"] == []


def test_query_empty_question_rejected():
    response = client.post("/query", json={"question": ""})
    assert response.status_code == 422


def test_query_missing_question_rejected():
    response = client.post("/query", json={})
    assert response.status_code == 422


# --- CORS ---

FRONTEND = "http://localhost:5173"


def test_cors_allows_frontend_origin():
    response = client.get("/health", headers={"Origin": FRONTEND})
    assert response.headers["access-control-allow-origin"] == FRONTEND


def test_cors_blocks_unknown_origin():
    response = client.get("/health", headers={"Origin": "https://evil.example.com"})
    assert "access-control-allow-origin" not in response.headers


def test_cors_preflight_for_post_query():
    response = client.options(
        "/query",
        headers={
            "Origin": FRONTEND,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == FRONTEND
    assert "POST" in response.headers["access-control-allow-methods"]
