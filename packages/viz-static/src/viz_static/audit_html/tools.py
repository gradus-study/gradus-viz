"""MCP 面的 **22 个 `pw_*` 工具** —— 薄适配（逻辑在 `checks.py` / `impl.py` / `session.py`）。

⚠ **工具名与回包形状是模型可见的契约**（模型会读 `verdicts`、`layout.culprits`、
`ratchet.trigger.growth` 这些路径）：名字不改，`{"ok":true, …}` 的键只做加法。
`path` 必须在 `VIZ_WORKDIR` 内（见 `impl.confined_path`）。

`_run()` 是唯一的错误归一入口：任何异常都回 `{"ok": false, "error": "…"}`（**不抛 5xx / 不断连**）。
"""

from __future__ import annotations

import json
from typing import Any, Awaitable

from viz_static.audit_html import checks, impl, session
from viz_static.audit_html.browser import BrowserError
from viz_static.audit_html.checks import AuditError
from viz_static.audit_html.impl import ProbeOutcome
from viz_static.audit_html.probes import _CONTRAST_JS, _LAYOUT_JS, _content_js
from viz_core.registry import AsyncMcpTool, ToolBuilder
from viz_core.deps import Deps

# `pw_audit_all` 的七项（比 `/audit/html` 的默认少 contrast、多耦合两项）；
# contrast 走 `pw_audit_doc`（静态文档模式）。
AUDIT_ALL_CHECKS = ("layout", "content", "console", "anim", "interact", "coupling", "ratchet")
AUDIT_DOC_CHECKS = ("layout", "content", "contrast", "console")


def _json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False)


