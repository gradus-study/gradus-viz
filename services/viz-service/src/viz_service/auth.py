"""Bearer-token ASGI middleware (all paths except ``/health``; real CORS preflights are answered by the outer CORSMiddleware)."""

from __future__ import annotations

import hmac
import json
from typing import Any

PUBLIC_PATHS = frozenset({"/health"})
_BODY = json.dumps({"ok": False, "status": "unauthorized"}).encode()


class BearerAuthMiddleware:
    """Pure ASGI so it also guards the mounted MCP app and streaming responses."""

    def __init__(self, app: Any, token: str) -> None:
        self._app = app
        self._token = token.encode()

    def _allowed(self, scope: dict[str, Any]) -> bool:
        if scope.get("path") in PUBLIC_PATHS:
            return True
        for key, value in scope.get("headers") or ():
            if key == b"authorization":
                scheme, _, presented = value.partition(b" ")
                if scheme.lower() == b"bearer":
                    return hmac.compare_digest(presented.strip(), self._token)
        return False

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] not in ("http", "websocket") or self._allowed(scope):
            await self._app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        await send({"type": "http.response.start", "status": 401, "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(_BODY)).encode()),
            (b"www-authenticate", b"Bearer")]})
        await send({"type": "http.response.body", "body": _BODY})


__all__ = ["BearerAuthMiddleware", "PUBLIC_PATHS"]
