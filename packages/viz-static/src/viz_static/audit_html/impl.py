"""`/audit/html` 的编排层 —— **唯一一份**（HTTP 面与 MCP 面都走这里）。

四条规则：

1. **测量口径不在这里**：探针 JS 在 `probes.py`（含"不能用 `documentElement`"的警告），
   测量/判定在 `checks.py`。本模块只做**入参归一 → 取来源 → 过闸门 → 编排**。
2. **失败一律结构化返回**：本模块只抛 `AuditError`（闭集机器码，`contracts.AUDIT_ERROR_CODES`）
   与 `BrowserError`；HTTP 面据此回 **200 + ok=false**（`AuditResult`），MCP 面回
   `{"ok":false,"error":...}`。未预料的异常在 `run_audit` 里兜成 `error="internal"`
   —— **审计永远不给 5xx**（服务端结果契约）。
3. **并发**：审计使用独立闸门，不与渲染作业共用线程或浏览器会话。
   审计**自己**必须串行（`GATE` + `BROWSER.use_lock`）：会话只有一个 page，探针靠换页工作。
4. **产物只写 `VIZ_WORKDIR`**（`deps.jobs.base`）：`pw_save` / `pw_patch` / `path=` 全部被
   `confined_path()` 关在这个目录里。
"""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Iterable, Mapping

from viz_static.audit_html.browser import BrowserError, BrowserSession
from viz_static.audit_html.checks import (
    ALL_CHECKS,
    DEFAULT_SCHEMES,
    DYNAMIC_CHECKS,
    SCHEMES,
    STATIC_CHECKS,
    AuditError,
    anim_probe,
    coupling_test,
    interact_probe,
    load_document,
    ratchet_test,
    run_static,
)
from viz_static.settings import AuditSettings
from viz_core.contracts import AuditResult
from viz_core.deps import Deps
from viz_core.execution import Busy, ExecutionGate
from viz_core.files import FileSourceError
from viz_core.jobs import JobStore

# ---- 通道自己的旋钮（经设置类在导入期求值一次）----------------------------------------------
SETTINGS = AuditSettings.from_env()
MAX_HTML_BYTES = SETTINGS.max_html_bytes
QUEUE_TIMEOUT_S = SETTINGS.queue_timeout_s
BROWSER_TIMEOUT_MS = SETTINGS.browser_timeout_ms

# ---- 进程内单例（懒启动）-------------------------------------------------------------------
# `BROWSER`：只有一个 chromium + 一个 page（`BrowserSession` 的 docstring 说明为什么）。
# `GATE`：审计串行（与渲染闸门相互独立）。
BROWSER = BrowserSession(timeout_ms=BROWSER_TIMEOUT_MS)
GATE = ExecutionGate(1, QUEUE_TIMEOUT_S)


@dataclass(frozen=True)
class ProbeOutcome:
    """一个工具/探针的输出（`pw_ratchet_test` 用 `test`，其余用 `probe`）。

    这些 JSON 是**模型看到的**东西，形状固定：`{"ok": true, "probe"|"test": <名字>, ...extra}`。
    """

    name: str
    extra: dict[str, Any] = field(default_factory=dict)
    key: str = "probe"  # "probe" | "test"（ratchet/coupling 用 test）| ""（不带这个键）

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"ok": True}
        if self.key:  # 有些回包没有 probe/test 键（pw_status 之类）
            out[self.key] = self.name
        out.update(self.extra)
        return out


# ---------------------------------------------------------------- 入参归一
def parse_list(value: str | Iterable[str] | None) -> tuple[str, ...]:
    """`anchors` / `forbidden`：JSON 数组字符串（MCP 面）或真列表（HTTP 面）都吃。"""
    if value is None:
        return ()
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return ()
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise AuditError("bad_input", f"JSON 数组解析失败: {exc}") from exc
        if not isinstance(parsed, list):
            raise AuditError("bad_input", f"要 JSON 数组，收到 {type(parsed).__name__}")
        return tuple(str(item) for item in parsed)
    return tuple(str(item) for item in value)


