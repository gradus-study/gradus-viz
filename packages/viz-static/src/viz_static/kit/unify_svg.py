#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""unify_svg.py —— 把静态矢量图（schemdraw / matplotlib / rdkit / graphviz）里的**结构色**

改写为 `currentColor` / `var(--*)`，**保留语义色**（rdkit 的 O 红 / N 蓝、Plotly 系列色等）。

为什么必须做：静态矢量图的颜色是**生成时**写进 SVG 的，不是运行时算的，
要统一配色只能先把结构色变量化。

分工：
  结构色（线 / 文字 / 背景 / 网格）→ 变量化        ← 本模块负责
  语义色（系列 / 状态 / 正负 / 杂原子）→ 固定色值   ← 从 viz_palette 取，本模块**不碰**

示意图成品不把 `currentColor` / `var(--*)` 留给宿主（viz-service 用 `<img>` 交付，没有宿主可继承）：
本模块只负责“识别结构色并归一”这一步；之后由 `svg_theme.apply` 换成 `kit/style.py` 的具体深色值，
成品用 `check_self_contained_svg` 自检。

零第三方依赖（只用标准库），所以可以在宿主、容器、测试里随便跑。

API
    load_palette()                      -> dict
    scan(svg)                           -> {colors, semantic, dead, dead_colors, has_bg_rect,
                                            has_currentcolor, has_var, xml_header}
    strip_xml_header(svg)               -> 剥掉开头的 <?xml?> / <!DOCTYPE>（内联嵌入前的必做）
    unify(svg, *, preserve=None, mode="fg", drop_background=True, extra=None)
                                        -> (svg, report)
    check_svg(svg, *, require_currentcolor=True) -> list[{kind, objects, ratio, detail}]

命令行（给维护用）：
    python3 unify_svg.py file.svg --stats
    python3 unify_svg.py file.svg -o out.svg
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from typing import Any, Iterable

# ── 常量 ──────────────────────────────────────────────────────────────────────

HEX_RE = re.compile(r"#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b")
# 只匹配**样式属性里的颜色值**（fill / stroke / stop-color / background 等），不动别的数字
STYLE_COLOR_RE = re.compile(
    r"(?P<prop>\b(?:fill|stroke|stop-color|flood-color|solid-color|lighting-color)\b"
    r"\s*:\s*)(?P<val>#[0-9a-fA-F]{3,8}\b|rgb\([^)]*\)|rgba\([^)]*\)|\b(?:white|black)\b)",
    re.IGNORECASE,
)
ATTR_COLOR_RE = re.compile(
    r"(?P<attr>\b(?:fill|stroke|stop-color)\b\s*=\s*)(?P<q>[\"'])(?P<val>[^\"']*)(?P=q)",
    re.IGNORECASE,
)

WHITEISH = {"#ffffff", "#fff", "white", "rgb(255,255,255)", "rgb(255, 255, 255)"}
BLACKISH = {"#000000", "#000", "black", "rgb(0,0,0)", "rgb(0, 0, 0)"}

# XML / DOCTYPE 头（**内联 SVG 的硬约束**）：
#   schemdraw / matplotlib / graphviz 产出的 SVG 带 `<?xml ...?>` 与 `<!DOCTYPE svg ...>`，
#   那是**独立 .svg 文件**的正确形态；但产物要**内联进卡片 HTML**时，这两个头会让宿主
#   的 HTML 解析器把它当处理指令/文档类型，**整段 SVG 可能被吞掉**（浏览器不报错，只是不画）。
#   所以内联前必须剥离 —— 剥离点统一在 `diagrams._finish_svg`，并由 `check_svg` 兜底。
_XML_HEADER_RE = re.compile(r"^\s*<\?xml[^>]*\?>\s*", re.IGNORECASE)
_DOCTYPE_RE = re.compile(r"^\s*<!DOCTYPE[^>]*>\s*", re.IGNORECASE)


def strip_xml_header(svg: str) -> str:
    """剥掉开头的 `<?xml ...?>` 与 `<!DOCTYPE ...>`（可能连出现，循环剥到干净）。"""
    prev = None
    out = svg
    while out != prev:
        prev = out
        out = _XML_HEADER_RE.sub("", out, count=1)
        out = _DOCTYPE_RE.sub("", out, count=1)
    return out


