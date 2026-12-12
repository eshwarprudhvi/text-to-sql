"""Structured logging for the whole app.

Every log line has the same shape:

    2026-12-12 14:30:00,123 | INFO | app.core.timing | req=3f9a1c2e | node=generate_sql duration_ms=750.50
    timestamp                 level  module            request id    message

The request id ties together all lines from one HTTP request: several
questions can be in progress at once and their node logs interleave.

Never log API keys, passwords, or the user's question text.
"""

import logging
import os
import sys
from contextvars import ContextVar

# Set per request by the middleware in app/main.py. A ContextVar is like a
# global variable, but each request (and the threads LangGraph starts for it)
# sees its own value.
request_id_var: ContextVar[str] = ContextVar("request_id", default="-")

LOG_FORMAT = "%(asctime)s | %(levelname)s | %(name)s | req=%(request_id)s | %(message)s"

# Libraries that log every HTTP call at INFO (e.g. each request to Groq)
NOISY_LOGGERS = ("httpx", "httpcore", "groq")


class RequestIdFilter(logging.Filter):
    """Adds the current request id to every log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        # keep an id passed explicitly with logger.info(..., extra={"request_id": ...})
        if not hasattr(record, "request_id"):
            record.request_id = request_id_var.get()
        return True


def setup_logging(level: str | None = None) -> None:
    """Configure the root logger. LOG_LEVEL env var: DEBUG, INFO (default), WARNING..."""
    level = (level or os.getenv("LOG_LEVEL", "INFO")).upper()

    handler = logging.StreamHandler(sys.stdout)   # Docker collects stdout
    handler.addFilter(RequestIdFilter())
    handler.setFormatter(logging.Formatter(LOG_FORMAT))

    logging.basicConfig(level=level, handlers=[handler], force=True)

    for name in NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
