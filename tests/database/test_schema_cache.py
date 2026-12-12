"""Tests for app/database/schema_cache.py.

Uses the real Redis (skipped if it isn't running) under a separate test key,
so the app's real cached schema is never touched.

Run:  uv run pytest tests/database/test_schema_cache.py -v
"""

import json

import pytest

from app.database import schema as db_schema
from app.database import schema_cache
from app.database.redis_client import get_redis

TEST_KEY = "text2sql:test:schema_cache"


@pytest.fixture
def redis_client(monkeypatch):
    r = get_redis()
    if r is None:
        pytest.skip("Redis is not running")
    monkeypatch.setattr(schema_cache, "_cache_key", lambda schema: f"{TEST_KEY}:{schema}")
    r.delete(f"{TEST_KEY}:public")
    yield r
    r.delete(f"{TEST_KEY}:public")


@pytest.fixture
def count_db_reads(monkeypatch):
    """Count how often the real PostgreSQL schema reader is called."""
    calls = []
    original = db_schema.get_schema
    monkeypatch.setattr(db_schema, "get_schema", lambda s="public": calls.append(s) or original(s))
    return calls


def test_first_call_reads_db_and_stores_in_redis(redis_client, count_db_reads):
    tables = schema_cache.get_schema()

    assert len(count_db_reads) == 1                      # MISS: went to Postgres
    assert {"customers", "orders", "products"} <= set(tables)
    assert json.loads(redis_client.get(f"{TEST_KEY}:public")) == tables


def test_second_call_uses_redis_not_db(redis_client, count_db_reads):
    first = schema_cache.get_schema()
    second = schema_cache.get_schema()

    assert len(count_db_reads) == 1                      # only the first call hit Postgres
    assert second == first


def test_cached_entry_has_ttl(redis_client):
    schema_cache.get_schema()

    ttl = redis_client.ttl(f"{TEST_KEY}:public")
    assert 0 < ttl <= schema_cache.SCHEMA_CACHE_TTL


def test_text_matches_uncached_version(redis_client):
    assert schema_cache.get_schema_text() == db_schema.get_schema_text()


def test_refresh_always_rereads_db(redis_client, count_db_reads):
    schema_cache.get_schema()
    schema_cache.refresh_schema()

    assert len(count_db_reads) == 2


def test_clear_removes_entry(redis_client):
    schema_cache.get_schema()
    schema_cache.clear_schema_cache()

    assert redis_client.get(f"{TEST_KEY}:public") is None


def test_falls_back_to_db_when_redis_is_down(monkeypatch, count_db_reads):
    monkeypatch.setattr(schema_cache, "get_redis", lambda: None)

    tables = schema_cache.get_schema()
    schema_cache.get_schema()

    assert {"customers", "orders", "products"} <= set(tables)
    assert len(count_db_reads) == 2                      # no cache: Postgres each time


def test_cache_key_includes_database():
    key = schema_cache._cache_key("public")

    assert key.startswith(f"text2sql:schema:{schema_cache.CACHE_VERSION}:")
    assert key.endswith(":public")
