"""Jev classify package: implementation and thin surfaces."""
from __future__ import annotations

__all__ = ["CLASSIFY"]


def __getattr__(name: str):
    if name != "CLASSIFY":
        raise AttributeError(name)
    from viz_core.registry import ChannelSpec, McpToolSpec
    from .http import build_mcp_tool, build_router

    return ChannelSpec(
        key="classify",
        path="/classify",
        method="POST",
        what="jev 闭集通道决策（filter 专用；对模型隐藏）",
        implemented=True,
        router_factory=build_router,
        mcp_tools=(McpToolSpec(name="viz_classify", build=build_mcp_tool),),
    )
