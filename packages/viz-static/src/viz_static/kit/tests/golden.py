#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""golden.py —— kit 的**回归网**：产物归一化 sha256 基线 + 负路径用例。

`tests/test_kit.py` 的断言只到“大小 / 子串”级别，抓不到产物变化；本文件把
6 个示意图 SVG + 22 个图表 HTML + 2 个 embed 全页 HTML（共 30 条）**逐字节**钉住。

跑法（基线与依赖版本绑定，换了 matplotlib / graphviz / plotly 的版本就会不同）：

    python3 tests/golden.py                          # 比对基线
    python3 tests/golden.py --record                 # 打印新基线（有意改了产物才用）
    python3 tests/golden.py --only hash|negative     # 只跑一组

归一化规则（**必须先归一化再比 hash**，否则每次都不同）：
  ① HTML：`write_html` 的 div id 是随机 uuid → `viz-[0-9a-f]{8}` 归一。
  ② SVG：schemdraw 出图时没传 `metadata={"Date": None}`，`<dc:date>` 每次不同 → 归一。
  ③ SVG：matplotlib 的 clip-path / marker id（`p<10hex>`、`m<10hex>`）每次不同 → 在
     `id="…"` / `url(#…)` / `xlink:href="#…"` 上下文里归一（只在 id 上归一，不动 path 数据）。

