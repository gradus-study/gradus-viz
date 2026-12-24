"""FastMCP facade for the four public service tools.

MCP and FastAPI share one process/port.  Registration is derived from
``service.SERVICE_TOOLS``; this module contains no rendering or routing logic.
"""

from __future__ import annotations

import os
from typing import Any

from mcp.server.fastmcp import FastMCP

from .deps import Deps
from .service import SERVICE_TOOLS, SERVICE_TOOL_NAMES


def _allowed_hosts() -> list[str]:
    raw = os.getenv("VIZ_MCP_ALLOWED_HOSTS") or (
        "viz-service:*,localhost:*,127.0.0.1:*,[::1]:*")
    return [part.strip() for part in raw.split(",") if part.strip()]


class McpFacade:
    """One FastMCP app plus its registration bookkeeping (instance state only)."""

    def __init__(self, deps: Deps) -> None:
        self._deps = deps
        self._registered: dict[str, Any] = {}
        self.mcp = FastMCP("viz-service", stateless_http=True, json_response=True)
        self.mcp.settings.transport_security.allowed_hosts = _allowed_hosts()
        self.mcp.settings.streamable_http_path = "/"
        self.register()

    def register(self) -> None:
        for spec in SERVICE_TOOLS:
            if spec.name in self._registered:
                continue
            fn = spec.build(self._deps)
            fn.__name__ = spec.name
            self.mcp.tool()(fn)
            self._registered[spec.name] = fn
        missing = sorted(set(SERVICE_TOOL_NAMES) - set(self._registered))
        if missing:
            raise RuntimeError("MCP tools not registered: %s" % missing)

    @property
    def tool_names(self) -> list[str]:
        return sorted(SERVICE_TOOL_NAMES)

    @property
    def registered_names(self) -> list[str]:
        return sorted(self._registered)


def build_mcp(deps: Deps) -> McpFacade:
    return McpFacade(deps)


__all__ = ["McpFacade", "build_mcp"]
