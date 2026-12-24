"""chart 通道 —— P 线的渲染 + PFAST 自检 + 作业目录落盘。

- `impl.py` 实现（模板渲染 / PFAST / 逃逸口 / 确定性预筛）
- `pfast.py` 产物自检
- `http.py` HTTP 面：`/chart/run`（渲染）/ `/chart/templates`（清单）/ `/chart/candidates`（预筛）

**MCP 面不在这里**：模型可见的唯一入口是服务的 `viz_render`（
模型不需要知道有哪些模板，所以“模板清单”不作为 MCP 工具暴露）。
"""

from __future__ import annotations

from viz_core.registry import ChannelSpec
from viz_static.chart.http import build_router
from viz_static.chart.impl import diagnostics

CHART = ChannelSpec(
    key="chart",
    path="/chart/run",
    method="POST",
    what="P 线渲染（kit 模板族：数据图 / 示意图 / 引擎）+ PFAST 脚本自检",
    implemented=True,
    router_factory=build_router,
    mcp_tools=(),          # 刻意为空：入口是服务的 viz_render
    diagnostics=diagnostics,
)

__all__ = ["CHART"]
