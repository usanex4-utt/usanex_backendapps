"""
Catch-all for unhandled exceptions in the ASGI pipeline.

Preserves the existing behaviour: log the traceback, return a generic
500 JSON body. If the response had already started, re-raise so we don't
try to append a second body to a partially-written response.
"""

from __future__ import annotations

import logging

from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger("usanex.errors")


class ErrorHandlerMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        response_started = False

        async def send_tracker(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive, send_tracker)
        except Exception:
            logger.exception(
                "Unhandled exception rid=%s",
                getattr(scope.get("state", {}), "request_id", "-"),
            )

            if response_started:
                raise

            response = JSONResponse(
                status_code=500,
                content={"detail": "Internal server error"},
            )
            await response(scope, receive, send)
