"""chart 通道的 HTTP 面。

`POST /chart/run` 是**唯一**的 P 线渲染入口；MCP 面的模型入口不在这里
（是服务的 `viz_render` —— 模型只看到一个工具，看不到模板名）。
本面服务于：① 调试与直接调用；② `viz_render` 的内部委派；③ 逃逸口。

契约（只增不改）：
    POST /chart/run
      jobid*     作业目录名（调用方建好；`<UTC时间戳>-<hex>`，见 jobs.JOB_NAME_RE）
      name       模板名（取 `GET /chart/templates`）
      params     模板参数（JSON object；不合 schema → 400 + 字段路径）
      variant    同一 schema 的另一种交付形态（如 reaction 的 `katex`）
      theme      已废弃（固定为系统主题，任意值被忽略）
      height     画布像素下限（2D ≥560 / 3D ≥620 由生成侧保证）
      summary    卡片上的一行说明（可选）
      expect     manifest 比对源（可选，逃逸口用）
      plot_py    逃逸口源码（**需 allow_code=true**，默认关闭）
    →   {ok, jobid, name, kind, media, bytes, sz, title, pfast, problems, seconds, message?}

    审计失败 = **HTTP 200 + ok=false**；只有“请求本身不合法”才 4xx。
"""

from __future__ import annotations

import functools
import os
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from viz_static.chart.impl import (
    P_LINE_CHANNELS,
    candidates,
    catalog,
    default_for,
    render_to_job,
    run_code,
)
from viz_core.deps import Deps

# 逃逸口开关（**默认关闭**）。env 可开，用于排障。
_ESCAPE_ALLOW_ENV = "VIZ_CHART_ALLOW_CODE"


class ChartRunRequest(BaseModel):
    """`POST /chart/run` 入参（模板路径 + 逃逸口路径共用；见模块 docstring）。"""

    jobid: str = Field(description="作业目录名，形如 20261014T052424Z-cf5763a5")
    name: str = Field(default="", description="模板名（留空且给了 plot_py 时走逃逸口）")
    params: dict[str, Any] = Field(default_factory=dict, description="模板参数")
    variant: str | None = Field(default=None, description="交付形态变体，如 reaction 的 'katex'")
    theme: str | None = Field(default=None, description="已废弃：固定为系统主题，任意值被忽略")
    height: int = Field(default=560, description="画布像素下限（2D 560 / 3D 620）")
    summary: str = Field(default="", description="卡片上的一行说明")
    expect: dict[str, Any] | None = Field(default=None, description="manifest 比对源（逃逸口用）")
    plot_py: str = Field(default="", description="逃逸口：自包含 plotly 源码（需 allow_code=true）")
    allow_code: bool = Field(default=False, description="显式开启逃逸口（默认关）")
    timeout_s: int | None = Field(default=None, description="逃逸口超时秒数")


class ChartHintRequest(BaseModel):
    """`POST /chart/candidates` 入参：给一段自然语言，回候选模板（排障/联调用）。"""

    what: str = Field(default="", description="语义意图（模型会给的 what）")
    data: Any = Field(default=None, description="模型会给的 data（用于形状兼容判定）")
    limit: int = Field(default=8, ge=1, le=30)


def build_router(deps: Deps, registry: Any) -> APIRouter:
    router = APIRouter()

    @router.get(
        "/chart/templates",
        summary="模板清单（diagnostics）：name / kind / media / desc / JSON Schema",
        response_description="{ok, templates: [...], count}",
    )
    async def templates() -> dict[str, Any]:
        entries = catalog()
        return {"ok": True, "count": len(entries), "templates": entries,
                "channel_defaults": {c: default_for(c) for c in P_LINE_CHANNELS}}

    @router.post(
        "/chart/candidates",
        summary="确定性预筛：`what` + `data` → 候选模板（jev 之前的廉价一层）",
        response_description="{ok, candidates: [...]}",
    )
    async def hint(req: ChartHintRequest) -> dict[str, Any]:
        return {"ok": True, "candidates": candidates(req.what, req.data, limit=req.limit)}

    @router.post(
        "/chart/run",
        summary="P 线渲染：模板名 + 参数 → 产物落作业目录 + PFAST 自检（回短回执，无产物内容）",
        response_description="{ok, jobid, name, kind, media, bytes, sz, title, pfast, problems}",
    )
    async def chart_run(req: ChartRunRequest) -> dict[str, Any]:
        # 1) 作业名校验（越界/格式错 → 400，不是 500）
        #    ⚠ 这一面 `create=True`：HTTP 面是**调试/联调口**（curl 直打），要求调用方先建目录
        #      过于繁琐。模型面（`viz_render`）相反 —— 严格 `create=False`，因为那里 jobid 由
        #      调用方注入，写错就该**当场报错**让模型用回正确值（静默新建只会掩盖问题）。
        try:
            deps.jobs.resolve(req.jobid, create=True)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        # 2) 逃逸口（默认关）
        if req.plot_py.strip():
            if not (req.allow_code or _escape_allowed()):
                raise HTTPException(
                    status_code=403,
                    detail="逃逸口（plot_py）默认关闭。请用模板路径（name + params）；"
                           f"确需代码执行时显式传 allow_code=true（服务侧开关 {_ESCAPE_ALLOW_ENV}）",
                )
            return await run_code(deps, jobid=req.jobid, plot_py=req.plot_py,
                                  expect=req.expect, timeout_s=req.timeout_s)

        # 3) 模板路径（渲染是 CPU 活 ⇒ 走 gate 的线程池；`run_blocking` 自己取名额）
        if not req.name.strip():
            raise HTTPException(status_code=400,
                                detail="需要 name（模板名，见 GET /chart/templates）或 plot_py（逃逸口）")
        out = await deps.gate.run_blocking(functools.partial(
            render_to_job, deps,
            jobid=req.jobid, name=req.name.strip(), params=req.params,
            variant=req.variant, theme=req.theme, height=req.height,
            summary=req.summary, expect=req.expect))
        # 参数不合 schema ⇒ 400（调用方能拿到字段路径）；其余失败（审计/PFAST）仍是 200 + ok=false
        if out.get("invalid_params"):
            raise HTTPException(status_code=400, detail=out.get("message") or "参数不合 schema")
        if out.get("message") and not out.get("media"):
            raise HTTPException(status_code=404, detail=out["message"])
        return out

    return router


def _escape_allowed() -> bool:
    return str(os.getenv(_ESCAPE_ALLOW_ENV) or "").strip().lower() in ("1", "true", "yes", "on")


__all__ = ["build_router", "ChartRunRequest", "ChartHintRequest"]
