"""示意图的参数校验与深色风格。

参数校验：autofit 字段表、`_sanitize` 的 anyOf / 数字转字符串、一次修复回合、`static.params_invalid`。
深色风格：每个示意图模板的 SVG 自洽（无 currentColor / var(--*)、首元素 #0c0c0c 背景矩形）、
WCAG 对比度（文字 >= 4.5，线条与填充边界 >= 3.0）、在 `<img>` 里真实渲染（Chromium 截图像素统计）。
"""
from __future__ import annotations

import asyncio
import base64
import io
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Iterator

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
KIT = SRC / "viz_static" / "kit"
for _p in (SRC, KIT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import registry  # noqa: E402
import style  # noqa: E402
from viz_core.deps import Deps, build_deps  # noqa: E402
from viz_core.execution import ExecutionGate  # noqa: E402
from viz_core.jobs import JobStore, new_job_name  # noqa: E402
from viz_static import provider as prov  # noqa: E402
from viz_static.chart import impl as chart_impl  # noqa: E402
from viz_static.render import autofit as autofit_mod  # noqa: E402
from viz_static.render.params_errors import ParamsErrorSummary  # noqa: E402
from viz_static.render.schema_table import SchemaFieldTable  # noqa: E402

BG = "#0c0c0c"
TEXT_MIN = 4.5
LINE_MIN = 3.0
DIAGRAMS = tuple(t.name for t in registry.by_kind("diagram"))
# 模型常见的错误形状：键名错（type / element / voltage），value 是 int。
BAD_SHAPE = {"circuits": [
    {"type": "battery", "label": "V1", "voltage": 12, "value": 12},
    {"element": "resistor", "label": "R1", "value": 4},
]}
GOOD_SHAPE = {"circuits": [
    {"kind": "battery", "label": "V1", "value": "12 V"},
    {"kind": "resistor", "label": "R1", "value": "4 Ω"},
]}


# ═════════════════════════════════════════════════════════════════════════════
# 参数校验
# ═════════════════════════════════════════════════════════════════════════════


def _fitter() -> autofit_mod.AutoFitter:
    return autofit_mod.AutoFitter("http://x.invalid", "m", "k")


def _user_prompt(template: str) -> str:
    msgs = _fitter()._messages(template, chart_impl.catalog_schema(template), "ctx", "")
    return msgs[1]["content"]


def test_autofit_prompt_lists_nested_circuit_fields_and_enums() -> None:
    user = _user_prompt("circuit")
    element = next(line for line in user.splitlines() if line.startswith("Element"))
    assert "不允许多余键" in element
    for kind in ("resistor", "capacitor", "battery", "voltage_source"):
        assert kind in element
    assert "kind: 枚举(" in element and "value: 字符串" in element and "label: 字符串" in element
    parallel = next(line for line in user.splitlines() if line.startswith("ParallelBlock"))
    assert "parallel: 数组[Element]（必填）" in parallel


def test_autofit_prompt_lists_nested_fields_for_other_templates() -> None:
    user = _user_prompt("sequence")
    msg = next(line for line in user.splitlines() if line.startswith("SeqMessage"))
    assert "枚举(default|pos|neg|muted)" in msg and "source: 字符串（必填）" in msg
    # 每个带 $defs 的模板，所有嵌套模型名都出现在字段表里
    for entry in chart_impl.catalog():
        schema = entry.get("schema") or {}
        for def_name, spec in (schema.get("$defs") or {}).items():
            if isinstance(spec, dict) and spec.get("properties"):
                assert def_name in SchemaFieldTable(schema).render(), (entry["name"], def_name)


def test_schema_table_empty_without_defs() -> None:
    assert SchemaFieldTable({"properties": {"x": {"type": "string"}}}).render() == ""
    assert SchemaFieldTable(None).render() == ""


def test_sanitize_anyof_picks_first_strictly_passing_branch() -> None:
    params, adjusted = chart_impl.fit_params("circuit", {"circuits": [
        {"kind": "resistor", "label": "R1", "value": 4},
        {"parallel": [{"kind": "capacitor", "label": "C1", "value": 10},
                      {"kind": "resistor", "label": "R2", "value": 3}]},
    ]})
    assert params["circuits"][0] == {"kind": "resistor", "label": "R1", "value": "4"}
    assert [e["value"] for e in params["circuits"][1]["parallel"]] == ["10", "3"]
    assert any("数字" in a and "字符串" in a for a in adjusted), adjusted
    registry.get("circuit").model()(**params)          # 净化后能过校验


def test_sanitize_number_to_string_is_the_only_conversion() -> None:
    san = chart_impl._sanitize
    assert san(7, {"type": "string"}, "p", [], {}) == "7"
    assert san(2.5, {"type": "string"}, "p", [], {}) == "2.5"
    assert san(True, {"type": "string"}, "p", [], {}) is True          # bool 不转
    assert san("7", {"type": "integer"}, "p", [], {}) == "7"            # 字符串不转数字
    assert san([1], {"type": "string"}, "p", [], {}) == [1]             # 容器不转


def test_sanitize_union_prefers_exact_type_before_coercion() -> None:
    schema = {"anyOf": [{"type": "string"}, {"type": "integer"}]}
    assert chart_impl._sanitize(5, schema, "p", [], {}) == 5            # 整数分支精确匹配，不被转成 "5"
    assert chart_impl._sanitize("a", schema, "p", [], {}) == "a"
    nullable = {"anyOf": [{"type": "string"}, {"type": "null"}]}
    assert chart_impl._sanitize(None, nullable, "p", [], {}) is None


def test_sanitize_does_not_silently_fix_wrong_shapes() -> None:
    """键名错的元素不被删字段、不被猜别名；原样留给校验去报错。"""
    params, adjusted = chart_impl.fit_params("circuit", BAD_SHAPE)
    assert params == BAD_SHAPE, params
    assert adjusted == []
    with pytest.raises(Exception) as err:
        registry.get("circuit").model()(**params)
    assert type(err.value).__name__ == "ValidationError"
    # 枚举外取值的元素：任何分支都不严格通过 ⇒ 原样保留
    bad_kind = {"circuits": [{"kind": "flux_capacitor", "label": "X"}]}
    params2, _ = chart_impl.fit_params("circuit", bad_kind)
    assert params2 == bad_kind


def test_params_error_summary_is_short_and_has_no_values_or_urls() -> None:
    with pytest.raises(Exception) as err:
        registry.get("circuit").model()(**BAD_SHAPE)
    summary = ParamsErrorSummary(err.value.errors())
    items = summary.items(8)
    assert 1 <= len(items) <= 8 and all(len(i) <= 80 for i in items)
    assert "circuits[0].value: 应为字符串，实际是整数" in items
    assert "circuits[0].type: 不允许的字段（字段表里没有）" in items
    msg = summary.message("circuit")
    assert msg.count("；") <= 4 and "http" not in msg and "pydantic" not in msg.lower()
    assert "battery" not in msg and "resistor" not in msg           # 不含输入值原文
    assert "Element" not in msg and "ParallelBlock" not in msg      # 分支标签已折叠


def test_render_to_job_invalid_params_is_structured(tmp_path: Path) -> None:
    out = chart_impl.render_to_job(_deps(tmp_path), jobid=new_job_name(), name="circuit",
                                   params=BAD_SHAPE, write_card=False)
    assert out["ok"] is False and out["invalid_params"] is True
    assert out["findings"][0]["code"] == "static.params_invalid"
    assert out["findings"][0]["message"] == out["message"]
    assert len(out["message"]) < 600
    assert "http" not in out["message"] and "ValidationError" not in out["message"]
    assert len(out["param_errors"]) <= 8


# ── 修复回合 ─────────────────────────────────────────────────────────────────


def _deps(tmp: Path) -> Deps:
    env = {"VIZ_WORKDIR": str(tmp), "VIZ_FILE_SOURCE": "db",
           "VIZ_OWUI_DB_PATH": str(tmp / "nonexistent.db")}
    built = build_deps(env)
    return Deps(jobs=JobStore(base=tmp, ttl_s=3600), gate=ExecutionGate(2, 10.0),
                files=built.files, cors_origins=())


class _ScriptedFitter:
    """假模型：第一次给 `first`，修复回合依次给 `repairs`；记录收到的清单。不发任何网络请求。"""

    persona = ""

    def __init__(self, first: dict[str, Any], repairs: list[dict[str, Any]]) -> None:
        self.first = first
        self.repairs = list(repairs)
        self.fit_calls = 0
        self.repair_problems: list[list[str]] = []

    def fit_sync(self, template, schema, ctx_state, facts=""):
        self.fit_calls += 1
        return self.first, {"mode": "autofit", "template": template}

    def repair_sync(self, template, schema, ctx_state, facts, previous, problems):
        self.repair_problems.append(list(problems))
        if not self.repairs:
            return None, {"mode": "autofit_repair", "error": "script_exhausted"}
        return self.repairs.pop(0), {"mode": "autofit_repair", "template": template}


def _run_circuit(tmp: Path, monkeypatch, fitter: _ScriptedFitter) -> dict[str, Any]:
    monkeypatch.setattr(autofit_mod, "_fitter_from_registry", lambda: fitter)
    return asyncio.run(prov.run_static_render(
        _deps(tmp), jobid=new_job_name(), what="画一个串联电路", template="circuit",
        channel="diagram", create_job=True, ctx_state="user: 12 V 电池串联 4 欧电阻"))


def test_repair_round_fixes_the_recorded_bad_shape(tmp_path: Path, monkeypatch) -> None:
    fitter = _ScriptedFitter(BAD_SHAPE, [GOOD_SHAPE])
    out = _run_circuit(tmp_path, monkeypatch, fitter)
    assert out["ok"] is True, out.get("message")
    assert fitter.fit_calls == 1 and len(fitter.repair_problems) == 1
    problems = fitter.repair_problems[0]
    assert "circuits[0].value: 应为字符串，实际是整数" in problems
    assert all(len(p) <= 80 and "http" not in p for p in problems)
    rep = out["routing"]["autofit_repair"]
    assert rep["ok"] is True and rep["mode"] == "autofit_repair" and rep["first_errors"] == len(problems)
    assert out["media"] == "svg"


def test_two_wrong_shapes_fail_with_params_invalid(tmp_path: Path, monkeypatch) -> None:
    fitter = _ScriptedFitter(BAD_SHAPE, [BAD_SHAPE, GOOD_SHAPE])      # 第二个正确形状不应被用到
    out = _run_circuit(tmp_path, monkeypatch, fitter)
    assert out["ok"] is False and out["error"] == "params_invalid"
    assert len(fitter.repair_problems) == 1 and len(fitter.repairs) == 1   # 只有一次修复回合
    assert out["findings"][0]["code"] == "static.params_invalid"
    msg = out["message"]
    assert len(msg) < 600 and "http" not in msg and "pydantic" not in msg.lower()
    assert msg.count("；") <= 4


def test_no_repair_for_caller_supplied_params(tmp_path: Path, monkeypatch) -> None:
    """调用方自带的 params / data 不走模型修复（没有 autofit 产物就没有回合）。"""
    fitter = _ScriptedFitter(GOOD_SHAPE, [GOOD_SHAPE])
    monkeypatch.setattr(autofit_mod, "_fitter_from_registry", lambda: fitter)
    out = asyncio.run(prov.run_static_render(
        _deps(tmp_path), jobid=new_job_name(), what="x", template="circuit", channel="diagram",
        create_job=True, data=BAD_SHAPE))
    assert out["ok"] is False and out["error"] == "params_invalid"
    assert fitter.fit_calls == 0 and fitter.repair_problems == []


def test_repair_prompt_carries_checklist_and_previous_params() -> None:
    sent: list[list[dict[str, str]]] = []

    class Recorder(autofit_mod.AutoFitter):
        def _complete(self, messages, note):
            sent.append(messages)
            return dict(GOOD_SHAPE), note

    fitter = Recorder("http://x.invalid", "m", "k")
    params, note = fitter.repair_sync("circuit", chart_impl.catalog_schema("circuit"), "ctx", "",
                                      BAD_SHAPE, ["circuits[0].value: 应为字符串，实际是整数"])
    assert params == GOOD_SHAPE and note["mode"] == "autofit_repair"
    roles = [m["role"] for m in sent[0]]
    assert roles == ["system", "user", "assistant", "user"]
    assert "circuits[0].value: 应为字符串，实际是整数" in sent[0][3]["content"]
    assert '"voltage"' in sent[0][2]["content"]                   # 上一次的参数原样带回
    assert "Element" in sent[0][1]["content"]                     # 字段表仍在


# ═════════════════════════════════════════════════════════════════════════════
# 深色风格
# ═════════════════════════════════════════════════════════════════════════════


def hex_rgb(value: str) -> tuple[int, int, int]:
    v = value.strip().lower().lstrip("#")
    if len(v) == 3:
        v = "".join(ch * 2 for ch in v)
    return int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)