`--defects` 打印底色清理前后的 path 计数，用来确认几何没有被误删。
"""
from __future__ import annotations

import hashlib
import os
import re
import sys
import tempfile
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
KIT = os.path.dirname(HERE)
if KIT not in sys.path:
    sys.path.insert(0, KIT)

# ── 归一化 ────────────────────────────────────────────────────────────────────

_DIV_ID_RE = re.compile(rb"viz-[0-9a-f]{8}")
_DC_DATE_RE = re.compile(rb"<dc:date>[^<]*</dc:date>")
_MPL_ID_RE = re.compile(rb"""([#"])([pm])[0-9a-f]{10}([\"\)])""")


def normalize(payload: bytes, media: str) -> bytes:
    """把“每次跑都不同、但与行为无关”的字节抹平（见模块 docstring 的 3 条规则）。"""
    if media == "html":
        return _DIV_ID_RE.sub(b"viz-XXXXXXXX", payload)
    out = _DC_DATE_RE.sub(b"<dc:date>NORMALIZED</dc:date>", payload)
    return _MPL_ID_RE.sub(rb"\1\2NORMALIZED\3", out)


def sha(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()[:16]


# ── 基线（由 `--record` 生成；bytes 是对**未归一化**产物的大小）──────────────────
# circuit、force_diagram、graphviz_flow 受 graphviz / matplotlib / 字体版本影响，
# 换环境后不一致时先确认是不是环境差异，再决定要不要重录。
GOLDEN: dict[str, dict[str, object]] = {
    "chart/area": {"bytes": 3187, "sha": "a4726ecd0cf2abc0"},
    "chart/bar": {"bytes": 2963, "sha": "f3df97f31b240b40"},
    "chart/candlestick": {"bytes": 3033, "sha": "5384174e49e71fe5"},
    "chart/comparison_table": {"bytes": 2373, "sha": "55c172525de34ed4"},
    "chart/dashboard": {"bytes": 4761, "sha": "115407db1a567fe8"},
    "chart/funnel": {"bytes": 2967, "sha": "92449e2b3deb8978"},
    "chart/gantt": {"bytes": 3527, "sha": "ac617618cd31c5f9"},
    "chart/gauge": {"bytes": 3129, "sha": "04c33dc25f3da2e7"},
    "chart/heatmap": {"bytes": 4021, "sha": "4d51f0934554bd4d"},
    "chart/line": {"bytes": 3169, "sha": "374ac0c3bb9c8fce"},
    "chart/metrics_grid": {"bytes": 2305, "sha": "c7931648a9d21ac1"},
    "chart/multi_chart": {"bytes": 2902, "sha": "f183a8335b1a2418"},
    "chart/pie_or_donut": {"bytes": 3131, "sha": "0b9d89039dfc2e5b"},
    "chart/radar": {"bytes": 3563, "sha": "16e4c8f3b0b8459d"},
    "chart/sankey": {"bytes": 3167, "sha": "66f1cd667b257882"},
    "chart/scatter": {"bytes": 3135, "sha": "a6b5eb57e67dd085"},
    "chart/surface": {"bytes": 4375, "sha": "1b3d349bd5407019"},
    "chart/surface_func": {"bytes": 37298, "sha": "8700eb4a7848cc4d"},   # n=41 的网格 JSON 占了大部分体积
    "chart/table": {"bytes": 2231, "sha": "eafde17327306c72"},
    "chart/timeline": {"bytes": 2492, "sha": "0da3b909274b3584"},
    "chart/tree": {"bytes": 2075, "sha": "41588a0dfb8791eb"},
    "chart/waterfall": {"bytes": 3138, "sha": "3f32427fac64c3f7"},
    "diagram/circuit": {"bytes": 18980, "sha": "c109f0c0e38805ba"},
    "diagram/force_diagram": {"bytes": 12621, "sha": "c5c4f4783e022319"},
    "diagram/graphviz_flow": {"bytes": 6440, "sha": "3d9d26a51ede9ed4"},
    "diagram/molecule": {"bytes": 8761, "sha": "d742b4c8409634c6"},
    "diagram/reaction": {"bytes": 10401, "sha": "b7e0d496a3eb674a"},
    "diagram/sequence": {"bytes": 3958, "sha": "51850006cf9bbcb9"},
    "embed/icn3d": {"bytes": 1571, "sha": "66cf5b5d71f8b9b9"},
    "embed/mindmap": {"bytes": 2506, "sha": "6ae2d5a06925dd7d"},
}

# ── 迷你 runner（容器里没有 pytest；名字保持 test_* 以便 pytest 也能收集）──────

CHECKS: list[tuple[bool, str, str]] = []


def check(cond: bool, label: str, detail: str = "") -> None:
    CHECKS.append((bool(cond), label, detail))
    print(f"  {'PASS' if cond else 'FAIL'}  {label}  {detail if not cond else ''}".rstrip())


def _failures() -> list[tuple[str, str]]:
    return [(lbl, det) for ok, lbl, det in CHECKS if not ok]


# ── ① golden hash：5 个示意图 SVG ─────────────────────────────────────────────


def test_golden_diagrams() -> None:
    import diagrams

    for name in diagrams.TEMPLATES:
        svg, size = diagrams.render_demo(name)
        got_bytes, got_sha = size, sha(normalize(svg.encode("utf-8"), "svg"))
        exp = GOLDEN.get(f"diagram/{name}")
        if exp is None:
            check(False, f"golden diagram/{name}", "基线缺失（跑 --record 生成）")
            continue
        check(got_bytes == exp["bytes"], f"golden diagram/{name} bytes", f"got {got_bytes} want {exp['bytes']}")
        check(got_sha == exp["sha"], f"golden diagram/{name} sha", f"got {got_sha} want {exp['sha']}")


# ── ② golden hash：9 个图表 HTML（div id 已归一）─────────────────────────────


def test_golden_charts(tmpdir: str) -> None:
    import charts
    import registry

    out = charts.render_all_demos(tmpdir)
    check(len(out) == len(registry.by_kind("chart")), "图表原型都有产物", str(len(out)))
    for name, path in out.items():
        payload = open(path, "rb").read()
        norm = normalize(payload, "html")
        exp = GOLDEN.get(f"chart/{name}")
        if exp is None:
            check(False, f"golden chart/{name}", "基线缺失（跑 --record 生成）")
            continue
        check(len(norm) == exp["bytes"], f"golden chart/{name} bytes", f"got {len(norm)} want {exp['bytes']}")
        check(sha(norm) == exp["sha"], f"golden chart/{name} sha", f"got {sha(norm)} want {exp['sha']}")


def test_golden_embed(tmpdir: str) -> None:
    """embed（mindmap / icn3d）产物 —— 全页 HTML，div id 已归一。"""
    import registry

    tpls = registry.by_kind("embed")
    check(len(tpls) == 2, "2 个 embed 模板", str([t.name for t in tpls]))
    for tpl in tpls:
        res = registry.render(tpl.name, tpl.demo)
        norm = normalize(res.payload.encode("utf-8"), "html")
        exp = GOLDEN.get(f"embed/{tpl.name}")
        if exp is None:
            check(False, f"golden embed/{tpl.name}", "基线缺失（跑 --record 生成）")
            continue
        check(len(norm) == exp["bytes"], f"golden embed/{tpl.name} bytes",
              f"got {len(norm)} want {exp['bytes']}")
        check(sha(norm) == exp["sha"], f"golden embed/{tpl.name} sha",
              f"got {sha(norm)} want {exp['sha']}")


# ── ③ 负路径用例（基线覆盖**不到**的触发条件）──────────────────────────────────


def test_neg_force_grid_renders() -> None:
    """`show_grid` 是 schema 合法入参，必须能出图。

    `palette` 的 `light.grid` 若不能被变量化，会在自检里报 `dead_colors ['#f0f1f2']`。
    """
    import diagrams
    import unify_svg

    params = {"forces": [{"name": "F", "angle": 30, "magnitude": 2}],
              "show_grid": True, "show_axes": True}
    try:
        svg = diagrams.force_diagram(params)
    except Exception as exc:
        check(False, "show_grid 能出图", f"{type(exc).__name__}: {exc}")
        return
    import svg_theme

    probs = unify_svg.check_self_contained_svg(svg)       # 自洽深色自检（含 dead 色判据）
    check(probs == [], "show_grid 自检通过", str(probs))
    check(not any(p["kind"] == "dead_colors" for p in probs), "show_grid 无 dead 色")
    check(svg_theme.GRID_LINE in svg, "网格线被换成主题网格色 GRID_LINE", svg[:60])



def test_neg_palette_structure_colors_mappable() -> None:
    """调色板里每个“有变量名”的结构色都必须被 `unify` 变量化。

    新增的色值只要进了 `structure_tokens.{light,dark}_defaults` 就自动可变量化，不必再去改 `unify_svg`。
    """
    import unify_svg

    pal = unify_svg.load_palette()
    bad: list[str] = []
    for mode in ("light", "dark"):
        for var, hexv in pal["structure_tokens"][f"{mode}_defaults"].items():
            svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
                   f'<path d="M0 0 L1 1" style="stroke:{hexv}"/></svg>')
            out, rep = unify_svg.unify(svg)
            keep = var == "--bg" and hexv.lower() == "#ffffff"   # 白色被 palette.fixed_keep 刻意保护
            if rep["dead_colors"] and not keep:
                bad.append(f"{mode}.{var}={hexv} -> dead {rep['dead_colors']}")
    check(not bad, "structure_tokens.*_defaults 的颜色都能被变量化", "; ".join(bad))


def test_neg_font_family_no_truncation() -> None:
    """`style` 属性里的 font-family 替换不得吃掉后续内容/闭合标签。"""
    import unify_svg

    src = ('<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
           '<text style="font-family: \'DejaVu Sans\', sans-serif" fill="#000000">x</text></svg>')
    out = unify_svg.unify_font_family(src)
    check(out.rstrip().endswith("</svg>"), "字体栈替换后仍以 </svg> 结尾", repr(out[-70:]))
    check("'DejaVu Sans'" not in out and "DejaVu Sans" not in out, "DejaVu Sans 已被换掉", repr(out))
    check(out.count("Noto Sans SC") == 1, "宿主字体栈恰好出现 1 次", str(out.count("Noto Sans SC")))
    check('fill="#000000"' in out and ">x</text>" in out, "后续属性/文本没被吃掉", repr(out))


def test_neg_reaction_katex_validates() -> None:
    """`reaction_katex` 也必须过校验：拼错的键要报错，不能被静默吞掉。"""
    import diagrams

    try:
        diagrams.reaction_katex({"reactants": ["CCO"], "products": ["CC=O"], "bogus_key": 1})
    except Exception as exc:
        check("ValidationError" in type(exc).__name__,
              "reaction_katex 非法参数抛 ValidationError", f"{type(exc).__name__}: {exc}")
    else:
        check(False, "reaction_katex 非法参数抛 ValidationError", "没抛错（无校验路径）")


def test_neg_new_templates_render_and_validate() -> None:
    """卡片型 / 嵌入型模板与 `sequence`：① 都能出产物；② **故意写坏参数**在校验期被拦。"""
    import registry

    new_names = ["table", "comparison_table", "metrics_grid", "timeline", "tree", "dashboard",
                 "gauge", "radar", "waterfall", "funnel", "candlestick", "multi_chart",
                 "mindmap", "icn3d", "sequence"]
    for n in new_names:
        tpl = registry.get(n)
        try:
            res = registry.render(n, tpl.demo)
        except Exception as exc:
            check(False, f"新增模板 {n} 能出产物", f"{type(exc).__name__}: {exc}")
            continue
        check(res.bytes > 500 and "<" in res.payload, f"新增模板 {n} 能出产物", f"{res.bytes}B")

    # 故意写坏参数：契约层必须抛 ValidationError（不是渲染期的 KeyError/静默吞掉）
    bad_cases = [
        ("gauge", {"value": 5, "min_val": 100, "max_val": 10}),   # max_val <= min_val
        ("radar", {"categories": ["a", "b"], "series": [{"name": "x", "values": [1, 2]}]}),  # <3 轴
        # sequence 的跨字段校验：消息引用了不存在的泳道
        ("sequence", {"participants": [{"id": "a"}],
                      "messages": [{"source": "a", "target": "ghost"}]}),
    ]
    for name, params in bad_cases:
        try:
            registry.render(name, params)
            check(False, f"registry.render({name}) 坏参数应抛 ValidationError", "没抛错")
        except Exception as exc:
            check("ValidationError" in type(exc).__name__,
                  f"registry.render({name}) 坏参数抛 ValidationError", f"{type(exc).__name__}: {exc}")


# ── ④ 底色清理的原始证据（只打印，不判 FAIL）─────────────────────────────


def show_defects() -> None:
    """原始证据视图：打印 raw 与 final 的 `<path>` 计数（应基本一致）。

    底色清理只删覆盖整幅画布的不透明纸面；`show_axes=False` 也要能出图（箭头端点并入 datalim）。
    """
    import diagrams
    import unify_svg

    holder: dict[str, str] = {}
    orig = diagrams._finish_svg

    def spy(svg: str, **kw):
        holder["raw"] = svg
        return orig(svg, **kw)

    print("  [evidence] _opaque_bg_spans 只删「覆盖整幅画布 + 显式不透明填充」的底色")
    diagrams._finish_svg = spy
    try:
        for name in ("circuit", "force_diagram"):
            holder.clear()
            final, _ = diagrams.render_demo(name)
            raw = holder["raw"]
            spans = unify_svg._opaque_bg_spans(raw)
            print(f"    {name}: patch 组 {len(re.findall(r'<g id=.patch_', raw))} 个、"
                  f"被删区间 {len(spans)} 个、path {raw.count('<path')} → {final.count('<path')}")

        for label, params in (("axis off（最小输入）",
                               {"forces": [{"name": "F", "angle": 30, "magnitude": 2}]}),
                              ("axis off + grid on",
                               {"forces": [{"name": "F", "angle": 30, "magnitude": 2}],
                                "show_grid": True})):
            try:
                out = diagrams.force_diagram(params)
                verdict = f"OK paths={out.count('<path')} check={unify_svg.check_self_contained_svg(out)}"
            except Exception as exc:
                verdict = f"RAISED {type(exc).__name__}: {exc}"
            print(f"    force_diagram({label}) → {verdict}")
    finally:
        diagrams._finish_svg = orig


# ── 入口 ──────────────────────────────────────────────────────────────────────


def record() -> dict[str, dict[str, object]]:
    import charts
    import diagrams
    import registry

    tmpdir = tempfile.mkdtemp(prefix="kit-golden-")
    out: dict[str, dict[str, object]] = {}
    for name in diagrams.TEMPLATES:
        svg, size = diagrams.render_demo(name)
        out[f"diagram/{name}"] = {"bytes": size, "sha": sha(normalize(svg.encode("utf-8"), "svg"))}
    for name, path in charts.render_all_demos(tmpdir).items():
        norm = normalize(open(path, "rb").read(), "html")
        out[f"chart/{name}"] = {"bytes": len(norm), "sha": sha(norm)}
    for tpl in registry.by_kind("embed"):
        res = registry.render(tpl.name, tpl.demo)
        norm = normalize(res.payload.encode("utf-8"), "html")
        out[f"embed/{tpl.name}"] = {"bytes": len(norm), "sha": sha(norm)}
    return out


def _print_record(data: dict[str, dict[str, object]]) -> None:
    print("\nGOLDEN: dict[str, dict[str, object]] = {")
    for k in sorted(data):
        print(f'    "{k}": {{"bytes": {data[k]["bytes"]}, "sha": "{data[k]["sha"]}"}},')
    print("}")


def _run(fn, *args) -> None:
    try:
        fn(*args)
    except Exception:
        traceback.print_exc()
        CHECKS.append((False, fn.__name__, "raised"))


def main(argv: list[str]) -> int:
    only = None
    if "--only" in argv:
        only = argv[argv.index("--only") + 1]
    if "--record" in argv:
        _print_record(record())
        return 0
    if "--defects" in argv:
        show_defects()
        return 0

    tmpdir = tempfile.mkdtemp(prefix="kit-golden-")
    print(f"== kit golden（临时产物目录 {tmpdir}）")
    if not GOLDEN:
        print("  ✗ 基线为空：先跑 `python3 tests/golden.py --record` 生成 GOLDEN 字典")
        return 2
    runs = []
    runs = []
    if only in (None, "hash"):
        runs += [(test_golden_diagrams, ()), (test_golden_charts, (tmpdir,)),
                 (test_golden_embed, (tmpdir,))]
    if only in (None, "negative"):
        runs += [(test_neg_force_grid_renders, ()),
                 (test_neg_palette_structure_colors_mappable, ()),
                 (test_neg_font_family_no_truncation, ()),
                 (test_neg_reaction_katex_validates, ()),
                 (test_neg_new_templates_render_and_validate, ())]
    for fn, args in runs:
        print(f"\n-- {fn.__name__}")
        _run(fn, *args)
    fails = _failures()
    print(f"\n== {len(fails)} failure(s) / {len(CHECKS)} checks")
    for lbl, det in fails:
        print(f"   - {lbl}: {det}")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
