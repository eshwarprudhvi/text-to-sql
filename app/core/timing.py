"""Log how long each LangGraph node takes.

    @track_time("generate_sql")
    def generate_sql(state): ...

logs:  node=generate_sql duration_ms=750.50
or:    node=generate_sql failed duration_ms=12.30  (+ traceback)

Works for normal (sync) functions, which is what our nodes are.
"""

import logging
import time
from functools import wraps

logger = logging.getLogger(__name__)


def track_time(node_name: str):

    def decorator(func):

        @wraps(func)   # keeps the name/signature LangGraph inspects
        def wrapper(*args, **kwargs):
            start = time.perf_counter()
            try:
                result = func(*args, **kwargs)
            except Exception:
                duration = (time.perf_counter() - start) * 1000
                logger.exception("node=%s failed duration_ms=%.2f", node_name, duration)
                raise

            duration = (time.perf_counter() - start) * 1000
            logger.info("node=%s duration_ms=%.2f", node_name, duration)
            return result

        return wrapper

    return decorator