def contrast(a: tuple[int, int, int], b: tuple[int, int, int]) -> float:
    la, lb = style.relative_luminance(a), style.relative_luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def parse_color(raw: str | None) -> tuple[int, int, int] | str | None:
    """颜色 -> RGB；'none' -> 'none'；url(...) -> 'paint-server'；认不出 -> None。"""
    if raw is None:
        return None
    v = raw.strip().lower()
    if v in ("none", "transparent"):
        return "none"
    if v.startswith("url("):
        return "paint-server"
    named = {"white": "#ffffff", "black": "#000000"}
    v = named.get(v, v)
    if re.fullmatch(r"#[0-9a-f]{3}|#[0-9a-f]{6}", v):
        return hex_rgb(v)
    m = re.fullmatch(r"rgb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)", v)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


_PAINT_PROPS = ("fill", "stroke", "fill-opacity", "stroke-opacity", "opacity")
_SHAPES = {"path", "rect", "circle", "ellipse", "polygon", "polyline", "line"}
_SKIP = {"metadata", "clipPath", "style", "title", "desc", "mask", "linearGradient",
         "radialGradient", "pattern", "script"}


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _explicit(el: ET.Element) -> dict[str, str]:
    props = {k: el.get(k) for k in _PAINT_PROPS if el.get(k) is not None}
    for decl in (el.get("style") or "").split(";"):
        if ":" in decl:
            key, val = decl.split(":", 1)
            if key.strip() in _PAINT_PROPS:
                props[key.strip()] = val.strip()
    return props  # type: ignore[return-value]


