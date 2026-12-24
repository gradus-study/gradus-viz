"""`POST /audit/html` —— OpenAPI 面的薄适配（入参模型 + 转成 `impl.AuditRequest`）。

MCP 面在 `tools.py`；两边都调 `impl.run_audit`，审计逻辑共用。
默认参数与返回形态由各自适配层决定：HTTP 默认全部检查项，返回 `AuditResult` 的 JSON；MCP 各工具自定默认（例如 `pw_audit_all` 固定 dark + 七项，`pw_audit_doc` 可传 `schemes`），把内部的 `ProbeOutcome` 序列化成 JSON 字符串返回。

**失败一律 HTTP 200 + `ok=false`**（`contracts.AuditResult`）；这里**没有** 5xx 分支。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from viz_static.audit_html.checks import ALL_CHECKS, DEFAULT_SCHEMES
from viz_static.audit_html.impl import AuditRequest, run_audit
from viz_core.registry import Registry
from viz_core.deps import Deps


class AuditHtmlRequest(BaseModel):
    """`/audit/html` 入参。

    三选一取 HTML：`data_ref`（OWUI 文件，最优先）> `path`（**VIZ_WORKDIR 内**的文件）> `html`（内联）。
    `checks` / `schemes` 留空 = 全跑（静态四项各主题 + 动态四项）。
    """

    html: str = Field(default="", description="HTML 片段全文或完整文档（`data_ref`/`path` 优先于它）")
    data_ref: str = Field(default="", description="OWUI 文件 id，按 `VIZ_FILE_SOURCE` 解析后取文本")
    path: str = Field(default="", description="作业目录（VIZ_WORKDIR）内的文件路径")
    anchors: list[str] = Field(default_factory=list, description="内容探针：必须出现的文本")
    forbidden: list[str] = Field(default_factory=list, description="内容探针：禁止出现的文本")
    schemes: list[str] | None = Field(
        default=None, description='主题（color-scheme）：留空 = ["dark","light"]'
    )
    checks: list[str] | None = Field(
        default=None,
        description="要跑的检查项子集：layout/content/contrast/console/anim/interact/coupling/ratchet",
    )
    trigger_selector: str = Field(default="", description="交互触发选择器；留空 = 自动找播放类按钮")
    gap_ms: int = Field(default=600, description="动画两采样间隔（ms）")
    idle_ticks: int = Field(default=4, description="棘轮：空闲基线采样次数")
    ticks: int = Field(default=8, description="棘轮：触发后采样次数")
    interval_ms: int = Field(default=1500, description="棘轮：触发后采样间隔（ms）")
    slack: int = Field(default=20, description="棘轮：复刻 OWUI 宿主的 height+slack 值")
    max_growth: int = Field(default=40, description="棘轮：判定为 FAIL 的高度增长阈值（px）")
    host_heights: str = Field(default="400,700,1000", description="视口耦合：宿主强制的高度档位")
    tolerance: int = Field(default=30, description="视口耦合：内容高度极差阈值（px）")


def build_router(deps: Deps, registry: Registry) -> APIRouter:
    router = APIRouter()

    @router.post(
        "/audit/html",
        summary="headless chromium 探针：iframe 棘轮/视口耦合 + 渲染后视觉取证",
        response_description="结构化审计结果（含 verdicts/detail/hint）；失败时 ok=false（不抛 5xx）",
    )
    async def audit_html_endpoint(req: AuditHtmlRequest) -> dict[str, Any]:
        result = await run_audit(
            deps,
            AuditRequest(
                html=req.html,
                data_ref=req.data_ref,
                path=req.path,
                anchors=tuple(req.anchors),
                forbidden=tuple(req.forbidden),
                schemes=tuple(req.schemes) if req.schemes else DEFAULT_SCHEMES,
                checks=tuple(req.checks) if req.checks else ALL_CHECKS,
                trigger_selector=req.trigger_selector,
                gap_ms=req.gap_ms,
                idle_ticks=req.idle_ticks,
                ticks=req.ticks,
                interval_ms=req.interval_ms,
                slack=req.slack,
                max_growth=req.max_growth,
                host_heights=req.host_heights,
                tolerance=req.tolerance,
            ),
        )
        return result.to_json()

    return router


__all__ = ["AuditHtmlRequest", "build_router"]