@dataclass(frozen=True)
class AuditRequest:
    """一次审计的入参。**归一放在这里**：`normalized()` 是唯一校验入口（HTTP / MCP 共用）。"""

    html: str = ""
    data_ref: str = ""
    path: str = ""
    anchors: tuple[str, ...] = ()
    forbidden: tuple[str, ...] = ()
    schemes: tuple[str, ...] = DEFAULT_SCHEMES
    checks: tuple[str, ...] = ALL_CHECKS
    trigger_selector: str = ""
    gap_ms: int = 600
    idle_ticks: int = 4
    ticks: int = 8
    interval_ms: int = 1500
    slack: int = 20
    max_growth: int = 40
    host_heights: str = "400,700,1000"
    tolerance: int = 30

    def normalized(self) -> "AuditRequest":
        """校验 `checks` / `schemes`（去重、保序）。未知名字一律 `bad_check`，不静默忽略。"""
        checks: list[str] = []
        for name in self.checks:
            key = str(name).strip().lower()
            if key not in ALL_CHECKS:
                raise AuditError("bad_check", f"未知检查项 {name!r}；可选: {list(ALL_CHECKS)}")
            if key not in checks:
                checks.append(key)
        if not checks:
            raise AuditError("bad_check", f"checks 为空；可选: {list(ALL_CHECKS)}")
        schemes: list[str] = []
        for name in self.schemes:
            key = str(name).strip().lower()
            if key not in SCHEMES:
                raise AuditError("bad_check", f"未知主题 {name!r}；可选: {list(SCHEMES)}")
            if key not in schemes:
                schemes.append(key)
        return AuditRequest(
            html=self.html,
            data_ref=self.data_ref,
            path=self.path,
            anchors=tuple(self.anchors),
            forbidden=tuple(self.forbidden),
            schemes=tuple(schemes) or DEFAULT_SCHEMES,
            checks=tuple(checks),
            trigger_selector=self.trigger_selector,
            gap_ms=self.gap_ms,
            idle_ticks=self.idle_ticks,
            ticks=self.ticks,
            interval_ms=self.interval_ms,
            slack=self.slack,
            max_growth=self.max_growth,
            host_heights=self.host_heights,
            tolerance=self.tolerance,
        )

    @property
    def static_checks(self) -> tuple[str, ...]:
        return tuple(c for c in self.checks if c in STATIC_CHECKS)

    @property
    def dynamic_checks(self) -> tuple[str, ...]:
        return tuple(c for c in self.checks if c in DYNAMIC_CHECKS)


# ---------------------------------------------------------------- 来源解析
@dataclass(frozen=True)
class AuditSource:
    """被审计的那份 HTML 从哪来（`kind` 三选一：内联片段 / OWUI 文件 / 作业目录里的文件）。"""

    kind: str  # html | data_ref | path
    label: str
    html: str

    def describe(self) -> dict[str, Any]:
        return {"kind": self.kind, "label": self.label, "bytes": len(self.html.encode("utf-8"))}


async def resolve_source(
    *, html: str = "", data_ref: str = "", path: str = "", deps: Deps
) -> AuditSource:
    """三种入参取一份 HTML；**优先级 `data_ref` > `path` > `html`**。

    没给任何输入 → `no_input`；`path` 越界 → `bad_path`；超过 `VIZ_AUDIT_MAX_HTML_BYTES` → `too_large`。
    """
    if data_ref.strip():
        text = await _read_data_ref(deps, data_ref.strip())
        return _capped(AuditSource(kind="data_ref", label=data_ref.strip(), html=text))
    if path.strip():
        file_path, text = read_confined_text(deps.jobs, path)
        return _capped(AuditSource(kind="path", label=str(file_path), html=text))
    if html.strip():
        return _capped(AuditSource(kind="html", label="inline", html=html))
    raise AuditError("no_input", "html / data_ref / path 至少给一个")


async def _read_data_ref(deps: Deps, file_id: str) -> str:
    """OWUI 文件 → 文本（与 `viz_file_size` 同一个 `FileResolver`；读盘放线程里，避免阻塞事件循环）。"""
    try:
        payload = await asyncio.to_thread(deps.files.read, file_id)
    except FileSourceError as exc:
        raise AuditError("data_ref", f"{type(exc).__name__}: {exc}") from exc
    except Exception as exc:  # 文件源之外的意外（不该有，但不能变成 5xx）
        raise AuditError("data_ref", f"{type(exc).__name__}: {exc}") from exc
    return payload.content.decode("utf-8", errors="replace")


def _capped(source: AuditSource) -> AuditSource:
    size = len(source.html.encode("utf-8"))
    if size > MAX_HTML_BYTES:
        raise AuditError(
            "too_large",
            f"{source.kind}={source.label} 有 {size} 字节 > VIZ_AUDIT_MAX_HTML_BYTES={MAX_HTML_BYTES}",
        )
    return source


# ---------------------------------------------------------------- 作业目录（唯一可写的地方）
def workdir_root(jobs: JobStore) -> Path:
    """`VIZ_WORKDIR`（`jobs.base`）—— 审计**唯一**的读写根（`confined_path()` 的边界）。"""
    return Path(jobs.base)


