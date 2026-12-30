"""Request ID ASGI middleware for request tracing and log correlation."""

import re
import uuid

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging import request_id_ctx


_SAFE_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


class RequestIDMiddleware:
    """Assigns or propagates X-Request-ID across request state, logs, and responses."""

    def __init__(self, app: ASGIApp, header_name: str = "X-Request-ID") -> None:
        self.app = app
        self.header_name = header_name
        self._header_bytes = header_name.lower().encode("latin-1")

    def _extract_or_generate_id(self, scope: Scope) -> str:
        for name, value in scope.get("headers", ()):
            if name.lower() == self._header_bytes:
                candidate = value.decode("latin-1").strip()
                if _SAFE_REQUEST_ID_RE.match(candidate):
                    return candidate
                break
        return str(uuid.uuid4())

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        request_id = self._extract_or_generate_id(scope)
        scope.setdefault("state", {})["request_id"] = request_id
        token = request_id_ctx.set(request_id)

        async def send_with_request_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                has_header = any(
                    name.lower() == self._header_bytes for name, _ in headers
                )
                if not has_header:
                    headers.append((self._header_bytes, request_id.encode("latin-1")))
                    message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            request_id_ctx.reset(token)
