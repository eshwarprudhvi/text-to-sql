
import logging
import os

from fastapi import HTTPException, Request
from redis.exceptions import RedisError

from app.database.redis_client import get_redis

logger = logging.getLogger(__name__)

RATE_LIMIT = int(os.getenv("RATE_LIMIT_REQUESTS", "10"))
WINDOW_SECONDS = int(os.getenv("RATE_LIMIT_WINDOW_SECONDS", "60"))

# Runs inside Redis as one atomic step, so two simultaneous requests can't both
# read the same counter. Returns {count, seconds_until_the_counter_resets}.
_COUNT_SCRIPT = """
local count = redis.call("INCR", KEYS[1])
local ttl = redis.call("TTL", KEYS[1])
if ttl < 0 then
    -- new key (or one that somehow lost its expiry): start the window now
    redis.call("EXPIRE", KEYS[1], ARGV[1])
    ttl = tonumber(ARGV[1])
end
return {count, ttl}
"""

_UNAVAILABLE = "Request service temporarily unavailable."


def rate_limit(request: Request) -> None:
    """FastAPI dependency: raises 429 when the client is over its limit."""
    client_ip = request.client.host if request.client else "unknown"
    key = f"text2sql:rate_limit:{client_ip}"

    redis_client = get_redis()
    if redis_client is None:
        raise HTTPException(status_code=503, detail=_UNAVAILABLE)

    try:
        count, ttl = redis_client.eval(_COUNT_SCRIPT, 1, key, WINDOW_SECONDS)
    except RedisError:
        logger.exception("Redis rate limiter unavailable")
        raise HTTPException(status_code=503, detail=_UNAVAILABLE) from None

    if count > RATE_LIMIT:
        retry_after = max(int(ttl), 1)
        logger.warning("Rate limit exceeded: ip=%s count=%s limit=%s", client_ip, count, RATE_LIMIT)
        raise HTTPException(
            status_code=429,
            detail=f"Rate limit exceeded. Please try again in {retry_after} seconds.",
            headers={"Retry-After": str(retry_after)},
        )
