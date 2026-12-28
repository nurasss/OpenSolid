"""Cuts off oversized upload bodies while they are still being received (SLD-UPLOAD)."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import problem_response

# Room for multipart boundaries and part headers around the file itself.
MULTIPART_OVERHEAD = 64 * 1024


class UploadLimitMiddleware:
    def __init__(self, app: ASGIApp, paths: frozenset[str], max_file_bytes: Callable[[], int]) -> None:
        self.app = app
        self.paths = paths
        self.max_file_bytes = max_file_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] not in self.paths:
            await self.app(scope, receive, send)
            return
        limit = self.max_file_bytes() + MULTIPART_OVERHEAD
        declared = dict(scope["headers"]).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > limit:
            state = scope.get("state", {})
            response = problem_response(
                413,
                "PAYLOAD_TOO_LARGE",
                "Upload too large",
                f"Uploaded file exceeds {self.max_file_bytes()} bytes.",
                "Upload a smaller file.",
                state.get("trace_id", ""),
            )
            await response(scope, receive, send)
            return
        received = 0

        async def counted() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise HTTPException(413, f"Uploaded file exceeds {self.max_file_bytes()} bytes.")
            return message

        await self.app(scope, counted, send)
