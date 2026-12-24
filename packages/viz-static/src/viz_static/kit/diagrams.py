#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""diagrams.py —— 静态矢量示意图模板族（P 线第二子类）。

**模型只产“参数 JSON”，不写代码**；参数不合 schema 立刻报错 ——
错误从“渲染期”提前到“校验期”，容易定位。

模板（每个都有 JSON Schema，见 `schema(name)` / `schemas.json`）：
    circuit(params)        schemdraw —— 电路示意（串联 / 并联 / 串并联）
    force_diagram(params)  matplotlib —— 受力 / 矢量图
    molecule(smiles)       rdkit —— 结构式
    reaction(params)       rdkit —— 方程式（结构式并排 + 箭头 + 系数）；另有 reaction_katex()
    graphviz_flow(params)  graphviz —— 流程图 / 依赖图 / 拓扑
    sequence(params)       手写 SVG —— 时序图（泳道 + 消息 + 激活块 + 便签；零第三方依赖）

校验方案的选择（**用 pydantic v2 BaseModel，不手写 jsonschema**）：
  · 理由：给模型看的只有导出的 JSON Schema 本身，pydantic 把“schema + 校验 + 默认值”
    一次写完，且不像手写 dict 那样两边容易漂移。
  · 代价：运行时要 pydantic。为不让这个依赖泄漏到别处：
      - `schema(name)` **不需要 pydantic** —— 读同目录 `schemas.json`（模型导出并做一致性校验）；
      - 只有真正调用模板函数（要校验参数）时才 import pydantic。
  · 一致性：`python3 diagrams.py --check-schemas` 比对“模型导出的 schema”与 `schemas.json`。

所有模板产出**内联 SVG 字符串**（不要 PNG）：
  · 结构色（线 / 文字 / 底）走 `currentColor` + `var(--*)`，宿主亮暗自动生效；
  · 语义色（O 红 / N 蓝 / 受力正负）取 palette 的固定色值，原样保留。
