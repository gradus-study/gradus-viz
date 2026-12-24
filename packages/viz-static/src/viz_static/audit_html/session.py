"""交互型工具的实现（`pw_set_content` / `pw_eval` / `pw_click` / `pw_save` …）。

REPL 式审计循环：`pw_save` 落盘 → `pw_set_content` 载入 → 探针取证 → `pw_patch` 精准修补 → 复载。

四条规则：

1. **落盘只写 `VIZ_WORKDIR`**：`pw_save` / `pw_patch` / `pw_set_content(path=…)` 的路径一律过
   `impl.confined_path()`，越界回 `bad_path`。
2. **不懒启动浏览器**：交互工具语义是"在当前页面上继续"，没有会话就报 `browser` 错误
   （`BrowserSession.require_page`），不会在空白页上执行再报一句难懂的 `document is not defined`。
3. **独占页面**：每个工具都在 `impl.leased()`（审计闸门 + 页面锁）里跑，避免与 `/audit/html`
   或另一个客户端交错换页。
4. **回包形状固定**（`{"ok":true, …}`；错误一律 `{"ok":false,"error":"…"}`）——
   这些 JSON 是模型看的东西，见 `tools.py` 的 `_run()`。
"""

from __future__ import annotations

import asyncio
from typing import Any

from viz_static.audit_html import impl
from viz_static.audit_html.browser import BrowserError
from viz_static.audit_html.checks import AuditError
from viz_static.audit_html.probes import _PROBE_JS, _as_audit_document
from viz_core.deps import Deps



async def set_content(deps: Deps, *, html: str = "", path: str = "") -> impl.ProbeOutcome:
    """载入页面并重置日志；`path` 相对/绝对都行，但必须在 `VIZ_WORKDIR` 内。"""
    if not html and not path:
        raise AuditError("bad_input", "html 与 path 至少给一个")
    src = "html"
    if path:
        _, html = impl.read_confined_text(deps.jobs, path)
        src = "path"
    async with impl.leased():
        page = await impl.BROWSER.page()
        impl.BROWSER.clear_logs()
        await page.set_content(_as_audit_document(html), wait_until="load")
        return impl.ProbeOutcome(
            name="set_content",
            key="",
            extra={"console_errors": impl.BROWSER.error_count(), "src": src},
        )


async def save(deps: Deps, *, path: str, html: str) -> impl.ProbeOutcome:
    """把片段写入作业目录里的 `path`（**唯一可写目录**：`VIZ_WORKDIR`）。"""
    file_path, size = impl.write_confined_text(deps.jobs, path, html)
    return impl.ProbeOutcome(name="save", key="", extra={"path": str(file_path), "bytes": size})


async def patch(
    deps: Deps, *, path: str, old: str, new: str, count: int = 1
) -> impl.ProbeOutcome:
    """精准替换（`old` 需唯一命中；`count=0` = 全部替换）—— 避免整文件重写。"""
    file_path, replacements, size = impl.patch_confined_text(deps.jobs, path, old, new, count)
    return impl.ProbeOutcome(
        name="patch",
        key="",
        extra={"replacements": replacements, "bytes": size, "path": str(file_path)},
    )


async def evaluate(deps: Deps, *, js: str = "", probe: str = "") -> impl.ProbeOutcome:
    """在当前页面上取值：`probe`（白名单探针名）优先，`js` 是兜底。"""
    if not probe and not js:
        raise AuditError("bad_input", "probe 与 js 至少给一个")
    async with impl.leased():
        if probe:
            src = _PROBE_JS.get(probe)
            if src is None:
                raise AuditError("bad_check", f"未知探针 {probe!r}；可选: {sorted(_PROBE_JS)}")
            page = await impl.BROWSER.require_page()
            return impl.ProbeOutcome(name=probe, extra={"data": await page.evaluate(src)})
        page = await impl.BROWSER.require_page()
        return impl.ProbeOutcome(name="eval", key="", extra={"data": await page.evaluate(js)})


async def _page_action(deps: Deps, action: str, fn: Any) -> None:
    """所有"点一下/挪一下"型工具的公共壳（同一个闸门 + 同一个 `{"ok": true}` 回包形状）。"""
    async with impl.leased():
        page = await impl.BROWSER.require_page()
        try:
            await fn(page)
        except Exception as exc:
            raise BrowserError(f"{action} 失败: {exc}") from exc


async def click(deps: Deps, *, selector: str) -> None:
    """CSS 选择器点击（等元素可点，超时 5s）。"""
    await _page_action(deps, "click", lambda page: page.click(selector, timeout=5000))


async def hover(deps: Deps, *, selector: str) -> None:
    """CSS 选择器悬停（触发 `:hover` / mouseenter）。"""
    await _page_action(deps, "hover", lambda page: page.hover(selector, timeout=5000))


async def drag(deps: Deps, *, x1: float, y1: float, x2: float, y2: float) -> None:
    """真实轨迹拖拽：move→down→分 5 步 move→up（滑块/拖拽交互验证）。"""

    async def _drag(page: Any) -> None:

        await page.mouse.move(x1, y1)
        await page.mouse.down()
        for i in range(1, 6):
            await page.mouse.move(x1 + (x2 - x1) * i / 5, y1 + (y2 - y1) * i / 5)
            await asyncio.sleep(0.02)
        await page.mouse.up()

    await _page_action(deps, "drag", _drag)


async def click_at(deps: Deps, *, x: float, y: float) -> None:
    """视口坐标点击（选择器点不到 canvas/SVG 内部时用）。"""
    await _page_action(deps, "click_at", lambda page: page.mouse.click(x, y))


async def wait(*, ms: int) -> None:
    """等待毫秒（动画采样间隔：两次 `pw_eval` 之间插一次 `pw_wait(1000)`）。"""

    await asyncio.sleep(max(0, min(ms, 15000)) / 1000)


async def resize(deps: Deps, *, width: int, height: int) -> None:
    """改视口尺寸（窄口响应式抽查：`pw_resize(360, 800)`）。"""
    await _page_action(
        deps, "resize", lambda page: page.set_viewport_size({"width": width, "height": height})
    )


async def console(deps: Deps, *, keep: bool = False) -> impl.ProbeOutcome:
    """读取累积的 console/pageerror 日志（默认读后清空；`keep=true` 保留）。"""
    logs = list(impl.BROWSER.logs)
    if not keep:
        impl.BROWSER.clear_logs()
    return impl.ProbeOutcome(
        name="console",
        key="",
        extra={
            "errors": sum(1 for kind, _ in logs if kind in ("error", "pageerror")),
            "logs": logs[-100:],
        },
    )


async def status(deps: Deps) -> impl.ProbeOutcome:
    """浏览器会话状态：是否存活、当前 URL、日志条数（排查用；**不**启动浏览器）。"""
    info = impl.BROWSER.status()
    url = ""
    alive = bool(info["alive"])
    if alive:
        try:
            url = (await impl.BROWSER.require_page()).url
        except Exception:
            alive = False
    return impl.ProbeOutcome(name="status", key="", extra={"alive": alive, "url": url, "logs": len(impl.BROWSER.logs)})


async def close(deps: Deps) -> None:
    """关闭浏览器释放资源（任务收尾必调；下次任何 `pw_*` 会自动重启会话）。"""
    async with impl.leased():
        await impl.BROWSER.close()


__all__ = [
    "click",
    "click_at",
    "close",
    "console",
    "drag",
    "evaluate",
    "hover",
    "patch",
    "resize",
    "save",
    "set_content",
    "status",
    "wait",
]
