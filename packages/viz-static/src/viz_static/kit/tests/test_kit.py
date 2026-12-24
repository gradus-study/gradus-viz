#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_kit.py —— kit 的回归测试（4 个 schemdraw 几何样例 + 每个模板出图 + 模板/配色自检）。

跑法：`python3 tests/test_kit.py`。

自带一个极小的 runner，返回非 0 = 有失败；
也能被 pytest 收集（每个 test_* 函数都是独立用例）。
"""
from __future__ import annotations

import json
import os
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
KIT = os.path.dirname(HERE)
if KIT not in sys.path:
    sys.path.insert(0, KIT)

import checks                      # noqa: E402
import style                       # noqa: E402
import unify_svg                   # noqa: E402
from unify_svg import scan, unify  # noqa: E402

FAILURES: list[tuple[str, str]] = []


def check(cond: bool, label: str, detail: str = "") -> None:
    if cond:
        print(f"  PASS  {label}")
    else:
        print(f"  FAIL  {label}  {detail}")
        FAILURES.append((label, detail))


# ── ① schemdraw 几何自检：4 个样例（2 正常 + 2 故意）──────────────────────────

def _series():
    import schemdraw
    import schemdraw.elements as elm
    d = schemdraw.Drawing(show=False)
    d += elm.Resistor().label("R1")
    d += elm.Capacitor().label("C1", loc="bottom")
    return d


def _lshape():
    import schemdraw
    import schemdraw.elements as elm
    d = schemdraw.Drawing(show=False)
    d += elm.Resistor().label("R1")
    d += elm.Line()
    d += elm.Capacitor().down().label("C1")
    d += elm.Line().left()
    return d


def _same_place():
    """故意：两个元件放在同一个 (0,0) → 交叠 1.00。"""
    import schemdraw
    import schemdraw.elements as elm
    d = schemdraw.Drawing(show=False)
    d += elm.Resistor().label("R1")
    d += elm.Capacitor().at((0, 0)).label("C1")
    return d


def _nearly_same():
    """故意：两元件几近重合（纵向错开 0.05）→ 交叠 0.90。"""
    import schemdraw
    import schemdraw.elements as elm
    d = schemdraw.Drawing(show=False)
    d += elm.Resistor().label("R1")
    d += elm.Capacitor().at((0, 0.05)).label("C1")
    return d


def test_schemdraw_regressions():
    """4 个样例：2 正常 → 0 问题；2 故意 → 检出。"""
    cases = [
        ("normal-series", _series, 0, None),
        ("normal-L-shape", _lshape, 0, None),
        ("deliberate-same-position", _same_place, 1, 1.00),
        ("deliberate-near-coincident", _nearly_same, 1, 0.90),
    ]
    for name, factory, expect_n, expect_ratio in cases:
        probs = checks.check_schemdraw(factory())
        s = checks.summary(probs)
        raw = json.dumps({"sample": name, "problems": probs}, ensure_ascii=False)
        print(f"    raw: {raw}")
        check(s["n"] == expect_n, f"{name}: 问题数 == {expect_n}", f"got {s['n']} {s['by_kind']}")
        if expect_ratio is not None:
            got = max((p["ratio"] for p in probs), default=0.0)
            check(abs(got - expect_ratio) <= 0.02,
                  f"{name}: 交叠比 ≈ {expect_ratio:.2f}", f"got {got}")


# ── ② 系统主题（style.py）─────────────────────

def test_plotly_templates():
    import plotly.graph_objects as go

    import charts
    from style import BG, CATEGORICAL, FONT_FAMILY

    fig = charts.line([0, 1, 2], [1, 3, 2], theme="cosmo")        # 已废弃的 theme 被忽略，不报错
    lay = fig.layout
    check(lay.paper_bgcolor == BG and lay.plot_bgcolor == BG, "纸面/绘图区底色=系统主题 #0c0c0c",
          str([lay.paper_bgcolor, lay.plot_bgcolor]))
    check(tuple(lay.colorway) == CATEGORICAL, "colorway=Okabe–Ito 顺序", str(lay.colorway))
    check(lay.font.family == FONT_FAMILY, "字体栈=系统主题", str(lay.font.family))
    check(lay.xaxis.showgrid is False and lay.yaxis.showgrid is False, "二维图无网格")

    html = go.Figure(go.Scatter(x=[1, 2], y=[3, 4])).to_html(include_plotlyjs="cdn", full_html=False)
    check("cdn.plot.ly" in html, "include_plotlyjs='cdn' 生效", "")


# ── ③ 9 个图表原型各出一张图 ─────────────────────────────────────────────────

def test_chart_prototypes(tmpdir: str):
    import charts

    out = charts.render_all_demos(tmpdir)
    check(len(out) == 22, "22 个图表原型都出了产物", f"{len(out)}")
    for name, path in out.items():
        size = os.path.getsize(path)
        body = open(path, encoding="utf-8").read()
        check(size > 1000 and ("plotly" in body or "viz-card" in body) and "VizThemeShim" not in body and "cerulean" not in body
              and "bootswatch" not in body and "#0c0c0c" in body,
              f"chart_{name}: 产物 {size}B、无 theme shim / bootswatch、含系统主题底色", "")


# ── ④ 每个示意图模板出图 + 内联 SVG + 自检 ────────────────────────────────────

def test_diagram_templates(tmpdir: str):
    from diagrams import TEMPLATES, render_demo, schema

    for name in TEMPLATES:
        svg, size = render_demo(name, tmpdir)
        # 产物交付时是 <img>，没有宿主可继承 ⇒ 自洽深色（无 currentColor / var(--*)，首元素是 #0c0c0c 背景矩形）。
        problems = unify_svg.check_self_contained_svg(svg)
        st = scan(svg)
        print(f"    {name}: {size} bytes  colors={list(st['colors'].keys())[:6]} "
              f"problems={[p['kind'] for p in problems]}")
        check(svg.lstrip().startswith("<?xml") or "<svg" in svg[:400],
              f"{name}: 是内联 SVG", svg[:40])
        check(problems == [], f"{name}: check_self_contained_svg 通过", str(problems))
        check("currentcolor" not in svg.lower() and "var(--" not in svg, f"{name}: 不依赖宿主（无 currentColor / var(--*)）")
        check(not any(p["kind"] in ("opaque_bg_rect", "no_bg_rect") for p in problems),
              f"{name}: 恰有一个自己的整幅底色矩形")
        check(isinstance(schema(name), dict) and schema(name).get("properties"),
              f"{name}: schema(name) 可读且含 properties")

    # molecule 的语义色必须保留（rdkit 杂原子色取主题色，O = style.NEG #D55E00；C 取前景色）
    mol = render_demo("molecule")[0]
    check("var(--" not in mol and "currentcolor" not in mol.lower(), "molecule: 结构色已换成具体前景色")
    check(style.FG in mol.lower(), "molecule: C / 键取前景色", style.FG)
    check(style.NEG.upper() in mol.upper(), f"molecule: 保留了 O 的语义色 {style.NEG}", "回包里没找到语义色")


# ── ⑤ schema 与模型不漂移 ────────────────────────────────────────────────────

def test_schema_sync():
    import diagrams
    from contracts import models

    for name in diagrams.TEMPLATES:
        live = models()[name].model_json_schema()
        disk = diagrams.schema(name)
        check(json.loads(json.dumps(live, sort_keys=True)) == json.loads(json.dumps(disk, sort_keys=True)),
              f"{name}: schemas.json 与模型一致")

    # 参数不合 schema 必须立刻报错
    try:
        diagrams.circuit({"circuits": [{"kind": "resistor", "bogus_field": 1}]})
        check(False, "非法参数应抛 ValidationError")
    except Exception as exc:  # pydantic.ValidationError
        check("ValidationError" in type(exc).__name__, "非法参数抛 ValidationError", type(exc).__name__)


def test_schema_without_pydantic():
    """`diagrams.schema(name)` **不需要 pydantic**。

    做法：临时把 `pydantic` 的 import 掐掉。`schema()` 只读 `schemas.json`，因此不该受影响；
    这条同时守住“没装 pydantic 的环境仍能拿到 schema”。
    """
    import builtins

    import diagrams

    real = builtins.__import__

    def blocked(name, *a, **k):
        if name == "pydantic" or name.startswith("pydantic."):
            raise ImportError("pydantic 被本测试屏蔽")
        return real(name, *a, **k)

    builtins.__import__ = blocked
    try:
        s = diagrams.schema("circuit")
        ok = isinstance(s, dict) and bool(s.get("properties"))
    finally:
        builtins.__import__ = real
    check(ok, "schema(name) 不需要 pydantic（只读 schemas.json）")


def test_registry():
    """注册表是**唯一登记点** —— 全量条目 + JSON Schema + chart 也走校验期报错。

    新增模板/图表只需“写函数 + 一行 register”，名单/顺序/demo/schema
    全部由注册表派生。
    """
    import registry

    cat = registry.catalog()
    names = [c["name"] for c in cat]
    expect = ["circuit", "force_diagram", "molecule", "reaction", "graphviz_flow", "sequence",
              "line", "bar", "scatter", "area", "heatmap", "surface", "surface_func",
              "gantt", "sankey", "pie_or_donut",
              "table", "comparison_table", "metrics_grid", "timeline", "tree", "dashboard",
              "gauge", "radar", "waterfall", "funnel", "candlestick", "multi_chart",
              "mindmap", "icn3d"]
    check(names == expect, "catalog() = 30 个条目且顺序稳定", str(names))
    bad = [c["name"] for c in cat if not (isinstance(c["schema"], dict) and c["schema"].get("properties"))]
    check(not bad, "30 个条目都有 JSON Schema", str(bad))
    check("katex" in registry.catalog()[3]["variants"], "reaction 登记了 katex 变体")

    # chart 也必须在校验期报错
    cases = [
        ("line", {"x": [1], "bogus": 2}),                                # 缺 y + 多余键
        ("heatmap", {"z": "not-a-matrix"}),                              # z 不是矩阵
        ("gantt", {"tasks": [{"label": "a"}]}),                          # 缺 start/end
    ]
    for name, params in cases:
        try:
            registry.render(name, params)
            check(False, f"registry.render({name}) 非法参数应抛 ValidationError")
        except Exception as exc:
            check("ValidationError" in type(exc).__name__,
                  f"registry.render({name}) 非法参数抛 ValidationError", type(exc).__name__)

    # 变体（同一份 schema 的另一种交付形态）
    res = registry.render("reaction", {"reactants": ["CCO"], "products": ["CC=O"]}, variant="katex")
    check(res.media == "text" and res.payload.startswith("$$\\ce{"), "katex 变体走注册表", res.payload)
    # `TEMPLATES` / `DEMOS` 由注册表派生
    import diagrams
    check(tuple(diagrams.DEMOS) == diagrams.TEMPLATES, "DEMOS 由注册表派生且与 TEMPLATES 同序")


# ── ⑥ unify_svg 的行为 ───────────────────────────────────────────────────────

def test_unify_svg():
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
           '<rect x="0" y="0" width="10" height="10" style="fill:#FFFFFF"/>'
           '<path d="M0 0 L1 1" style="fill:none;stroke:#000000"/>'
           '<path d="M0 0 L1 1" style="stroke:#FF0000"/>'
           '<text style="font-family: \'DejaVu Sans\', sans-serif" fill="#000000">x</text></svg>')
    out, rep = unify(svg)
    check("currentColor" in out, "黑 → currentColor")
    check("#FF0000" in out.upper(), "语义红保留")
    check("<rect" not in out, "整幅白底 rect 被删")
    check(rep["bg_rect_dropped"] and "#ff0000" in rep["preserved_semantic"],
          "报告里登记了背景删除与保留色", json.dumps(rep["preserved_semantic"]))
    # ⚠ 断言**结构完整**，不只断言子串：产物仍以 `</svg>` 收尾、后续属性/文本还在、字体栈恰好替换一次。
    #   只看子串时，把闭合引号之后的内容全部吃掉也能通过。
    out2 = unify_svg.unify_font_family(out)
    check("DejaVu Sans" not in out2, "字体栈被换成宿主栈")
    check(out2.count("Noto Sans SC") == 1, "宿主字体栈恰好出现 1 次", str(out2.count("Noto Sans SC")))
    check(out2.rstrip().endswith("</svg>"), "font-family 替换不吃掉闭合标签", repr(out2[-60:]))
    check('fill="currentColor"' in out2 and ">x</text></svg>" in out2,
          "font-family 替换不吃掉后面的属性/文本", repr(out2))
    check(unify_svg.check_svg(out2) == [], "自检通过")

    # matplotlib/schemdraw 的 patch_1“纸面”不是 <rect>，必须也能去掉
    patchy = ('<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
              '<g id="figure_1"><g id="patch_1"><path d="M0 0 L10 0 L10 10 z" '
              'style="fill: #ffffff"/></g><g id="axes_1"><path d="M1 1 L2 2" '
              'style="stroke:#000000"/></g></g></svg>')
    check(scan(patchy)["has_bg_rect"] is True, "patch_1 纸面被识别为不透明底")
    out3, _ = unify(patchy)
    check("patch_1" not in out3, "patch_1 纸面被删（暗色宿主下不再出现白块）")
    check("axes_1" in out3, "只删纸面，不动真正的图形")


def test_catalog_and_new_templates():
    """catalog() 覆盖 3 个工种共 30 个条目；模板能出产物、坏参数被拦。

    与 `tests/golden.py` 的 `test_neg_new_templates_render_and_validate` 同源，但这里只验
    “能出 / 校验期报错”、不依赖基线 —— 新增模板一进来就有非 golden 的断言兜着。

    计数：diagram 6（`circuit` / `force_diagram` / `molecule` / `reaction` / `graphviz_flow` /
    `sequence`）+ chart 22 + embed 2 = 30。
    """
    import registry

    cat = registry.catalog()
    names = [c["name"] for c in cat]
    check(len(names) == 30, "catalog() 共 30 个条目（diagram 6 + chart 22 + embed 2）", str(len(names)))
    check({c["kind"] for c in cat} == {"diagram", "chart", "embed"},
          "catalog() 覆盖 diagram/chart/embed 三类", str(sorted({c["kind"] for c in cat})))
    bad = [c["name"] for c in cat if not (isinstance(c["schema"], dict) and c["schema"].get("properties"))]
    check(not bad, "30 个条目都有 JSON Schema", str(bad))

    for name in ("table", "comparison_table", "metrics_grid", "timeline", "tree", "dashboard",
                 "gauge", "radar", "waterfall", "funnel", "candlestick", "multi_chart",
                 "mindmap", "icn3d", "sequence", "surface_func"):
        tpl = registry.get(name)
        try:
            res = registry.render(name, tpl.demo)
        except Exception as exc:
            check(False, f"{name}: 能出产物", f"{type(exc).__name__}: {exc}")
            continue
        check(res.bytes > 500 and len(res.payload) > 200, f"{name}: 能出产物", f"{res.bytes}B")

    # 故意写坏参数（负例）：契约层必须抛 ValidationError
    for name, params in (("gauge", {"value": 1, "min_val": 10, "max_val": 0}),
                         ("table", {"rows": []}),
                         # sequence 的跨字段校验（model_validator）：引用不存在的泳道必须在校验期报错
                         ("sequence", {"participants": [{"id": "a"}],
                                       "messages": [{"source": "a", "target": "nope"}]}),
                         ("sequence", {"participants": [{"id": "a"}], "messages": []})):
        try:
            registry.render(name, params)
            check(False, f"{name}: 坏参数应抛 ValidationError", "没抛错")
        except Exception as exc:
            check("ValidationError" in type(exc).__name__,
                  f"{name}: 坏参数抛 ValidationError", f"{type(exc).__name__}: {exc}")


def _run(fn, *args):
    try:
        fn(*args)
    except Exception:
        traceback.print_exc()
        FAILURES.append((fn.__name__, "raised"))


def main() -> int:
    import tempfile

    tmpdir = tempfile.mkdtemp(prefix="kit-tests-")
    print(f"== kit tests（临时产物目录 {tmpdir}）")
    for fn, args in [(test_schemdraw_regressions, ()),
                     (test_plotly_templates, ()),
                     (test_chart_prototypes, (tmpdir,)),
                     (test_diagram_templates, (tmpdir,)),
                     (test_schema_sync, ()),
                     (test_schema_without_pydantic, ()),
                     (test_registry, ()),
                     (test_catalog_and_new_templates, ()),
                     (test_unify_svg, ())]:
        print(f"\n-- {fn.__name__}")
        _run(fn, *args)
    print(f"\n== {len(FAILURES)} failure(s)")
    for label, detail in FAILURES:
        print(f"   - {label}: {detail}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