def xml_header_span(svg: str) -> int:
    """开头有多少字符属于 XML 声明 / DOCTYPE（0 = 干净）。"""
    return len(svg) - len(strip_xml_header(svg))

# 全画布背景矩形特征：整幅大小、从 0,0 起（rdkit 会加一个 #FFFFFF 的 rect）
# 底色判定用到的解析器（不能按 `patch_N` 编号一刀切，见 `_opaque_bg_spans`）
_SVG_TAG_RE = re.compile(r"<svg\b[^>]*>", re.IGNORECASE)
_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?")
_FILL_RE = re.compile(r"\bfill\s*[:=]\s*[\"']?\s*([^;\"'\s>]+)", re.IGNORECASE)
_PATH_D_RE = re.compile(r"\bd\s*=\s*[\"']([^\"']*)[\"']", re.IGNORECASE)
BG_RECT_RE = re.compile(
    r"<rect\b[^>]*?(?:x\s*=\s*[\"']?0(?:\.0+)?[\"']?[^>]*?)"
    r"(?:y\s*=\s*[\"']?0(?:\.0+)?[\"']?[^>]*?)"
    r"(?:width|style)[^>]*?>",
    re.IGNORECASE | re.DOTALL,
)

_HERE = os.path.dirname(os.path.abspath(__file__))
PALETTE_PATH = os.path.join(_HERE, "palette", "viz_palette.json")

_PALETTE_CACHE: dict[str, Any] | None = None


def load_palette(path: str | None = None) -> dict[str, Any]:
    """读 viz_palette.json（单一事实源）。"""
    global _PALETTE_CACHE
    if path is None and _PALETTE_CACHE is not None:
        return _PALETTE_CACHE
    with open(path or PALETTE_PATH, encoding="utf-8") as fh:
        pal = json.load(fh)
    if path is None:
        _PALETTE_CACHE = pal
    return pal


def _sematic_preserve() -> set[str]:
    """语义色（绝不能变量化）。除 palette.semantic_preserve 外，还并入 palette.fixed_keep
    —— 后者装的是“在**固定底色**上的文字色”（如 graphviz 给 palette.series 填充节点写的
    fontcolor=white）：它一变量化就会在暗色宿主下变成同色、文字消失。"""
    pal = load_palette()
    keep = {k.lower() for k in pal["semantic_preserve"]["colors"]}
    keep |= {k.lower() for k in pal.get("fixed_keep", {}).get("colors", [])}
    return keep


def semantic_preserve() -> set[str]:
    """语义色集合（公开入口）：palette 的 semantic_preserve + fixed_keep。"""
    return _sematic_preserve()


def _norm(c: str) -> str:
    """颜色归一化：小写 + #rgb → #rrggbb。"""
    c = c.strip().lower()
    if c in WHITEISH:
        return "#ffffff"
    if c in BLACKISH:
        return "#000000"
    m = re.fullmatch(r"#([0-9a-f]{3})", c)
    if m:
        return "#" + "".join(ch * 2 for ch in m.group(1))
    return c


# ── 扫描 ──────────────────────────────────────────────────────────────────────


def iter_colors(svg: str) -> Iterable[tuple[str, str]]:
    """产出 (prop, raw_color)。只取样式/属性里的颜色，不误抓 path 的 d 数据。"""
    for m in STYLE_COLOR_RE.finditer(svg):
        yield m.group("prop").strip().lower().rstrip(":").strip(), m.group("val")
    for m in ATTR_COLOR_RE.finditer(svg):
        val = m.group("val").strip()
        if val and val.lower() not in ("none", "currentcolor", "inherit"):
            yield m.group("attr").strip().lower(), val


