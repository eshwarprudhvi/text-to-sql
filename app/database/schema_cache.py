"""Schema cache: read the database schema from Redis instead of PostgreSQL.

Reading the schema from PostgreSQL runs several catalog queries per table.
The schema rarely changes, so we read it once, store it in Redis, and reuse it.

    get_schema()         same result as app.database.schema.get_schema()
    get_schema_text()    same result as app.database.schema.get_schema_text()
    refresh_schema()     re-read from PostgreSQL and overwrite the cache
    clear_schema_cache() delete the cached copy

Flow of get_schema():

    Redis has it?  --yes-->  return it                      (cache HIT)
         | no
         v
    read from PostgreSQL, store in Redis with a TTL, return  (cache MISS)

    Redis down?  -> read from PostgreSQL, exactly like before (no cache)
"""

import json
import logging
import os
from typing import Any

import redis

from app.database import schema as db_schema
from app.database.connection import get_engine
from app.database.redis_client import get_redis

logger = logging.getLogger(__name__)

# How long a cached schema lives before it is re-read from PostgreSQL.
# After a migration (new table/column), call refresh_schema() to update at once.
SCHEMA_CACHE_TTL = int(os.getenv("SCHEMA_CACHE_TTL", "3600"))  # seconds

# Bump this if the cached format ever changes, so old entries are ignored.
CACHE_VERSION = "v1"


def _cache_key(schema: str) -> str:
    """One key per database + Postgres schema, e.g.

    text2sql:schema:v1:localhost:5432:postgres:public

    Including the database means switching DATABASE_URL never serves the
    schema of a different database.
    """
    url = get_engine().url
    return f"text2sql:schema:{CACHE_VERSION}:{url.host}:{url.port}:{url.database}:{schema}"


def _read_cache(schema: str) -> dict[str, Any] | None:
    r = get_redis()
    if r is None:
        return None
    try:
        cached = r.get(_cache_key(schema))
    except redis.RedisError as error:
        logger.warning("Schema cache read failed: %s", error)
        return None
    return json.loads(cached) if cached else None


def _write_cache(schema: str, tables: dict[str, Any]) -> None:
    r = get_redis()
    if r is None:
        return
    try:
        # ex=TTL: Redis deletes the key automatically after TTL seconds
        r.set(_cache_key(schema), json.dumps(tables), ex=SCHEMA_CACHE_TTL)
    except redis.RedisError as error:
        logger.warning("Schema cache write failed: %s", error)


def get_schema(schema: str = "public") -> dict[str, dict[str, Any]]:
    """Return the schema dict, from Redis if cached, else from PostgreSQL."""
    tables = _read_cache(schema)
    if tables is not None:
        return tables                          # cache HIT

    tables = db_schema.get_schema(schema)      # cache MISS: read the database
    _write_cache(schema, tables)
    return tables


def get_schema_text(schema: str = "public") -> str:
    """Return the schema as prompt text (built from the cached dict)."""
    return db_schema.format_schema_text(get_schema(schema))


def refresh_schema(schema: str = "public") -> dict[str, dict[str, Any]]:
    """Always re-read from PostgreSQL and overwrite the cache (e.g. after a migration)."""
    tables = db_schema.get_schema(schema)
    _write_cache(schema, tables)
    return tables


def clear_schema_cache(schema: str = "public") -> None:
    r = get_redis()
    if r is not None:
        r.delete(_cache_key(schema))


if __name__ == "__main__":
    import time

    def timed(label, fn, runs=5):
        times = []
        for _ in range(runs):
            start = time.perf_counter()
            fn()
            times.append((time.perf_counter() - start) * 1000)
        print(f"{label:<38} avg {sum(times) / runs:7.2f} ms   (min {min(times):.2f}, max {max(times):.2f})")

    key = _cache_key("public")
    print("Cache key:", key)
    print("TTL setting:", SCHEMA_CACHE_TTL, "seconds\n")

    clear_schema_cache()
    start = time.perf_counter()
    get_schema()
    print(f"1st call (MISS: Postgres + store)       {(time.perf_counter() - start) * 1000:7.2f} ms")

    r = get_redis()
    print(f"Stored in Redis: {len(r.get(key)):,} bytes, expires in {r.ttl(key)} s\n")

    timed("PostgreSQL every time (old way)", lambda: db_schema.get_schema())
    timed("Redis cache (HIT)", lambda: get_schema())

    same = get_schema_text() == db_schema.get_schema_text()
    print("\nCached text identical to Postgres text:", same)