每个模板出口都过 `_finish_svg()`（unify_svg.unify + check_svg），出口不一致会直接抛错。
"""
from __future__ import annotations

import json
import math
import os
from typing import Any

import registry as _registry
from contracts import models as _models          # 兼容入口：`diagrams._models()`
from contracts import validate                   # noqa: F401  （`diagrams.validate` 保持可用）
from deps import require
from registry import Template, Variant, kw_render, register   # 唯一登记点（文件末尾用它注册）
from style import CATEGORICAL, FONT_FAMILY, MUTED, NEG, POS, WARN

_HERE = os.path.dirname(os.path.abspath(__file__))
SCHEMAS_PATH = os.path.join(_HERE, "schemas.json")

# 语义色取 kit/style.py 的 Okabe–Ito 深色系统主题，与 P 线图表同源。
# viz_palette.json 的 light.semantic 不能用在这里：#a70010 压 #0c0c0c 只有 2.47:1，不达标。
SEM_POS = POS
SEM_NEG = NEG
SEM_WARN = WARN

# 参数契约在 `contracts.py`；这里只有取用入口：
#   · `schema(name)` / `all_schemas()` 读 `schemas.json` ⇒ **不需要 pydantic**
#   · `TEMPLATES` / `DEMOS` / `render_demo` 全部**由注册表派生**（文件末尾的 register 调用之后）


def _coerce(name: str, params: Any) -> Any:
    """模板的统一入参：dict → 校验后的模型实例；**已经是模型实例则原样返回**。

    这是注册表路径（`registry.render` 先校验一次）不重复校验、也不重复构造的原因。
    """
    if isinstance(params, _models()[name]):
        return params
    return validate(name, params)


def schema(name: str) -> dict[str, Any]:
    """取某个模板的 JSON Schema —— **不需要 pydantic**（读 schemas.json）。"""
    with open(SCHEMAS_PATH, encoding="utf-8") as fh:
        return json.load(fh)[name]


def all_schemas() -> dict[str, Any]:
    with open(SCHEMAS_PATH, encoding="utf-8") as fh:
        return json.load(fh)


# ── 公共工具 ─────────────────────────────────────────────────────────────────


def _palette() -> dict[str, Any]:
    from unify_svg import load_palette
    return load_palette()


def _series_colors() -> list[str]:
    """分类色：深色系统主题的 Okabe–Ito（原为 viz_palette.json light.series）。"""
    return list(CATEGORICAL[:5])


def _join_label(label: str | None, value: str | None) -> str | None:
    if label and value:
        return f"{label} = {value}"
    return label or value


def _matplotlib_fonts() -> Any:
    """让 matplotlib 在**渲染期**用得上 CJK 字体（否则中文标签变豆腐块），返回 pyplot。

    注意产物里不留痕：SVG 的 font-family 会被 unify_font_family() 换成宿主字体栈，
    字形最终由浏览器决定。这一步只保证“服务端自己出图 / 自检”时不变豆腐块
    （schemdraw 也走 mpl 后端出图，同样受益）。
    """
    matplotlib = require("matplotlib", for_what="示意图出图（matplotlib 后端）",
                         hint="pip install matplotlib")

    if not str(matplotlib.get_backend()).lower().startswith("agg"):
        matplotlib.use("Agg", force=True)
    matplotlib.rcParams["font.family"] = "sans-serif"
    matplotlib.rcParams["font.sans-serif"] = [
        "Noto Sans CJK SC", "Noto Sans CJK JP", "WenQuanYi Zen Hei",
        "Source Han Sans SC", "DejaVu Sans", "sans-serif",
    ]
    plt = require("matplotlib.pyplot", for_what="示意图出图（matplotlib 后端）",
                  hint="pip install matplotlib")

    return plt


def _finish_svg(svg: str, *, extra_map: dict[str, str] | None = None) -> str:
    """统一出口：**剥 XML/DOCTYPE 头** + 结构色归一 + 干掉不透明底色 + 字体栈统一 + 深色自洽主题 + 自检。

    ⚠ 剥头必须在这里做：schemdraw / matplotlib / graphviz 的 SVG 自带
    `<?xml ...?>` 与 `<!DOCTYPE svg ...>`，那是独立 .svg 文件的正确形态；但本套件的产物
    要**内联进卡片 HTML**，带着这两个头会让宿主 HTML 解析器把整段 SVG 吞掉（浏览器不报错、
    只是不画）。`check_self_contained_svg` 也会把残留的头部报成 `svg_xml_header`。

    产物交付时是 `<img>`，没有宿主可继承，所以 `unify` 归一出的 `currentColor` / `var(--*)`
    在这里一次性换成 `kit/style.py` 的具体深色值，并在第一个子元素放 `#0c0c0c` 背景矩形（`svg_theme.apply`）。
    """
    import svg_theme
    from unify_svg import (check_self_contained_svg, semantic_preserve, strip_xml_header,
                           unify, unify_font_family)

    keep = semantic_preserve() | svg_theme.THEME_COLORS
    out, _rep = unify(strip_xml_header(svg), preserve=keep, extra=extra_map or {})
    out = svg_theme.apply(unify_font_family(out, FONT_FAMILY))
    problems = check_self_contained_svg(out)
    if problems:  # 模板自身出错要立刻可见，而不是等前端发现
        raise AssertionError(f"template produced unclean svg: {problems}")
    return out


# ── 模板 1：电路（schemdraw）─────────────────────────────────────────────────


_KIND_MAP = {
    "resistor": "Resistor", "capacitor": "Capacitor", "inductor": "Inductor",
    "battery": "Battery", "voltage_source": "SourceV", "current_source": "SourceI",
    "lamp": "Lamp", "diode": "Diode", "switch": "Switch", "ground": "Ground",
    "wire": "Line", "ammeter": "MeterA", "voltmeter": "MeterV",
}


def _place_element(elm: Any, spec: Any, lo: float, hi: float, y: float, axis: str) -> Any:
    """把一个元件放在 [lo, hi] 上：axis='x' → 水平（y 为纵坐标）；axis='y' → 竖直（y 为横坐标）。"""
    cls = getattr(elm, _KIND_MAP[spec.kind])
    start = (lo, y) if axis == "x" else (y, lo)
    end = (hi, y) if axis == "x" else (y, hi)
    e = cls().at(start).to(end)
    if spec.reverse:
        e = e.reverse()
    lab = _join_label(spec.label, spec.value)
    if lab:
        loc = spec.label_loc
        if loc == "auto":
            # 竖直元件（并联支路）标签放右侧，避开主路 / 回流线；水平放上侧
            loc = "right" if axis != "x" else "top"
        e = e.label(lab, loc=loc)
    return e


def circuit(params: Any) -> str:
    """电路示意图 → 内联 SVG（串联 / 并联 / 串并联）。

    布局约定（schema 的描述里也写了，模型照填即可）：
      · `circuits` 是**沿电流方向**的串联序列；
      · 每个 `Element` 占 `element_span` 宽的主路段，块与块之间留引出线；
      · 每个 `ParallelBlock` 在它的横向区间内向下（`direction='down'`）或向上引出一组并联支路，
        支路之间用一段横线连起来 —— 主路串联 + 局部并联的经典画法；
      · `return_line` 在下方补一条回流线把回路闭合成矩形，高度由 `return_dy` 控制。

    例：`circuit({"circuits": [{"kind": "battery", "label": "V1", "value": "12 V"},
                              {"kind": "resistor", "label": "R1"},
                              {"parallel": [{"kind": "resistor", "label": "R2"},
                                            {"kind": "capacitor", "label": "C1"}],
                               "direction": "down"}]})`
    """
    schemdraw = require("schemdraw", for_what="电路示意图（circuit）", hint="pip install schemdraw")
    _matplotlib_fonts()   # schemdraw 走 matplotlib 后端出 SVG，中文标签需要 CJK 字体

    p = _coerce("circuit", params)
    elm = _elm_module()
    span = float(p.element_span)
    dy = float(p.return_dy)
    par_dy = 1.5      # 支路行相对主路的偏移
    par_lead = 0.25   # 支路元件上端离主路的距离（留一小段引线，避免与主路bbox相碰）
    lead = 0.4
    x0 = 0.0

    # 先算各块的横向区间（并联块更宽：每条支路 span，支路间 0.6）
    layout: list[tuple[str, float, float, Any]] = []
    cursor = x0
    for block in p.circuits:
        par = getattr(block, "parallel", None)
        width = (span + 0.6 * (len(par) - 1) + 0.6) if par is not None else span
        layout.append(("parallel" if par is not None else "element",
                       cursor + lead, cursor + lead + width, block))
        cursor += lead + width + lead
    total = cursor

    d = schemdraw.Drawing(show=False)
    lowest = 0.0
    for i, (kind, a, b, block) in enumerate(layout):
        d += elm.Line().at((a - lead, 0)).to((a, 0))
        d += elm.Line().at((b, 0)).to((b + lead, 0))
        if kind == "parallel":
            sign = -1.0 if block.direction == "down" else 1.0
            branch_y = sign * par_dy
            left_x = a + 0.3
            right_x = left_x + (len(block.parallel) - 1) * (span + 0.6)
            for k, br in enumerate(block.parallel):
                bx = left_x + k * (span + 0.6)
                d += _place_element(elm, br, branch_y, sign * par_lead, bx, "y")
                d += elm.Line().at((bx, sign * par_lead)).to((bx, 0))
            d += elm.Line().at((left_x, branch_y)).to((right_x, branch_y))
            d += elm.Dot().at((left_x, branch_y))
            d += elm.Dot().at((right_x, branch_y))
            if block.label:
                d += elm.Label().at(((a + b) / 2, branch_y + sign * 0.5)).label(block.label)
            if sign < 0:
                lowest = min(lowest, branch_y)
        else:
            d += _place_element(elm, block, a, b, 0.0, "x")

    if p.return_line:
        ret_y = min(dy, lowest - 1.0) if lowest < 0 else dy
        d += elm.Line().at((total - lead, 0)).to((total - lead, ret_y))
        d += elm.Line().at((total - lead, ret_y)).to((x0 - lead, ret_y))
        d += elm.Line().at((x0 - lead, ret_y)).to((x0 - lead, 0))
        d += elm.Dot().at((x0 - lead, 0))
        d += elm.Dot().at((total - lead, 0))

    return _finish_svg(d.get_imagedata("svg").decode("utf-8"))


def _elm_module() -> Any:
    elm = require("schemdraw.elements", for_what="电路元件（circuit）", hint="pip install schemdraw")
    return elm


# ── 模板 2：受力图（matplotlib）──────────────────────────────────────────────


def force_diagram(params: Any) -> str:
    """受力 / 矢量图 → 内联 SVG。

    两个关键设置：
      · `svg.fonttype='none'`：文字保留 `<text>`（不是转成 path），这样才可被宿主 CSS 着色；
      · 结构色统一交给 `_finish_svg` 变量化，语义色（pos/neg/warn/seriesN）保留。
    """
    import io

    from matplotlib.patches import Circle, Rectangle

    plt = _matplotlib_fonts()
    import matplotlib   # force_diagram 里用到的 rc_context

    p = _coerce("force_diagram", params)
    pal = _palette()
    fg = pal["light"]["fg"]
    series = _series_colors()
    cmap = {"pos": SEM_POS, "neg": SEM_NEG, "warn": SEM_WARN,
            "series1": series[0], "series2": series[1], "series3": series[2], "none": fg}

    with matplotlib.rc_context({
        "figure.facecolor": "none", "axes.facecolor": "none",
        "savefig.facecolor": "none", "savefig.transparent": True,
        "text.color": fg, "axes.labelcolor": fg, "axes.edgecolor": fg,
        "xtick.color": fg, "ytick.color": fg, "font.size": 12, "font.family": "sans-serif",
        "svg.fonttype": "none",
    }):
        fig, ax = plt.subplots(figsize=(6.4, 4.8), dpi=110)
        maxmag = max(f.magnitude for f in p.forces)

        for ob in p.objects:
            if ob.shape == "circle":
                ax.add_patch(Circle(ob.center, ob.size / 2, fill=False, lw=1.8, edgecolor=fg))
            else:
                ax.add_patch(Rectangle((ob.center[0] - ob.size / 2, ob.center[1] - ob.size / 2),
                                       ob.size, ob.size, fill=False, lw=1.8, edgecolor=fg))
            if ob.label:
                ax.annotate(ob.label, ob.center, color=fg, ha="center", va="center", fontsize=11)

        arrow_pts: list[tuple[float, float]] = []
        for f in p.forces:
            length = 2.2 * f.magnitude / maxmag
            rad = math.radians(f.angle)
            dx, dy = length * math.cos(rad), length * math.sin(rad)
            arrow_pts += [(f.origin[0], f.origin[1]), (f.origin[0] + dx, f.origin[1] + dy),
                          (f.origin[0] + dx * 1.08, f.origin[1] + dy * 1.08)]
            ax.annotate("", xy=(f.origin[0] + dx, f.origin[1] + dy), xytext=f.origin,
                        arrowprops={"arrowstyle": "-|>", "lw": 2.0, "color": cmap[f.color],
                                    "linestyle": "--" if f.dashed else "-",
                                    "shrinkA": 0, "shrinkB": 0})
            # 标签是**文字**，用前景色；语义色只做描边 / 底纹 / 数据线
            # （`warn` #ff8235 压白底只有 ≈2.4:1）。
            ax.annotate(f.name, (f.origin[0] + dx * 1.08, f.origin[1] + dy * 1.08),
                        color=fg, fontsize=12, ha="center", va="center")

        # `annotate()` 的箭头/文字**不参与 autoscale**：
        # `show_axes=False` 时坐标轴没了；若又没给 xlim/ylim、也没有物体/底纹，数据范围会停在
        # 默认 (0, 1)，箭头整个被裁到画布外 → 产物一个颜色都没有 → check_svg 报 svg_clean 而崩。
        # 把箭头端点并入 datalim，axis off 也能正常出图；给了 xlim/ylim 时后面的 set_*lim 覆盖。
        ax.update_datalim(arrow_pts)
        ax.autoscale_view()

        shade = (0.5, 0.5, 0.5, 0.22)   # 半透明灰 → unify 会把它换成 var(--muted)
        if p.surface == "ground":
            ax.axhline(0, color=fg, lw=1.2)
            ax.fill_between([-4, 4], -0.4, 0, color=shade, lw=0)
        elif p.surface == "incline":
            th = math.radians(p.incline_deg)
            ax.plot([0, 3], [0, 3 * math.tan(th)], color=fg, lw=1.4)
            ax.fill_between([0, 3], [0, 0], [0, 3 * math.tan(th)], color=shade, lw=0)

        if p.show_grid:
            ax.grid(True, color=pal["light"]["grid"], lw=0.6)
        if p.show_axes:
            ax.axhline(0, color=pal["light"]["muted"], lw=0.8)
            ax.axvline(0, color=pal["light"]["muted"], lw=0.8)
            # `#adb5bd`（palette.light.muted）做**文字**色压白底只有 1.83:1，几乎读不出来
            # —— 坐标轴标签是文字，走前景色；轴线（描边）保持 muted。
            ax.annotate(p.axis_labels[0], (1.0, 0.06), color=fg, fontsize=10)
            ax.annotate(p.axis_labels[1], (0.06, 1.0), color=fg, fontsize=10)
        else:
            ax.set_axis_off()

        if p.xlim:
            ax.set_xlim(*p.xlim)
        if p.ylim:
            ax.set_ylim(*p.ylim)
        ax.set_aspect("equal", adjustable="datalim")
        if p.title:
            ax.set_title(p.title, color=fg, fontsize=13, loc="left")

        buf = io.StringIO()
        fig.savefig(buf, format="svg", bbox_inches="tight", transparent=True,
                    metadata={"Date": None})
        plt.close(fig)
    return _finish_svg(buf.getvalue())


# ── 模板 3：结构式（rdkit）───────────────────────────────────────────────────


def _hex_float(h: str) -> tuple[float, float, float]:
    return tuple(int(h.lstrip("#")[i:i + 2], 16) / 255.0 for i in (0, 2, 4))  # type: ignore[return-value]


def _rdkit_atom_palette() -> dict[int, tuple[float, float, float]]:
    """杂原子语义色（原 rdkit 默认：N #0000ff 仅 2.28:1、Br #7f4c19 2.75:1、P #a62929 2.77:1 不达标）。

    C 保持 rdkit 默认黑，由 `unify` 归一成前景色；其余取 Okabe–Ito，碰到相同色的原子（F/Cl 同绿）靠标签区分。
    """
    cat = dict(N=CATEGORICAL[0], O=NEG, F=POS, P=WARN, S=CATEGORICAL[6],
               Cl=POS, Br=CATEGORICAL[3], I=CATEGORICAL[3])
    num = dict(N=7, O=8, F=9, P=15, S=16, Cl=17, Br=35, I=53)
    out = {num[k]: _hex_float(v) for k, v in cat.items()}
    out[-1] = _hex_float(MUTED)
    return out


def _rdkit_svg(mol: Any, w: int, h: int, highlight: list[int] | None = None) -> str:
    rdMolDraw2D = require("rdkit.Chem.Draw", for_what="结构式渲染（molecule / reaction）",
                         hint="pip install rdkit").rdMolDraw2D

    d = rdMolDraw2D.MolDraw2DSVG(w, h)
    d.drawOptions().clearBackground = False   # 不要白底（unify 也会兜一层）
    d.drawOptions().updateAtomPalette(_rdkit_atom_palette())   # 杂原子色取深色主题
    d.drawOptions().addStereoAnnotation = True
    rdMolDraw2D.PrepareAndDrawMolecule(d, mol, highlightAtoms=highlight or [])
    d.FinishDrawing()
    return d.GetDrawingText()


def molecule(smiles: str, *, label: str | None = None, width: int = 320, height: int = 240,
             highlight: list[int] | None = None) -> str:
    """结构式 → 内联 SVG（rdkit）。杂原子语义色（O 红 / N 蓝…）保留，其余结构色变量化。"""
    return molecule_from_mol(mol_from_smiles(smiles), label=label, width=width,
                             height=height, highlight=highlight)


def mol_from_smiles(smiles: str) -> Any:
    Chem = require("rdkit.Chem", for_what="结构式解析（molecule / reaction）", hint="pip install rdkit")

    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        raise ValueError(f"cannot parse SMILES: {smiles!r}")
    return mol


def molecule_from_mol(mol: Any, *, label: str | None = None, width: int = 320, height: int = 240,
                      highlight: list[int] | None = None) -> str:
    svg = _rdkit_svg(mol, width, height, highlight)
    if label:
        svg = _wrap_caption(svg, label, width)
    return _finish_svg(svg)


def _wrap_caption(inner: str, label: str, width: int) -> str:
    """把说明文字拼到 rdkit SVG 下方（rdkit 自己不带标题能力）。"""
    import re

    m = re.search(r"height=[\"']([0-9.]+)", inner)
    h = float(m.group(1)) if m else 240.0
    new_h = h + 26
    inner = re.sub(r"height=[\"']([0-9.]+)(px)?[\"']", f'height="{new_h}"', inner, count=1)
    inner = re.sub(r"viewBox=[\"']([0-9. ]+)[\"']", f'viewBox="0 0 {width} {new_h:.0f}"',
                   inner, count=1)
    return inner.replace(
        "</svg>",
        f'<text x="{width / 2:.0f}" y="{h + 18:.0f}" text-anchor="middle" font-size="13" '
        f'fill="currentColor">{label}</text></svg>')


# ── 模板 4：方程式（rdkit 结构式并排 + mhchem 文本）──────────────────────────


def _formula_count(mol: Any) -> dict[str, int]:
    from collections import Counter

    c: Counter[str] = Counter()
    for a in mol.GetAtoms():
        c[a.GetSymbol()] += 1
    return dict(c)


def _formula_str(counts: dict[str, int]) -> str:
    """化学式：C 在前、H 次之，其余按字母序；数字用 Unicode 下标。"""
    sub = str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉")
    order = ([("C", counts["C"])] if "C" in counts else [])
    order += ([("H", counts["H"])] if "H" in counts else [])
    order += [(k, v) for k, v in sorted(counts.items()) if k not in ("C", "H")]
    return "".join(k + (str(v).translate(sub) if v > 1 else "") for k, v in order)


def reaction(params: Any) -> str:
    """反应式 → 内联 SVG（反应物 / 产物结构式并排 + 箭头 + 条件 + 原子数）。

    ⚠ 计量数说明：本模板**不做配平求解**。`coefficients=True` 时显示的是每个分子的
    **原子总数**（比一律写 1 更有信息量，且永远不会算错）；要展示真正的计量数，
    直接把系数写进 caption，或改用 `reaction_katex()` 手写 `\\ce{}`。
    """
    p = _coerce("reaction", params)
    mols_l = [mol_from_smiles(s) for s in p.reactants]
    mols_r = [mol_from_smiles(s) for s in p.products]
    counts_l = [_formula_count(m) for m in mols_l]
    counts_r = [_formula_count(m) for m in mols_r]
    atoms_l = [sum(c.values()) for c in counts_l]
    atoms_r = [sum(c.values()) for c in counts_r]

    def order(atoms: list[int]) -> list[int]:
        return sorted(range(len(atoms)), key=lambda k: (-atoms[k], k))

    order_l, order_r = order(atoms_l), order(atoms_r)

    w, h, pad, arrow_w, gap = p.width_per_mol, p.height, 26, 96, 26
    n_l, n_r = len(mols_l), len(mols_r)
    total_w = pad * 2 + n_l * w + (n_l - 1) * gap + arrow_w + n_r * w + (n_r - 1) * gap
    total_h = h + 56
    ay = 24 + h / 2

    def side(mols: list[Any], counts: list[dict[str, int]], atoms: list[int],
             order_: list[int], x0: float) -> list[str]:
        """把一侧的分子（含化学式 + 原子数 + 加号）排成一行。"""
        out: list[str] = []
        x = x0
        for j, i in enumerate(order_):
            label = _formula_str(counts[i])
            if p.coefficients:
                label += f" · {atoms[i]} 原子"
            out.append(f'<g transform="translate({x:.0f},24)">{_rdkit_body(mols[i], w, h)}</g>')
            out.append(f'<text x="{x + w / 2:.0f}" y="18" text-anchor="middle" font-size="12" '
                       f'fill="currentColor">{label}</text>')
            if j != len(order_) - 1:
                out.append(f'<text x="{x + w + gap / 2:.0f}" y="{ay:.0f}" text-anchor="middle" '
                           f'font-size="20" fill="currentColor">+</text>')
            x += w + gap
        return out

    parts = [_svg_header(total_w, total_h), _svg_defs()]
    parts += side(mols_l, counts_l, atoms_l, order_l, pad)
    x = pad + n_l * (w + gap)

    parts.append(_svg_arrow(x, ay, arrow_w, p.arrow))
    if p.conditions:
        parts.append(f'<text x="{x + arrow_w / 2:.0f}" y="{ay - 14:.0f}" text-anchor="middle" '
                     f'font-size="12" fill="currentColor">{p.conditions}</text>')
    x += arrow_w

    parts += side(mols_r, counts_r, atoms_r, order_r, x)
    if p.caption:
        parts.append(f'<text x="{total_w / 2:.0f}" y="{total_h - 10:.0f}" text-anchor="middle" '
                     f'font-size="12" fill="currentColor">{p.caption}</text>')
    parts.append("</svg>")
    return _finish_svg("".join(parts))


def _svg_header(w: float, h: float) -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w:.0f}" height="{h:.0f}" '
            f'viewBox="0 0 {w:.0f} {h:.0f}">')


def _svg_defs() -> str:
    """箭头的 marker 定义（三种箭头）。"""
    def one(mid: str, double: bool) -> str:
        return (f'<marker id="{mid}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" '
                f'markerHeight="7" orient="auto-start-reverse">'
                f'<path d="M 0 1 L 9 5 L 0 9 z" fill="currentColor"/></marker>')

    return ("<defs>" + one("viz-arrow", False) + one("viz-arrow-rev", False)
            + one("viz-arrow-double", True) + "</defs>")


def _rdkit_body(mol: Any, w: int, h: int) -> str:
    """只取 rdkit SVG 的 <g> 内容（去掉它自己的 svg 外壳 / 注释 / 尺寸）。"""
    svg = _rdkit_svg(mol, w, h)
    body = svg.split("<!-- END OF HEADER -->", 1)[-1]
    return body.replace("</svg>", "").strip()


def _svg_arrow(x: float, y: float, w: float, kind: str) -> str:
    if kind == "<->":
        return (f'<path d="M {x:.0f},{y:.0f} L {x + w:.0f},{y:.0f}" fill="none" stroke="currentColor" '
                f'stroke-width="1.6" marker-end="url(#viz-arrow)" '
                f'marker-start="url(#viz-arrow-rev)"/>')
    head = "url(#viz-arrow-double)" if kind == "=>" else "url(#viz-arrow)"
    return (f'<path d="M {x:.0f},{y:.0f} L {x + w:.0f},{y:.0f}" fill="none" stroke="currentColor" '
            f'stroke-width="1.6" marker-end="{head}"/>')


def reaction_katex(params: dict[str, Any]) -> str:
    """同一个反应式的 **mhchem/KaTeX 文本**（给已挂 KaTeX+mhchem 的容器用，如 OWUI）。

    注意：这条给的是化学式文本，不是结构式图；宿主的 markdown 渲染带 KaTeX + mhchem 时能直接渲染。
    """
    p = _coerce("reaction", params)

    def fmt(smiles: str) -> str:
        mol = mol_from_smiles(smiles)
        return _formula_str(_formula_count(mol))

    lhs = " + ".join(fmt(s) for s in p.reactants)
    rhs = " + ".join(fmt(s) for s in p.products)
    arrow = {"->": "->", "=>": "->>", "<->": "<->"}[p.arrow]
    cond = f"[{p.conditions}]" if p.conditions else ""
    return f"$$\\ce{{{lhs} {arrow}{cond} {rhs}}}$$"


# ── 模板 5：流程图 / 依赖图（graphviz）───────────────────────────────────────


_SENTINEL = "#123456"   # 结构色哨兵：dot 布局时用合法颜色，渲染后 replace 成变量


def graphviz_flow(params: Any) -> str:
    """流程图 / 依赖图 / 拓扑 → 内联 SVG（graphviz dot）。

    为什么用哨兵色再 replace：graphviz 的颜色是 dot 在布局时**写死**的，
    `fill="var(--bg)"` 这种值会被它当颜色名解析而报错 —— 所以先写一个合法颜色（哨兵），
    渲染完再字符串替换成 `currentColor`。语义色（pos/neg/节点类型色）走 palette，替换时保留。
    """
    graphviz = require("graphviz", for_what="流程图 / 依赖图（graphviz_flow）",
                       hint="pip install graphviz（另需系统 dot 可执行文件）")

    p = _coerce("graphviz_flow", params)
    series = _series_colors()
    # 节点类型 → **语义强调色**，只用来描边，不做实心填充、更不在色块上写白字
    # （白压 #6aa936 = 2.86:1、白压 #ff8235 = 2.47:1，读不清）。
    kind_accent = {"start": series[0], "end": series[2], "decision": series[3],
                   "data": series[1], "store": series[4], "warn": SEM_WARN, "default": None}
    edge_col = {"pos": SEM_POS, "neg": SEM_NEG, "default": _SENTINEL, "muted": _SENTINEL}

    g = graphviz.Digraph("viz", format="svg")
    g.attr(rankdir=p.direction, bgcolor="transparent", fontname="sans-serif",
           fontcolor=_SENTINEL)
    g.attr("node", shape="box", style="rounded", color=_SENTINEL, fontcolor=_SENTINEL,
           fontname="sans-serif", penwidth="1.4", margin="0.18,0.10")
    g.attr("edge", color=_SENTINEL, fontcolor=_SENTINEL, fontname="sans-serif", arrowsize="0.7")
    if p.title:
        g.attr(label=p.title, labelloc="t", fontsize="14")

    def add_node(sub: Any, n: Any) -> None:
        kw: dict[str, str] = {"label": n.label or n.id, "shape": n.shape}
        accent = kind_accent.get(n.kind)
        if accent:
            kw["color"] = accent       # 语义色 → 描边
            kw["penwidth"] = "2"
            # 前景色保持结构色（fontcolor 缺省 = node 级的 _SENTINEL → currentColor），底色透明。
        sub.node(n.id, **kw)

    for n in [x for x in p.nodes if not x.group]:
        add_node(g, n)
    for grp in dict.fromkeys(x.group for x in p.nodes if x.group):
        with g.subgraph(name=f"cluster_{grp}") as sub:
            sub.attr(label=grp, color=_SENTINEL, fontcolor=_SENTINEL, style="rounded")
            for n in [x for x in p.nodes if x.group == grp]:
                add_node(sub, n)

    for e in p.edges:
        g.edge(e.source, e.target, label=e.label or "", style=e.style,
               color=edge_col[e.kind], fontcolor=_SENTINEL)

    svg = g.pipe().decode("utf-8").replace(_SENTINEL, "currentColor")
    return _finish_svg(svg)


# ── 注册表（**唯一登记点**）───────────────────────────────────────────────────
#
# `TEMPLATES` / `DEMOS` / `render_demo` 全部由注册表派生。
# 新增一个模板 = 写一个渲染函数 + 在下面加一行 `register(Template(...))`。
#   · 注册表条目的 `render` 收**已校验的模型实例**（校验由 `registry.render` 负责，见 `_coerce`）；
#   · 只有 `molecule` 用 `kw_render(...)` 包一层：它的公开签名是 `molecule(smiles, *…)`
#     （调用方直接在用）—— 该改适配器，不该为了统一去改签名。

register(Template(
    name="circuit", kind="diagram", media="svg", render=circuit,
    desc="电路示意图（schemdraw）：主路串联 + 局部并联，可补回流线",
    demo={"circuits": [
        {"kind": "battery", "label": "V1", "value": "12 V"},
        {"kind": "resistor", "label": "R1", "value": "1 kΩ"},
        {"parallel": [{"kind": "resistor", "label": "R2", "value": "2 kΩ"},
                      {"kind": "capacitor", "label": "C1", "value": "10 µF"}],
         "direction": "down", "label": "并联负载"},
    ]},
))

register(Template(
    name="force_diagram", kind="diagram", media="svg", render=force_diagram,
    desc="受力 / 矢量图（matplotlib）",
    demo={"title": "滑块受力", "show_axes": True, "surface": "ground",
          "objects": [{"shape": "box", "center": [0, 0.6], "size": 1.0, "label": "m"}],
          "forces": [{"name": "F", "angle": 35, "magnitude": 3, "color": "series1"},
                     {"name": "N", "angle": 90, "magnitude": 2, "color": "pos"},
                     {"name": "mg", "angle": -90, "magnitude": 2.4, "color": "neg"},
                     {"name": "f", "angle": 180, "magnitude": 1.2, "color": "warn",
                      "dashed": True}],
          "xlim": [-3, 3], "ylim": [-2, 3]},
))

register(Template(
    name="molecule", kind="diagram", media="svg", render=kw_render(molecule),
    desc="结构式（rdkit）：杂原子语义色保留",
    demo={"smiles": "CC(=O)Oc1ccccc1C(=O)O", "label": "阿司匹林", "highlight": [3, 4]},
))

register(Template(
    name="reaction", kind="diagram", media="svg", render=reaction,
    desc="反应式（rdkit 结构式并排 + 箭头 + 化学式）；variant='katex' = $$\\ce{...}$$ 文本",
    demo={"reactants": ["CCO", "CC(=O)O"], "products": ["CC(=O)OCC", "O"],
          "conditions": "Δ", "caption": "酯化反应"},
    # `reaction_katex` 登记成变体，与结构式图共用同一份 `ReactionParams` 校验。
    variants={"katex": Variant(media="text", render=reaction_katex)},
))

register(Template(
    name="graphviz_flow", kind="diagram", media="svg", render=graphviz_flow,
    desc="流程图 / 依赖图 / 拓扑（graphviz dot，哨兵色方案）",
    demo={"title": "P 线链路", "direction": "LR", "nodes": [
        {"id": "planner", "label": "planner", "kind": "start"},
        {"id": "jev", "label": "jev"},
        {"id": "chart", "label": "图表模板"},
        {"id": "diagram", "label": "示意图模板"},
        {"id": "check", "label": "脚本自检", "kind": "decision"},
        {"id": "out", "label": "产物", "kind": "end"},
    ], "edges": [
        {"source": "planner", "target": "jev"},
        {"source": "jev", "target": "chart", "label": "数据图"},
        {"source": "jev", "target": "diagram", "label": "示意图"},
        {"source": "chart", "target": "check"},
        {"source": "diagram", "target": "check"},
        {"source": "check", "target": "out", "kind": "pos"},
        {"source": "check", "target": "chart", "label": "不合格", "kind": "neg", "style": "dashed"},
    ]},
))


# ── 模板 6：时序图（纯手写 SVG，零第三方依赖）────────────────────────────────
#
# 时序图：
# 为什么不用 graphviz 代替：时序图的语义是“泳道 + 按时间推进的横向消息”，
# dot 的布局是**图**布局（层级/环），表达不了 lifeline 与激活块；硬套会把语义抹平。
# 好处是这个模板**零第三方依赖**（纯字符串拼 SVG），宿主/容器/测试都能出图。


def _esc(text: Any) -> str:
    """SVG 文本转义（本模板直接拼字符串，不像 graphviz 那样有转义层）。"""
    return (str(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def sequence(params: Any) -> str:
    """时序图（泳道 + 消息 + 激活块 + 便签）→ 内联 SVG。

    坐标**全由模板算**，模型只给顺序与文本：
      · `participants` 定泳道顺序（左右位置）；
      · `messages` 自上而下逐条画；`source == target` 画自调用回环；
      · `style='dashed'` 表异步 / 返回；`kind` 只改箭头描边的语义色；
      · `activations` 在泳道上画粗竖条（`start`/`end` 是消息下标，含两端）；
      · `notes` 落在第 `after` 条消息之后的间隙里。

    配色：结构色一律 `currentColor` / `var(--*)`（宿主亮暗自适应，暗色宿主下不糊）；
    语义色（pos/neg/muted）取自 `viz_palette` 的 series / semantic，**只做描边**。

    出口自检：除 `_finish_svg` 的颜色自检外，本模板**额外**跑 `checks.check_svg_bounds`
    —— 它是手写坐标，长便签最容易把盒子推出画布（在 iframe 里表现为静默裁切）。
    画布宽度按“便签最长者”放宽，所以正常输入不会触发；触发即真越界。
    """
    from checks import check_svg_bounds, est_text_width

    p = _coerce("sequence", params)

    pad, box_w, box_h, gap = 16.0, 132.0, 34.0, 36.0
    row_h, self_w, self_h = 42.0, 28.0, 14.0
    lane = box_w + gap
    n_p, n_m = len(p.participants), len(p.messages)

    def _lane_x_plain(idx: int) -> float:
        """泳道中心 x（**只依赖 pad/lane**，与画布宽度无关 ⇒ 可以在定宽之前算）。"""
        return pad + idx * lane + box_w / 2

    # 画布宽度 = max(泳道占位, 便签所需, **消息标签所需**)。
    # ⚠ 消息标签也要算进来：自调用消息的标签画在回环**右侧**（`x + self_w + 6` 起、左对齐），
    #   落在最后一个泳道时会顶出右边界，`check_svg_bounds` 会报 `outside_canvas`。
    #   居中标（普通消息）同理：中心在两条泳道之间，半宽可能越过右边界。
    note_w = {id(n): est_text_width(n.text, 12.0) + 16.0 for n in p.notes}
    idx_of = {pt.id: i for i, pt in enumerate(p.participants)}
    msg_need = 0.0
    for msg in p.messages:
        if not msg.label:
            continue
        if msg.source == msg.target:
            right = _lane_x_plain(idx_of[msg.source]) + self_w + 6.0 + est_text_width(msg.label, 12.0)
        else:
            right = (_lane_x_plain(idx_of[msg.source]) + _lane_x_plain(idx_of[msg.target])) / 2 \
                + est_text_width(msg.label, 12.0) / 2
        msg_need = max(msg_need, right)
    width = max([pad * 2 + n_p * box_w + (n_p - 1) * gap]
                + [w + pad * 2 for w in note_w.values()]
                + [msg_need + pad])
    header_top = 46.0 if p.title else 26.0
    header_bot = header_top + box_h

    def lane_x(idx: int) -> float:
        return _lane_x_plain(idx)

    x_of = {pt.id: lane_x(i) for i, pt in enumerate(p.participants)}

    def msg_y(i: int) -> float:
        return header_bot + 24.0 + i * row_h

    def note_y(after: int) -> float:
        return header_bot + 12.0 if after == 0 else msg_y(after - 1) + row_h / 2

    arrow_col = {"default": "currentColor", "pos": SEM_POS, "neg": SEM_NEG, "muted": "var(--muted)"}
    dash = {"solid": None, "dashed": "6 4", "dotted": "1.5 4"}

    body: list[str] = []

    if p.title:
        body.append(f'<text x="{width / 2:.0f}" y="20" text-anchor="middle" font-size="14" '
                    f'fill="currentColor">{_esc(p.title)}</text>')

    # 泳道头 + lifeline
    for i, pt in enumerate(p.participants):
        x = lane_x(i)
        body.append(
            f'<rect x="{x - box_w / 2:.1f}" y="{header_top:.1f}" width="{box_w}" height="{box_h}" '
            f'rx="6" fill="var(--bg)" stroke="currentColor" stroke-width="1"/>')
        body.append(f'<text x="{x:.1f}" y="{header_top + box_h / 2 + 4:.1f}" text-anchor="middle" '
                    f'font-size="13" fill="currentColor">{_esc(pt.label or pt.id)}</text>')

    lifeline_bot = msg_y(n_m - 1) + 26.0
    for i in range(n_p):
        x = lane_x(i)
        body.append(f'<path class="seq-life" d="M {x:.1f},{header_bot:.1f} L {x:.1f},{lifeline_bot:.1f}" '
                    f'fill="none" stroke="var(--muted)" stroke-width="1" stroke-dasharray="4 4"/>')

    # 激活块（画在消息之前，让箭头压在竖条上）
    for act in p.activations:
        x = x_of[act.participant]
        y0, y1 = msg_y(act.start) - 10.0, msg_y(act.end) + 10.0
        body.append(f'<rect x="{x - 6:.1f}" y="{y0:.1f}" width="12" height="{y1 - y0:.1f}" rx="2" '
                    f'fill="var(--bg)" stroke="currentColor" stroke-width="1"/>')

    # 消息
    for i, msg in enumerate(p.messages):
        y = msg_y(i)
        x1, x2 = x_of[msg.source], x_of[msg.target]
        color = arrow_col[msg.kind]
        dash_attr = f' stroke-dasharray="{dash[msg.style]}"' if dash[msg.style] else ""
        if msg.source == msg.target:
            body.append(f'<path class="seq-self" d="M {x1:.1f},{y:.1f} L {x1 + self_w:.1f},{y:.1f} '
                        f'L {x1 + self_w:.1f},{y + self_h:.1f} L {x1:.1f},{y + self_h:.1f}" '
                        f'fill="none" stroke="{color}" stroke-width="1.5"{dash_attr} '
                        f'marker-end="url(#viz-seq-arrow)"/>')
            lx, anchor = x1 + self_w + 6.0, "start"
        else:
            body.append(f'<path class="seq-msg" d="M {x1:.1f},{y:.1f} L {x2:.1f},{y:.1f}" '
                        f'fill="none" stroke="{color}" stroke-width="1.5"{dash_attr} '
                        f'marker-end="url(#viz-seq-arrow)"/>')
            lx, anchor = (x1 + x2) / 2, "middle"
        if msg.label:
            # 标签在箭头上方 8px（12px 字 → 盒底离箭头还有 ~1px 余量），避免压线
            body.append(f'<text x="{lx:.1f}" y="{y - 8:.1f}" text-anchor="{anchor}" font-size="12" '
                        f'fill="currentColor">{_esc(msg.label)}</text>')

    # 便签
    bottom = lifeline_bot
    for note in p.notes:
        y = note_y(note.after)
        w, h = note_w[id(note)], 24.0
        x = width / 2 if note.participant is None else x_of[note.participant]
        body.append(f'<rect x="{x - w / 2:.1f}" y="{y - h / 2:.1f}" width="{w:.1f}" height="{h:.1f}" '
                    f'rx="4" fill="var(--bg)" stroke="var(--muted)" stroke-width="1"/>')
        body.append(f'<text x="{x:.1f}" y="{y + 4:.1f}" text-anchor="middle" font-size="12" '
                    f'fill="currentColor">{_esc(note.text)}</text>')
        bottom = max(bottom, y + h / 2)

    height = bottom + pad
    head = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width:.0f}" height="{height:.0f}" '
        f'viewBox="0 0 {width:.0f} {height:.0f}">'
        '<defs><marker id="viz-seq-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" '
        'markerHeight="7" orient="auto-start-reverse">'
        '<path d="M 0 1 L 9 5 L 0 9 z" fill="currentColor"/></marker></defs>')

    svg = _finish_svg(head + "".join(body) + "</svg>")
    bounds = check_svg_bounds(svg)
    if bounds:   # 手写坐标的模板要自己保证不越界（越界在 iframe 里是静默裁切）
        raise AssertionError(f"sequence produced out-of-canvas svg: {bounds}")
    return svg


register(Template(
    name="sequence", kind="diagram", media="svg", render=sequence,
    desc="时序图（泳道 + 消息 + 激活块 + 便签）：纯手写 SVG，零第三方依赖",
    demo={"title": "登录时序", "participants": [
        {"id": "u", "label": "用户浏览器"},
        {"id": "gw", "label": "网关"},
        {"id": "auth", "label": "认证服务"},
        {"id": "db", "label": "用户库"},
    ], "messages": [
        {"source": "u", "target": "gw", "label": "POST /login"},
        {"source": "gw", "target": "auth", "label": "校验凭据"},
        {"source": "auth", "target": "db", "label": "SELECT user"},
        {"source": "db", "target": "auth", "label": "用户记录", "style": "dashed", "kind": "muted"},
        {"source": "auth", "target": "gw", "label": "签发 token", "style": "dashed", "kind": "pos"},
        {"source": "gw", "target": "u", "label": "200 OK", "style": "dashed", "kind": "pos"},
    ], "activations": [
        {"participant": "gw", "start": 0, "end": 5},
        {"participant": "auth", "start": 1, "end": 4},
        {"participant": "db", "start": 2, "end": 3},
    ], "notes": [
        {"text": "凭据不落日志", "participant": "auth", "after": 1},
        {"text": "token 有效期 2h", "after": 6},
    ]},
))


# ── 派生量 + demo / schema 漂移检查 ──────────────────────────────────────────

# 验收命令按 `TEMPLATES` 迭代，CLI 的 `--demo` 用它的顺序。
# 顺序 = 注册顺序，**与 import 先后无关**（`registry.by_kind` 按工种分开记）。
TEMPLATES = tuple(t.name for t in _registry.by_kind("diagram"))
DEMOS: dict[str, dict[str, Any]] = {t.name: t.demo for t in _registry.by_kind("diagram")}


def render_demo(name: str, outdir: str | None = None) -> tuple[str, int]:
    """出一个 demo 图，返回 (svg, 字节数)；给了 outdir 就落盘 diagram_{name}.svg。

    demo 数据与渲染器都从注册表取，并且走**同一条**校验路径 ——
    demo 也吃 `ValidationError`，不会出现“demo 出得来图但 schema 已漂移”。
    """
    result = _registry.render(name, _registry.get(name).demo)
    svg = result.payload
    if outdir:
        os.makedirs(outdir, exist_ok=True)
        with open(os.path.join(outdir, f"diagram_{name}.svg"), "w", encoding="utf-8") as fh:
            fh.write(svg)
    return svg, result.bytes


def _dump_schemas() -> int:
    models = _models()
    out = {name: models[name].model_json_schema() for name in TEMPLATES}
    with open(SCHEMAS_PATH, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2, ensure_ascii=False, sort_keys=True)
        fh.write("\n")
    print(f"wrote {SCHEMAS_PATH} ({os.path.getsize(SCHEMAS_PATH)} bytes, {len(out)} templates)")
    return 0


def _check_schemas() -> int:
    models = _models()
    live = {name: models[name].model_json_schema() for name in TEMPLATES}
    with open(SCHEMAS_PATH, encoding="utf-8") as fh:
        disk = json.load(fh)
    bad = [n for n in TEMPLATES
           if json.loads(json.dumps(disk.get(n), sort_keys=True))
           != json.loads(json.dumps(live[n], sort_keys=True))]
    if bad:
        print(f"SCHEMA DRIFT in {bad} —— 跑 `python3 diagrams.py --dump-schemas` 重新生成")
        return 1
    print(f"schemas in sync for {len(TEMPLATES)} templates: {', '.join(TEMPLATES)}")
    return 0


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="示意图模板族")
    ap.add_argument("--dump-schemas", action="store_true")
    ap.add_argument("--check-schemas", action="store_true")
    ap.add_argument("--demo", choices=(*TEMPLATES, "all"))
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    if a.dump_schemas:
        raise SystemExit(_dump_schemas())
    if a.check_schemas:
        raise SystemExit(_check_schemas())
    if a.demo:
        names = list(TEMPLATES) if a.demo == "all" else [a.demo]
        rc = 0
        for n in names:
            try:
                _svg, size = render_demo(n, a.out)
                print(f"{n:15s} {size:7d} bytes inline-svg=yes")
            except Exception as exc:   # 让失败可见（模板自检的一部分）
                rc = 1
                print(f"{n:15s} FAILED: {type(exc).__name__}: {exc}")
        raise SystemExit(rc)
    ap.print_help()
