"""audit_html 通道：`POST /audit/html` + **22 个 `pw_*` MCP 工具**。

文件分工（探针只在这个目录里有一份）：

| 文件 | 作用 |
|---|---|
| `probes.py` | 探针 JS（harness / 白名单探针），含"不能用 `documentElement`"的警告 |
| `checks.py` | 测量层：怎么测、怎么判；失败抛 `AuditError` |
| `browser.py` | 一个 chromium 会话 + 一个 page 的懒启动单例 |
| `impl.py` | 编排层：入参归一 → 取来源（`html`/`data_ref`/`path`）→ 过闸门 → `AuditResult` |
| `session.py` | 交互型工具的实现（`pw_set_content` / `pw_eval` / `pw_save` …；落盘只写 `VIZ_WORKDIR`） |
| `tools.py` | MCP 面：22 个 `pw_*` 工具的薄适配（**名字与回包形状是模型可见的契约**） |
| `http.py` | OpenAPI 面：`POST /audit/html` 的路由 + 入参模型 |

两类检查**只能在浏览器里做**：
① `pw_ratchet_test` / `pw_viewport_coupling_test` —— 复刻宿主页按 `body.scrollHeight+20`
调 iframe 高度的公式（有 `documentElement` 假阴性陷阱）；
② 渲染后的视觉取证（读真实 `fill` / 计算样式算 WCAG 对比度，验"主题色真的上线了吗"）。
"""

from __future__ import annotations

from viz_static.audit_html.http import build_router
from viz_static.audit_html.impl import diagnostics, shutdown
from viz_static.audit_html.tools import TOOL_BUILDERS
from viz_core.registry import ChannelSpec, McpToolSpec

# `implemented=True`：501 占位由 `wiring` 自动让位给 `router_factory`（`what` 同时进 `/` 的端点表）。
AUDIT_HTML = ChannelSpec(
    key="audit_html",
    path="/audit/html",
    method="POST",
    what="headless chromium 探针：iframe 棘轮/视口耦合复刻 + 渲染后视觉取证（自 pw-audit-mcp 并入）",
    implemented=True,
    router_factory=build_router,
    mcp_tools=tuple(
        McpToolSpec(name=name, build=build) for name, build in TOOL_BUILDERS
    ),
    diagnostics=diagnostics,
    shutdown=shutdown,
)

__all__ = ["AUDIT_HTML"]
