"""`audit_html` 通道的单元测试（**不需要 docker、不需要 chromium**）。

覆盖四类不变量：
1. **路径边界**：`confined_path()` 只放行 `VIZ_WORKDIR` 内的路径（`..`、绝对路径、符号链接都拦）。
2. **契约**：`ProbeOutcome` 的回包形状（工具 JSON 的键）、`AuditResult` 键集恒定、
   错误码闭集；`AuditRequest.normalized()` 的校验。
3. **编排**：`run_static()` 用 stub 页面验证"跨主题取最坏 + console 只在被要求时判定"。
4. **两个面共用一份实现**：MCP 工具的错误归一（`{"ok":false,"error":…}`）与 HTTP 的 `ok=false`。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from viz_static.audit_html import checks, impl, session, tools
from viz_static.audit_html.browser import BrowserSession
from viz_static.audit_html.checks import AuditError
from viz_core.contracts import AUDIT_ERROR_CODES, AuditResult
from viz_core.deps import Deps
from viz_core.execution import ExecutionGate
from viz_core.files import build_file_resolver
from viz_core.jobs import JobStore


def _deps(tmp_path: Path) -> Deps:
    return Deps(
        jobs=JobStore(base=tmp_path / "viz", ttl_s=1),
        gate=ExecutionGate(1, 5),
        files=build_file_resolver({}),
    )


# ---------------------------------------------------------------- 1. 路径边界
def test_confined_path_allows_only_the_workdir(tmp_path: Path) -> None:
    deps = _deps(tmp_path)
    root = deps.jobs.base
    inside_rel = impl.confined_path(deps.jobs, "shot/storyboard.html")
    inside_abs = impl.confined_path(deps.jobs, str(root / "shot" / "b.html"))
    assert inside_rel == (root / "shot" / "storyboard.html")
    assert inside_abs == (root / "shot" / "b.html")

    for bad in ("/etc/passwd", "../escape.html", "a/../../escape.html", "", "   "):
        with pytest.raises(AuditError) as err:
            impl.confined_path(deps.jobs, bad)
        assert err.value.code == "bad_path"


def test_confined_path_blocks_symlink_escape(tmp_path: Path) -> None:
    """`link -> /etc` 这类绕法也要判越界（`.resolve()` 先把已存在的符号链接解掉）。"""
    deps = _deps(tmp_path)
    deps.jobs.ensure()
    link = deps.jobs.base / "out"
    try:
        link.symlink_to(Path("/etc"))
    except OSError:  # 无权限/不支持符号链接的环境 —— 跳过这条，不算失败
        pytest.skip("本环境不支持创建符号链接")
    with pytest.raises(AuditError) as err:
        impl.confined_path(deps.jobs, "out/passwd")
    assert err.value.code == "bad_path"


def test_write_and_patch_stay_inside_workdir(tmp_path: Path) -> None:
    deps = _deps(tmp_path)
    path, size = impl.write_confined_text(deps.jobs, "frag.html", "<p>hi</p>")
    assert path == deps.jobs.base / "frag.html" and size == len("<p>hi</p>")
    assert path.exists()
    same, replacements, _ = impl.patch_confined_text(deps.jobs, "frag.html", "hi", "yo")
    assert same == path and replacements == 1
    assert path.read_text(encoding="utf-8") == "<p>yo</p>"
    with pytest.raises(AuditError):  # old 命中 0 处
        impl.patch_confined_text(deps.jobs, "frag.html", "nope", "x")


# ---------------------------------------------------------------- 2. 契约
def test_parse_list_accepts_json_string_and_sequence() -> None:
    assert impl.parse_list('["Origin","TTL"]') == ("Origin", "TTL")
    assert impl.parse_list(["a", "b"]) == ("a", "b")
    assert impl.parse_list("") == () and impl.parse_list(None) == ()
    with pytest.raises(AuditError) as err:
        impl.parse_list("{not json")
    assert err.value.code == "bad_input"
    with pytest.raises(AuditError):
        impl.parse_list('{"a":1}')  # JSON 但不是数组


def test_audit_request_normalized_validates_and_dedupes() -> None:
    req = impl.AuditRequest(checks=("layout", "layout", "CONTRAST"), schemes=["DARK"]).normalized()
    assert req.checks == ("layout", "contrast") and req.schemes == ("dark",)
    assert req.static_checks == ("layout", "contrast")
    assert req.dynamic_checks == ()
    assert impl.AuditRequest().normalized().checks == checks.ALL_CHECKS
    assert impl.AuditRequest().normalized().schemes == checks.DEFAULT_SCHEMES
    for bad in (impl.AuditRequest(checks=("nope",)), impl.AuditRequest(checks=()),
                impl.AuditRequest(schemes=("solarized",))):
        with pytest.raises(AuditError) as err:
            bad.normalized()
        assert err.value.code == "bad_check"


def test_probe_outcome_keeps_the_old_payload_shapes() -> None:
    """回包形状是模型可见的契约，别顺手改。"""
    assert impl.ProbeOutcome(name="layout", extra={"data": {}}).to_json() == {
        "ok": True, "probe": "layout", "data": {}}
    assert impl.ProbeOutcome(name="ratchet", key="test", extra={"verdict": "FAIL"}).to_json() == {
        "ok": True, "test": "ratchet", "verdict": "FAIL"}
    assert impl.ProbeOutcome(name="status", key="", extra={"alive": False}).to_json() == {
        "ok": True, "alive": False}


def test_audit_result_key_set_is_constant() -> None:
    ok = AuditResult(ok=True, overall="PASS")
    failed = AuditResult.failed(error="busy", note="排队超时")
    assert set(ok.to_json()) == set(failed.to_json())
    assert failed.to_json()["ok"] is False and failed.to_json()["error"] == "busy"
    assert set(AuditResult().to_json()) == {
        "ok", "error", "note", "overall", "source", "checks", "schemes", "verdicts",
        "detail", "hint", "browser", "elapsed_ms",
    }
    with pytest.raises(ValueError):  # 闭集之外的码 = 编程错误
        AuditResult.failed(error="whatever")
    assert "bad_path" in AUDIT_ERROR_CODES and "browser" in AUDIT_ERROR_CODES


def test_run_audit_reports_input_errors_without_touching_the_browser(tmp_path: Path) -> None:
    deps = _deps(tmp_path)
    for req, code in (
        (impl.AuditRequest(), "no_input"),
        (impl.AuditRequest(path="/etc/passwd"), "bad_path"),
        (impl.AuditRequest(html="<p>x</p>", checks=("nope",)), "bad_check"),
    ):
        result = asyncio.run(impl.run_audit(deps, req))
        assert result.ok is False and result.error == code
        assert result.browser == impl.BROWSER.status()  # 诊断片段仍然带着（键集恒定）
        assert not impl.BROWSER.alive  # 入参错**不该**拉起浏览器


# ---------------------------------------------------------------- 3. 编排（stub 页面）
class _StubPage:
    """假页面：按内容回放预置的 JS 结果，并记录调用顺序。"""

    def __init__(self, results: dict[str, Any], errors: dict[str, int] | None = None) -> None:
        self.results = results
        self.errors = errors or {}
        self.calls: list[tuple[str, Any]] = []
        self.scheme: str | None = None
        self.content = ""

    async def goto(self, url: str) -> None:
        self.calls.append(("goto", url))

    async def set_content(self, html: str, wait_until: str | None = None) -> None:
        self.content = html
        self.calls.append(("set_content", html[:40]))

    async def emulate_media(self, color_scheme: str) -> None:
        self.scheme = color_scheme
        self.calls.append(("emulate_media", color_scheme))

    async def evaluate(self, js: str) -> Any:
        self.calls.append(("evaluate", js[:40]))
        for marker, value in self.results.items():
            if marker in js:
                return value
        raise AssertionError(f"stub 没有为这段 JS 配结果: {js[:80]}")


class _StubSession(BrowserSession):
    """只覆盖 `page()`/日志三件套：`run_static` 需要的就是这些。"""

    def __init__(self, page: _StubPage, errors: list[str] | None = None) -> None:
        super().__init__()
        self._stub_page = page
        self.errors_list = errors or []

    async def page(self) -> Any:  # type: ignore[override]
        return self._stub_page

    def clear_logs(self) -> None:  # type: ignore[override]
        """清日志（stub 不做别的事）。"""

    def errors(self) -> list[str]:  # type: ignore[override]
        return list(self.errors_list)

    def error_count(self) -> int:  # type: ignore[override]
        return len(self.errors_list)


def test_run_static_takes_the_worst_scheme_and_only_reports_requested_checks() -> None:
    page = _StubPage(
        {
            "querySelectorAll('body *')": {"elements": 3, "verdict": "PASS", "docOverflowX": 0, "culprits": []},
            "document.body.innerText": {"miss": [], "viol": []},
            "offenders": {"min_ratio": 1.2, "offenders": [], "offender_n": 0, "shapes": 4,
                          "bg_painted_by_fragment": True, "verdict": "FAIL"},
        }
    )
    stub = _StubSession(page)
    out = asyncio.run(
        checks.run_static(
            stub, html="<p>x</p>", anchors=("x",), forbidden=(), schemes=("dark", "light"),
            checks=("layout", "content", "contrast", "console"),
        )
    )
    assert out["verdicts"] == {"layout": "PASS", "content": "PASS", "contrast": "FAIL", "console": "PASS"}
    assert set(out["per_scheme"]) == {"dark", "light"}
    assert [c for c in page.calls if c[0] == "emulate_media"][-1] == ("emulate_media", "dark")  # 收尾回 dark

    # 只要 contrast 时：其他三项必须是 n/a（不许拿"没测过"的 0 错误顶 PASS）
    page2 = _StubPage({"offenders": {"min_ratio": None, "offenders": [], "offender_n": 0,
                                     "shapes": 0, "bg_painted_by_fragment": False, "verdict": "n/a"}})
    out2 = asyncio.run(
        checks.run_static(_StubSession(page2), html="<p>x</p>", anchors=(), forbidden=(),
                          schemes=("dark",), checks=("contrast",))
    )
    assert out2["verdicts"] == {"layout": "n/a", "content": "n/a", "contrast": "n/a", "console": "n/a"}
    assert all("layout" not in str(c[1]) and "innerText" not in str(c[1])
               for c in page2.calls if c[0] == "evaluate")


def test_load_document_navigates_away_before_loading(tmp_path: Path) -> None:
    """陈旧定时器防护：载入前先 `about:blank`（原因见 `checks.load_document` 的 docstring）。"""
    page = _StubPage({})
    stub = _StubSession(page, errors=["boom"])
    errors = asyncio.run(checks.load_document(stub, "<p>x</p>", settle_s=0))
    assert errors == 1
    assert [c[0] for c in page.calls][:2] == ["goto", "set_content"]
    assert page.calls[0][1] == "about:blank"


def test_gate_serializes_audits(tmp_path: Path) -> None:
    """审计闸门：第二个请求排队（`busy`），且 HTTP 面与 MCP 面共用同一把（`impl.GATE`）。"""
    async def main() -> None:
        impl.GATE.queue_timeout_s = 0.05
        try:
            async with impl.leased():
                with pytest.raises(AuditError) as err:
                    async with impl.leased():
                        pass
                assert err.value.code == "busy"
        finally:
            impl.GATE.queue_timeout_s = impl.QUEUE_TIMEOUT_S
            assert impl.GATE.in_use == 0

    asyncio.run(main())


# ---------------------------------------------------------------- 4. MCP 面的错误归一
def test_mcp_tools_error_envelope_and_workdir_only_writes(tmp_path: Path) -> None:
    deps = _deps(tmp_path)
    save = tools.build_pw_save(deps, None)  # type: ignore[arg-type]
    bad = json.loads(asyncio.run(save(path="/etc/x.html", html="<p>")))  # type: ignore[arg-type]
    assert bad["ok"] is False and "VIZ_WORKDIR" in bad["error"]
    good = json.loads(asyncio.run(save(path="a/b.html", html="<p>hi</p>")))  # type: ignore[arg-type]
    assert good["ok"] is True and good["bytes"] == len("<p>hi</p>")
    assert (deps.jobs.base / "a" / "b.html").exists()
    assert not Path("/etc/x.html").exists()

    patch = tools.build_pw_patch(deps, None)  # type: ignore[arg-type]
    missing = json.loads(asyncio.run(patch(path="a/b.html", old="zz", new="y")))  # type: ignore[arg-type]
    assert missing["ok"] is False and "未在文件中命中" in missing["error"]

    wait = tools.build_pw_wait(deps, None)  # type: ignore[arg-type]
    assert json.loads(asyncio.run(wait(ms=1))) == {"ok": True}  # type: ignore[arg-type]

    status = tools.build_pw_status(deps, None)  # type: ignore[arg-type]
    obj = json.loads(asyncio.run(status()))  # type: ignore[arg-type]
    assert obj["ok"] is True and obj["alive"] is False  # 没会话也不许偷偷拉起浏览器


def test_mcp_tool_list_is_the_frozen_22_names() -> None:
    names = [name for name, _ in tools.TOOL_BUILDERS]
    assert names == [
        "pw_set_content", "pw_save", "pw_patch", "pw_eval", "pw_click", "pw_hover", "pw_drag",
        "pw_click_at", "pw_wait", "pw_console", "pw_resize", "pw_ratchet_test",
        "pw_viewport_coupling_test", "pw_audit_layout", "pw_audit_content", "pw_audit_contrast",
        "pw_audit_anim", "pw_audit_interact", "pw_audit_all", "pw_audit_doc", "pw_status", "pw_close",
    ]
    assert len(names) == len(set(names)) == 22


def test_session_tools_need_an_existing_page(tmp_path: Path) -> None:
    """交互型工具不懒启动浏览器：没会话就给 `browser` 类错误，不偷偷起一个空白页。"""
    deps = _deps(tmp_path)
    # 会话没起来 → 直接抛（不是回 {"ok":false} 那种）；MCP 面由 `_run()` 归一成错误回包。
    with pytest.raises(Exception) as err:
        asyncio.run(session.evaluate(deps, js="1+1"))
    assert "未启动" in str(err.value)
    assert not impl.BROWSER.alive
