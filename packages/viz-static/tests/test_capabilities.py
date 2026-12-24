"""Category declarations and structured findings."""
from __future__ import annotations

import asyncio
import json
import types
from pathlib import Path

import pytest

from viz_core.catalog import CategorySpec, Problem, merge_catalog
from viz_core.deps import Deps, build_deps
from viz_core.execution import ExecutionGate
from viz_core.jobs import JobStore, new_job_name
from viz_core.render import RenderRequest
from viz_static import provider as prov
from viz_static.chart import impl as chart_impl
from viz_static.chart import pfast as pfast_mod

EXPECTED_KEYS = [("diagram", ""), ("diagram", "mindmap"), ("chart", ""),
                 ("structure3d", "icn3d"), ("geogebra", "geogebra")]


def _deps(tmp: Path) -> Deps:
    env = {"VIZ_WORKDIR": str(tmp), "VIZ_FILE_SOURCE": "db",
           "VIZ_OWUI_DB_PATH": str(tmp / "nonexistent.db")}
    built = build_deps(env)
    return Deps(jobs=JobStore(base=tmp, ttl_s=3600), gate=ExecutionGate(2, 10.0),
                files=built.files, cors_origins=())


def _provider(tmp: Path) -> prov.StaticProvider:
    return prov.StaticProvider(_deps(tmp))


# ── capabilities ─────────────────────────────────────────────────────────────


def test_capabilities_declare_five_entries(tmp_path: Path) -> None:
    caps = _provider(tmp_path).capabilities()
    assert len(caps) == 5
    assert [(c.category, c.template) for c in caps] == EXPECTED_KEYS
    by_key = {(c.category, c.template): c for c in caps}
    assert by_key[("diagram", "")].channel == "diagram"
    assert by_key[("diagram", "mindmap")].channel == "engine"
    assert by_key[("diagram", "mindmap")].media_type == "text/html"
    assert by_key[("geogebra", "geogebra")].status == "planned"
    assert by_key[("structure3d", "icn3d")].capability == "engine"
    assert all(c.status == "available" for k, c in by_key.items() if k[0] != "geogebra")
    assert not any("desmos" in json.dumps(c.to_dict()).lower() for c in caps)


def test_merge_catalog_and_json_safe(tmp_path: Path) -> None:
    merged = merge_catalog([_provider(tmp_path)])
    assert len(merged) == 5
    for spec in merged:
        json.dumps(spec.to_dict())
        assert CategorySpec.from_dict(json.loads(json.dumps(spec.to_dict()))) == spec


def test_missing_required_field_fails_loudly(tmp_path: Path) -> None:
    raw = json.loads(prov.CAPABILITIES_FILE.read_text(encoding="utf-8"))
    del raw[0]["renderer"]
    bad = tmp_path / "capabilities.json"
    bad.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="invalid static capabilities file"):
        prov.load_capabilities(bad)
    with pytest.raises(ValueError, match="invalid static capabilities file"):
        prov.load_capabilities(tmp_path / "absent.json")


# ── structured findings ──────────────────────────────────────────────────────


def _to_result(out: dict) -> object:
    return prov._to_result(out, RenderRequest(brief="x", jobid="j"), 0.0)


def _assert_pairs(result: object, codes: list[str]) -> None:
    assert [f.code for f in result.findings] == codes
    assert all(isinstance(f, Problem) for f in result.findings)
    assert len(result.problems) == len(result.findings) >= 1


def test_static_audit_failure_has_findings(tmp_path: Path, monkeypatch) -> None:
    deps = _deps(tmp_path)

    async def fake_run_code(deps, **kw):
        return {"ok": True, "jobid": kw["jobid"], "name": "plot_py", "media": "html"}

    async def fake_audit(deps, jobid):
        return {"ok": True, "verdicts": {"layout": "FAIL", "content": "PASS", "contrast": "FAIL"},
                "hint": {"layout": "元素越界"}}

    monkeypatch.setattr(prov, "run_code", fake_run_code)
    monkeypatch.setattr(prov, "_audit_static", fake_audit)
    out = asyncio.run(prov.run_static_render(
        deps, jobid=new_job_name(), what="x", code="out.html", create_job=True))
    assert out["error"] == "audit_failed"
    result = _to_result(out)
    _assert_pairs(result, ["static.layout", "static.contrast"])
    assert result.problems[0] == result.findings[0].message
    assert "元素越界" in result.findings[0].message


def test_kit_audit_failure_has_findings(tmp_path: Path, monkeypatch) -> None:
    payload = "<svg></svg>"
    fake_result = types.SimpleNamespace(media="svg", payload=payload, kind="diagram",
                                        bytes=len(payload))
    fake_kit = types.SimpleNamespace(render=lambda *a, **k: fake_result,
                                    SvgAuditError=chart_impl.kit().SvgAuditError)
    monkeypatch.setattr(chart_impl, "kit", lambda: fake_kit)
    out = chart_impl.render_to_job(_deps(tmp_path), jobid=new_job_name(), name="fake",
                                   params={}, write_card=False)
    assert out["ok"] is False
    result = _to_result(out)
    _assert_pairs(result, ["static.pfast.sz_ok"])
    assert "字节数越界" in result.findings[0].message


