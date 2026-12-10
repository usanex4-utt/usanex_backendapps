"""
Log request duration and flag slow calls.

Emits one structured log line per request and sets `X-Response-Time`.
Requests above `SLOW_THRESHOLD_MS` are logged at WARNING.
"""

from __future__ import annotations

import logging
import time

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

logger = logging.getLogger("usanex.http")

SLOW_THRESHOLD_MS = 1000
RESPONSE_TIME_HEADER = "X-Response-Time"


class TimingMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        started = time.perf_counter()

        try:
            response = await call_next(request)
        except Exception:
            duration_ms = (time.perf_counter() - started) * 1000
            logger.exception(
                "%s %s 500 %.0fms rid=%s",
                request.method,
                request.url.path,
                duration_ms,
                getattr(request.state, "request_id", "-"),
            )
            raise

        duration_ms = (time.perf_counter() - started) * 1000

        level = (
            logging.WARNING
            if duration_ms > SLOW_THRESHOLD_MS
            else logging.INFO
        )
        logger.log(
            level,
            "%s %s %d %.0fms rid=%s",
            request.method,
            request.url.path,
            response.status_code,
            duration_ms,
            getattr(request.state, "request_id", "-"),
        )

        response.headers[RESPONSE_TIME_HEADER] = f"{duration_ms:.0f}ms"
        return response