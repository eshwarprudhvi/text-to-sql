"""Shared test fixtures.

Two LLM steps run on every question (query rewriting and entity extraction).
They are stubbed here for every test, so no test calls Groq by accident.

The rate limiter is switched off for every test: it needs Redis, and tests send
many questions from the same address. A test that wants the real limiter
removes the override: app.dependency_overrides.pop(rate_limit).
"""

import json

import pytest
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda

from app.agents import entity_extractor, query_rewriter
from app.agents.entity_extractor import EntityExtraction, ExtractedEntity
from app.core.rate_limit import rate_limit
from app.main import app

CLEAR = {"status": "clear", "rewritten_question": "", "assumptions": [],
         "clarification_question": None, "options": []}


def _replying(*replies: dict):
    """Fake chat model returning the given dicts as JSON, in order (last one repeats)."""
    queue = list(replies)

    def _invoke(_prompt):
        reply = queue.pop(0) if len(queue) > 1 else queue[0]
        return AIMessage(content=json.dumps(reply))

    return RunnableLambda(_invoke)


@pytest.fixture(autouse=True)
def no_rate_limit():
    app.dependency_overrides[rate_limit] = lambda: None
    yield
    app.dependency_overrides.pop(rate_limit, None)


@pytest.fixture(autouse=True)
def no_real_llm_preprocessing(monkeypatch):
    """Every test: the rewriter says "clear" and extraction finds no entities."""
    monkeypatch.setattr(query_rewriter, "llm", _replying(CLEAR))
    monkeypatch.setattr(
        entity_extractor, "structured_llm",
        RunnableLambda(lambda _prompt: EntityExtraction(entities=[])),
    )


@pytest.fixture
def fake_entities(monkeypatch):
    """Make entity extraction return the given (value, attribute, type) tuples."""

    def _set(*entities: tuple[str, str, str]):
        result = EntityExtraction(entities=[
            ExtractedEntity(value=v, attribute=a, entity_type=t) for v, a, t in entities
        ])
        monkeypatch.setattr(
            entity_extractor, "structured_llm", RunnableLambda(lambda _prompt: result)
        )

    return _set


@pytest.fixture
def fake_rewrite(monkeypatch):
    """Script the rewriter's replies, one dict per call (missing keys default to CLEAR)."""

    def _set(*replies: dict):
        monkeypatch.setattr(query_rewriter, "llm", _replying(*[{**CLEAR, **r} for r in replies]))

    return _set