def _canvas_size(svg: str) -> tuple[float, float] | None:
    """画布尺寸（用户单位）：优先 viewBox 的 w/h，退回 `<svg>` 的 width/height。"""
    m = _SVG_TAG_RE.search(svg)
    if not m:
        return None
    tag = m.group(0)
    vb = re.search(r"viewBox\s*=\s*[\"']([^\"']+)[\"']", tag, re.IGNORECASE)
    if vb:
        nums = [float(x) for x in _NUM_RE.findall(vb.group(1))]
        if len(nums) >= 4 and nums[2] > 0 and nums[3] > 0:
            return nums[2], nums[3]
    w = re.search(r"\bwidth\s*=\s*[\"']?([0-9.]+)", tag, re.IGNORECASE)
    h = re.search(r"\bheight\s*=\s*[\"']?([0-9.]+)", tag, re.IGNORECASE)
    if w and h:
        return float(w.group(1)), float(h.group(1))
    return None


def _explicit_opaque_fill(text: str) -> bool:
    """是否存在**显式的不透明** fill（`none` / `transparent` / `url(...)` / `currentColor` 都不算）。"""
    for m in _FILL_RE.finditer(text):
        v = m.group(1).strip().lower()
        if v in ("none", "transparent", "currentcolor", "inherit") or v.startswith("url("):
            continue
        return True
    return False


def _coords_bbox(d: str) -> tuple[float, float, float, float] | None:
    """从 path 的 `d` 取坐标包围盒（命令坐标按 (x, y) 对交替解析；min/max 兜住所有命令）。"""
    nums = [float(x) for x in _NUM_RE.findall(d)]
    if len(nums) < 4:
        return None
    xs, ys = nums[0::2], nums[1::2]
    return min(xs), min(ys), max(xs), max(ys)


def _rect_bbox(tag: str) -> tuple[float, float, float, float] | None:
    def _num(attr: str, default: float) -> float:
        m = re.search(r"\b" + attr + r"\s*=\s*[\"']?([0-9.]+)", tag, re.IGNORECASE)
        return float(m.group(1)) if m else default

    w, h = _num("width", 0.0), _num("height", 0.0)
    if w <= 0 or h <= 0:
        return None
    x, y = _num("x", 0.0), _num("y", 0.0)
    return x, y, x + w, y + h


def _covers_canvas(bbox: tuple[float, float, float, float] | None,
                   canvas: tuple[float, float] | None, tol: float = 0.02) -> bool:
    """元素是否（几乎）覆盖整幅画布。拿不到画布尺寸时**不删**（宁可留下不可见纸面，
    也不能把真实几何当底色删掉）。"""
    if bbox is None or canvas is None:
        return False
    x0, y0, x1, y1 = bbox
    cw, ch = canvas
    return (x1 - x0) >= (1 - tol) * cw and (y1 - y0) >= (1 - tol) * ch \
        and x0 <= tol * cw and y0 <= tol * ch


def _opaque_bg_spans(svg: str) -> list[tuple[int, int]]:
    """**真正覆盖整幅画布的**不透明底色元素区间（(start, end)），按位置排序、互不重叠。

    ⚠ 关键：不能按 `patch_N` 编号/组名一刀切 —— matplotlib 把
    **所有**绘图元素（力箭头 / 物体框 / 轴线 / 连接点）也放进 `<g id="patch_N">`，
    一刀切会**静默删掉几何**，`show_axes=False` 时甚至一个颜色都不剩（`check_svg` 报 `svg_clean`）。

    判据 =“覆盖整幅画布 + 显式不透明填充”，两类：
      ① `<g id="patch_N">`：组内所有 path 的联合包围盒覆盖整幅画布，且组内有显式不透明
         fill（matplotlib/schemdraw 的“纸面”；`transparent=True` 时它是 `fill: none`，
         不算底色 → 不删，几何自然完整）；
      ② `<rect>`：宽高覆盖整幅画布且 fill 不透明（rdkit 的 `fill:#FFFFFF` 背景块）。
    """
    canvas = _canvas_size(svg)
    spans: list[tuple[int, int]] = []

    for m in re.finditer(r"<g\b[^>]*id\s*=\s*[\"']patch_[^\"']*[\"'][^>]*>", svg, re.IGNORECASE):
        close = svg.find("</g>", m.end())
        if close == -1:
            continue
        body = svg[m.end():close]
        if not _explicit_opaque_fill(body):
            continue
        boxes = [b for b in (_coords_bbox(d) for d in _PATH_D_RE.findall(body)) if b]
        if not boxes:
            continue
        ubox = (min(b[0] for b in boxes), min(b[1] for b in boxes),
                max(b[2] for b in boxes), max(b[3] for b in boxes))
        if _covers_canvas(ubox, canvas):
            spans.append((m.start(), close + len("</g>")))

    for m in re.finditer(r"<rect\b[^>]*>", svg, re.IGNORECASE):
        tag = m.group(0)
        if not _explicit_opaque_fill(tag):
            continue
        if _covers_canvas(_rect_bbox(tag), canvas):
            spans.append((m.start(), m.end()))

    spans.sort()
    merged: list[tuple[int, int]] = []
    for s, e in spans:
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