def _href(el: ET.Element) -> str:
    return (el.get("{http://www.w3.org/1999/xlink}href") or el.get("href") or "").lstrip("#")


def paints(svg: str) -> Iterator[dict[str, Any]]:
    """逐个可见元素产出有效绘制属性：{tag, text, fill, stroke, fill_op, stroke_op, bg}。

    fill / stroke 沿祖先继承；`<use>` 取被引用元素自己的显式值覆盖；`<defs>` 里只看 `<marker>`。
    默认 fill 是黑（SVG 规则），所以漏写 fill 的形状会被当成黑色填充抓出来。
    """
    root = ET.fromstring(svg)
    by_id = {el.get("id"): el for el in root.iter() if el.get("id")}
    first = next(iter(root), None)
    inherited = {"fill": "black", "stroke": "none", "fill-opacity": "1", "stroke-opacity": "1",
                 "opacity": "1"}

    def walk(el: ET.Element, inh: dict[str, str], in_defs: bool) -> Iterator[dict[str, Any]]:
        tag = _local(el.tag)
        if tag in _SKIP:
            return
        cur = {**inh, **_explicit(el)}
        cur["opacity"] = str(float(inh.get("opacity", "1")) * float(_explicit(el).get("opacity", "1")))
        if tag == "defs":
            for child in el:
                if _local(child.tag) == "marker":
                    yield from walk(child, cur, True)
            return
        if tag in _SHAPES or tag == "use":
            target = el
            if tag == "use" and by_id.get(_href(el)) is not None:
                target = by_id[_href(el)]
                cur = {**cur, **_explicit(target)}
                tag = _local(target.tag)
            if tag in _SHAPES and not (tag == "path" and not (target.get("d") or "").strip()):
                yield _record(el, tag, cur, el is first)       # 没有 d 的 path 不画任何东西
        if tag in ("text", "tspan"):
            own = "".join(el.itertext()).strip()
            if own and (tag == "text" or (el.text or "").strip()):
                yield _record(el, "text", cur, False, text=own)
        for child in el:
            if tag != "text" or _local(child.tag) == "tspan":
                yield from walk(child, cur, in_defs)

    yield from walk(root, inherited, False)


