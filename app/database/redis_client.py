"""Shared Redis connection.

Redis is only a cache in this app: if it is down, callers fall back to
PostgreSQL. So get_redis() returns None instead of raising when Redis
can't be reached.
"""

import logging
import os
from functools import lru_cache

import redis
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")


@lru_cache
def _client() -> redis.Redis:
    """Create the client once per process. It keeps a pool of connections."""
    return redis.Redis.from_url(
        REDIS_URL,
        decode_responses=True,     # return str instead of bytes
        socket_connect_timeout=1,  # give up quickly if Redis is down...
        socket_timeout=1,          # ...so a dead cache never slows a request
    )


def get_redis() -> redis.Redis | None:
    """Return a working Redis client, or None if Redis is unreachable."""
    client = _client()
    try:
        client.ping()
        return client
    except redis.RedisError as error:
        logger.warning("Redis unavailable at %s: %s", REDIS_URL, error)
        return None


if __name__ == "__main__":
    r = get_redis()
    if r is None:
        print(f"Could not connect to Redis at {REDIS_URL}")
    else:
        print(f"Connected to Redis at {REDIS_URL}")
        print("PING ->", r.ping())
        r.set("text2sql:hello", "world", ex=10)   # ex=10: delete after 10 seconds
        print("GET text2sql:hello ->", r.get("text2sql:hello"))
        print("TTL text2sql:hello ->", r.ttl("text2sql:hello"), "seconds left")