def confined_path(jobs: JobStore, raw: str) -> Path:
    """把调用方给的 path 解析到 `VIZ_WORKDIR` 之内；越界 = `bad_path`。

    只允许作业目录，避免"诊断端点顺手写别处的数据"。相对路径按 `VIZ_WORKDIR` 解析；`.resolve()`
    会把已存在的符号链接解掉，所以 `link -> /etc/passwd` 这类绕法同样判越界。
    """
    text = (raw or "").strip()
    if not text:
        raise AuditError("bad_path", "path 为空")
    root = workdir_root(jobs).resolve()
    candidate = Path(text)
    resolved = (candidate if candidate.is_absolute() else root / candidate).resolve()
    if resolved != root and not resolved.is_relative_to(root):
        raise AuditError("bad_path", f"path 必须在 VIZ_WORKDIR({root}) 之内（收到 {text}）")
    return resolved


def read_confined_text(jobs: JobStore, raw: str) -> tuple[Path, str]:
    file_path = confined_path(jobs, raw)
    try:
        return file_path, file_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise AuditError("read", f"读取 {file_path} 失败: {exc}") from exc


def write_confined_text(jobs: JobStore, raw: str, text: str) -> tuple[Path, int]:
    file_path = confined_path(jobs, raw)
    try:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(text, encoding="utf-8")
    except OSError as exc:
        raise AuditError("read", f"写入 {file_path} 失败: {exc}") from exc
    return file_path, len(text.encode("utf-8"))


def patch_confined_text(
    jobs: JobStore, raw: str, old: str, new: str, count: int = 1
) -> tuple[Path, int, int]:
    """精准替换（`old` 需唯一命中；`count=0` = 全部替换）。"""
    file_path, text = read_confined_text(jobs, raw)
    hits = text.count(old)
    if hits == 0:
        raise AuditError("bad_input", "old 未在文件中命中，未做替换")
    if count == 1 and hits > 1:
        raise AuditError(
            "bad_input",
            f"old 命中 {hits} 处（不唯一），请多带上下文使其唯一，或传 count=0 全部替换",
        )
    _, size = write_confined_text(jobs, raw, text.replace(old, new, 1 if count == 1 else -1))
    return file_path, (1 if count == 1 else hits), size


# ---------------------------------------------------------------- 闸门
@asynccontextmanager
async def leased() -> AsyncIterator[None]:
    """审计闸门 + 页面互斥（HTTP 面与 MCP 面共用）。排队超时 → `AuditError("busy")`。

    ⚠ 顺序固定：先拿闸门再拿页面锁；两把锁都只有一个名额，反序会与 `run_audit` 形成死等。
    """
    try:
        async with GATE.lease():
            async with BROWSER.use_lock:
                yield
    except Busy as exc:
        raise AuditError("busy", str(exc)) from exc


# ---------------------------------------------------------------- 编排
def _overall(verdicts: Mapping[str, str]) -> str:
    """总判定：任一 FAIL/EMPTY ⇒ FAIL；否则有 WARN ⇒ WARN；全 n/a ⇒ n/a；其余 PASS。"""
    values = [v for v in verdicts.values() if v]
    if any(v in ("FAIL", "EMPTY") for v in values):
        return "FAIL"
    if any(v == "WARN" for v in values):
        return "WARN"
    if not values or all(v == "n/a" for v in values):
        return "n/a"
    return "PASS"


def _interacted_selector(interact: Mapping[str, Any] | None) -> str:
    """把 interact 阶段找到的选择器交给 ratchet。"""
    if not interact:
        return ""
    return str(interact.get("selector") or "")