def _record(el: ET.Element, tag: str, cur: dict[str, str], is_bg: bool, text: str = "") -> dict[str, Any]:
    op = float(cur.get("opacity", "1"))
    return {"tag": tag, "text": text, "bg": is_bg, "id": el.get("id") or "",
            "fill": cur.get("fill"), "stroke": cur.get("stroke"),
            "fill_op": float(cur.get("fill-opacity", "1")) * op,
            "stroke_op": float(cur.get("stroke-opacity", "1")) * op}


def contrast_findings(svg: str) -> tuple[list[str], dict[str, float]]:
    """(违规清单, {min_text, min_line, min_fill})。违规 = 文字 < 4.5 或 线条 / 填充 < 3.0。

    豁免（各有理由）：背景矩形本身；与背景同色的填充（挖空，边界由描边另判）；
    不透明度 < 0.5 的填充或描边（装饰性色调，不承载边界）；`paint-server`（url(...)）无法静态判。
    """
    bg = hex_rgb(BG)
    bad: list[str] = []
    mins = {"min_text": 99.0, "min_line": 99.0, "min_fill": 99.0}
    for p in paints(svg):
        if p["bg"]:
            continue
        if p["tag"] == "text":
            col = parse_color(p["fill"])
            if not isinstance(col, tuple):
                bad.append(f"text {p['text'][:20]!r}: fill {p['fill']!r} not visible")
                continue
            ratio = contrast(col, bg)
            mins["min_text"] = min(mins["min_text"], ratio)
            if ratio < TEXT_MIN:
                bad.append(f"text {p['text'][:20]!r}: {ratio:.2f} < {TEXT_MIN}")
            continue
        for kind, key, op_key in (("stroke", "stroke", "stroke_op"), ("fill", "fill", "fill_op")):
            col = parse_color(p[key])
            if col is None:
                bad.append(f"{p['tag']} {p['id']}: unparsed {kind} {p[key]!r}")
            if not isinstance(col, tuple) or p[op_key] < 0.5 or col == bg:
                continue
            ratio = contrast(col, bg)
            mins["min_line" if kind == "stroke" else "min_fill"] = min(
                mins["min_line" if kind == "stroke" else "min_fill"], ratio)
            if ratio < LINE_MIN:
                bad.append(f"{p['tag']} {p['id']}: {kind} {p[key]} {ratio:.2f} < {LINE_MIN}")
    return bad, mins


