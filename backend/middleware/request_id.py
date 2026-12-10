"""
Inject a per-request correlation ID.

Reads `X-Request-ID` from the client (so browser→API→worker keeps the
same id) or mints a short hex one. Stores on `request.state.request_id`
for downstream logging and echoes it back as a response header.
"""

from __future__ import annotations

import uuid

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

REQUEST_ID_HEADER = "X-Request-ID"


class RequestIDMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        request_id = (
            request.headers.get(REQUEST_ID_HEADER)
            or uuid.uuid4().hex[:16]
        )

        request.state.request_id = request_id
        response = await call_next(request)
        response.headers[REQUEST_ID_HEADER] = request_id
        return response