async def audit_once(session: BrowserSession, source: AuditSource, req: AuditRequest) -> AuditResult:
    """**已持有闸门**时的编排：动态四项跑在"刚载入"的页面上，静态各主题遍放最后。

    coupling/ratchet 各自会 `set_content` 一次（换页），
    所以必须放在"需要在同一页面上连续取数"的 anim/interact 之后。
    """
    result = AuditResult(
        ok=True,
        source=source.describe(),
        checks=list(req.checks),
        schemes=list(req.schemes) if req.static_checks else [],
    )
    dynamic_errors = 0
    if req.dynamic_checks or "console" in req.checks:
        dynamic_errors = await load_document(session, source.html)
    if "anim" in req.checks:
        anim = await anim_probe(session, gap_ms=req.gap_ms)
        result.verdicts["anim"] = str(anim["verdict"])
        result.detail["anim"] = anim
    else:
        anim = None
    if "interact" in req.checks:
        interact = await interact_probe(session, selector=req.trigger_selector)
        result.verdicts["interact"] = str(interact["verdict"])
        result.detail["interact"] = interact
    else:
        interact = None
    if "console" in req.checks and not req.static_checks:
        result.verdicts["console"] = "PASS" if dynamic_errors == 0 else "FAIL"
        result.detail["console"] = {"errors": dynamic_errors, "samples": session.errors()[:3]}

    if req.static_checks:
        static = await run_static(
            session,
            html=source.html,
            anchors=req.anchors,
            forbidden=req.forbidden,
            schemes=req.schemes,
            checks=req.checks,
        )
        result.detail["per_scheme"] = static["per_scheme"]
        for name, value in static["verdicts"].items():
            result.verdicts[name] = value

    if "coupling" in req.checks:
        coupling = await coupling_test(
            session, html=source.html, host_heights=req.host_heights, tolerance=req.tolerance
        )
        result.verdicts["coupling"] = str(coupling["verdict"])
        result.detail["coupling"] = coupling
        result.detail["coupling_delta"] = coupling["coupling_delta"]
        result.hint["coupling"] = str(coupling["hint"])
    if "ratchet" in req.checks:
        ratchet = await ratchet_test(
            session,
            html=source.html,
            trigger_selector=req.trigger_selector or _interacted_selector(interact),
            idle_ticks=req.idle_ticks,
            ticks=req.ticks,
            interval_ms=req.interval_ms,
            slack=req.slack,
            max_growth=req.max_growth,
        )
        result.verdicts["ratchet"] = str(ratchet["verdict"])
        result.detail["ratchet"] = ratchet
        result.detail["ratchet_growth"] = ratchet["trigger"]["growth"]
        result.hint["ratchet"] = str(ratchet["hint"])
    if anim is not None:
        result.detail["anim_sample_a"] = anim["sample_a"]
    result.overall = _overall(result.verdicts)
    return result


async def run_audit(deps: Deps, req: AuditRequest) -> AuditResult:
    """`/audit/html` 的主入口：**任何失败都回 `AuditResult`**（HTTP 一律 200）。"""
    started = time.perf_counter()
    result = AuditResult(ok=False, browser=BROWSER.status())
    try:
        request = req.normalized()
        source = await resolve_source(
            html=request.html, data_ref=request.data_ref, path=request.path, deps=deps
        )
    except AuditError as exc:
        return result.failed_with(exc.code, exc.message).stamp_elapsed(started)

    try:
        async with leased():
            result = await audit_once(BROWSER, source, request)
            result.browser = BROWSER.status()
    except AuditError as exc:
        return result.failed_with(exc.code, exc.message).stamp_elapsed(started)
    except BrowserError as exc:
        return result.failed_with("browser", str(exc)).stamp_elapsed(started)
    except Exception as exc:  # 兜底：探针的意外异常**不能**变 5xx（审计失败一律 HTTP 200 + ok=false）
        return result.failed_with(
            "internal", f"{type(exc).__name__}: {exc}"
        ).stamp_elapsed(started)
    return result.stamp_elapsed(started)


# ---------------------------------------------------------------- 诊断 / 关停钩子
def diagnostics(deps: Deps) -> dict[str, object]:
    """给 `GET /` 的诊断片段：检查项清单、限额、路径边界、chromium 状态（**不启动浏览器**）。"""
    return {
        "audit": {
            "checks": list(ALL_CHECKS),
            "default_schemes": list(DEFAULT_SCHEMES),
            "max_html_bytes": MAX_HTML_BYTES,
            "queue_timeout_s": QUEUE_TIMEOUT_S,
            "in_use": GATE.in_use,
            "path_scope": str(workdir_root(deps.jobs)),
            # 探针口径里最容易踩的两条直接写进诊断（诊断不说谎 ⇒ 也不省略关键事实）
            "host_height_formula": "contentWindow.document.body.scrollHeight + 20",
            "ratchet_thresholds": {"max_growth_px": 40, "monotonic_ratio": 0.6, "slack_px": 20},
            "coupling_threshold_px": 30,
        },
        "chromium": BROWSER.status(),
    }


async def shutdown() -> None:
    """进程关停钩子：关掉 chromium（懒启动 ⇒ 没审计过就等于什么都没做）。"""
    await BROWSER.close()


__all__ = [
    "ALL_CHECKS",
    "DEFAULT_SCHEMES",
    "AuditError",
    "AuditRequest",
    "AuditSource",
    "BROWSER",
    "GATE",
    "ProbeOutcome",
    "audit_once",
    "confined_path",
    "diagnostics",
    "leased",
    "patch_confined_text",
    "read_confined_text",
    "resolve_source",
    "run_audit",
    "shutdown",
    "workdir_root",
    "write_confined_text",
]
