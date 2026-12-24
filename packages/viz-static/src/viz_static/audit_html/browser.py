"""Chromium 会话 —— **单例、懒启动、串行使用**（唯一实现）。

浏览器用 `chromium-headless-shell`，比完整 chromium 省约三分之一内存，判定结果相同。
`playwright install --with-deps chromium` 会同时装好它和所需的系统库。换浏览器或启动开关会改变
"渲染后"的行为，必须用真实产物比对各项 verdict 和颜色；单元测试不启动浏览器，测不出这类差异。

三条设计取舍：

1. **懒启动**：进程起来时不碰 Chromium（空载 ≈0 内存；浏览器渲染进程很重），
   第一次 `/audit/html` 或任何 `pw_*` 工具才拉起。`close()` 由通道的 `shutdown` 钩子在关停时调。
2. **串行**：只有一个 page，探针靠 `set_content` 反复换页 —— 两个请求交错会互相换页。
   串行由调用方（`impl.py` 的 `GATE`）保证；本模块只负责"一次只服务一个"的页面状态。
3. **console 日志在会话里累积**：换页前由调用方 `clear_logs()`。
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

from viz_static.audit_html.public_files import PublicFileRoutes

DEFAULT_VIEWPORT: dict[str, int] = {"width": 1280, "height": 900}
DEFAULT_TIMEOUT_MS = 10000


# ---- 浏览器二进制与启动开关（**唯一一份**：`_launch()` 与两处 `status()` 都读这里，避免漂移）--------
# The two GPU switches save about 11 MiB on full chromium and cost nothing here: the probes never take
#   a screenshot. `--single-process` is left out: Chromium calls it unsupported, and a renderer crash
#   would then kill the whole browser, which only a container restart brings back.
CHANNEL = "chromium-headless-shell"
LAUNCH_ARGS = ("--no-sandbox", "--disable-gpu", "--disable-software-rasterizer")


class BrowserError(RuntimeError):
    """浏览器侧失败（起不来 / 页面被关掉 / evaluate 抛错）。调用方归一成 `error="browser"`。"""


class BrowserSession:
    """一个 chromium + 一个 page 的进程内单例（懒启动；`close()` 幂等）。"""

    def __init__(
        self,
        *,
        viewport: dict[str, int] | None = None,
        timeout_ms: int = DEFAULT_TIMEOUT_MS,
    ) -> None:
        self._viewport = dict(viewport or DEFAULT_VIEWPORT)
        self.timeout_ms = timeout_ms
        self._playwright: Any = None
        self._browser: Any = None
        self._page: Any = None
        self._init_lock = asyncio.Lock()
        self._use_lock = asyncio.Lock()
        # 累积的 console/pageerror：`(type, text)` 序列。
        self.logs: list[tuple[str, str]] = []

    # ---- 状态（诊断只报事实，不碰浏览器）------------------------------------------------
    @property
    def alive(self) -> bool:
        return self._page is not None

    @property
    def version(self) -> str | None:
        """chromium 版本（启动后才有；未启动 = None，诊断里据此报 false）。"""
        try:
            return str(self._browser.version) if self._browser is not None else None
        except Exception:  # 浏览器已死时读属性会抛
            return None

    # ---- 会话使用 ----------------------------------------------------------------------
    @property
    def use_lock(self) -> asyncio.Lock:
        """页面级互斥（`impl.run_audit` 用它把一次审计从头到尾占住，防换页交错）。"""
        return self._use_lock

    async def page(self) -> Any:
        """懒启动并返回 page（并发首次调用只会拉起一个浏览器）。"""
        if self._page is None:
            async with self._init_lock:
                if self._page is None:
                    await self._launch()
        return self._page

    async def require_page(self) -> Any:
        """**不**拉起浏览器：只有已经活着才回 page，否则抛 `BrowserError`。

        交互型工具（`pw_eval` / `pw_click` / `pw_console` …）用这个 —— 它们语义上是
        "在当前页面上继续"，没页面时报错比偷偷起一个空浏览器（然后 evaluate 报
        "document is not defined" 之类）更好诊断。
        """
        if self._page is None:
            raise BrowserError(
                "浏览器会话未启动：先 pw_set_content(html=…|path=…) 或 pw_audit_all(…) 载入页面"
            )
        return self._page

    def status(self) -> dict[str, Any]:
        return {
            "channel": CHANNEL,
            "alive": self.alive,
            "version": self.version,
            "executable": chromium_executable(),
            "viewport": dict(self._viewport),
            "default_timeout_ms": self.timeout_ms,
            "log_lines": len(self.logs),
        }

    async def _launch(self) -> None:
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:  # 镜像没装 playwright（本地跑单测时也会走到这）
            raise BrowserError(f"playwright 未安装：{exc}") from exc

        try:
            self._playwright = await async_playwright().start()
            # 二进制与开关见文件顶部的 CHANNEL / LAUNCH_ARGS。
            self._browser = await self._playwright.chromium.launch(
                args=list(LAUNCH_ARGS), channel=CHANNEL
            )
            self._page = await self._browser.new_page(viewport=self._viewport)
            await PublicFileRoutes().install(self._page)
        except Exception as exc:
            await self.close()
            raise BrowserError(f"chromium 启动失败：{type(exc).__name__}: {exc}") from exc

        self.logs = []

        def _on_console(message: Any) -> None:
            self.logs.append((message.type, message.text))

        def _on_pageerror(error: Any) -> None:
            self.logs.append(("pageerror", str(error)))

        self._page.on("console", _on_console)
        self._page.on("pageerror", _on_pageerror)
        self._page.set_default_timeout(self.timeout_ms)

    def clear_logs(self) -> None:
        self.logs = []

    def errors(self) -> list[str]:
        """console/pageerror 里的错误文本（只看 error/pageerror）。"""
        return [text for kind, text in self.logs if kind in ("error", "pageerror")]

    def error_count(self) -> int:
        return len(self.errors())

    async def close(self) -> None:
        """关浏览器并释放 playwright（幂等；任何异常都吞掉 —— 关停路径不该再抛）。"""
        try:
            if self._browser is not None:
                await self._browser.close()
            if self._playwright is not None:
                await self._playwright.stop()
        except Exception:
            pass
        finally:
            self._playwright = None
            self._browser = None
            self._page = None
            self.logs = []


__all__ = [
    "BrowserError",
    "BrowserSession",
    "CHANNEL",
    "DEFAULT_TIMEOUT_MS",
    "DEFAULT_VIEWPORT",
    "LAUNCH_ARGS",
]


def chromium_executable() -> str | None:
    """镜像里**当前通道**二进制的绝对路径（不启动浏览器的静态探测，给 `GET /` 的 diagnostics 用）。

    只看 playwright 的浏览器根目录（`PLAYWRIGHT_BROWSERS_PATH`，本镜像 = `/ms-playwright`）。
    路径形状随 playwright 版本变（`chromium-<build>/chrome-linux64/chrome` 或
    `chrome-linux/chrome`）——两种都认；本地开发机上没装就是 `None`（诊断报 false，不报错）。

    **按 `CHANNEL` 选**：headless shell 的二进制在
    `chromium_headless_shell-<build>/chrome-headless-shell-linux64/chrome-headless-shell`，
    只 glob `chromium-*` 会漏掉它。全量 chromium 的路径作为**回退**保留。
    """
    root = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or "/ms-playwright")
    patterns = (
        (
            "chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell",
            "chromium-*/chrome-linux*/chrome",
        )
        if CHANNEL == "chromium-headless-shell"
        else ("chromium-*/chrome-linux*/chrome",)
    )
    for pattern in patterns:
        for candidate in sorted(root.glob(pattern)):
            return str(candidate)
    return None