def has_bg_rect(svg: str) -> bool:
    """是否存在整幅不透明底色元素（patch_1 纸面 / 白色背景 rect）。"""
    return bool(_opaque_bg_spans(svg))


def scan(svg: str, *, preserve: set[str] | None = None) -> dict[str, Any]:
    """统计 SVG 里的颜色：结构色 / 语义色 / dead 色。"""
    preserve = preserve if preserve is not None else _sematic_preserve()
    pal = load_palette()
    var_targets = {v.lower() for v in pal["structure_tokens"]["vars"]}
    series = {c.lower() for c in pal["light"]["series"]} | {c.lower() for c in pal["dark"]["series"]}

    counts: dict[str, int] = {}
    for _prop, raw in iter_colors(svg):
        counts[_norm(raw)] = counts.get(_norm(raw), 0) + 1

    semantic, dead = [], []
    for c, n in sorted(counts.items()):
        if c.startswith("var(") or c in var_targets:
            continue
        if c in preserve or c in series:
            semantic.append({"color": c, "count": n, "why": "preserve" if c in preserve else "series"})
        elif c in ("#ffffff", "#000000") or c == "none":
            continue  # 纯黑白 = 结构色，unify 会改掉
        else:
            dead.append({"color": c, "count": n, "why": "not in palette.series / semantic_preserve"})

    return {
        "colors": counts,
        "semantic": semantic,
        "dead": dead,
        "dead_colors": len(dead),
        "has_bg_rect": has_bg_rect(svg),
        "has_currentcolor": "currentcolor" in svg.lower(),
        "has_var": "var(--" in svg.lower(),
        "xml_header": xml_header_span(svg),
    }


# ── 改写 ──────────────────────────────────────────────────────────────────────


def _structure_default_map() -> dict[str, str]:
    """从 `palette.structure_tokens.{light,dark}_defaults` **反推** hex → `var(--*)`。

    这样 palette 里任何**有变量名**的颜色都自动可变量化，不用逐个登记；
    漏登记的颜色会被当成 dead color，让模板自检直接抛错。
    """
    tokens = load_palette().get("structure_tokens", {})
    out: dict[str, str] = {}
    for key in ("light_defaults", "dark_defaults"):
        for var, hexv in (tokens.get(key) or {}).items():
            if isinstance(var, str) and var.startswith("--") and isinstance(hexv, str):
                out.setdefault(_norm(hexv), f"var({var})")
    return out


def _build_map(preserve: set[str], mode: str, extra: dict[str, str] | None) -> dict[str, str]:
    """结构色 → 目标变量（优先级从低到高，见下面每一段注释）。

    ⚠ 顺序是与产物 golden hash 绑定的：**新规则只能 `setdefault`**，不能覆盖已有条目 ——
    例如 `#495057`（= `light.fg`）在 `mode="fg"` 下早已归到 `currentColor`；若让
    `light_defaults` 反推出来的 `var(--fg)` 抢先，5 张 diagram 的字节级产物都会变
    （`--fg` 与 `currentColor` 在宿主里是同一个色，但字面量不同）。
    """
    mapping = dict(extra or {})
    # palette 里手工登记的“渲染库中间色 → 变量”（如 matplotlib 的半透明灰 #808080）
    for k, v in (load_palette().get("structure_tokens", {}).get("extra") or {}).items():
        mapping.setdefault(k.lower(), v)
    for k in ("#000000", "#ffffff"):
        mapping.setdefault(k, "currentColor" if k == "#000000" else "var(--bg)")
    if mode == "fg":
        # 深灰等“近黑”也归到当前前景色；不去猜浅灰（浅灰可能是网格，交给 extra 指定）
        for c in ("#2a3f5f", "#373a3c", "#495057", "#212529", "#333333", "#4d4d4d", "#555555"):
            mapping.setdefault(c, "currentColor")
    # palette 的 *_defaults 反推（#f0f1f2 → var(--grid) 等）：补漏，不动上面已定的条目
    for k, v in _structure_default_map().items():
        mapping.setdefault(k, v)
    for k, v in (extra or {}).items():   # 调用方显式给的映射优先级最高
        mapping[k.lower()] = v
    for k in preserve:  # 语义色永远不被覆盖
        mapping.pop(k, None)
    return mapping


