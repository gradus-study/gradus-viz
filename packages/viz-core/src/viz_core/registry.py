"""通道注册表的数据形状 —— **唯一**的"对外有哪些入口 / MCP 工具 / 诊断"声明。

反过度设计：这里**没有** `Channel` ABC、没有插件自动发现（条目少，用显式 tuple 更诚实）；
`ChannelSpec` 只当数据表用。`shutdown` 同理：只是同一张表上的一个可选回调（与 `diagnostics`
同形），**不**为一个实现建生命周期 ABC。

条目由各包自己声明：`viz_static.chart.CHART`、`viz_static.audit_html.AUDIT_HTML`、
`viz_router.classify.CLASSIFY`。`Registry` 是这些条目的派生视图（端点表 / 工具名 / 诊断
同源，不手写第二份）；当前没有 `Registry(...)` 的构造者，它只出现在 router 工厂的类型标注里。

**不反向 import** `mcp_server` / `status`：`MCP_ENDPOINT` 在这里定义。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Awaitable, Callable

if TYPE_CHECKING:  # 只为标注；运行时不 import（避免任何环）
    from fastapi import APIRouter

    from viz_core.deps import Deps

# MCP 面的挂载路径（唯一一处定义；`wiring` 用它挂载，`GET /` 用它回显）。
MCP_ENDPOINT = "/mcp/"

AsyncMcpTool = Callable[..., Awaitable[str]]
RouterFactory = Callable[["Deps", "Registry"], "APIRouter"]
ToolBuilder = Callable[["Deps", "Registry"], AsyncMcpTool]
DiagnosticsFn = Callable[["Deps"], dict[str, object]]
ShutdownFn = Callable[[], Awaitable[None]]


@dataclass(frozen=True)
class McpToolSpec:
    """一个 MCP 工具：名字 + "绑定 Deps 的转发函数"的工厂。

    `name` 是清单的唯一来源（`FastMCP` 用函数的 `__name__` 当工具名，注册时统一设定）。
    """

    name: str
    build: ToolBuilder


@dataclass(frozen=True)
class ChannelSpec:
    """一个对外条目。`implemented=False` → `wiring` 按 `what` 生成 501 占位。"""

    key: str
    what: str
    implemented: bool
    path: str | None = None  # None = 只在 MCP 面暴露（没有 HTTP 端点）
    method: str = "POST"
    router_factory: RouterFactory | None = None
    mcp_tools: tuple[McpToolSpec, ...] = ()
    diagnostics: DiagnosticsFn | None = None
    shutdown: ShutdownFn | None = None


@dataclass(frozen=True)
class Registry:
    """`ChannelSpec` 元组的派生视图 —— 端点表 / 工具名 / 诊断都从这里来（不手写第二份）。"""

    channels: tuple[ChannelSpec, ...]

    # MCP 面的挂载路径（也算"对外入口"的一部分：`wiring` 用它挂载、`GET /` 用它回显）。
    mcp_endpoint: str = MCP_ENDPOINT

    def with_http(self) -> tuple[ChannelSpec, ...]:
        return tuple(c for c in self.channels if c.path)

    def endpoint_table(self) -> dict[str, dict[str, str]]:
        """`GET /` 的 endpoints 清单：与 `wiring` 挂的路由、501 的文案**同源**。"""
        return {
            c.path: {
                "method": c.method,
                "status": "implemented" if c.implemented else "not_implemented",
                "what": c.what,
            }
            for c in self.with_http()
        }

    def mcp_tool_specs(self) -> tuple[McpToolSpec, ...]:
        return tuple(t for c in self.channels for t in c.mcp_tools)

    def mcp_tool_names(self) -> list[str]:
        return sorted(t.name for t in self.mcp_tool_specs())

    def diagnostics(self, deps: "Deps") -> dict[str, object]:
        """各条目自报的诊断片段（合并进 `GET /` 的顶层）。"""
        out: dict[str, object] = {}
        for spec in self.channels:
            if spec.diagnostics is not None:
                out.update(spec.diagnostics(deps))
        return out

    async def shutdown(self) -> None:
        """关停各条目自报的清理钩子（本仓只有 chromium 会话用得上）。单个失败不影响其余。"""
        for spec in self.channels:
            if spec.shutdown is None:
                continue
            try:
                await spec.shutdown()
            except Exception:  # 关停路径：容器随后就被停掉，这里再抛只会盖掉真正的退出原因
                pass