async def _run(coro: Awaitable[ProbeOutcome | None]) -> str:
    """跑一个工具：`None` → `{"ok":true}`；异常 → `{"ok":false,"error":…}`。"""
    try:
        outcome = await coro
    except (AuditError, BrowserError) as exc:
        return _json({"ok": False, "error": str(exc)})
    except Exception as exc:  # 任何异常都只回 error，不卡死会话
        return _json({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
    return _json({"ok": True} if outcome is None else outcome.to_json())


# ---------------------------------------------------------------- 会话/落盘（11 个）
def build_pw_set_content(deps: Deps, registry: Any) -> AsyncMcpTool:
    async def pw_set_content(html: str = "", path: str = "") -> str:
        """载入页面并重置日志，供细粒度白名单探针在“当前页面”上取证。
        html 传片段全文；或 path 传**VIZ_WORKDIR 内**的文件路径（二选一；path 优先）
        —— path 让临时文件成为单一事实源：改文件=pw_patch 即可，不必把片段全文反复灌进对话。
        **只要文件已在作业目录里，就必须用 path，严禁再把全文抄进 html**（手抄必漏字、纯烧 token）。
        返回初始 console 错误数。"""
        return await _run(session.set_content(deps, html=html, path=path))

    return pw_set_content


def build_pw_save(deps: Deps, registry: Any) -> AsyncMcpTool:
    async def pw_save(path: str, html: str) -> str:
        """把片段/文档写入作业目录里的 path（相对 VIZ_WORKDIR，或 VIZ_WORKDIR 内的绝对路径）。
        建立“文件为单一事实源”的调试处理线第一步：
        pw_save 落盘 → pw_set_content(path=...) 载入 → 白名单探针取证 → pw_patch 精准修补 → 复载。
        返回写入字节数。**越界（写别的目录）= error，不落盘**（改前可写任意绝对路径）。"""
        return await _run(session.save(deps, path=path, html=html))

    return pw_save


def build_pw_patch(deps: Deps, registry: Any) -> AsyncMcpTool:
    async def pw_patch(path: str, old: str, new: str, count: int = 1) -> str:
        """精准替换：把作业目录里的文件 path 中 old 子串替换为 new（默认仅第一处；count=0 替换全部）。
        调试期局部修补用它，**避免整文件重写**——仅当改动是结构性的（换载体/拆幕/大改布局）
        才整文件重写。old 需唯一命中（count=1 时命中 0 或 >1 处报错，防误替）——可多带上下文使其唯一。
        返回替换处数与新字节数。"""
        return await _run(session.patch(deps, path=path, old=old, new=new, count=count))

    return pw_patch


def build_pw_eval(deps: Deps, registry: Any) -> AsyncMcpTool:
    async def pw_eval(js: str = "", probe: str = "") -> str:
        """在当前页面取值（先用 pw_set_content 载入页面）。二选一，probe 优先。
        **首选 probe**：传白名单探针名，跑固化探针并返回其**原始输出**（粒度与 pw_audit_* 一致）：
          "layout"（元素数/横向溢出/culprits）| "contrast"（逐形状 WCAG 对比度/offenders）。
          动画/交互/内容另有专tools：pw_audit_anim / pw_audit_interact / pw_audit_content。
        **兜底 js**：仅当白名单探针确实覆盖不到你的取证需求（如某元素 rect）时才传 JS 表达式
          （语句块写成 (()=>{...})()）；返回值（{"ok":true,"data":<值>}）。
          **禁用它搭完整探针**——白名单能答的一律走 probe。"""
        return await _run(session.evaluate(deps, js=js, probe=probe))

    return pw_eval


def build_pw_click(deps: Deps, registry: Any) -> AsyncMcpTool:
    async def pw_click(selector: str) -> str:
        """CSS 选择器点击。返回是否成功。"""
        return await _run(session.click(deps, selector=selector))

    return pw_click


def build_pw_hover(deps: Deps, registry: Any) -> AsyncMcpTool:
    async def pw_hover(selector: str) -> str:
        """CSS 选择器悬停（触发 :hover / mouseenter）。"""
        return await _run(session.hover(deps, selector=selector))

    return pw_hover


def build_pw_drag(deps: Deps, registry: Any) -> AsyncMcpTool:
    async def pw_drag(x1: float, y1: float, x2: float, y2: float) -> str:
        """真实轨迹拖拽：move→down→分5步move→up。滑块/拖拽交互验证。坐标为视口像素（先 pw_eval 取元素中心）。"""
        return await _run(session.drag(deps, x1=x1, y1=y1, x2=x2, y2=y2))

    return pw_drag


def build_pw_click_at(deps: Deps, registry: Any) -> AsyncMcpTool:
    async def pw_click_at(x: float, y: float) -> str:
        """视口坐标点击（选择器点不到 canvas/SVG 内部时用）。"""
        return await _run(session.click_at(deps, x=x, y=y))

    return pw_click_at


def build_pw_wait(deps: Deps, registry: Any) -> AsyncMcpTool:
    async def pw_wait(ms: int) -> str:
        """等待毫秒（动画采样间隔：两次 pw_eval 之间插一次 pw_wait(1000)）。"""
        await session.wait(ms=ms)
        return _json({"ok": True})

    return pw_wait


def build_pw_console(deps: Deps, registry: Any) -> AsyncMcpTool:
    async def pw_console(keep: bool = False) -> str:
        """读取累积的 console/pageerror 日志。默认读后清空（keep=true 保留）。"""
        return await _run(session.console(deps, keep=keep))

    return pw_console


def build_pw_resize(deps: Deps, registry: Any) -> AsyncMcpTool:
    async def pw_resize(width: int, height: int) -> str:
        """改视口尺寸（窄口响应式抽查：pw_resize(360, 800)）。"""
        return await _run(session.resize(deps, width=width, height=height))

    return pw_resize


# ---------------------------------------------------------------- 两个 harness 测试（2 个）
def build_pw_ratchet_test(deps: Deps, registry: Any) -> AsyncMcpTool:
    async def pw_ratchet_test(
        viz_html: str,
        trigger_selector: str = "",
        idle_ticks: int = 4,
        ticks: int = 8,
        interval_ms: int = 1500,
        slack: int = 20,
        max_growth: int = 40,
    ) -> str:
        """棘轮检测: 在双层 harness(宿主 iframe srcdoc=片段, 复刻 OWUI body.scrollHeight+20 自适应+事件驱动重测)中载入片段, 先测空闲基线, 再自动找播放类按钮触发交互, 采样 iframe 高度时序。判定: 空闲或交互后高度持续单向增长(>max_growth 且单调占比>=0.6) => FAIL(视口耦合棘轮)。命中即片段含 height:100%/100vh 视口耦合高度。"""

        async def _call() -> ProbeOutcome:
            async with impl.leased():
                outcome = await checks.ratchet_test(
                    impl.BROWSER,
                    html=viz_html,
                    trigger_selector=trigger_selector,
                    idle_ticks=idle_ticks,
                    ticks=ticks,
                    interval_ms=interval_ms,
                    slack=slack,
                    max_growth=max_growth,
                )
            return ProbeOutcome(name="ratchet", key="test", extra=outcome)

        return await _run(_call())

    return pw_ratchet_test


def build_pw_viewport_coupling_test(deps: Deps, registry: Any) -> AsyncMcpTool:
    async def pw_viewport_coupling_test(
        viz_html: str, host_heights: str = "400,700,1000", tolerance: int = 30
    ) -> str:
        """视口耦合检测: 双层 harness 中宿主将 iframe 依次固定为多个高度档位(不读内容), 每档读取片段 body.scrollHeight / 文档 scrollHeight / 最大根容器高度。若内容高度随宿主高度线性跟随(极差>tolerance) => FAIL(棘轮必要条件: 内容用了视口耦合高度)。另附 CSSOM 静态扫描证据(仅参考, 判定以动态数据为准)。"""

        async def _call() -> ProbeOutcome:
            async with impl.leased():
                outcome = await checks.coupling_test(
                    impl.BROWSER, html=viz_html, host_heights=host_heights, tolerance=tolerance
                )
            return ProbeOutcome(name="viewport_coupling", key="test", extra=outcome)

        return await _run(_call())

    return pw_viewport_coupling_test


# ---------------------------------------------------------------- 当前页面上的细粒度探针（5 个）
def build_pw_audit_layout(deps: Deps, registry: Any) -> AsyncMcpTool:
    async def pw_audit_layout() -> str:
        """白名单探针·布局（当前页面）：元素数 / 横向溢出 / culprits。elements==0 = 注入截断。"""

        async def _call() -> ProbeOutcome:
            async with impl.leased():
                data = await checks.document_probe(impl.BROWSER, js=_LAYOUT_JS)
            return ProbeOutcome(name="layout", extra={"data": data})

        return await _run(_call())

    return pw_audit_layout


def build_pw_audit_content(deps: Deps, registry: Any) -> AsyncMcpTool:
    async def pw_audit_content(anchors: str = "[]", forbidden: str = "[]") -> str:
        """白名单探针·内容（当前页面）：anchors 缺失项列表 / forbidden 命中项列表。
        anchors/forbidden 传 JSON 数组字符串，如 '["Origin","TTL"]'。"""

        async def _call() -> ProbeOutcome:
            wanted = impl.parse_list(anchors)
            banned = impl.parse_list(forbidden)
            async with impl.leased():
                data = await checks.document_probe(
                    impl.BROWSER, js=_content_js(list(wanted), list(banned))
                )
            data["verdict"] = "PASS" if not data["miss"] and not data["viol"] else "FAIL"
            return ProbeOutcome(name="content", extra={"data": data})

        return await _run(_call())

    return pw_audit_content


def build_pw_audit_contrast(deps: Deps, registry: Any) -> AsyncMcpTool:
    async def pw_audit_contrast() -> str:
        """白名单探针·对比度（当前页面）：逐可见 SVG 形状/文本算 WCAG 对比度，
        沿祖先找首个不透明底色。比值 <2.0 = FAIL（配色不可见）。
        专门拦布局/console 全绿但白底画白线一类的静态图配色事故。
        **读的是渲染后的真实颜色**（getComputedStyle / stop-color），源码字符串在这里无效。"""

        async def _call() -> ProbeOutcome:
            async with impl.leased():
                data = await checks.document_probe(impl.BROWSER, js=_CONTRAST_JS)
            return ProbeOutcome(name="contrast", extra={"data": data})

        return await _run(_call())

    return pw_audit_contrast


def build_pw_audit_anim(deps: Deps, registry: Any) -> AsyncMcpTool:
    async def pw_audit_anim(gap_ms: int = 600) -> str:
        """白名单探针·动画（当前页面）：两采样。优先读 __VIZ.tick（T3），否则比对元素 transform。
        Δtick>0 或 deg 变化 = PASS；采样不可动 = n/a。"""

        async def _call() -> ProbeOutcome:
            async with impl.leased():
                outcome = await checks.anim_probe(impl.BROWSER, gap_ms=gap_ms)
            return ProbeOutcome(name="anim", extra=outcome)

        return await _run(_call())

    return pw_audit_anim


def build_pw_audit_interact(deps: Deps, registry: Any) -> AsyncMcpTool:
    async def pw_audit_interact(selector: str = "") -> str:
        """白名单探针·交互（当前页面）：点一个真实控件，比对 DOM 长度/__VIZ 状态 diff。
        无变化且无新增 error = FAIL；无控件 = n/a。"""

        async def _call() -> ProbeOutcome:
            async with impl.leased():
                outcome = await checks.interact_probe(impl.BROWSER, selector=selector)
            return ProbeOutcome(name="interact", extra=outcome)

        return await _run(_call())

    return pw_audit_interact


# ---------------------------------------------------------------- 两个"一键"入口（2 个）
def build_pw_audit_all(deps: Deps, registry: Any) -> AsyncMcpTool:
    async def pw_audit_all(
        viz_html: str = "",
        anchors: str = "[]",
        forbidden: str = "[]",
        gap_ms: int = 600,
        trigger_selector: str = "",
        path: str = "",
    ) -> str:
        """白名单探针·一键全量：自建 harness 载入片段，依次跑
        layout / console / content / anim / interact / coupling / ratchet，返回单一结构化 JSON。
        子模型只需本调用 + 传 anchors/forbidden，无需再手写任何探针 JS。
        viz_html 传片段全文，或 path 传**VIZ_WORKDIR 内**的文件路径（二选一；path 优先，免手抄全文）。
        注：这里不含 contrast（那是 pw_audit_doc 的静态文档模式）；`/audit/html` 的默认检查项
        比它多 contrast。"""

        async def _call() -> ProbeOutcome:
            result = await impl.run_audit(
                deps,
                impl.AuditRequest(
                    html=viz_html,
                    path=path,
                    anchors=impl.parse_list(anchors),
                    forbidden=impl.parse_list(forbidden),
                    schemes=("dark",),
                    checks=AUDIT_ALL_CHECKS,
                    gap_ms=gap_ms,
                    trigger_selector=trigger_selector,
                ),
            )
            if not result.ok:
                raise AuditError(result.error or "internal", result.note)
            return ProbeOutcome(
                name="audit_all",
                extra={
                    "data": {
                        "overall": result.overall,
                        "verdicts": result.verdicts,
                        "detail": result.detail,
                        "hint": result.hint,
                    }
                },
            )

        return await _run(_call())

    return pw_audit_all


def build_pw_audit_doc(deps: Deps, registry: Any) -> AsyncMcpTool:
    async def pw_audit_doc(
        viz_html: str = "",
        anchors: str = "[]",
        forbidden: str = "[]",
        path: str = "",
        schemes: str = "",
    ) -> str:
        """白名单探针·静态文档模式：把 viz_html 包成完整文档载入并跑 layout/content/console/contrast。
        （不做交互/动画/coupling——适合静态矢量图产物：电路图/化学结构式/受力图的回归自检。）
        viz_html 传片段/产物全文，或传 path 直读产物文件（二选一；大产物免粘贴防手抄缺字）。
        path 必须是 **VIZ_WORKDIR 内**的路径（作业目录是唯一可读写的宿主目录）。
        schemes：主题模式。"" 单跑当前；"dark,light" 双主题各跑一遍（配色错配必查，默认即此）。
        任主题 contrast FAIL（含隐形分子键）或 console 报错 → overall FAIL。"""

        async def _call() -> ProbeOutcome:
            wanted = tuple(
                part.strip() for part in (schemes or "").split(",") if part.strip()
            ) or checks.DEFAULT_SCHEMES
            result = await impl.run_audit(
                deps,
                impl.AuditRequest(
                    html=viz_html,
                    path=path,
                    anchors=impl.parse_list(anchors),
                    forbidden=impl.parse_list(forbidden),
                    schemes=wanted,
                    checks=AUDIT_DOC_CHECKS,
                ),
            )
            if not result.ok:
                raise AuditError(result.error or "internal", result.note)
            per_scheme = result.detail.get("per_scheme") or {}
            failed = [name for name, row in per_scheme.items() if row.get("verdict") == "FAIL"]
            return ProbeOutcome(
                name="audit_doc",
                extra={
                    "data": {
                        "overall": result.overall,
                        "schemes": result.schemes,
                        "failed_schemes": failed,
                        "per_scheme": per_scheme,
                    }
                },
            )

        return await _run(_call())

    return pw_audit_doc


# ---------------------------------------------------------------- 会话管理（2 个）
def build_pw_status(deps: Deps, registry: Any) -> AsyncMcpTool:
    async def pw_status() -> str:
        """浏览器会话状态：是否存活、当前 URL、日志条数。排查用。"""
        return await _run(session.status(deps))

    return pw_status


def build_pw_close(deps: Deps, registry: Any) -> AsyncMcpTool:
    async def pw_close() -> str:
        """关闭浏览器释放资源。任务收尾必调；下次任何 pw_* 会自动重启会话。"""
        return await _run(session.close(deps))

    return pw_close


# 名字 → 工厂。顺序就是工具清单的顺序。
TOOL_BUILDERS: tuple[tuple[str, ToolBuilder], ...] = (
    ("pw_set_content", build_pw_set_content),
    ("pw_save", build_pw_save),
    ("pw_patch", build_pw_patch),
    ("pw_eval", build_pw_eval),
    ("pw_click", build_pw_click),
    ("pw_hover", build_pw_hover),
    ("pw_drag", build_pw_drag),
    ("pw_click_at", build_pw_click_at),
    ("pw_wait", build_pw_wait),
    ("pw_console", build_pw_console),
    ("pw_resize", build_pw_resize),
    ("pw_ratchet_test", build_pw_ratchet_test),
    ("pw_viewport_coupling_test", build_pw_viewport_coupling_test),
    ("pw_audit_layout", build_pw_audit_layout),
    ("pw_audit_content", build_pw_audit_content),
    ("pw_audit_contrast", build_pw_audit_contrast),
    ("pw_audit_anim", build_pw_audit_anim),
    ("pw_audit_interact", build_pw_audit_interact),
    ("pw_audit_all", build_pw_audit_all),
    ("pw_audit_doc", build_pw_audit_doc),
    ("pw_status", build_pw_status),
    ("pw_close", build_pw_close),
)

__all__ = ["AUDIT_ALL_CHECKS", "AUDIT_DOC_CHECKS", "TOOL_BUILDERS"]
