# -*- coding: utf-8 -*-
"""style.py —— P 线图表的**系统主题**（唯一事实源，只有深色）。

P 线图表统一为 Okabe–Ito 分类色 + 深色背景
`#0c0c0c`；无网格、1 px 细坐标轴、外刻度；字体 Inter + 思源黑体；
顺序色标 viridis 截去暗端，发散色标蓝–橙，禁用红–绿。模型不选配色，`theme` 参数已废弃。

来源与许可：
  · 分类色：Okabe & Ito (2008) "Color Universal Design"，https://jfly.uni-koeln.de/color/
    （2008 年公开发表的色值，无许可声明；署名见根 `ACKNOWLEDGEMENTS.md`）。
  · 顺序色标：viridis（van der Walt & Smith，matplotlib，CC0），取 0.15–1.0 段共 11 个停靠点
    （暗端 `#440154` 对 `#0c0c0c` 仅 1.28:1，截去后为 1.92:1）。
  · 发散色标：Okabe–Ito 蓝 `#56B4E9` 与橙 `#E69F00`，中点 `#2a2a2a`（对背景 1.36:1，≥1.3）。

全部常量是元组 / 冻结 dataclass，没有可变模块状态。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

BG = "#0c0c0c"
FG = "#e8e8e8"
MUTED = "#9a9ca3"            # 次要文字与坐标轴
GRID_3D = "#2a2a2a"          # 仅 3D 场景保留网格（最少的空间参照）
FONT_FAMILY = "Inter, Noto Sans SC, PingFang SC, sans-serif"

# 分类色，顺序固定。#0072B2 对背景只有 3.77:1，排第 5，用于第 5 个及以后的系列。
CATEGORICAL = ("#56B4E9", "#E69F00", "#009E73", "#CC79A7", "#0072B2", "#D55E00", "#F0E442")

# 语义色（只做描边/底纹/涨跌线色，不承载文字）。蓝绿 + 朱红，红绿色盲下仍可分（ΔE00 deut 20.5 / prot 18.2）。
POS = "#009E73"
NEG = "#D55E00"
WARN = "#E69F00"

# viridis 0.15–1.0，11 个等距停靠点。
SEQUENTIAL_STOPS = ("#463480", "#3d4e8a", "#32648e", "#29798e", "#218e8d", "#1fa287",
                    "#32b67a", "#5ac864", "#8ed645", "#c8e020", "#fde725")
DIVERGING_STOPS = ("#56B4E9", "#2a2a2a", "#E69F00")


def _scale(stops: tuple[str, ...]) -> tuple[tuple[float, str], ...]:
    n = len(stops)
    return tuple((i / (n - 1), c) for i, c in enumerate(stops))


SEQUENTIAL = _scale(SEQUENTIAL_STOPS)
DIVERGING = _scale(DIVERGING_STOPS)


def hex_to_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def sample_scale(scale: tuple[tuple[float, str], ...], t: float) -> tuple[int, int, int]:
    """在 `(位置, #hex)` 色标上线性插值（与 Plotly 的 RGB 插值同口径），t 夹到 [0, 1]。"""
    t = min(1.0, max(0.0, float(t)))
    for (p0, c0), (p1, c1) in zip(scale, scale[1:]):
        if t <= p1:
            u = 0.0 if p1 == p0 else (t - p0) / (p1 - p0)
            a, b = hex_to_rgb(c0), hex_to_rgb(c1)
            return tuple(round(a[i] + (b[i] - a[i]) * u) for i in range(3))  # type: ignore[return-value]
    return hex_to_rgb(scale[-1][1])


def relative_luminance(rgb: tuple[int, int, int]) -> float:
    def lin(v: int) -> float:
        c = v / 255.0
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (lin(v) for v in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


@dataclass(frozen=True)
class SystemTheme:
    """P 线图表的系统主题：各方法返回 Plotly layout 片段 / CSS 变量。"""

    bg: str = BG
    fg: str = FG
    muted: str = MUTED
    grid_3d: str = GRID_3D
    font_family: str = FONT_FAMILY
    categorical: tuple[str, ...] = CATEGORICAL
    axis_width: int = 1

    def series(self, i: int) -> str:
        """第 i 个系列的颜色（环形取用）。"""
        return self.categorical[i % len(self.categorical)]

    def axis(self) -> dict[str, Any]:
        """二维坐标轴：无网格、1 px 细轴、外刻度。"""
        return {
            "showgrid": False, "zeroline": False, "showline": True,
            "linecolor": self.muted, "linewidth": self.axis_width,
            "ticks": "outside", "ticklen": 4, "tickcolor": self.muted,
            "tickfont": {"color": self.muted, "size": 13},
            "title": {"font": {"color": self.muted, "size": 13}},
        }

    def scene_axis(self) -> dict[str, Any]:
        """3D 坐标轴：面板与背景同色，网格线 `#2a2a2a`（唯一保留网格处）。"""
        return {
            "showbackground": True, "backgroundcolor": self.bg,
            "showgrid": True, "gridcolor": self.grid_3d, "gridwidth": 1,
            "zeroline": False, "showline": False,
            "tickfont": {"color": self.muted, "size": 11},
            "title": {"font": {"color": self.muted, "size": 13}},
        }

    def scene(self) -> dict[str, Any]:
        return {"bgcolor": self.bg, "xaxis": self.scene_axis(),
                "yaxis": self.scene_axis(), "zaxis": self.scene_axis()}

    def colorbar(self) -> dict[str, Any]:
        return {"outlinewidth": 0, "thickness": 12, "len": 0.85,
                "tickfont": {"color": self.muted, "size": 12},
                "title": {"font": {"color": self.muted}}}

    def layout(self, title: str | None, legend: str = "h") -> dict[str, Any]:
        """所有原型共用的 layout 底座（显式写在 layout 上，不依赖 Plotly 模板）。"""
        out: dict[str, Any] = {
            "template": "none",
            "paper_bgcolor": self.bg,
            "plot_bgcolor": self.bg,
            "font": {"family": self.font_family, "color": self.fg, "size": 14},
            "hovermode": "x unified",
            "hoverlabel": {"bgcolor": "#1a1a1a", "bordercolor": self.grid_3d,
                           "font": {"color": self.fg, "family": self.font_family}},
            "margin": {"l": 64, "r": 24, "t": 80 if title else 44, "b": 52},
            "legend": {"orientation": legend, "yanchor": "bottom", "y": 1.02, "x": 0,
                       "bgcolor": "rgba(0,0,0,0)", "borderwidth": 0,
                       "font": {"color": self.fg, "size": 13}},
            "colorway": list(self.categorical),
            "xaxis": self.axis(),
            "yaxis": self.axis(),
            "separators": ", ",
        }
        if title:
            out["title"] = {"text": title, "x": 0, "xanchor": "left",
                            "font": {"color": self.fg, "size": 16}}
        return out

    def css_vars(self) -> dict[str, str]:
        """给卡片型原型 / 嵌入页用的 CSS 变量（静态写入）。"""
        out = {"--bg": self.bg, "--fg": self.fg, "--muted": self.muted,
               "--grid": self.grid_3d, "--pos": POS, "--neg": NEG, "--warn": WARN,
               "--font-family": self.font_family}
        for i, c in enumerate(self.categorical):
            out[f"--series-{i + 1}"] = c
        return out

    def css_block(self) -> str:
        decl = ";".join(f"{k}:{v}" for k, v in self.css_vars().items())
        return (f".viz-plot{{{decl};color:var(--fg);background:var(--bg);"
                f"font-family:var(--font-family)}}")


SYSTEM = SystemTheme()