def _demo_svg(name: str) -> str:
    """渲染 demo。缺系统库（rdkit 要 libXrender、matplotlib 要 libz、graphviz 要 dot）时跳过——
    与既有 6 个环境类失败同类；在 nix-shell 配方里这些库齐全，测试照常运行。"""
    try:
        return str(registry.render(name, registry.get(name).demo).payload)
    except (ImportError, FileNotFoundError) as exc:
        pytest.skip(f"{name}: system library missing in this environment: {type(exc).__name__}")
    except Exception as exc:  # noqa: BLE001 —— graphviz.ExecutableNotFound 不是 FileNotFoundError 子类
        if type(exc).__name__ == "ExecutableNotFound":
            pytest.skip(f"{name}: graphviz dot not installed")
        raise


def test_unfilled_glyph_labels_default_to_foreground() -> None:
    """schemdraw 的黑色标签是 <use> 字形轮廓，matplotlib 不给它写 fill；根上补前景色后才不会黑字压深底。"""
    root = ET.fromstring(_demo_svg("circuit"))
    assert root.get("fill") == style.FG
    uses = [el for el in root.iter() if _local(el.tag) == "use"]
    assert uses and all(_explicit(el).get("fill") is None for el in uses)    # 靠根上的默认色
    for name in DIAGRAMS:                                                      # 其余模板的根不被改写已有 fill
        assert ET.fromstring(_demo_svg(name)).get("fill") in (None, style.FG)


