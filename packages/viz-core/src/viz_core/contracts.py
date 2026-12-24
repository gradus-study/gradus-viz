"""Stable result contracts shared by the service and browser-audit layers.

What remains is the browser HTML audit result that is still consumed by
``viz-static`` and the service shell.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Mapping


# ---- /audit/html (headless Chromium probes): only the shape of the result lives here ----

# `error` 的闭集（`/audit/html`）：只描述审计入参、文件与浏览器失败。
AUDIT_ERROR_CODES = (
    "no_input",   # html / data_ref / path 一个都没给
    "data_ref",   # data_ref 解析失败（文件源报错）
    "read",       # 读文件失败（path 越界以外的 IO 错）
    "bad_path",   # path 为空 / 不在 VIZ_WORKDIR 之内
    "too_large",  # HTML 超过 VIZ_AUDIT_MAX_HTML_BYTES
    "bad_check",  # checks 里有不认识的检查项
    "browser",    # chromium 起不来 / 页面被关 / evaluate 抛错
    "busy",       # 审计闸门排队超时（同一时刻只跑一个审计：只有一个 page）
    "internal",   # 兜底：未预料的异常
)


@dataclass(slots=True)
class AuditResult:
    """`/audit/html` 的结果。**键集恒定**：成功 / 失败两条路 `to_json()` 的键完全一样。

    - `ok` = **"审计本身跑完了"**，不是"被审计的片段合格"；片段合格与否看 `overall` /
      `verdicts`（`PASS | FAIL | WARN | n/a`）。⇒ **HTTP 一律 200**，`ok=false` + `error`
      才是失败。
    - `error` ∈ `AUDIT_ERROR_CODES`（机器码）；人类可读的原因在 `note` 里。
    - `source` = 这次审的是谁（`{"kind": "html|data_ref|path", "label": …, "bytes": N}`）；
      `detail` / `hint` 是**探针原始输出**与修复提示（形状由探针决定 —— 它是模型可见的契约，
      不在这里二次加工）。
    """

    ok: bool = False
    error: str | None = None
    note: str = ""
    overall: str = "n/a"
    source: dict[str, Any] = field(default_factory=dict)
    checks: list[str] = field(default_factory=list)
    schemes: list[str] = field(default_factory=list)
    verdicts: dict[str, str] = field(default_factory=dict)
    detail: dict[str, Any] = field(default_factory=dict)
    hint: dict[str, str] = field(default_factory=dict)
    browser: dict[str, Any] = field(default_factory=dict)
    elapsed_ms: int = 0

    @classmethod
    def failed(
        cls, *, error: str, note: str = "", browser: Mapping[str, Any] | None = None
    ) -> "AuditResult":
        """直接构造失败结果；`error` 不在闭集里 = 编程错误（当场抛，别让它悄悄漏出去）。"""
        if error not in AUDIT_ERROR_CODES:
            raise ValueError(f"error 不在闭集里: {error!r}（见 contracts.AUDIT_ERROR_CODES）")
        return cls(ok=False, error=error, note=note, browser=dict(browser or {}))

    def failed_with(self, code: str, note: str = "") -> "AuditResult":
        """原地记失败并返回 self。"""
        if code not in AUDIT_ERROR_CODES:
            raise ValueError(f"error 不在闭集里: {code!r}（见 contracts.AUDIT_ERROR_CODES）")
        self.ok = False
        self.error = code
        if note:
            self.note = note if not self.note else f"{note}\n{self.note}".strip()
        return self

    def stamp_elapsed(self, started: float) -> "AuditResult":
        """记下从 `started`（`time.perf_counter()`）到现在的毫秒数。"""
        self.elapsed_ms = int((time.perf_counter() - started) * 1000)
        return self

    def to_json(self) -> dict[str, Any]:
        """对外形状。**键集恒定**（失败也带 `overall`/`verdicts`/`detail`）。"""
        return {
            "ok": self.ok,
            "error": self.error,
            "note": self.note,
            "overall": self.overall,
            "source": dict(self.source),
            "checks": list(self.checks),
            "schemes": list(self.schemes),
            "verdicts": dict(self.verdicts),
            "detail": dict(self.detail),
            "hint": dict(self.hint),
            "browser": dict(self.browser),
            "elapsed_ms": self.elapsed_ms,
        }
