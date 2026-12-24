# -*- coding: utf-8 -*-
"""svg_theme.py —— 示意图 SVG 的**自洽深色主题**。

viz-service 把示意图当 `<img src="payload.svg">` 交付。`<img>` 里的 SVG 是隔离文档，
`currentColor` 解析为黑色、`var(--*)` 无定义，跟随宿主配色的写法在深色宿主里近乎不可见。
所以产物自己带底色与全部颜色：

  · `currentColor` / `var(--fg)` → `style.FG`，`var(--bg)` → `style.BG`，`var(--muted)` → `style.MUTED`，
    `var(--grid)` → `GRID_LINE`，`var(--warn)` → `style.WARN`；
  · 第一个子元素是铺满 viewBox 的背景矩形（`style.BG`）；
  · 语义色取 `style.py` 的 Okabe–Ito（POS / NEG / WARN / CATEGORICAL）。

结构色先由 `unify_svg.unify` 归一成 `currentColor` / `var(--*)`（这一步保留，它是识别结构色的手段），
再由本模块一次性换成具体值。零第三方依赖。
"""
from __future__ import annotations

import re

from style import BG, CATEGORICAL, FG, MUTED, NEG, POS, WARN

GRID_LINE = "#6b6e75"        # 网格线：对 BG 3.83:1（线条要求 ≥ 3.0）

# 结构变量 → 具体值（不区分大小写）。顺序无关。
TOKENS = (
    ("currentColor", FG), ("var(--fg)", FG), ("var(--bg)", BG),
    ("var(--muted)", MUTED), ("var(--grid)", GRID_LINE), ("var(--warn)", WARN),
)

# 本主题允许出现在示意图里的全部具体颜色（check_svg 的 dead 色判据按它放行）。
THEME_COLORS = frozenset(c.lower() for c in (
    BG, FG, MUTED, GRID_LINE, POS, NEG, WARN, *CATEGORICAL))

_SVG_OPEN_RE = re.compile(r"<svg\b[^>]*>", re.IGNORECASE)
_VIEWBOX_RE = re.compile(r"viewBox\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)
_VAR_LEFT_RE = re.compile(r"var\(--[a-z-]+\)", re.IGNORECASE)


def background_rect(svg_open_tag: str) -> str:
    """铺满 viewBox 的背景矩形；没有 viewBox 时用 100%。"""
    m = _VIEWBOX_RE.search(svg_open_tag)
    nums = m.group(1).replace(",", " ").split() if m else []
    if len(nums) == 4:
        x, y, w, h = nums
        return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{BG}"/>'
    return f'<rect x="0" y="0" width="100%" height="100%" fill="{BG}"/>'


def replace_tokens(svg: str) -> str:
    """把 currentColor / var(--*) 换成具体颜色；换完不得再剩任何变量引用。"""
    for token, value in TOKENS:
        svg = re.sub(re.escape(token), value, svg, flags=re.IGNORECASE)
    left = _VAR_LEFT_RE.findall(svg)
    if left:
        raise AssertionError(f"unmapped css variable in svg: {sorted(set(left))}")
    return svg


def default_fill(svg_open_tag: str) -> str:
    """根 `<svg>` 没有 fill 时补 `fill=前景色`。

    未写 fill 的图元按 SVG 规则默认黑色。schemdraw 的标签是字形轮廓（`<use>` 引用 `<defs>` 里的 path），
    颜色为黑时 matplotlib 不写任何 fill，`unify` 看不到它，于是 `<img>` 里黑字压深底。
    根上补前景色后，所有“没写 fill”的图元都落在前景色上；显式写了 fill 的不受影响。
    """
    if re.search(r"\sfill\s*=", svg_open_tag, re.IGNORECASE):
        return svg_open_tag
    end = "/>" if svg_open_tag.endswith("/>") else ">"
    return svg_open_tag[:-len(end)] + f' fill="{FG}"' + end


def apply(svg: str) -> str:
    """unify 之后调用：换具体色、根上补默认前景色，并在 `<svg>` 开标签之后插入背景矩形。"""
    out = replace_tokens(svg)
    m = _SVG_OPEN_RE.search(out)
    if not m:
        raise AssertionError("no <svg> element to theme")
    tag = default_fill(m.group(0))
    return out[:m.start()] + tag + background_rect(m.group(0)) + out[m.end():]
