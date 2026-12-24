#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""charts.py —— P 线数据图原型（Plotly）。模型只给**数据 + 标签**，不给样式。

组成：
  系统主题   → kit/style.py（Okabe–Ito 分类色 + 深色 `#0c0c0c`；唯一事实源，只有深色）
  图表原型   → 本模块的 line / bar / scatter / area / heatmap / surface / gantt / sankey / pie_or_donut
  产物骨架   → write_html()：`<div>` + to_html(include_plotlyjs='cdn') + 静态 CSS 变量

约定（重要）：
  · 每个原型都返回**已套系统主题**的 go.Figure；模型不要再 update_layout 改样式。
  · `theme` 参数**已废弃，固定为系统主题**：保留并忽略任意取值（模型可能仍会传 `cosmo`/`cerulean`，
    不能因此报错）。
  · 底色 `#0c0c0c`、无网格（3D 除外）、1 px 细轴、外刻度，见 `style.SystemTheme`。
"""
from __future__ import annotations

import html
import os
from typing import Any, Literal, Sequence

from registry import Template, by_kind, kw_render, register, render as render_template
from style import DIVERGING, hex_to_rgb, NEG, POS, SEQUENTIAL, SYSTEM, WARN, relative_luminance, sample_scale

_HERE = os.path.dirname(os.path.abspath(__file__))

# 已废弃：保留类型名只为让旧调用 / 模型传入的 theme 不报错（取值被忽略）。
Theme = str

# 3D trace 类型（判“画布下限给 560 还是 620”用）。
_TRACE_3D = ("surface", "mesh3d", "scatter3d", "cone", "streamtube", "isosurface", "volume")


def series_colors() -> list[str]:
    """系列色（Okabe–Ito，见 `style.CATEGORICAL`）。**唯一取值口**。"""
    return list(SYSTEM.categorical)


def _series(i: int) -> str:
    """第 i 条数据线的颜色（环形取用）。"""
    return SYSTEM.series(i)


def tokens(theme: Theme | None = None, mode: str | None = None) -> dict[str, str]:
    """给卡片型原型 / 网页用的 CSS 变量值。`theme`、`mode` 已废弃，固定为系统主题。"""
    return SYSTEM.css_vars()


def _merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    """递归合并：`over` 的键覆盖 `base`，二者都是 dict 时逐层合并（调用方的 xaxis/scene 不会抹掉主题）。"""
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def _base_layout(theme: Theme | None, title: str | None, *, legend: str = "h") -> dict[str, Any]:
    """所有原型共用的 layout 底座：系统主题（`theme` 已废弃，忽略）。"""
    return SYSTEM.layout(title, legend)


def _has_3d(traces: Sequence[Any]) -> bool:
    return any(str(getattr(t, "type", "") or "") in _TRACE_3D for t in traces)


def _colorbar(title: str | None) -> dict[str, Any]:
    cb = SYSTEM.colorbar()
    cb["title"] = {**cb["title"], "text": title or ""}
    return cb


def _colorscale(name: str | None, default: tuple[tuple[float, str], ...]) -> Any:
    """`name` 留空 → 系统色标（`style.SEQUENTIAL` / `DIVERGING`）；给了 plotly 色标名则原样用。"""
    return name if name else [list(p) for p in default]


def _fig(traces: Sequence[Any], theme: Theme | None, title: str | None, **layout: Any) -> Any:
    import plotly.graph_objects as go

    fig = go.Figure(list(traces))
    base = _base_layout(theme, title)
    if _has_3d(fig.data):
        base["scene"] = SYSTEM.scene()
    fig.update_layout(**_merge(base, layout))
    return fig


def _xy(x: Any, y: Any, xaxis_title: str | None = None, yaxis_title: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if xaxis_title:
        out["xaxis_title"] = xaxis_title
    if yaxis_title:
        out["yaxis_title"] = yaxis_title
    return out


# ── 原型 ──────────────────────────────────────────────────────────────────────


def line(
    x: Sequence[Any],
    y: Sequence[Any] | Sequence[Sequence[Any]],
    *,
    names: Sequence[str] | None = None,
    title: str | None = None,
    xaxis_title: str | None = None,
    yaxis_title: str | None = None,
    theme: Theme = "system",
    dash_last: bool = False,
    mode: str = "lines+markers",
    **kwargs: Any,
) -> Any:
    """折线（单条 or 多条）。y 为“一维数组”= 1 条；“数组的数组”= 多条（名字取 names）。"""
    import plotly.graph_objects as go

    ys = list(y)
    multi = bool(ys) and isinstance(ys[0], (list, tuple))
    traces = []
    if not multi:
        ys = [ys]  # type: ignore[list-item]
    for i, series in enumerate(ys):  # type: ignore[union-attr]
        traces.append(go.Scatter(
            x=list(x), y=list(series),  # type: ignore[arg-type]
            name=(names[i] if names else f"系列 {i + 1}"),
            mode=mode,
            line={"width": 2.2, **({"dash": "dash"} if (dash_last and i == len(ys) - 1) else {})},
            hovertemplate="%{y:.4~g}<extra>%{fullData.name}</extra>",
        ))
    return _fig(traces, theme, title, **_xy(x, y, xaxis_title, yaxis_title), **kwargs)


def bar(
    x: Sequence[Any],
    y: Sequence[Any] | Sequence[Sequence[Any]],
    *,
    names: Sequence[str] | None = None,
    title: str | None = None,
    xaxis_title: str | None = None,
    yaxis_title: str | None = None,
    horizontal: bool = False,
    stacked: bool = False,
    theme: Theme = "system",
    **kwargs: Any,
) -> Any:
    """柱状 / 条形（horizontal=True）、分组或堆叠（stacked=True）。"""
    import plotly.graph_objects as go

    ys = list(y)
    multi = bool(ys) and isinstance(ys[0], (list, tuple))
    if not multi:
        ys = [ys]  # type: ignore[list-item]
    traces = []
    for i, series in enumerate(ys):  # type: ignore[union-attr]
        kwargs_t: dict[str, Any] = {
            "name": (names[i] if names else f"系列 {i + 1}"),
            "orientation": "h" if horizontal else "v",
        }
        if horizontal:
            kwargs_t["x"] = list(series)
            kwargs_t["y"] = list(x)
        else:
            kwargs_t["x"] = list(x)
            kwargs_t["y"] = list(series)
        traces.append(go.Bar(**kwargs_t))
    layout: dict[str, Any] = {}
    if stacked:
        layout["barmode"] = "stack"
    return _fig(traces, theme, title, **_xy(x, y, xaxis_title, yaxis_title), **layout, **kwargs)


def scatter(
    x: Sequence[Any],
    y: Sequence[Any],
    *,
    name: str | None = None,
    size: Sequence[float] | None = None,
    color: Sequence[float] | None = None,
    colorbar_title: str | None = None,
    title: str | None = None,
    xaxis_title: str | None = None,
    yaxis_title: str | None = None,
    theme: Theme = "system",
    trendline: bool = False,
    **kwargs: Any,
) -> Any:
    """散点（可带气泡大小 / 颜色标量 / 一次趋势线）。"""
    import plotly.graph_objects as go

    marker: dict[str, Any] = {"size": list(size) if size else 9, "line": {"width": 0}}
    if color is not None:
        marker["color"] = list(color)
        marker["colorscale"] = [list(p) for p in SEQUENTIAL]
        marker["showscale"] = True
        marker["colorbar"] = _colorbar(colorbar_title)
    traces: list[Any] = [go.Scatter(
        x=list(x), y=list(y), mode="markers", name=name or "散点", marker=marker,
        hovertemplate="%{x}, %{y}<extra></extra>",
    )]
    if trendline and len(x) >= 2:
        try:
            import numpy as np

            k, b = np.polyfit([float(v) for v in x], [float(v) for v in y], 1)
            xs = [float(min(x)), float(max(x))]
            traces.append(go.Scatter(
                x=xs, y=[k * v + b for v in xs], mode="lines", name="拟合",
                line={"dash": "dash", "width": 1.8}, hoverinfo="skip",
            ))
        except Exception:  # numpy 缺失或数据退化 → 静默跳过趋势线
            pass
    return _fig(traces, theme, title, **_xy(x, y, xaxis_title, yaxis_title), **kwargs)


def area(
    x: Sequence[Any],
    y: Sequence[Any] | Sequence[Sequence[Any]],
    *,
    names: Sequence[str] | None = None,
    title: str | None = None,
    xaxis_title: str | None = None,
    yaxis_title: str | None = None,
    stacked: bool = True,
    theme: Theme = "system",
    **kwargs: Any,
) -> Any:
    """面积图（默认堆叠）。"""
    import plotly.graph_objects as go

    ys = list(y)
    multi = bool(ys) and isinstance(ys[0], (list, tuple))
    if not multi:
        ys = [ys]  # type: ignore[list-item]
    traces = []
    for i, series in enumerate(ys):  # type: ignore[union-attr]
        traces.append(go.Scatter(
            x=list(x), y=list(series), name=(names[i] if names else f"系列 {i + 1}"),
            mode="lines", stackgroup=("1" if stacked else None), fill="tozeroy" if not stacked else None,
            line={"width": 1.6, "color": _series(i)},
            hovertemplate="%{y:.4~g}<extra>%{fullData.name}</extra>",
        ))
    return _fig(traces, theme, title, **_xy(x, y, xaxis_title, yaxis_title), **kwargs)


def _cell_annotations(z: Sequence[Sequence[float]], x: Sequence[Any] | None, y: Sequence[Any] | None,
                      scale: tuple[tuple[float, str], ...], lo: float, hi: float) -> list[dict[str, Any]]:
    """每格一个数值标注；字色按格底亮度在深/浅二者间取（保证读得出）。"""
    span = (hi - lo) or 1.0
    out: list[dict[str, Any]] = []
    for r, row in enumerate(z):
        for c, v in enumerate(row):
            lum = relative_luminance(sample_scale(scale, (float(v) - lo) / span))
            out.append({"x": x[c] if x is not None else c, "y": y[r] if y is not None else r,
                        "text": f"{float(v):.2f}".rstrip("0").rstrip("."), "showarrow": False,
                        "font": {"size": 12, "color": SYSTEM.bg if lum > 0.3 else SYSTEM.fg}})
    return out


def heatmap(
    z: Sequence[Sequence[float]],
    *,
    x: Sequence[Any] | None = None,
    y: Sequence[Any] | None = None,
    title: str | None = None,
    xaxis_title: str | None = None,
    yaxis_title: str | None = None,
    colorbar_title: str | None = None,
    colorscale: str | None = None,
    diverging: bool = True,
    show_values: bool = False,
    theme: Theme = "system",
    **kwargs: Any,
) -> Any:
    """热力图。diverging=True 时把色标中心钉在 0（相关系数 / 差值类）。

    格间留缝（`xgap`/`ygap` = 1）；`colorscale` 留空 = 系统色标（发散：蓝–暗灰–橙；
    否则 viridis 截去暗端）；`show_values=True` 在每格显示数值（默认关）。
    """
    import plotly.graph_objects as go

    zmax = max((abs(float(v)) for row in z for v in row), default=1.0) or 1.0
    cmid = 0.0 if diverging else None
    scale = DIVERGING if diverging else SEQUENTIAL
    trace = go.Heatmap(
        z=[list(r) for r in z], x=list(x) if x is not None else None,
        y=list(y) if y is not None else None,
        colorscale=_colorscale(colorscale, scale), zmid=cmid,
        zmin=-zmax if diverging else None, zmax=zmax,
        xgap=1, ygap=1,
        colorbar=_colorbar(colorbar_title),
        hovertemplate="%{x}, %{y}: %{z:.4~g}<extra></extra>",
    )
    extra: dict[str, Any] = {}
    if show_values and colorscale:
        trace.update(texttemplate="%{z:.2f}", textfont={"size": 12})
    elif show_values:
        zmin = -zmax if diverging else min((float(v) for row in z for v in row), default=0.0)
        extra["annotations"] = _cell_annotations(z, x, y, scale, zmin, zmax)
    return _fig([trace], theme, title, **_xy(x, z, xaxis_title, yaxis_title), **extra, **kwargs)


def surface(
    z: Sequence[Sequence[float]],
    *,
    x: Sequence[Any] | None = None,
    y: Sequence[Any] | None = None,
    title: str | None = None,
    colorbar_title: str | None = None,
    colorscale: str | None = None,
    theme: Theme = "system",
    **kwargs: Any,
) -> Any:
    """3D 曲面（系统主题：坐标面板与背景同色，网格线 `#2a2a2a`）。`colorscale` 留空 = 系统顺序色标（viridis 截去暗端）。"""
    import plotly.graph_objects as go

    trace = go.Surface(
        z=[list(r) for r in z],
        x=list(x) if x is not None else None,
        y=list(y) if y is not None else None,
        colorscale=_colorscale(colorscale, SEQUENTIAL), showscale=True,
        colorbar=_colorbar(colorbar_title),
    )
    return _fig([trace], theme, title, **kwargs)


def surface_func(
    expr: str,
    *,
    x_range: Sequence[float] = (-10.0, 10.0),
    y_range: Sequence[float] = (-10.0, 10.0),
    n: int = 41,
    title: str | None = None,
    xaxis_title: str | None = None,
    yaxis_title: str | None = None,
    zaxis_title: str | None = None,
    colorbar_title: str | None = None,
    colorscale: str | None = None,
    theme: Theme = "system",
    **kwargs: Any,
) -> Any:
    """3D 函数曲面：`expr` 是 z=f(x,y) 的 numpy 表达式，模板自算 n×n 网格。

    为什么是 eval（而不是让调用方先算好 z 矩阵）：模板的**契约边界**在这里收窄成一句
    数学表达式 —— 模型侧只需一段话，不用逐 token 吐数值网格（手算 z 网格会占掉大部分时延）。

    边界口径：eval 的**名字空间**只有 `np` / `x` / `y` —— 挡的是**误用**
    （表达式里写错变量名直接报错，而不是静默拿到意外值）；它**不是安全沙箱**
    （np 自身暴露大量模块属性，且 numpy ufunc 的惰性导入需要内建 `__import__`，
    剥掉 builtins 会偶发 KeyError）。真正的不可信代码隔离在 viz_render 的
    `compute`（子进程 + 超时杀进程组）。expr 求值失败报**中文可照做**错误，不是裸 traceback。
    """
    import numpy as np
    import plotly.graph_objects as go

    if not (5 <= int(n) <= 201):
        raise ValueError("n 必须在 5..201（每轴采样点数；大网格请走 compute 子进程）")
    x0, x1 = float(x_range[0]), float(x_range[1])
    y0, y1 = float(y_range[0]), float(y_range[1])
    if not (x1 > x0 and y1 > y0):
        raise ValueError("x_range/y_range 必须是 [min, max] 且 max > min")

    xs = np.linspace(x0, x1, int(n))
    ys = np.linspace(y0, y1, int(n))
    grid_x, grid_y = np.meshgrid(xs, ys)
    namespace = {"np": np, "x": grid_x, "y": grid_y}
    try:
        raw = eval(expr, namespace)              # noqa: S307 —— 边界口径见 docstring
    except Exception as exc:                     # noqa: BLE001 —— 中文可照做错误
        raise ValueError(
            "expr 求值失败：%s。请用 numpy 语法（变量只有 x/y，numpy 以 np. 可用），"
            "例：'np.sin(np.sqrt(x**2 + y**2))'" % exc) from exc
    arr = np.asarray(raw, dtype=float)
    if arr.shape == ():
        arr = np.full(grid_x.shape, float(arr))  # 常数表达式 → 广播成平面
    elif arr.shape != grid_x.shape:
        raise ValueError("expr 结果形状 %s 与 %d×%d 网格不一致（expr 必须对 x/y 逐点取值）"
                         % (arr.shape, len(ys), len(xs)))
    if not np.isfinite(arr).all():
        raise ValueError("expr 结果里有 nan/inf（检查定义域，或用 np.where / np.maximum 兜底）")

    trace = go.Surface(
        z=arr.tolist(), x=xs.tolist(), y=ys.tolist(),
        colorscale=_colorscale(colorscale, SEQUENTIAL), showscale=True,
        colorbar=_colorbar(colorbar_title),
    )
    scene = {"xaxis_title": xaxis_title or "x", "yaxis_title": yaxis_title or "y",
             "zaxis_title": zaxis_title or ""}
    return _fig([trace], theme, title, scene=scene, **kwargs)


def gantt(
    tasks: Sequence[dict[str, Any]],
    *,
    title: str | None = None,
    xaxis_title: str | None = None,
    theme: Theme = "system",
    **kwargs: Any,
) -> Any:
    """甘特图。tasks = [{label, start, end, category?}]，start/end 是字符串（'2026-10-01'）
    或 datetime；用 go.Bar 的 base + 时长实现（不引 plotly.express，避免依赖链）。"""
    import plotly.graph_objects as go

    cats = list(dict.fromkeys(str(t.get("category", "任务")) for t in tasks))
    traces = []
    for ci, cat in enumerate(cats):
        rows = [t for t in tasks if str(t.get("category", "任务")) == cat]
        traces.append(go.Bar(
            orientation="h",
            name=cat,
            x=[_dur(t["start"], t["end"]) for t in rows],
            y=[t["label"] for t in rows],
            base=[t["start"] for t in rows],
            marker={"color": _series(ci)},
            hovertemplate="%{y}: %{base} +%{x}<extra>" + cat + "</extra>",
        ))
    fig = _fig(traces, theme, title, barmode="stack",
               xaxis={"type": "date", "title": {"text": xaxis_title or ""}},
               yaxis={"autorange": "reversed"}, **kwargs)
    return fig


def _dur(start: Any, end: Any) -> float:
    """甘特条长度（毫秒）。日期字符串 → 毫秒；数字原样（当作相对时长）。"""
    from datetime import datetime

    def _ms(v: Any) -> float:
        if isinstance(v, (int, float)):
            return float(v)
        s = str(v).replace("T", " ").strip()
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%Y/%m/%d"):
            try:
                return datetime.strptime(s, fmt).timestamp() * 1000.0
            except ValueError:
                continue
        return float(v)  # 交给 plotly 自己解释

    d = _ms(end) - _ms(start)
    return d if d > 0 else 1.0


def _rgba(hex_color: str, alpha: float) -> str:
    r, g, b = hex_to_rgb(hex_color)
    return f"rgba({r},{g},{b},{alpha})"


def sankey(
    nodes: Sequence[str],
    links: Sequence[dict[str, Any]],
    *,
    title: str | None = None,
    theme: Theme = "system",
    **kwargs: Any,
) -> Any:
    """桑基图。links = [{source, target, value}]（source/target 是 nodes 里的**索引**或名称）。"""
    import plotly.graph_objects as go

    idx = {n: i for i, n in enumerate(nodes)}
    src, dst, val = [], [], []
    for lk in links:
        s = lk["source"] if isinstance(lk["source"], int) else idx[str(lk["source"])]
        t = lk["target"] if isinstance(lk["target"], int) else idx[str(lk["target"])]
        src.append(s)
        dst.append(t)
        val.append(float(lk["value"]))
    trace = go.Sankey(
        node={
            "label": list(nodes),
            "pad": 14, "thickness": 20,
            "line": {"width": 0},
            "color": [_series(i) for i in range(len(nodes))],
        },
        link={"source": src, "target": dst, "value": val,
              "color": [_rgba(_series(s), 0.3) for s in src]},
        textfont={"size": 12},
    )
    return _fig([trace], theme, title, **kwargs)


def pie_or_donut(
    labels: Sequence[str],
    values: Sequence[float],
    *,
    title: str | None = None,
    donut: bool = True,
    theme: Theme = "system",
    **kwargs: Any,
) -> Any:
    """饼图 / 环图（donut=True）。"""
    import plotly.graph_objects as go

    trace = go.Pie(
        labels=list(labels), values=list(values),
        hole=0.55 if donut else 0.0,
        marker={"colors": [_series(i) for i in range(len(labels))],
                "line": {"width": 0}},
        textinfo="percent", textfont={"color": SYSTEM.bg, "size": 13},
        hovertemplate="%{label}: %{value} (%{percent})<extra></extra>",
    )
    return _fig([trace], theme, title, **kwargs)




# ── 卡片型 / 结构化原型（HTML 片段，不是 go.Figure）──────────────────────────────
#
# 6 个原型（table / comparison_table / metrics_grid / timeline / tree / dashboard）返回的是
# **HTML 片段**（`write_html` 把 str payload 原样套外壳）。为什么不用 Plotly：内容是文本/结构，
# 卡片用系统主题的 CSS 变量（深色，见 `style.py`）。
#
# 配色纪律：
#   · 文字**一律** `var(--fg)` —— `--muted` 不当文字色（muted 压底色只有 ≈1.8:1）；
#   · 语义色（`--pos`/`--neg`/`--warn`）**只做描边/底纹**，绝不承载文字；
#   · 变量由 `write_html` 以静态 `<style>` 写在 `.viz-plot` 上（无 JS）；
#     `var(--fg, 兜底值)` 的兜底值 = 系统主题对应色。

_CARD_CSS = (
    "<style>"
    ".viz-card{box-sizing:border-box;width:100%;max-width:1100px;color:var(--fg,#e8e8e8);font-family:inherit}"
    ".viz-card .viz-title{font-size:15px;font-weight:700;margin:14px 0 10px}"
    ".viz-card .viz-dim{opacity:.78}"
    ".viz-card table{border-collapse:collapse;width:100%;font-size:13px}"
    ".viz-card th,.viz-card td{border:1px solid var(--grid,#2a2a2a);padding:6px 10px;text-align:left}"
    ".viz-card th{font-weight:600}"
    ".viz-card .viz-num{text-align:right}"
    ".viz-card td.viz-best{border-left:3px solid var(--pos,#009E73);font-weight:600}"
    ".viz-card .viz-grid{display:grid;gap:12px}"
    ".viz-card .viz-metric{border:1px solid var(--grid,#2a2a2a);border-radius:8px;padding:14px;text-align:center}"
    ".viz-card .viz-metric .k{font-size:12px}"
    ".viz-card .viz-metric .v{font-size:22px;font-weight:700}"
    ".viz-card .viz-tl{display:flex;gap:14px;margin-bottom:16px}"
    ".viz-card .viz-tl-date{min-width:96px;font-weight:600;font-size:13px}"
    ".viz-card .viz-tl-body{flex:1;border-left:2px solid var(--muted,#9a9ca3);padding-left:14px}"
    ".viz-card pre.viz-tree{margin:0;white-space:pre;overflow:auto;"
    "font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:13px}"
    "</style>"
)


def _esc(v: Any) -> str:
    return html.escape("" if v is None else str(v))


def _title_html(title: str | None) -> str:
    return f'<div class="viz-title">{_esc(title)}</div>' if title else ""


def _card(title: str | None, inner: str) -> str:
    return f'{_CARD_CSS}<div class="viz-card">{_title_html(title)}{inner}</div>'


def _as_float(v: Any) -> float | None:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return None


def _numeric_cols(cols: Sequence[str], rows: Sequence[dict[str, Any]]) -> set[str]:
    """哪些列是纯数值（用于右对齐）。空列 / 含非数值 → 不算。"""
    out: set[str] = set()
    for c in cols:
        vals = [r.get(c) for r in rows if r.get(c) is not None]
        if vals and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vals):
            out.add(c)
    return out


def _is_best(best: dict[str, float] | None, criterion: str, raw: Any) -> bool:
    if not best or criterion not in best:
        return False
    f = _as_float(raw)
    return f is not None and f == best[criterion]


def _table_html(cols: Sequence[str], rows: Sequence[dict[str, Any]], *,
                best: dict[str, float] | None = None) -> str:
    numeric = _numeric_cols(cols, rows)
    th = "".join(f'<th class="{"viz-num" if c in numeric else ""}">{_esc(c)}</th>' for c in cols)
    trs: list[str] = []
    for r in rows:
        tds: list[str] = []
        for c in cols:
            raw = r.get(c, "")
            cls = "viz-num" if c in numeric else ""
            if _is_best(best, c, raw):
                cls = (cls + " viz-best").strip()
            tds.append(f'<td class="{cls}">{_esc(raw)}</td>')
        trs.append("<tr>" + "".join(tds) + "</tr>")
    return (f'<div style="overflow:auto"><table><thead><tr>{th}</tr></thead>'
            f'<tbody>{"".join(trs)}</tbody></table></div>')


def table(rows: Sequence[dict[str, Any]], *, title: str | None = None,
          columns: Sequence[str] | None = None, theme: Theme = "system") -> str:
    """表格 → HTML 卡片。`rows` 各键的并集（首次出现顺序）为列；纯数值列右对齐。"""
    rows = [r for r in rows if isinstance(r, dict)]
    cols: list[str] = [str(c) for c in columns] if columns else []
    if not cols:
        seen: set[str] = set()
        for r in rows:
            for k in r:
                if str(k) not in seen:
                    seen.add(str(k))
                    cols.append(str(k))
    return _card(title, _table_html(cols, rows))


def comparison_table(items: Sequence[str], criteria: Sequence[str], *,
                     scores: dict[str, dict[str, Any]] | None = None,
                     title: str | None = None, highlight_best: bool = True,
                     theme: Theme = "system") -> str:
    """对比表 → HTML 卡片。`highlight_best` 时每列最大数值加 `var(--pos)` 描边（不写文字色）。"""
    scores = scores or {}
    crit = [str(c) for c in criteria]
    best: dict[str, float] = {}
    if highlight_best:
        for c in crit:
            vals = [f for it in items if (f := _as_float((scores.get(it) or {}).get(c))) is not None]
            if vals:
                best[c] = max(vals)
    rows: list[dict[str, Any]] = []
    for it in items:
        s = scores.get(it) or {}
        row: dict[str, Any] = {"Item": it}
        for c in crit:
            row[c] = s.get(c, "—")
        rows.append(row)
    return _card(title, _table_html(["Item"] + crit, rows, best=best))


def _metrics_inner(metrics: dict[str, Any], columns: int, title: str | None = None) -> str:
    cols = max(1, min(int(columns), 6))
    cards = "".join(
        f'<div class="viz-metric"><div class="k">{_esc(k)}</div><div class="v">{_esc(v)}</div></div>'
        for k, v in metrics.items())
    return (_title_html(title)
            + f'<div class="viz-grid" style="grid-template-columns:repeat({cols},1fr)">{cards}</div>')


def metrics_grid(metrics: dict[str, Any], *, title: str | None = None,
                 columns: int = 3, theme: Theme = "system") -> str:
    """指标卡网格 → HTML 卡片。"""
    return _card(title, _metrics_inner(metrics, columns))


def _timeline_inner(events: Sequence[dict[str, Any]]) -> str:
    items: list[str] = []
    for e in events:
        det = e.get("details")
        det_html = f'<div class="viz-dim" style="font-size:13px;margin-top:2px">{_esc(det)}</div>' if det else ""
        items.append(
            f'<div class="viz-tl"><div class="viz-tl-date">{_esc(e.get("date", ""))}</div>'
            f'<div class="viz-tl-body"><div style="font-weight:600">{_esc(e.get("event", ""))}</div>'
            f'{det_html}</div></div>')
    return "".join(items)


def timeline(events: Sequence[dict[str, Any]], *, title: str | None = None,
             theme: Theme = "system") -> str:
    """时间线 → HTML 卡片（左侧竖线 + 日期 / 事件 / 详情）。"""
    return _card(title, _timeline_inner(events))


def _tree_lines(node: Any, prefix: str = "", depth: int = 0) -> list[str]:
    if depth > 12:
        return [prefix + "…"]
    out: list[str] = []
    if isinstance(node, dict):
        entries = list(node.items())
        for i, (k, v) in enumerate(entries):
            last = i == len(entries) - 1
            out.append(prefix + ("└── " if last else "├── ") + str(k))
            out.extend(_tree_lines(v, prefix + ("    " if last else "│   "), depth + 1))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            last = i == len(node) - 1
            tail = "…" if isinstance(v, (dict, list)) else str(v)
            out.append(prefix + ("└── " if last else "├── ") + tail)
            if isinstance(v, (dict, list)):
                out.extend(_tree_lines(v, prefix + ("    " if last else "│   "), depth + 1))
    return out


def _tree_from_edges(edges: Sequence[dict[str, Any]], root_name: str) -> str:
    children: dict[str, list[str]] = {}
    all_nodes: set[str] = set()
    child_set: set[str] = set()
    for e in edges:
        p, c = str(e.get("parent", "")).strip(), str(e.get("child", "")).strip()
        if p and c:
            children.setdefault(p, []).append(c)
            all_nodes.update((p, c))
            child_set.add(c)
    root = next(iter(all_nodes - child_set), root_name) if all_nodes else root_name

    def build(n: str, prefix: str = "", depth: int = 0) -> list[str]:
        if depth > 12:
            return [prefix + "…"]
        out: list[str] = []
        kids = children.get(n, [])
        for i, k in enumerate(kids):
            last = i == len(kids) - 1
            out.append(prefix + ("└── " if last else "├── ") + k)
            out.extend(build(k, prefix + ("    " if last else "│   "), depth + 1))
        return out

    return "\n".join([str(root), *build(str(root))])


def tree(data: Any, *, title: str | None = None, root_name: str = "Root",
         theme: Theme = "system") -> str:
    """层级树 → HTML 卡片（`<pre>` 文本树）。`data` = 嵌套 dict 或 `[{parent, child}]`。"""
    if isinstance(data, dict):
        text = "\n".join([root_name, *_tree_lines(data)])
    else:
        text = _tree_from_edges([e for e in data if isinstance(e, dict)], root_name)
    return _card(title, f'<pre class="viz-tree">{_esc(text)}</pre>')


def _dashboard_fig(spec: dict[str, Any], theme: Theme) -> Any:
    """dashboard 的 chart 组件 → go.Figure（复用 line / bar / scatter 原型）。"""
    fn = {"bar": bar, "scatter": scatter}.get(str(spec.get("chart_type", "line")), line)
    return fn(list(spec.get("x", [])), list(spec.get("y", [])),
              title=spec.get("title"), theme=theme)


def dashboard(components: Sequence[dict[str, Any]], *, title: str | None = None,
              layout: Literal["grid", "vertical"] = "vertical", theme: Theme = "system") -> str:
    """仪表盘 → HTML 卡片：`metrics` / `chart` / `table` 组件拼一页。

    chart 组件内联 `fig.to_html(include_plotlyjs="cdn")`（自带 CDN 引导 + **确定性** div id，
    这样 golden hash 才稳）。
    """
    sections: list[str] = []
    for i, comp in enumerate(components):
        comp = comp if isinstance(comp, dict) else {}
        ct, cd = comp.get("type"), comp.get("data") or {}
        cd = cd if isinstance(cd, dict) else {}
        ctitle = comp.get("title") or cd.get("title")
        if ct == "metrics":
            sections.append(_metrics_inner(cd.get("metrics") or {}, cd.get("columns", 3) or 3, ctitle))
        elif ct == "chart" and cd.get("x") and cd.get("y"):
            fig = _dashboard_fig({**cd, "title": ctitle}, theme)
            sections.append(fig.to_html(include_plotlyjs="cdn", full_html=False,
                                        div_id=f"viz-dash-{i}", default_height="320px"))
        elif ct == "table" and cd.get("rows"):
            rows = list(cd["rows"])
            cols: list[str] = []
            seen: set[str] = set()
            for r in rows:
                if isinstance(r, dict):
                    for k in r:
                        if str(k) not in seen:
                            seen.add(str(k))
                            cols.append(str(k))
            sections.append(_title_html(ctitle) + _table_html(cols, rows))
    grid = "repeat(auto-fit,minmax(380px,1fr))" if layout == "grid" else "1fr"
    return _card(title, f'<div class="viz-grid" style="grid-template-columns:{grid}">'
                        f'{"".join(sections)}</div>')


# ── Plotly 原生补充原型（6 个）───────────────────────────────────────────────────
#
# 文字色不显式指定 → 用 `_base_layout` 的 font（系统主题，只有深色）；
# **不**把 muted 当 tickfont，**不**在语义色底纹上写文字。


def gauge(value: float, *, title: str | None = None, min_val: float = 0,
          max_val: float = 100, unit: str = "", theme: Theme = "system") -> Any:
    """仪表盘（Plotly Indicator）：数值条是唯一饱和元素（`#56B4E9`，厚 0.25）；三段语义色降为 alpha 0.25 底纹。"""
    import plotly.graph_objects as go

    rng = max_val - min_val
    trace = go.Indicator(
        mode="gauge+number",
        value=float(value),
        number={"suffix": f" {unit}" if unit else ""},
        gauge={
            "axis": {"range": [min_val, max_val]},
            "bar": {"color": _series(0), "thickness": 0.25},
            "bgcolor": "rgba(0,0,0,0)", "borderwidth": 0,
            "steps": [
                {"range": [min_val, min_val + rng * 0.33], "color": _rgba(NEG, 0.25)},
                {"range": [min_val + rng * 0.33, min_val + rng * 0.66], "color": _rgba(WARN, 0.25)},
                {"range": [min_val + rng * 0.66, max_val], "color": _rgba(POS, 0.25)},
            ],
        },
    )
    return _fig([trace], theme, title,
                margin={"l": 30, "r": 30, "t": 48 if title else 18, "b": 10})


def radar(categories: Sequence[str], series: Sequence[dict[str, Any]], *,
          title: str | None = None, theme: Theme = "system") -> Any:
    """雷达图（scatterpolar，`fill=toself`）。系列色取 palette.light.series 环形。"""
    import plotly.graph_objects as go

    cats = [str(c) for c in categories]
    traces = []
    for i, s in enumerate(series):
        vals = list(s.get("values", []))
        traces.append(go.Scatterpolar(
            r=vals + vals[:1], theta=cats + cats[:1], fill="toself",
            fillcolor=_rgba(_series(i), 0.35),
            name=str(s.get("name", f"系列 {i + 1}")), line={"color": _series(i), "width": 2},
        ))
    ax = {"gridcolor": SYSTEM.grid_3d, "linecolor": SYSTEM.grid_3d, "showline": False,
          "tickfont": {"color": SYSTEM.muted, "size": 11}}
    polar = {"bgcolor": "rgba(0,0,0,0)",
             "radialaxis": {**ax, "nticks": 5, "ticks": "outside", "angle": 90, "tickangle": 90},
             "angularaxis": {**ax, "tickfont": {"color": SYSTEM.fg, "size": 13}}}
    return _fig(traces, theme, title, polar=polar)


def waterfall(labels: Sequence[Any], values: Sequence[Any], *, title: str | None = None,
              theme: Theme = "system") -> Any:
    """瀑布图：首项 absolute、末项 total、中间 relative。语义色只做柱色（不承载文字）。"""
    import plotly.graph_objects as go

    n = len(values)
    measures = ["absolute"] + ["relative"] * max(0, n - 2) + (["total"] if n >= 2 else [])
    trace = go.Waterfall(
        x=list(labels), y=list(values), measure=measures,
        increasing={"marker": {"color": POS}},
        decreasing={"marker": {"color": NEG}},
        totals={"marker": {"color": _series(0)}},
        connector={"line": {"color": SYSTEM.muted}},
        textposition="outside",
    )
    return _fig([trace], theme, title, showlegend=False)


def funnel(stages: Sequence[str], values: Sequence[Any], *, title: str | None = None,
           theme: Theme = "system") -> Any:
    """漏斗图（`textinfo=value+percent initial`，文字在色带外）。"""
    import plotly.graph_objects as go

    trace = go.Funnel(
        y=list(stages), x=list(values), textinfo="value+percent initial",
        marker={"color": _series(0)}, textposition="outside",
    )
    return _fig([trace], theme, title,
                margin={"l": 120, "r": 24, "t": 48 if title else 18, "b": 32})


def candlestick(dates: Sequence[Any], open: Sequence[Any], high: Sequence[Any],
                low: Sequence[Any], close: Sequence[Any], *, title: str | None = None,
                theme: Theme = "system") -> Any:
    """K 线（OHLC）。涨/跌用 palette 的正/负语义色（只做线色）。"""
    import plotly.graph_objects as go

    trace = go.Candlestick(
        x=list(dates), open=list(open), high=list(high), low=list(low), close=list(close),
        increasing={"line": {"color": POS}},
        decreasing={"line": {"color": NEG}},
    )
    return _fig([trace], theme, title,
                xaxis={"type": "date", "rangeslider": {"visible": False}})


def multi_chart(series: Sequence[dict[str, Any]], *, title: str | None = None,
                chart_type: Literal["line", "bar", "scatter"] = "line",
                xaxis_title: str | None = None, yaxis_title: str | None = None,
                theme: Theme = "system") -> Any:
    """多系列图：每个系列自带 x/y（对比 `line` 的共享 x）。"""
    import plotly.graph_objects as go

    traces = []
    for i, s in enumerate(series):
        name = str(s.get("name", f"系列 {i + 1}"))
        x, y = list(s.get("x", [])), list(s.get("y", []))
        if chart_type == "bar":
            traces.append(go.Bar(x=x, y=y, name=name))
        elif chart_type == "scatter":
            traces.append(go.Scatter(x=x, y=y, mode="markers", name=name))
        else:
            traces.append(go.Scatter(x=x, y=y, mode="lines+markers", name=name,
                                     line={"width": 2.2}))
    return _fig(traces, theme, title, **_xy(None, None, xaxis_title, yaxis_title))
# ── 产物骨架 ─────────────────────────────────────────────────────────────


def write_html(
    payload: Any,
    path: str | None = None,
    *,
    title: str | None = None,
    theme: Theme = "system",
    height: int = 560,
    full_html: bool = True,
    div_id: str | None = None,
) -> str:
    """出产物：<div class="viz-plot"> + 静态 CSS 变量（系统主题，深色）+ 内容。`theme` 已废弃，忽略。

    `payload` 有两种形态（两者套同一套外壳）：
      · `go.Figure` → `to_html(include_plotlyjs='cdn')`（Plotly 数据图）；
      · **HTML 片段 str** → 原样放入（卡片型 / 引擎型：table / metrics_grid / timeline /
        tree / dashboard / mindmap / icn3d —— 它们自带头部样式，不引 Plotly）。

    ⚠ **画布显式像素**：Figure 若没有显式 `height`，这里补一个像素值（2D ≥560、3D ≥620）——
    不补的话 Plotly 会写 `height:100%`，而 embed 宿主的 iframe 是自适应型，100% 链会让画布高度
    随初始视口**塌缩**。这条也正是 PFAST 的 `ht` 项在核的东西。

    path 给了就写文件。返回 HTML 字符串（不写文件时给调用方自取）。
    """
    import uuid

    div_id = div_id or ("viz-" + uuid.uuid4().hex[:8])
    if isinstance(payload, str):
        body = payload
    else:
        if getattr(payload.layout, "height", None) is None:
            # 3D 判定**不能看 `layout.scene`**：模板 JSON 里自带 scene 段，二维图也有它
            # （按它判会把所有图都当成 3D → 全部 620 高）。按**trace 类型**判才准。
            floor = 620 if _has_3d(payload.data) else 560
            height = max(int(height), floor)
            payload.update_layout(height=height)
        else:
            height = int(payload.layout.height)
        body = payload.to_html(
            include_plotlyjs="cdn", full_html=False,
            div_id=div_id, default_height=f"{height}px",
            config={"displaylogo": False, "responsive": True},
        )
    parts = [
        '<div class="viz-plot" style="width:100%;max-width:1100px">',
        f"<style>{SYSTEM.css_block()}</style>",
        body,
        "</div>",
    ]
    html = "\n".join(p for p in parts if p)
    if full_html:
        html = (
            "<!doctype html>\n<html><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<meta name='color-scheme' content='dark'>"
            f"<style>:root{{color-scheme:dark}}html,body{{background:{SYSTEM.bg}}}</style>"
            "</head><body>\n"
            + html + "\n</body></html>\n"
        )
    if path:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(html)
    return html


# ── 注册表（**唯一登记点**）───────────────────────────────────────────────────
#
# `--list` / demo 名单 / `/chart/run` 的“名字 → 渲染器 + 契约”都从这里派生。
# 新增一个图表原型 = 写一个函数 + 在下面加一行 `register(Template(...))`。
#   · `render=kw_render(<fn>)`：原型的公开签名（调用方直接在用）与注册表的
#     `fn(model)` 形状不一致 —— 用适配器，不改签名；
#   · `demo_theme`：demo 产物给 `write_html` 的模板名（已废弃：`theme` 被忽略，仅为兼容保留）。

register(Template(
    name="line", kind="chart", media="html", render=kw_render(line),
    desc="折线（单条 / 多条，可多条命名）",
    demo={"x": [0, 1, 2, 3, 4, 5], "y": [[1, 3, 2, 5, 4, 6], [0.5, 1.1, 0.9, 1.6, 1.2, 2.0]],
          "names": ["观测", "基线"], "title": "折线：观测 vs 基线",
          "xaxis_title": "t / s", "yaxis_title": "y"},
))

register(Template(
    name="bar", kind="chart", media="html", render=kw_render(bar),
    desc="柱状 / 条形（horizontal / stacked）",
    demo={"x": ["甲", "乙", "丙", "丁"], "y": [[3, 5, 2, 6], [1, 2, 4, 1]],
          "names": ["2026Q3", "2026Q4"], "title": "柱状：分组", "yaxis_title": "件"},
))

register(Template(
    name="scatter", kind="chart", media="html", render=kw_render(scatter),
    desc="散点（气泡大小 / 颜色标量 / 一次趋势线）",
    demo={"x": [1, 2, 3, 4, 5, 6], "y": [2.1, 4.2, 5.9, 8.4, 9.8, 12.3],
          "size": [10, 20, 30, 40, 50, 60], "title": "散点：带趋势线",
          "xaxis_title": "x", "yaxis_title": "y", "trendline": True},
))

register(Template(
    name="area", kind="chart", media="html", render=kw_render(area),
    desc="面积图（默认堆叠）",
    demo={"x": [0, 1, 2, 3, 4], "y": [[1, 2, 3, 4, 5], [2, 2, 2, 2, 2]],
          "names": ["A", "B"], "title": "面积：堆叠", "yaxis_title": "量"},
))

register(Template(
    name="heatmap", kind="chart", media="html", render=kw_render(heatmap),
    desc="热力图（diverging 把色标中心钉在 0；格间留缝，show_values 显示数值）",
    demo={"z": [[1, -0.4, 0.2], [-0.4, 1, -0.8], [0.2, -0.8, 1]],
          "x": ["A", "B", "C"], "y": ["A", "B", "C"],
          "title": "热力图：相关系数", "colorbar_title": "r", "show_values": True},
))

register(Template(
    name="surface", kind="chart", media="html", render=kw_render(surface),
    desc="3D 曲面（坐标面板与背景同色，网格线 #2a2a2a）",
    demo={"z": [[((i - 5) ** 2 + (j - 5) ** 2) / 10.0 for j in range(11)] for i in range(11)],
          "title": "3D 曲面", "colorbar_title": "z"},
))

register(Template(
    name="surface_func", kind="chart", media="html", render=kw_render(surface_func),
    desc="3D 函数曲面（给 z=f(x,y) 的 numpy 表达式，模板自算网格；变量只有 x/y）",
    demo={"expr": "np.sin(np.sqrt(x**2 + y**2)) * 10 / (1 + np.sqrt(x**2 + y**2))",
          "x_range": [-10, 10], "y_range": [-10, 10], "n": 41,
          "title": "3D 函数曲面：径向衰减波包", "zaxis_title": "z"},
))

register(Template(
    name="gantt", kind="chart", media="html", render=kw_render(gantt),
    desc="甘特图（go.Bar 的 base + 时长，不引 plotly.express）",
    demo={"tasks": [
        {"label": "需求", "start": "2026-10-01", "end": "2026-10-08", "category": "前置"},
        {"label": "实现", "start": "2026-10-08", "end": "2026-10-20", "category": "主线"},
        {"label": "验收", "start": "2026-10-20", "end": "2026-10-26", "category": "验证"},
    ], "title": "甘特"},
))

register(Template(
    name="sankey", kind="chart", media="html", render=kw_render(sankey),
    desc="桑基图（source/target 可给索引或节点名）",
    demo={"nodes": ["输入", "解析", "渲染", "缓存"],
          "links": [{"source": "输入", "target": "解析", "value": 8},
                    {"source": "解析", "target": "渲染", "value": 6},
                    {"source": "解析", "target": "缓存", "value": 2},
                    {"source": "缓存", "target": "渲染", "value": 2}],
          "title": "桑基：数据流"},
))

register(Template(
    name="pie_or_donut", kind="chart", media="html", render=kw_render(pie_or_donut),
    desc="饼图 / 环图（donut=True）",
    demo={"labels": ["RAG", "检索", "写作", "其它"], "values": [42, 25, 20, 13],
          "title": "环图：调用占比"},
))

# ── 卡片型 / 结构化原型登记（12 个：6 HTML 片段 + 6 Plotly Figure）───────────────
# media 一律 `html`：Figure 走 `write_html` 的 `to_html`，HTML 片段原样套外壳。

register(Template(
    name="table", kind="chart", media="html", render=kw_render(table),
    desc="表格（HTML 卡片；rows 键并集 = 列，数值列右对齐）",
    demo={"rows": [{"科目": "数学", "分数": 92}, {"科目": "物理", "分数": 85},
                   {"科目": "化学", "分数": 78}], "title": "成绩表"},
))

register(Template(
    name="comparison_table", kind="chart", media="html", render=kw_render(comparison_table),
    desc="对比表（items × criteria；每列最优值加语义色描边）",
    demo={"items": ["方案 A", "方案 B"], "criteria": ["成本", "性能", "维护"],
          "scores": {"方案 A": {"成本": 10, "性能": 95, "维护": 60},
                     "方案 B": {"成本": 15, "性能": 80, "维护": 88}}, "title": "方案对比"},
))

register(Template(
    name="metrics_grid", kind="chart", media="html", render=kw_render(metrics_grid),
    desc="指标卡网格（metrics 键值 → 卡片，columns 1–6）",
    demo={"metrics": {"营收": "¥1.2M", "用户": 15420, "增长": "+23%", "留存": "43%"},
          "title": "KPI", "columns": 4},
))

register(Template(
    name="timeline", kind="chart", media="html", render=kw_render(timeline),
    desc="时间线（date / event / details 卡片，左侧竖线）",
    demo={"events": [{"date": "2026-10-01", "event": "立项", "details": "确定目标与范围"},
                     {"date": "2026-10-08", "event": "原型", "details": "跑通端到端"},
                     {"date": "2026-10-13", "event": "评审"}], "title": "里程碑"},
))

register(Template(
    name="tree", kind="chart", media="html", render=kw_render(tree),
    desc="层级树（嵌套 dict 或 {parent,child} 边列表 → <pre> 树）",
    demo={"data": {"src": {"main.py": None, "lib": {"utils.py": None, "viz.py": None}},
                   "README.md": None}, "title": "目录树", "root_name": "repo"},
))

register(Template(
    name="dashboard", kind="chart", media="html", render=kw_render(dashboard),
    desc="仪表盘（metrics / chart / table 组件拼页，layout=vertical|grid）",
    demo={"title": "运营看板", "layout": "grid", "components": [
        {"type": "metrics", "title": "KPI",
         "data": {"metrics": {"用户": 1200, "留存": "43%"}, "columns": 2}},
        {"type": "chart", "title": "增长", "data": {"x": [1, 2, 3, 4], "y": [10, 20, 15, 28]}},
        {"type": "table", "title": "明细",
         "data": {"rows": [{"项": "A", "值": 1}, {"项": "B", "值": 2}]}},
    ]},
))

register(Template(
    name="gauge", kind="chart", media="html", render=kw_render(gauge),
    desc="仪表盘指针（Plotly Indicator + 三段语义色底纹）",
    demo={"value": 72, "title": "负载", "unit": "%", "min_val": 0, "max_val": 100},
))

register(Template(
    name="radar", kind="chart", media="html", render=kw_render(radar),
    desc="雷达图（scatterpolar，多系列填充）",
    demo={"categories": ["速度", "力量", "续航", "防御"],
          "series": [{"name": "甲", "values": [90, 60, 80, 70]},
                     {"name": "乙", "values": [70, 85, 55, 90]}], "title": "能力雷达"},
))

register(Template(
    name="waterfall", kind="chart", media="html", render=kw_render(waterfall),
    desc="瀑布图（首项 absolute / 末项 total / 中间 relative）",
    demo={"labels": ["营收", "成本", "税", "利润"], "values": [500, -200, -50, 250],
          "title": "利润瀑布"},
))

register(Template(
    name="funnel", kind="chart", media="html", render=kw_render(funnel),
    desc="漏斗图（value+percent initial，文字在色带外）",
    demo={"stages": ["访问", "注册", "试用", "付费"], "values": [10000, 3000, 800, 200],
          "title": "转化漏斗"},
))

register(Template(
    name="candlestick", kind="chart", media="html", render=kw_render(candlestick),
    desc="K 线（OHLC；涨跌用 palette 正负语义色描边）",
    demo={"dates": ["2026-10-01", "2026-10-02", "2026-10-03"], "open": [100, 105, 102],
          "high": [110, 108, 107], "low": [98, 101, 100], "close": [105, 102, 106],
          "title": "日 K"},
))

register(Template(
    name="multi_chart", kind="chart", media="html", render=kw_render(multi_chart),
    desc="多系列图（每系列自带 x/y；chart_type=line|bar|scatter）",
    demo={"series": [{"name": "销售", "x": ["Jan", "Feb", "Mar"], "y": [100, 150, 130]},
                     {"name": "成本", "x": ["Jan", "Feb", "Mar"], "y": [80, 90, 85]}],
          "title": "多系列", "chart_type": "bar", "yaxis_title": "万元"},
))


# ── 自检入口 ──────────────────────────────────────────────────────────────────


def render_all_demos(outdir: str) -> dict[str, str]:
    """给 9 个原型各出一张图（验收用）。返回 {原型名: 文件路径}。

    名单、demo 参数、主题全从注册表取，并且走**同一个** `render_template`（含校验）——
    不会再出现“demo 出得来图但契约已漂移”。
    """
    os.makedirs(outdir, exist_ok=True)
    out: dict[str, str] = {}
    for tpl in by_kind("chart"):
        path = os.path.join(outdir, f"chart_{tpl.name}.html")
        render_template(tpl.name, tpl.demo, path=path)   # theme 缺省 = 条目自己的 demo_theme
        out[tpl.name] = path
    return out


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="P 线图表原型 demo")
    ap.add_argument("--out", default="./charts_demo")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()
    if args.list:
        print(" ".join(t.name for t in by_kind("chart")))   # 顺序 = 注册顺序
    else:
        for k, v in render_all_demos(args.out).items():
            print(f"{k:14s} {os.path.getsize(v):8d} bytes  {v}")