def unify(
    svg: str,
    *,
    preserve: set[str] | None = None,
    mode: str = "fg",
    drop_background: bool = True,
    extra: dict[str, str] | None = None,
) -> tuple[str, dict[str, Any]]:
    """把结构色改写为 currentColor / var(--*)。

    drop_background: 删掉整幅白色背景矩形（不透明底色 = 暗色宿主下的白块；rp 的 rdkit
                     与部分 schemdraw 版本都会加）。
    返回 (新 svg, 报告)。报告里 replaced 是 {原色: 新值}，保留的语义色在 preserved。
    """
    preserve = preserve if preserve is not None else _sematic_preserve()
    mapping = _build_map(preserve, mode, extra)
    replaced: dict[str, int] = {}
    preserved: dict[str, int] = {}

    def _pick(raw: str) -> str | None:
        c = _norm(raw)
        if c in preserve:
            preserved[c] = preserved.get(c, 0) + 1
            return None
        return mapping.get(c)

    # ③ 去掉整幅不透明底色（matplotlib/schemdraw 的 patch_1 纸面 path、rdkit 的白色背景 rect）
    #    必须在颜色替换**之前**做：否则 `fill:#FFFFFF` 会先被换成 `fill:var(--bg)`，
    #    这里就再也认不出“白底矩形”了。
    bg_dropped = False
    if drop_background:
        spans = _opaque_bg_spans(svg)
        if spans:
            chunks, last = [], 0
            for s0, e0 in spans:
                chunks.append(svg[last:s0])
                last = e0
            chunks.append(svg[last:])
            svg = "".join(chunks)
            bg_dropped = True

    # ① style 属性里的 fill:/stroke:
    def _style_sub(m: re.Match[str]) -> str:
        new = _pick(m.group("val"))
        if new is None:
            return m.group(0)
        replaced[_norm(m.group("val"))] = replaced.get(_norm(m.group("val")), 0) + 1
        return m.group("prop") + new

    svg = STYLE_COLOR_RE.sub(_style_sub, svg)

    # ② 元素属性 fill="..." / stroke="..."
    def _attr_sub(m: re.Match[str]) -> str:
        val = m.group("val").strip()
        if val.lower() in ("none", "currentcolor", "inherit") or val.startswith(("var(", "url(")):
            return m.group(0)
        new = _pick(val)
        if new is None:
            return m.group(0)
        replaced[_norm(val)] = replaced.get(_norm(val), 0) + 1
        return f'{m.group("attr")}{m.group("q")}{new}{m.group("q")}'

    svg = ATTR_COLOR_RE.sub(_attr_sub, svg)

    report = {
        "replaced": {k: {"to": mapping.get(k, "?"), "count": v} for k, v in sorted(replaced.items())},
        "preserved_semantic": dict(sorted(preserved.items())),
        "bg_rect_dropped": bg_dropped,
        "dead_colors": [
            c for c in sorted({_norm(raw) for _p, raw in iter_colors(svg)})
            if c not in preserve
            and not c.startswith("var(")
            and c not in ("#000000", "#ffffff", "none")
        ],
    }
    return svg, report


# ── 自检 ──────────────────────────────────────────────────────────────────────


