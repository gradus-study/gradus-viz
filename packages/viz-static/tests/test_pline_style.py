"""P 线图表统一为 Okabe–Ito 深色系统主题（kit/style.py）。

覆盖：每个 chart 模板的 demo 都带系统主题（底色 / colorway / 无网格 / 字体）；HTML 里没有
bootswatch；废弃的 `theme` 参数传任意值都不报错且结果与默认相同；热力图的格间留缝与 show_values。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
KIT = SRC / "viz_static" / "kit"
for p in (SRC, KIT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import pytest  # noqa: E402

pytest.importorskip("plotly")

import registry  # noqa: E402
import style  # noqa: E402

OKABE_ITO = ("#56B4E9", "#E69F00", "#009E73", "#CC79A7", "#0072B2", "#D55E00", "#F0E442")
FONT = "Inter, Noto Sans SC, PingFang SC, sans-serif"
THREE_D = {"surface", "surface_func"}
BANNED = re.compile(r"cerulean|cosmo|bootswatch", re.IGNORECASE)


def _chart_names() -> list[str]:
    return [t.name for t in registry.by_kind("chart")]


def _build(name: str):
    t = registry.get(name)
    return t.render(t.model()(**t.demo))


def test_constants_match_ruling() -> None:
    assert style.CATEGORICAL == OKABE_ITO
    assert style.BG == "#0c0c0c" and style.FG == "#e8e8e8" and style.MUTED == "#9a9ca3"
    assert style.FONT_FAMILY == FONT
    assert style.DIVERGING_STOPS == ("#56B4E9", "#2a2a2a", "#E69F00")
    assert len(style.SEQUENTIAL_STOPS) == 11


def test_palette_json_okabe_block_mirrors_style() -> None:
    pal = json.loads((KIT / "palette" / "viz_palette.json").read_text(encoding="utf-8"))
    assert tuple(pal["okabe_ito"]["categorical"]) == style.CATEGORICAL
    assert pal["okabe_ito"]["background"] == style.BG


@pytest.mark.parametrize("name", _chart_names())
def test_every_chart_template_uses_system_theme(name: str) -> None:
    out = _build(name)
    if isinstance(out, str):          # 卡片型：HTML 片段，用 CSS 变量
        assert "var(--fg" in out
        return
    lay = out.layout
    assert lay.paper_bgcolor == "#0c0c0c" and lay.plot_bgcolor == "#0c0c0c"
    assert tuple(lay.colorway) == OKABE_ITO
    assert lay.font.family == FONT
    assert lay.legend.borderwidth == 0
    if name in THREE_D:
        for ax in ("xaxis", "yaxis", "zaxis"):
            axis = lay.scene[ax]
            assert axis.showgrid is True and axis.gridcolor == "#2a2a2a"
            assert axis.backgroundcolor == "#0c0c0c"
    else:
        assert lay.xaxis.showgrid is False and lay.yaxis.showgrid is False
        assert lay.xaxis.linewidth == 1 and lay.xaxis.ticks == "outside"


@pytest.mark.parametrize("name", _chart_names())
def test_html_has_no_bootswatch(name: str) -> None:
    t = registry.get(name)
    html = registry.render(name, t.demo).payload
    assert not BANNED.search(html), BANNED.search(html).group(0)
    assert "VizThemeShim" not in html and "#0c0c0c" in html


@pytest.mark.parametrize("theme", ["cosmo", "cerulean", "whatever"])
def test_deprecated_theme_is_ignored(theme: str) -> None:
    t = registry.get("line")
    a = registry.render("line", t.demo, div_id="viz-aaaaaaaa").payload
    b = registry.render("line", {**t.demo, "theme": theme}, theme=theme, div_id="viz-aaaaaaaa").payload
    assert a == b
    assert not BANNED.search(b)


def test_heatmap_gap_and_show_values() -> None:
    import charts

    z = [[1, -0.4], [-0.4, 1]]
    fig = charts.heatmap(z, x=["A", "B"], y=["A", "B"])
    assert fig.data[0].xgap == 1 and fig.data[0].ygap == 1
    assert not fig.layout.annotations
    shown = charts.heatmap(z, x=["A", "B"], y=["A", "B"], show_values=True)
    assert len(shown.layout.annotations) == 4
    assert [a.text for a in shown.layout.annotations] == ["1", "-0.4", "-0.4", "1"]
    # 经契约路径也接受 show_values
    t = registry.get("heatmap")
    assert registry.render("heatmap", {**t.demo, "show_values": True}).payload


def test_semantic_colors_are_not_red_green() -> None:
    # 涨跌 / 正负语义色用蓝绿 + 朱红（Okabe–Ito），不用红–绿
    assert style.POS == "#009E73" and style.NEG == "#D55E00"