def test_diagram_names_cover_all_six_templates() -> None:
    assert set(DIAGRAMS) == {"circuit", "force_diagram", "graphviz_flow", "sequence",
                             "molecule", "reaction"}


@pytest.mark.parametrize("name", DIAGRAMS)
def test_diagram_svg_is_self_contained_dark(name: str) -> None:
    svg = _demo_svg(name)
    low = svg.lower()
    assert "currentcolor" not in low and "var(--" not in low
    root = ET.fromstring(svg)
    first = next(iter(root))
    assert _local(first.tag) == "rect"
    assert first.get("fill", "").lower() == BG
    vb = [float(x) for x in re.split(r"[ ,]+", (root.get("viewBox") or "").strip())]
    assert len(vb) == 4
    assert float(first.get("x")) == vb[0] and float(first.get("y")) == vb[1]
    assert float(first.get("width")) == vb[2] and float(first.get("height")) == vb[3]
    assert sum(1 for el in root.iter() if _local(el.tag) == "rect"
               and el.get("fill", "").lower() == BG
               and el.get("width") == first.get("width")) == 1                 # 只有一个整幅底


@pytest.mark.parametrize("name", DIAGRAMS)
def test_diagram_contrast_meets_wcag(name: str) -> None:
    bad, mins = contrast_findings(_demo_svg(name))
    assert bad == [], bad
    assert mins["min_text"] >= TEXT_MIN and mins["min_line"] >= LINE_MIN and mins["min_fill"] >= LINE_MIN


def test_contrast_checker_catches_old_light_palette() -> None:
    """检查器本身要抓得到问题：黑字、#a70010 描边、漏写 fill 的形状。"""
    old = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="10" height="10" fill="#0c0c0c"/>'
           '<text x="1" y="5" fill="#000000">A</text>'
           '<path d="M0 0L5 5" stroke="#a70010" fill="none"/><path d="M0 0L5 5"/></svg>')
    bad, _ = contrast_findings(old)
    assert any(b.startswith("text") for b in bad)
    assert any("#a70010" in b for b in bad)
    assert any("fill 'black'" in b or "fill #" in b or "black" in b for b in bad), bad


def test_semantic_colours_replaced_with_theme_values() -> None:
    from diagrams import SEM_NEG, SEM_POS, SEM_WARN
    assert (SEM_POS, SEM_NEG, SEM_WARN) == (style.POS, style.NEG, style.WARN)
    for col in (SEM_POS, SEM_NEG, SEM_WARN):
        assert contrast(hex_rgb(col), hex_rgb(BG)) >= TEXT_MIN


def test_checker_rejects_host_dependent_svg() -> None:
    import unify_svg
    ok = _demo_svg("sequence")
    assert unify_svg.check_self_contained_svg(ok) == []
    leaked = ok.replace('stroke="#e8e8e8"', 'stroke="currentColor"', 1)
    assert any(p["kind"] == "host_dependent" for p in unify_svg.check_self_contained_svg(leaked))
    nobg = ok.replace(f'fill="{BG}"/>', 'fill="none"/>', 1)
    assert any(p["kind"] == "no_bg_rect" for p in unify_svg.check_self_contained_svg(nobg))


# ── 在 <img> 里真实渲染（Chromium 截图 + 像素统计）──────────────────────────────


def _render_in_img(svg: str, tmp_path: Path) -> tuple[Any, tuple[int, int]]:
    sync_api = pytest.importorskip("playwright.sync_api")
    Image = pytest.importorskip("PIL.Image")
    data = base64.b64encode(svg.encode("utf-8")).decode("ascii")
    # 宿主故意用白底黑字：证明可读性来自产物自己，而不是宿主。
    html = (f'<!doctype html><body style="margin:0;background:#fff;color:#000">'
            f'<img id="d" style="display:block" src="data:image/svg+xml;base64,{data}"></body>')
    page_file = tmp_path / "host.html"
    page_file.write_text(html, encoding="utf-8")
    with sync_api.sync_playwright() as play:
        try:
            browser = play.chromium.launch(
                channel="chromium-headless-shell",
                args=["--no-sandbox", "--disable-gpu", "--disable-software-rasterizer"])
        except sync_api.Error as exc:
            pytest.skip(f"Chromium not launchable: {exc}")
        try:
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            page.goto(page_file.as_uri(), wait_until="load")
            png = page.locator("#d").screenshot()
        finally:
            browser.close()
    img = Image.open(io.BytesIO(png)).convert("RGB")
    return img, img.size