def test_kit_findings_use_objects_without_parsing() -> None:
    found = pfast_mod.kit_findings([
        {"kind": "text_overlap", "objects": ["a", "b"], "ratio": 0.5, "detail": "标签重叠"}])
    assert found == [{"code": "kit.text_overlap", "message": "标签重叠（对象：a、b）"}]


def test_custom_code_run_failure_has_findings(tmp_path: Path, monkeypatch) -> None:
    async def fake_run_code(deps, **kw):
        return {"ok": False, "jobid": kw["jobid"], "stderr_tail": "Traceback: boom",
                "message": "plot.py 执行失败"}

    monkeypatch.setattr(prov, "run_code", fake_run_code)
    out = asyncio.run(prov.run_static_render(
        _deps(tmp_path), jobid=new_job_name(), what="x", code="out.html", create_job=True))
    assert out["ok"] is False
    result = _to_result(out)
    _assert_pairs(result, ["static.run_failed"])
    assert result.problems == ("Traceback: boom",)
    assert result.findings[0].message == "Traceback: boom"


def test_success_has_no_findings(tmp_path: Path) -> None:
    result = _to_result({"ok": True, "problems": []})
    assert result.findings == () and result.problems == ()


def test_run_failure_prefers_stderr_tail_then_stderr_then_message() -> None:
    f = prov._run_failure
    assert f({"stderr_tail": "T", "stderr": "S", "message": "M"})[0] == ["T"]
    assert f({"stderr": "x" * 300 + "END", "message": "M"})[0][0].endswith("END")
    assert f({"stderr": "S", "message": "M"})[1][0]["message"] == "S"
    assert f({"message": "M"})[0] == ["M"]
    assert f({})[0] == ["执行失败"]


def test_registry_unclean_svg_yields_kit_findings(tmp_path: Path, monkeypatch) -> None:
    reg = chart_impl.kit()
    items = [{"kind": "dead_colors", "objects": ["svg"], "ratio": 1.0, "detail": "手写色"}]
    err = reg.SvgAuditError(items)
    assert isinstance(err, AssertionError)
    assert str(err) == f"template produced unclean svg: {items}"

    def boom(*a, **k):
        raise err

    monkeypatch.setattr(chart_impl, "kit", lambda: types.SimpleNamespace(
        render=boom, SvgAuditError=reg.SvgAuditError))
    out = chart_impl.render_to_job(_deps(tmp_path), jobid=new_job_name(), name="fake",
                                   params={}, write_card=False)
    assert out["ok"] is False and "unclean svg" in out["message"]
    result = _to_result(out)
    _assert_pairs(result, ["kit.dead_colors"])
    assert "手写色" in result.findings[0].message and "svg" in result.findings[0].message


_PFAST_FAIL = {
    "ok": False, "jobid": "j", "name": "plot_py", "media": "html",
    "problems": [{"kind": "ht", "detail": "无高度"}],
    "findings": [{"code": "static.pfast.ht", "message": "无高度"}],
    "message": "",
}


def test_run_failure_keeps_existing_structured_info() -> None:
    problems, findings = prov._run_failure(_PFAST_FAIL)
    assert problems == [str(_PFAST_FAIL["problems"][0])]
    assert findings == _PFAST_FAIL["findings"]


def test_escape_pfast_failure_keeps_pfast_findings(tmp_path: Path, monkeypatch) -> None:
    async def fake_run_code(deps, **kw):
        return dict(_PFAST_FAIL)

    monkeypatch.setattr(prov, "run_code", fake_run_code)
    out = asyncio.run(prov.run_static_render(
        _deps(tmp_path), jobid=new_job_name(), what="x", code="out.html", create_job=True))
    result = _to_result(out)
    _assert_pairs(result, ["static.pfast.ht"])
    assert result.problems == (str(_PFAST_FAIL["problems"][0]),)


def test_loop_pfast_failure_keeps_pfast_findings(tmp_path: Path, monkeypatch) -> None:
    async def fake_pick(*a, **k):
        return "custom", {}

    async def fake_autocode(state, problems=None, persona=""):
        return "code", {}

    async def fake_run_code(deps, **kw):
        return dict(_PFAST_FAIL)

    import viz_static.render.autocode as ac
    monkeypatch.setattr(prov, "pick_template", fake_pick)
    monkeypatch.setattr(ac, "autocode", fake_autocode)
    monkeypatch.setattr(prov, "run_code", fake_run_code)
    out = asyncio.run(prov.run_static_render(
        _deps(tmp_path), jobid=new_job_name(), what="x", channel="chart", create_job=True))
    assert out["error"] == "escape_needs_code"
    result = _to_result(out)
    _assert_pairs(result, ["static.pfast.ht"])
    assert result.problems == (str(_PFAST_FAIL["problems"][0]),)