def check_svg(svg: str, *, name: str = "svg", require_currentcolor: bool = True) -> list[dict[str, Any]]:
    """模板级自检：返回 [{kind, objects, ratio, detail}]，空列表 = 通过。

    五类判据：
      · `svg_present`   —— 有 `<svg>`；
      · `svg_clean`     —— 出现了 `currentColor` 或 `var(--*)`（颜色可被宿主驱动）；
      · `opaque_bg_rect` —— 没有整幅不透明底（暗色宿主下的白块）；
      · `dead_colors`   —— 没有 palette 之外的手写色；
      · `svg_xml_header` —— **开头没有 `<?xml ...?>` / `<!DOCTYPE svg>`**（内联进 HTML 时
        这两个头会让宿主解析器把整段 SVG 吞掉，见 `strip_xml_header` 的说明）。
        ⚠ 它与 `svg_clean` 是两个不同的东西（后者管颜色、前者管文档头），不得混用。
    """
    problems: list[dict[str, Any]] = []
    if not svg or "<svg" not in svg.lower():
        problems.append({"kind": "svg_present", "objects": [name], "ratio": 1.0,
                         "detail": "no <svg> element in output"})
        return problems

    st = scan(svg)
    if require_currentcolor and not (st["has_currentcolor"] or st["has_var"]):
        problems.append({"kind": "svg_clean", "objects": [name], "ratio": 1.0,
                         "detail": f"neither currentColor nor var(--*) present; colors={st['colors']}"})
    if st["has_bg_rect"]:
        problems.append({"kind": "opaque_bg_rect", "objects": [name], "ratio": 1.0,
                         "detail": "full-canvas opaque background rect (dark host will show a white block)"})
    if st["dead_colors"]:
        problems.append({"kind": "dead_colors", "objects": [d["color"] for d in st["dead"]],
                         "ratio": float(st["dead_colors"]),
                         "detail": "colors outside palette.series / semantic_preserve"})
    if st["xml_header"]:
        problems.append({"kind": "svg_xml_header", "objects": [name], "ratio": float(st["xml_header"]),
                         "detail": "leading <?xml?> / <!DOCTYPE> (breaks inline embedding into HTML)"})
    return problems


# ── 自洽深色产物的自检（`<img>` 里没有宿主，产物自己带全部颜色）─────────────────


def _themed_problems(svg: str, name: str) -> list[dict[str, Any]]:
    """宿主依赖与背景矩形两类问题（颜色之外）。"""
    from svg_theme import BG, background_rect

    problems: list[dict[str, Any]] = []
    low = svg.lower()
    if "currentcolor" in low or "var(--" in low:
        problems.append({"kind": "host_dependent", "objects": [name], "ratio": 1.0,
                         "detail": "currentColor / var(--*) left in a self-contained svg"})
    m = _SVG_TAG_RE.search(svg)
    first = svg[m.end():m.end() + len(background_rect(m.group(0)))] if m else ""
    if not m or first != background_rect(m.group(0)):
        problems.append({"kind": "no_bg_rect", "objects": [name], "ratio": 1.0,
                         "detail": f"first element must be the full-viewBox background rect {BG}"})
    elif _opaque_bg_spans(svg[:m.end()] + svg[m.end() + len(first):]):
        problems.append({"kind": "opaque_bg_rect", "objects": [name], "ratio": 1.0,
                         "detail": "second full-canvas opaque rect hides the drawing"})
    return problems


def check_self_contained_svg(svg: str, *, name: str = "svg") -> list[dict[str, Any]]:
    """自洽深色 SVG 自检：空列表 = 通过。

    与 `check_svg` 的区别：后者要求产物里**有** `currentColor` / `var(--*)`（跟随宿主），
    这里相反——不得有任何宿主依赖，且第一个元素必须是铺满 viewBox 的 `#0c0c0c` 背景矩形；
    颜色只能取主题色（`svg_theme.THEME_COLORS`）、rdkit 语义色或固定白，其余（含纯黑）算 dead 色。
    """
    from svg_theme import THEME_COLORS

    if not svg or "<svg" not in svg.lower():
        return [{"kind": "svg_present", "objects": [name], "ratio": 1.0,
                 "detail": "no <svg> element in output"}]
    problems = _themed_problems(svg, name)
    allowed = _sematic_preserve() | THEME_COLORS
    dead = sorted(c for c in scan(svg, preserve=allowed)["colors"]
                  if c not in allowed and c != "none")
    if dead:
        problems.append({"kind": "dead_colors", "objects": dead, "ratio": float(len(dead)),
                         "detail": "colors outside the dark theme"})
    if xml_header_span(svg):
        problems.append({"kind": "svg_xml_header", "objects": [name],
                         "ratio": float(xml_header_span(svg)),
                         "detail": "leading <?xml?> / <!DOCTYPE>"})
    return problems


