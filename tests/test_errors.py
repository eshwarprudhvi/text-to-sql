"""Tests for global exception handling (app/core/errors.py + middleware in app/main.py).

No LLM or database calls are made: failures are injected with monkeypatch.

Run:  uv run pytest tests/test_errors.py -v
"""

import logging

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

import app.main as main_module
from app.main import app

client = TestClient(app)
FRONTEND = "http://localhost:5173"


def boom(*args, **kwargs):
    raise RuntimeError("secret-internal-detail host=10.0.0.5 password=hunter2")


# --- unexpected errors -> generic 500 ---

def test_unexpected_error_returns_generic_500(monkeypatch):
    monkeypatch.setattr(main_module, "run_agent", boom)

    response = client.post("/query", json={"question": "anything"})
    body = response.json()

    assert response.status_code == 500
    assert body["detail"] == "Internal server error. Please try again later."
    assert "secret" not in response.text and "hunter2" not in response.text
    assert body["request_id"] == response.headers["X-Request-ID"]


def test_unexpected_error_is_logged_with_traceback(monkeypatch, caplog):
    monkeypatch.setattr(main_module, "run_agent", boom)
    caplog.set_level(logging.ERROR)

    client.post("/query", json={"question": "anything"})

    [record] = [r for r in caplog.records if r.getMessage().startswith("Unhandled exception")]
    assert record.exc_info is not None
    assert "secret-internal-detail" in str(record.exc_info[1])   # in the log, not the response


def test_500_still_has_cors_headers(monkeypatch):
    """Otherwise the browser shows a CORS error instead of the real 500."""
    monkeypatch.setattr(main_module, "run_agent", boom)

    response = client.post("/query", json={"question": "anything"}, headers={"Origin": FRONTEND})

    assert response.status_code == 500
    assert response.headers["access-control-allow-origin"] == FRONTEND
    assert "x-request-id" in response.headers["access-control-expose-headers"].lower()


# --- database down -> 503 ---

def test_database_connection_error_returns_503(monkeypatch):
    def db_down(*args, **kwargs):
        raise OperationalError("SELECT 1", {}, Exception("could not connect to 10.0.0.5 password=hunter2"))

    monkeypatch.setattr(main_module.schema_cache, "get_schema", db_down)

    response = client.get("/schema")

    assert response.status_code == 503
    assert response.json()["detail"] == "The database is temporarily unavailable. Please try again later."
    assert "hunter2" not in response.text and "10.0.0.5" not in response.text


def test_health_does_not_leak_error_details(monkeypatch):
    class BrokenEngine:
        def connect(self):
            raise ConnectionError("could not connect to server at 10.0.0.5")

    monkeypatch.setattr(main_module, "readonly_engine", BrokenEngine())

    response = client.get("/health")

    assert response.status_code == 503
    assert response.json()["detail"] == "Database unavailable"
    assert "10.0.0.5" not in response.text


# --- caller errors keep their status and the same shape ---

def test_unknown_route_is_404_with_same_shape():
    response = client.get("/no-such-page")

    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found", "request_id": response.headers["X-Request-ID"]}


def test_wrong_method_is_405_and_keeps_allow_header():
    response = client.post("/health")

    assert response.status_code == 405
    assert "GET" in response.headers["allow"]
    assert set(response.json()) == {"detail", "request_id"}


def test_validation_error_is_422_without_echoing_input():
    response = client.post("/query", json={"question": ""})
    body = response.json()

    assert response.status_code == 422
    assert body["request_id"] == response.headers["X-Request-ID"]
    [problem] = body["detail"]
    assert problem["loc"] == ["body", "question"]
    assert problem["msg"]                      # the frontend shows this text
    assert set(problem) == {"loc", "msg", "type"}


def test_missing_body_is_422():
    assert client.post("/query", json={}).status_code == 422


@pytest.mark.parametrize("path", ["/", "/schema"])
def test_success_responses_are_unchanged(path):
    response = client.get(path)

    assert response.status_code == 200
    assert "request_id" not in response.json()
