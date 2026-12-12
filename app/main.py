

import json
import logging
import os
import re
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from typing import Any, Literal

from dotenv import load_dotenv

load_dotenv()

from app.core.logging_config import request_id_var, setup_logging  # noqa: E402

setup_logging()   # before the other imports, so their loggers use this format

from fastapi import Depends, FastAPI, HTTPException, Request  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from fastapi.responses import StreamingResponse  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.core.errors import register_exception_handlers, unhandled_error_response  # noqa: E402
from app.core.rate_limit import rate_limit  # noqa: E402
from app.database import schema_cache  # noqa: E402
from app.database.readonly_connection import readonly_engine  # noqa: E402
from app.database.redis_client import get_redis  # noqa: E402
from app.graph.run_agent import run_agent, stream_agent  # noqa: E402

logger = logging.getLogger(__name__)


def warm_schema_cache() -> None:
    """Read the schema from PostgreSQL and store it in Redis.

    Runs once at startup, so the first question doesn't pay for it. Always
    re-reads (refresh, not get) so a restart picks up database changes.
    Never stops the server: if the database is down, the app starts anyway
    and /health reports the problem.
    """
    start = time.perf_counter()
    try:
        tables = schema_cache.refresh_schema()
    except Exception as error:
        logger.warning("Schema warm-up failed (will retry on first request): %s", error)
        return

    elapsed = (time.perf_counter() - start) * 1000
    where = "cached in Redis" if get_redis() else "Redis unavailable, NOT cached"
    logger.info("Schema loaded: %d tables in %.0f ms (%s)", len(tables), elapsed, where)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # --- code before `yield` runs once when the server starts ---
    warm_schema_cache()
    yield
    # --- code after `yield` runs once when the server shuts down (nothing yet) ---


app = FastAPI(
    title="Text-to-SQL Agent",
    description="Ask questions about your PostgreSQL data in plain English.",
    version="0.1.0",
    lifespan=lifespan,
)

# Frontend origins allowed to call the API from the browser.
# Override with CORS_ORIGINS in .env (comma-separated), e.g.
#   CORS_ORIGINS=https://myapp.example.com,http://localhost:5173
DEFAULT_CORS_ORIGINS = (
    "http://localhost:5173,http://127.0.0.1:5173,"   # vite dev
    "http://localhost:4173,http://127.0.0.1:4173"    # vite preview
)
CORS_ORIGINS = [
    origin.strip()
    for origin in os.getenv("CORS_ORIGINS", DEFAULT_CORS_ORIGINS).split(",")
    if origin.strip()
]

register_exception_handlers(app)   # 404/405/422/503 -> {"detail", "request_id"}


# A caller may send its own X-Request-ID (e.g. a proxy); accept only safe values
# so nobody can inject fake log lines through the header.
_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9\-]{1,64}$")

# Docker calls /health every 30 s; log it at DEBUG so it doesn't flood the logs
_QUIET_PATHS = {"/health"}


@app.middleware("http")
async def request_timing_middleware(request: Request, call_next):
    """Log method, path, status and duration of every request, with a request id."""
    incoming = request.headers.get("X-Request-ID", "")
    request_id = incoming if _SAFE_REQUEST_ID.match(incoming) else uuid.uuid4().hex[:8]
    token = request_id_var.set(request_id)

    start = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        # Global catch-all for any bug nothing else handled. The traceback goes
        # to the log (with this request's id); the caller gets a generic 500.
        # It is done HERE, not in an `Exception` handler, because that kind of
        # handler runs outside the CORS middleware, so the browser would
        # report a confusing CORS error instead of the real one.
        logger.exception("Unhandled exception in %s %s", request.method, request.url.path)
        response = unhandled_error_response()
    finally:
        request_id_var.reset(token)

    duration = (time.perf_counter() - start) * 1000
    level = logging.DEBUG if request.url.path in _QUIET_PATHS else logging.INFO
    # For /query/stream this is time-to-first-byte; the full duration is logged
    # when the stream ends (see query_stream).
    logger.log(
        level, "%s %s | status=%s | duration_ms=%.2f",
        request.method, request.url.path, response.status_code, duration,
        extra={"request_id": request_id},
    )
    response.headers["X-Request-ID"] = request_id
    return response


# Added AFTER the middleware above, which makes it the outermost layer: every
# response, including error responses, passes through it and gets CORS headers.
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
    expose_headers=["X-Request-ID"],   # lets the browser read the id to quote in a bug report
)


def _log_outcome(response: dict[str, Any], started: float) -> None:
    """Log how the agent finished. "failed"/"error" still return HTTP 200, so the
    HTTP status alone doesn't show them. Never logs the question text."""
    level = logging.WARNING if response["status"] in ("failed", "error") else logging.INFO
    logger.log(
        level, "agent status=%s attempts=%s rows=%s duration_ms=%.2f",
        response["status"], response["attempts"], response["row_count"],
        (time.perf_counter() - started) * 1000,
    )


# --- Request / response models ---

class ClarificationAnswer(BaseModel):
    """Send this back with the ORIGINAL question to answer a clarifying question."""

    question: str = Field(..., max_length=1000)  # the clarification question we asked
    answer: str = Field(..., min_length=1, max_length=500)  # the user's reply


class QueryRequest(BaseModel):
    question: str = Field(
        ...,
        min_length=1,
        max_length=1000,
        examples=["Which customers live in Hyderabad?"],
    )
    clarification: ClarificationAnswer | None = None


