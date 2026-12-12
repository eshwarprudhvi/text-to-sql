"""Global exception handling: every error leaves the API in the same shape.

    {"detail": "<message or list of problems>", "request_id": "3f9a1c2e"}

- `detail` is safe to show to a user: no stack traces, SQL, hostnames or
  passwords. The real error goes to the log, with the same request id, so a
  user can quote the id and you can find the traceback.
- 4xx errors (the caller's fault) keep their meaning: 404, 405, 422 ...
- Database connection problems become 503 (try again later).
- Anything else becomes 500. That last catch-all lives in the middleware in
  app/main.py, not here, so the response still passes through the CORS
  middleware and the browser can read it (see request_timing_middleware).
"""

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import InterfaceError, OperationalError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging_config import request_id_var

logger = logging.getLogger(__name__)

INTERNAL_ERROR = "Internal server error. Please try again later."
DATABASE_UNAVAILABLE = "The database is temporarily unavailable. Please try again later."


def error_response(status_code: int, detail, headers: dict | None = None) -> JSONResponse:
    """The one place that builds an error body."""
    return JSONResponse(
        status_code=status_code,
        content={"detail": detail, "request_id": request_id_var.get()},
        headers=headers,
    )


def unhandled_error_response() -> JSONResponse:
    """500 for an exception nothing else handled (used by the middleware)."""
    return error_response(500, INTERNAL_ERROR)


# --- Handlers ---

async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    """404 Not Found, 405 Method Not Allowed, and any HTTPException we raise."""
    # keep headers such as "Allow" on a 405
    return error_response(exc.status_code, exc.detail, headers=getattr(exc, "headers", None))


async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    """422: the request body or parameters are wrong.

    Only where (loc), what (msg) and the kind of problem (type) are returned,
    not the submitted value (FastAPI's default echoes it back).
    """
    problems = [{"loc": e["loc"], "msg": e["msg"], "type": e["type"]} for e in exc.errors()]
    return error_response(422, problems)


async def database_unavailable_handler(request: Request, exc: Exception) -> JSONResponse:
    """503: PostgreSQL can't be reached or timed out. The cause stays in the log."""
    logger.error("Database unavailable: %s", type(exc).__name__, exc_info=exc)
    return error_response(503, DATABASE_UNAVAILABLE)


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(OperationalError, database_unavailable_handler)
    app.add_exception_handler(InterfaceError, database_unavailable_handler)
