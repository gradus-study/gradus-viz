#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""checks.py —— 几何自检（不需要浏览器）。

**几何错位只有 schemdraw 需要检**（元件由模型手工串接，最易错位）；
matplotlib 布局由库管，只做轻量检查（文字越出 axes）；graphviz / rdkit 的布局求解
是它们的本职，几何错位结构性罕见 → 交给 unify_svg.check_svg 的 svg_clean / dead_colors。

⚠ 本模块的存在理由：
    `Element.get_bbox()` 是**元素局部坐标**，拿它做重叠检测会**全线误报**
    （正常串联的两个元件局部坐标都在原点附近，交叠比 0.54）。
    **必须用 `Drawing.get_segments()`** —— 它返回的 `Segment` / `SegmentText`
    的 `get_bbox()`（以及 `SegmentText.xy`）都是**绝对坐标**。

判据：
    ① 不同 Segment 的 bbox 两两相交，交叠比 ≥ 0.35 ⇒ kind="element_overlap"（元件重叠）
    ② SegmentText 的 bbox ∩ 别的 Segment bbox，交叠比 ≥ 0.25 ⇒ kind="label_on_element"（标签压线）

交叠比定义：**交叠面积 / min(两者面积)**。为什么用 min 而不是 IoU —— 标签 bbox 很小、
被压在长线段上时 IoU 永远很小，用 min 才能表达“标签整个被压住”。
"""
from __future__ import annotations

import re
from typing import Any, Iterable

DEFAULT_ELEMENT_THRESHOLD = 0.35
DEFAULT_LABEL_THRESHOLD = 0.25


# ── 基础几何 ──────────────────────────────────────────────────────────────────


def _bbox(o: Any) -> tuple[float, float, float, float]:
    """取任何“有 get_bbox()”对象的 bbox（schemdraw BBox / matplotlib Bbox 都吃）。"""
    b = o.get_bbox() if hasattr(o, "get_bbox") else o
    for name in (("xmin", "ymin", "xmax", "ymax"), ("x0", "y0", "x1", "y1")):
        if all(hasattr(b, a) for a in name):
            return tuple(float(getattr(b, a)) for a in name)  # type: ignore[return-value]
    if isinstance(b, (tuple, list)) and len(b) == 4:
        return tuple(float(v) for v in b)  # type: ignore[return-value]
    raise TypeError(f"cannot get bbox from {type(o).__name__}: {b!r}")


def _area(box: tuple[float, float, float, float]) -> float:
    x0, y0, x1, y1 = box
    return max(0.0, x1 - x0) * max(0.0, y1 - y0)


def overlap_ratio(a: tuple[float, float, float, float],
                  b: tuple[float, float, float, float]) -> float:
    """交叠面积 / min(面积a, 面积b)。0.0 = 不相交；1.0 = 较小者完全被包含。"""
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    ix = min(ax1, bx1) - max(ax0, bx0)
    iy = min(ay1, by1) - max(ay0, by0)
    if ix <= 0 or iy <= 0:
        return 0.0
    denom = min(_area(a), _area(b))
    if denom <= 0:
        return 0.0
    return (ix * iy) / denom


# ── schemdraw ─────────────────────────────────────────────────────────────────


def _segment_bounds(seg: Any) -> tuple[float, float, float, float]:
    """Segment 的绝对包围盒。"""
    return _bbox(seg)


def _text_bounds(seg: Any) -> tuple[float, float, float, float]:
    """SegmentText 的绝对包围盒（绝对坐标来自 get_bbox()；xy 也是绝对的，用于定位说明）。"""
    return _bbox(seg)


def check_schemdraw(
    drawing: Any,
    *,
    element_threshold: float = DEFAULT_ELEMENT_THRESHOLD,
    label_threshold: float = DEFAULT_LABEL_THRESHOLD,
) -> list[dict[str, Any]]:
    """对 schemdraw.Drawing 做元件重叠 / 标签压线检测。

    返回 [{kind, objects, ratio, detail}]，空列表 = 布局干净。
    """
    problems: list[dict[str, Any]] = []

    # ⚠ 必须走 get_segments()：Element.get_bbox() 是元素局部坐标，会全线误报
    segs = [s for s in drawing.get_segments()]
    elements = [s for s in segs if type(s).__name__ == "Segment"]
    labels = [s for s in segs if type(s).__name__ == "SegmentText"]

    eboxes = [(_segment_bounds(s), s) for s in elements]

    # ① 元件（Segment）两两重叠
    for i in range(len(eboxes)):
        for j in range(i + 1, len(eboxes)):
            bi, si = eboxes[i]
            bj, sj = eboxes[j]
            r = overlap_ratio(bi, bj)
            if r >= element_threshold:
                problems.append({
                    "kind": "element_overlap",
                    "objects": [f"segment[{i}]", f"segment[{j}]"],
                    "ratio": round(r, 3),
                    "detail": f"bbox {bi} ∩ {bj}",
                    "xy": [getattr(si, "xy", None), getattr(sj, "xy", None)],
                })

    # ② 标签（SegmentText）压到别的 Segment 上
    for k, lab in enumerate(labels):
        lb = _text_bounds(lab)
        for i, (eb, seg) in enumerate(eboxes):
            r = overlap_ratio(lb, eb)
            if r >= label_threshold:
                problems.append({
                    "kind": "label_on_element",
                    "objects": [f"text[{k}]", f"segment[{i}]"],
                    "ratio": round(r, 3),
                    "detail": f"label bbox {lb} ∩ segment bbox {eb}",
                    "text_xy": [float(getattr(lab, "xy", (0, 0))[0]),
                                float(getattr(lab, "xy", (0, 0))[1])],
                })

    return problems


# ── matplotlib ────────────────────────────────────────────────────────────────


def check_matplotlib(fig: Any, *, tol: float = 1.0) -> list[dict[str, Any]]:
    """轻量检查：文字是否越出它所属 axes 的 bbox。

    tol: 允许溢出的像素（antialias / 字体度量误差）；默认 1px。
    """
    problems: list[dict[str, Any]] = []
    fig.canvas.draw()  # 必须有 renderer 才能拿 window_extent

    renderer = getattr(fig.canvas, "get_renderer", lambda: None)()
    for ax in fig.axes:
        abox = ax.get_window_extent(renderer=renderer)
        for txt in ([ax.title, ax.xaxis.label, ax.yaxis.label,
                     ax.xaxis.get_offset_text(), ax.yaxis.get_offset_text()]
                    + list(ax.texts) + list(ax.get_xticklabels()) + list(ax.get_yticklabels())):
            if txt is None or not txt.get_text():
                continue
            try:
                tb = txt.get_window_extent(renderer=renderer)
            except Exception:  # pragma: no cover - 少数 artist 拿不到 extent
                continue
            dx = max(abox.x0 - tb.x0, tb.x1 - abox.x1, 0.0)
            dy = max(abox.y0 - tb.y0, tb.y1 - abox.y1, 0.0)
            if dx > tol or dy > tol:
                problems.append({
                    "kind": "text_outside_axes",
                    "objects": [txt.get_text()[:40]],
                    "ratio": round(max(dx, dy) / max(1.0, abox.width), 3),
                    "detail": f"text bbox {tuple(round(v, 1) for v in (tb.x0, tb.y0, tb.x1, tb.y1))} "
                              f"vs axes {tuple(round(v, 1) for v in (abox.x0, abox.y0, abox.x1, abox.y1))}",
                })
    return problems


# ── 通用：元素是否越出画布（手写坐标的模板用得上）─────────────────────────────
#
# 为什么需要：`sequence` 是**手写坐标**的模板（不像 graphviz / matplotlib 有布局求解器），
# 长文本便签很容易把盒子推出画布 —— 那在 OWUI 的 iframe 里表现为“被裁掉一角”，
# 而且**不会有任何报错**。这一条把“画布尺寸没人核”变成可判定的自检。

_SVG_TAG_RE = re.compile(r"<svg\b[^>]*>", re.IGNORECASE)
_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?")
_RECT_TAG_RE = re.compile(r"<rect\b(?P<attrs>[^>]*)>", re.IGNORECASE)
_TEXT_TAG_RE = re.compile(r"<text\b(?P<attrs>[^>]*)>(?P<body>.*?)</text>",
                          re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")


def _attr(attrs: str, name: str, default: float = 0.0) -> float:
    m = re.search(r"\b" + name + r"\s*=\s*[\"']?(-?[0-9.]+)", attrs, re.IGNORECASE)
    return float(m.group(1)) if m else default


def est_text_width(text: str, size: float = 12.0) -> float:
    """粗略文本宽度（CJK 按 1.0em、其它按 0.55em）。

    ⚠ 这是**估算**，不是度量 —— 目的是抓“明显越界”（长便签推出画布），
    不是像素级排版核对。既有模板里 `sequence` 用它给便签定宽，这里再用同一把尺子核。
    """
    return sum(size * (1.0 if ord(ch) > 0x2E7F else 0.55) for ch in str(text))


def check_svg_bounds(svg: str, *, tol: float = 1.0) -> list[dict[str, Any]]:
    """`<rect>` / `<text>` 是否越出画布（返回 [{kind, objects, ratio, detail}]，空 = 过）。

    tol: 允许的溢出像素（估算宽度有误差，给 1px 余量）。
    """
    problems: list[dict[str, Any]] = []
    m = _SVG_TAG_RE.search(svg)
    if not m:
        return [{"kind": "outside_canvas", "objects": ["<svg>"], "ratio": 1.0,
                 "detail": "no <svg> element"}]
    tag = m.group(0)
    vb = re.search(r"viewBox\s*=\s*[\"']([^\"']+)[\"']", tag, re.IGNORECASE)
    if vb:
        nums = [float(x) for x in _NUM_RE.findall(vb.group(1))]
        w, h = (nums[2], nums[3]) if len(nums) >= 4 else (0.0, 0.0)
    else:
        w, h = _attr(tag, "width"), _attr(tag, "height")
    if w <= 0 or h <= 0:
        return problems   # 拿不到画布尺寸就不判（宁可漏报，不误报）

    def _flag(kind_tag: str, x0: float, y0: float, x1: float, y1: float) -> None:
        dx = max(-x0, x1 - w, 0.0)
        dy = max(-y0, y1 - h, 0.0)
        if dx > tol or dy > tol:
            problems.append({
                "kind": "outside_canvas",
                "objects": [kind_tag],
                "ratio": round(max(dx, dy) / max(1.0, max(w, h)), 3),
                "detail": f"bbox {tuple(round(v, 1) for v in (x0, y0, x1, y1))} "
                          f"outside canvas {w:.0f}x{h:.0f}",
            })

    for rm in _RECT_TAG_RE.finditer(svg):
        a = rm.group("attrs")
        x, y = _attr(a, "x"), _attr(a, "y")
        _flag("rect", x, y, x + _attr(a, "width"), y + _attr(a, "height"))

    for tm in _TEXT_TAG_RE.finditer(svg):
        a = tm.group("attrs")
        body = _TAG_RE.sub("", tm.group("body")).strip()
        if not body:
            continue
        size = _attr(a, "font-size", 12.0) or 12.0
        x, y = _attr(a, "x"), _attr(a, "y")
        tw = est_text_width(body, size)
        anchor = (re.search(r"text-anchor\s*=\s*[\"'](\w+)", a, re.IGNORECASE) or [None, "start"])[1]
        x0 = x if anchor == "start" else (x - tw if anchor == "end" else x - tw / 2)
        _flag(f"text:{body[:24]}", x0, y - size, x0 + tw, y + size * 0.25)

    return problems


# ── 汇总 ──────────────────────────────────────────────────────────────────────


def summary(problems: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """把问题列表压成 {n, by_kind: {...}, max_ratio}，给测试与日志用。"""
    problems = list(problems)
    by_kind: dict[str, int] = {}
    for p in problems:
        by_kind[p["kind"]] = by_kind.get(p["kind"], 0) + 1
    return {
        "n": len(problems),
        "by_kind": by_kind,
        "max_ratio": max((p.get("ratio", 0.0) for p in problems), default=0.0),
    }