class ClarificationOut(BaseModel):
    question: str
    options: list[str]


class EntityMatchOut(BaseModel):
    value: str            # real value in the database, e.g. "Laptop"
    attribute: str | None  # where it was found, e.g. "products.product_name"


class EntityOut(BaseModel):
    value: str            # as the user typed it, e.g. "laptops"
    entity_type: str
    status: Literal["resolved", "ambiguous", "not_found", "invalid_attribute", "skipped"]
    match_type: Literal["exact", "plural", "partial", "fuzzy"] | None
    matches: list[EntityMatchOut]
    message: str


class QueryResponse(BaseModel):
    question: str
    status: Literal["success", "unanswerable", "failed", "error", "needs_clarification"]
    answer: str
    sql: str | None
    is_valid: bool
    attempts: int
    columns: list[str]
    rows: list[dict[str, Any]]
    row_count: int
    truncated: bool
    entities: list[EntityOut] = []
    rewritten_question: str | None = None  # only when it differs from `question`
    assumptions: list[str] = []
    clarification: ClarificationOut | None = None  # set when status is needs_clarification


class HealthResponse(BaseModel):
    status: Literal["ok"]
    database: Literal["connected"]


class SchemaResponse(BaseModel):
    tables: dict[str, Any]
    schema_text: str


# --- Endpoints ---

@app.get("/", tags=["info"])
def root() -> dict[str, str]:
    return {"message": "Text-to-SQL Agent is running. See /docs for the API."}


@app.get("/health", response_model=HealthResponse, tags=["info"])
def health() -> HealthResponse:
    """Check that the API can reach the database with the read-only user."""
    try:
        with readonly_engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as error:
        # the real reason (hostname, driver message...) goes to the log, not the response
        logger.error("Health check failed: %s", error)
        raise HTTPException(status_code=503, detail="Database unavailable") from error
    return HealthResponse(status="ok", database="connected")


@app.get("/schema", response_model=SchemaResponse, tags=["info"])
def schema() -> SchemaResponse:
    """Return the database schema the agent sees (from the Redis cache)."""
    tables = schema_cache.get_schema()
    return SchemaResponse(tables=tables, schema_text=schema_cache.get_schema_text())


@app.post("/schema/refresh", response_model=SchemaResponse, tags=["info"])
def refresh_schema() -> SchemaResponse:
    """Re-read the schema from PostgreSQL and update the cache.

    Call this after adding or changing tables/columns, instead of waiting
    for the cache to expire (SCHEMA_CACHE_TTL) or restarting the server.
    """
    tables = schema_cache.refresh_schema()
    return SchemaResponse(tables=tables, schema_text=schema_cache.get_schema_text())


@app.post("/query", response_model=QueryResponse, tags=["agent"],
          dependencies=[Depends(rate_limit)])   # 429 when over the per-IP limit
def query(request: QueryRequest) -> QueryResponse:
    """Answer a natural-language question about the data.

    `status` tells you what happened:
    - **success**: SQL ran and `answer` summarises the results
    - **unanswerable**: the question isn't about this data; `answer` says why
    - **failed**: no working SQL after several attempts
    - **error**: an unexpected problem (e.g. LLM or database unreachable)
    - **needs_clarification**: the question is ambiguous. Show
      `clarification.question` and `clarification.options`, then call /query
      again with the SAME `question` plus
      `clarification: {"question": <what we asked>, "answer": <user's reply>}`
    """
    # sync endpoint: FastAPI runs it in a thread pool, so the blocking
    # LLM and database calls don't freeze the server
    started = time.perf_counter()
    clarification = request.clarification.model_dump() if request.clarification else None
    response = run_agent(request.question, clarification=clarification)
    _log_outcome(response, started)
    return QueryResponse(**response)


def _sse(event: str, data: dict[str, Any]) -> str:
    """Format one Server-Sent Event: an event name line, a data line, a blank line."""
    # default=str: Decimal prices and dates in result rows become strings
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


# Same dependency, same per-IP counter as /query: streaming can't be used to double the limit
@app.post("/query/stream", tags=["agent"], dependencies=[Depends(rate_limit)])
def query_stream(request: QueryRequest) -> StreamingResponse:
    """Same as /query, but streams progress, results and the answer as they happen.

    Response is `text/event-stream` (Server-Sent Events). Events, in order:
    - `progress` `{"step", "label"}`: a step started (e.g. "Writing SQL")
    - `result` `{"sql", "columns", "rows", "row_count", "truncated"}`: query results,
      sent BEFORE the answer is written
    - `token` `{"text"}`: the next piece of the answer text
    - `done`: the full final response, exactly the same shape as /query
    """
    started = time.perf_counter()
    clarification = request.clarification.model_dump() if request.clarification else None

    def events() -> Iterator[str]:
        for event, data in stream_agent(request.question, clarification=clarification):
            if event == "done":
                # the stream's real end: the middleware only sees time-to-first-byte
                _log_outcome(data, started)
                # validate with the same model as /query, so both return identical JSON
                data = QueryResponse(**data).model_dump(mode="json")
            yield _sse(event, data)

    # A plain (sync) generator: FastAPI iterates it in a worker thread, so the
    # blocking LLM/DB calls don't freeze the server.
    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",   # never cache a live stream
            "X-Accel-Buffering": "no",     # tell proxies (e.g. nginx) not to buffer it
        },
    )