@pytest.mark.parametrize("name", DIAGRAMS)
def test_diagram_visible_inside_img_on_white_host(name: str, tmp_path: Path) -> None:
    img, (w, h) = _render_in_img(_demo_svg(name), tmp_path)
    bg = hex_rgb(BG)
    px = list(img.get_flattened_data())
    near_bg = sum(1 for p in px if all(abs(p[i] - bg[i]) <= 3 for i in range(3)))
    visible = sum(1 for p in px if contrast(p, bg) >= LINE_MIN)
    white = sum(1 for p in px if min(p) >= 250)
    assert w > 50 and h > 50
    assert near_bg / len(px) >= 0.40, (name, near_bg / len(px))     # 底色是产物自己的
    assert visible >= 150, (name, visible)                         # 文字与线条确有像素
    assert white / len(px) <= 0.01, (name, white / len(px))        # 白色宿主没有透出来
    # 画布宽高是小数像素时，最外一圈会和白色宿主抗锯齿混色，所以取离边 3 px 的四角。
    for corner in ((3, 3), (w - 4, 3), (3, h - 4), (w - 4, h - 4)):
        assert all(abs(img.getpixel(corner)[i] - bg[i]) <= 3 for i in range(3)), (name, corner)


# ═════════════════════════════════════════════════════════════════════════════
# autofit 与修复回合带 registry 的 reasoning_effort
# ═════════════════════════════════════════════════════════════════════════════


class _FakeResponse:
    def __init__(self, content: str) -> None:
        self.content = content

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self) -> bytes:
        import json
        return json.dumps({"choices": [{"message": {"content": self.content}}]}).encode()


@pytest.mark.parametrize("effort", ["none", "low"])
def test_autofit_and_repair_requests_carry_registry_effort(monkeypatch, effort: str) -> None:
    import json
    bodies: list[dict[str, Any]] = []

    def fake_urlopen(req, timeout=None):
        bodies.append(json.loads(req.data.decode("utf-8")))
        return _FakeResponse(json.dumps(GOOD_SHAPE))

    reg = {"llm": {"base_url": "http://x.invalid", "api_key_env": "DEEPSEEK_API_KEY"},
           "roles": {"writer": {"model": "m", "effort": effort, "max_tokens": 100}},
           "chain": {"temperature": 0.2}}
    monkeypatch.setattr(autofit_mod.vizconfig, "registry", lambda *a, **k: reg)
    monkeypatch.setattr(autofit_mod.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
    fitter = autofit_mod._fitter_from_registry()
    schema = chart_impl.catalog_schema("circuit")
    assert fitter.fit_sync("circuit", schema, "ctx")[0] == GOOD_SHAPE
    assert fitter.repair_sync("circuit", schema, "ctx", "", BAD_SHAPE, ["p"])[0] == GOOD_SHAPE
    assert len(bodies) == 2
    for body in bodies:
        assert body["reasoning_effort"] == effort                # 来自 registry，不是写死
        assert ("temperature" in body) == (effort != "none")     # 与 ports.py 同一约定


def test_no_effort_in_registry_sends_no_reasoning_field(monkeypatch) -> None:
    import json
    bodies: list[dict[str, Any]] = []
    monkeypatch.setattr(autofit_mod.urllib.request, "urlopen",
                        lambda req, timeout=None: (bodies.append(json.loads(req.data)),
                                                   _FakeResponse(json.dumps(GOOD_SHAPE)))[1])
    fitter = autofit_mod.AutoFitter("http://x.invalid", "m", "k")
    fitter.fit_sync("circuit", chart_impl.catalog_schema("circuit"), "ctx")
    assert "reasoning_effort" not in bodies[0] and "temperature" in bodies[0]