# ── 字体栈统一（matplotlib 会把 'DejaVu Sans' 写死进 SVG，宿主字体栈就管不到文字了）──────

# ⚠ 值域**不能吞掉引号**：`font-family: 'DejaVu Sans', sans-serif` 里的引号是**值的一部分**。
#   只用 `[^;{}\n]+` 而不看上下文时，这个 `style` 属性里若没有 `;`（如
#   `<text style="font-family: 'DejaVu Sans', sans-serif" fill="#000">`），greedy 会一路吃到行尾，
#   **闭合引号、后面的属性、乃至 `</svg>` 全被删掉**（SVG 被静默损坏）。
#
#   正确做法：**声明边界由所在上下文决定**——
#     · 在 `style="…"` 属性内：边界 = 该属性的引号（值里可以自由带引号）；
#     · 在属性之外（`<style>` 块等）：边界 = `;` `{` `}` 换行。
#   所以先按属性切段，再对每段用对应的规则替换（见 `unify_font_family`）。
_STYLE_ATTR_RE = re.compile(r"""(?P<pre>\bstyle\s*=\s*)(?P<q>["'])(?P<val>.*?)(?P=q)""",
                            re.DOTALL | re.IGNORECASE)
FONT_FAMILY_RE = re.compile(r"font-family\s*:\s*[^;{}\n]+", re.IGNORECASE)


def unify_font_family(text: str, family: str | None = None) -> str:
    """把 SVG 里写死的 font-family 换成宿主字体栈（palette.font.family）。

    为什么需要：`svg.fonttype='none'` 保住了 `<text>`（可着色），但 matplotlib 会把
    `'DejaVu Sans', 'Bitstream Vera Sans', …` 一起写进 style —— 不换掉的话中文标签
    在浏览器里退到默认字体，和其它图观感不一致。

    实现要点：替换**只在各自的上下文里**做（属性内 / 属性外），否则替换文本里自带的引号
    会制造新的截断。整段替换成 `font-family: <栈>`，不是拼接。
    """
    if family is None:
        family = load_palette()["font"]["family"]
    decl = f"font-family: {family}"
    out: list[str] = []
    last = 0
    for m in _STYLE_ATTR_RE.finditer(text):
        out.append(FONT_FAMILY_RE.sub(decl, text[last:m.start("val")]))   # 属性之外
        out.append(FONT_FAMILY_RE.sub(decl, m.group("val")))             # 属性之内（边界=引号）
        last = m.end("val")
    out.append(FONT_FAMILY_RE.sub(decl, text[last:]))
    return "".join(out)


def _main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="结构色变量化 + 自检")
    ap.add_argument("files", nargs="+")
    ap.add_argument("-o", "--out", help="输出文件（多输入时作为目录）")
    ap.add_argument("--stats", action="store_true", help="只打印颜色统计，不改写")
    ap.add_argument("--json", action="store_true", help="机器可读输出")
    args = ap.parse_args(argv)

    results = {}
    for path in args.files:
        with open(path, encoding="utf-8") as fh:
            svg = fh.read()
        if args.stats:
            results[path] = scan(svg)
            continue
        new, rep = unify(svg)
        results[path] = rep
        if args.out:
            dst = args.out if len(args.files) == 1 and not os.path.isdir(args.out) \
                else os.path.join(args.out, os.path.basename(path))
            with open(dst, "w", encoding="utf-8") as fh:
                fh.write(new)
            results[path]["written_to"] = dst

    if args.json:
        print(json.dumps(results, indent=2, ensure_ascii=False))
    else:
        for p, r in results.items():
            print(f"== {p}")
            print(json.dumps(r, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
