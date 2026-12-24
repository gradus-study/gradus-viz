"""Thin HTTP/MCP surface for the classify decision (routing logic lives in impl)."""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from viz_core.deps import Deps
from viz_core.registry import AsyncMcpTool, Registry
from viz_core.textutil import json_text

from .impl import run_classify


class ClassifyRequest(BaseModel):
    messages: list[dict[str, Any]] = Field(default_factory=list)
    what: str = Field(default="", description="追加进 state 的当前用户输入（可选）")


def build_router(deps: Deps, registry: Registry) -> APIRouter:
    router = APIRouter()

    @router.post("/classify", summary="jev 闭集通道决策（filter 专用；对模型隐藏）")
    async def classify_endpoint(req: ClassifyRequest) -> dict[str, Any]:
        return await run_classify(req.messages, req.what)

    return router


def build_mcp_tool(deps: Deps, registry: Registry) -> AsyncMcpTool:
    async def viz_classify(messages_json: str = "", what: str = "") -> str:
        try:
            msgs = json.loads(messages_json) if messages_json.strip() else []
            if not isinstance(msgs, list):
                msgs = []
        except Exception:  # noqa: BLE001
            msgs = []
        return json_text(await run_classify(msgs, what))

    viz_classify.__name__ = "viz_classify"
    return viz_classify
