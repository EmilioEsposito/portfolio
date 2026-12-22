"""Bound HTTP uploads before the API or connector can parse them."""

import asyncio
from collections.abc import Callable

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

DEFAULT_BODY_BYTES = 1024 * 1024


class RequestBodyLimit:
    """Buffer one bounded body and replay the exact bytes, including signed requests."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        limit: Callable[[Scope], int | None] | None = None,
        timeout: float = 15,
    ) -> None:
        self.app = app
        self.limit = limit
        self.timeout = timeout

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        maximum = self.limit(scope) if self.limit else DEFAULT_BODY_BYTES
        if maximum is None:
            # These routes already enforce their own byte and time limits.
            await self.app(scope, receive, send)
            return

        async def refuse(status: int, detail: str) -> None:
            await JSONResponse({"detail": detail}, status_code=status)(scope, receive, send)

        for value in Headers(scope=scope).getlist("content-length"):
            if not value.isascii() or not value.isdecimal():
                await refuse(400, "Invalid Content-Length")
                return
            digits = value.lstrip("0") or "0"
            if len(digits) > len(str(maximum)) or int(digits) > maximum:
                await refuse(413, "Request is too large.")
                return

        data: bytearray | None = bytearray()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.timeout
        while True:
            try:
                async with asyncio.timeout_at(deadline):
                    event = await receive()
            except TimeoutError:
                await refuse(408, "Request timed out.")
                return
            if event["type"] == "http.disconnect":
                return
            # An already-buffered receive need not suspend for cancellation.
            if loop.time() >= deadline:
                await refuse(408, "Request timed out.")
                return
            chunk = event.get("body", b"")
            if len(data) + len(chunk) > maximum:
                await refuse(413, "Request is too large.")
                return
            data.extend(chunk)
            if not event.get("more_body"):
                break

        # Release the upload buffer on the first read. Subsequent reads must
        # still reach the real transport for streaming disconnect detection.
        async def replay() -> Message:
            nonlocal data
            if data is None:
                return await receive()
            body = bytes(data)
            data = None
            return {"type": "http.request", "body": body, "more_body": False}

        await self.app(scope, replay, send)
