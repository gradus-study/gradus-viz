#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""contracts.py —— **全部**模板 / 原型的参数契约（pydantic v2）＝ 唯一事实源。

契约单独放一个文件：

  · 服务端 / 文档 / 模型只认 **JSON Schema**（`BaseModel.model_json_schema()`），
    永远不接触 pydantic 类本身；
  · 实现、demo 数据与契约分开改；渲染函数的登记在实现文件里 `register(Template(...))`；
  · 契约文件的 import **零第三方依赖**（pydantic 延迟到 `models()` 里）——
    所以没装 pydantic 的环境也能 `import contracts`，而 `diagrams.schema(name)` 走
    `schemas.json`、根本不经过这里（`tests/test_kit.py` 有专项断言）。

三条不变量：
  ① `extra="forbid"`：拼错的键在**校验期**报错，不被 `.get()` 静默吞掉。
  ② 元素类型**不做强制转换**：`x/y/z/values/size` 是 `list[Any]` —— 这些是交给 Plotly 的
     数据（数值 / 日期串 / 类别名都合法），若写成 `list[float]`，`[1, 2]` 会变成 `[1.0, 2.0]`
     再进产物 JSON（图表 HTML 的 golden hash 会因此变化）。契约管的是**字段名 + 必填 + 默认值**。
  ③ `models()` 结果**只读**：一份模型 dict 被 `lru_cache` 共享（模型构造 ≈8.7ms/次，见下）。
"""
from __future__ import annotations

from functools import lru_cache
from typing import Any, Literal


def _diagram_models() -> dict[str, Any]:
    """示意图模板的参数模型。"""
    from pydantic import BaseModel, ConfigDict, Field, model_validator

    class _Base(BaseModel):
        model_config = ConfigDict(extra="forbid")

    class Element(_Base):
        """一个电路元件。"""
        kind: Literal["resistor", "capacitor", "inductor", "battery",
                      "voltage_source", "current_source", "lamp", "diode",
                      "switch", "ground", "wire", "ammeter", "voltmeter"] = "resistor"
        label: str | None = Field(None, description="元件旁的标签，如 'R1'（支持 schemdraw 的 LaTeX：'$R_1$'）")
        value: str | None = Field(None, description="数值，如 '10 kΩ'、'5 V'（拼到 label 后面）")
        label_loc: Literal["top", "bottom", "left", "right", "auto"] = "auto"
        reverse: bool = Field(False, description="元件符号反向（电池 / 二极管等有极性时用）")

    class ParallelBlock(_Base):
        """一组并联支路：从主路引出、并联、再回到主路。"""
        parallel: list[Element] = Field(..., min_length=2,
                                        description="并联支路：每条一个元件，≥2 条")
        direction: Literal["up", "down"] = Field("down", description="支路往主路的哪一侧引")
        label: str | None = Field(None, description="这一组并联的注释（画在支路外侧）")

    class CircuitParams(_Base):
        circuits: list[Element | ParallelBlock] = Field(
            ..., min_length=1,
            description="沿电流方向排列的元件与并联块；ParallelBlock 与左右邻接元件串联")
        title: str | None = None
        return_line: bool = Field(True, description="画下方的回流线（把回路闭合成矩形）")
        return_dy: float = Field(-1.6, description="回流线的 y 偏移（负值在主路下方）")
        element_span: float = Field(3.0, description="每个元件占的横向跨度（schemdraw 单位）")
        theme: Literal["light", "dark"] = Field("light", description="已废弃：示意图固定为自洽深色主题（背景 #0c0c0c），此参数不影响产物")

    class Force(_Base):
        """一个力箭头。"""
        name: str = Field(..., description="标签，如 'F'、'mg'、'N'、'F_f'")
        angle: float = Field(..., description="与 +x 轴夹角（度，逆时针为正）")
        magnitude: float = Field(1.0, gt=0, description="箭头长度（任意单位，按最大值归一化显示）")
        origin: tuple[float, float] = Field((0.0, 0.0), description="起点 (x, y)")
        color: Literal["pos", "neg", "warn", "series1", "series2", "series3", "none"] = "none"
        dashed: bool = False

    class Obj(_Base):
        """被作用的物体。"""
        shape: Literal["box", "circle"] = "box"
        center: tuple[float, float] = (0.0, 0.0)
        size: float = 1.2
        label: str | None = None

    class ForceParams(_Base):
        title: str | None = None
        objects: list[Obj] = Field(default_factory=list)
        forces: list[Force] = Field(..., min_length=1)
        surface: Literal["none", "ground", "incline"] = "none"
        incline_deg: float = Field(20.0, description="斜面角度（surface='incline' 时）")
        show_axes: bool = False
        axis_labels: tuple[str, str] = ("x", "y")
        show_grid: bool = False
        xlim: tuple[float, float] | None = None
        ylim: tuple[float, float] | None = None
        theme: Literal["light", "dark"] = "light"

    class MoleculeParams(_Base):
        smiles: str = Field(..., description="SMILES，如 'CCO'")
        label: str | None = Field(None, description="分子下方的说明文字")
        width: int = 320
        height: int = 240
        highlight: list[int] = Field(default_factory=list, description="要高亮的原子索引（0 基）")

    class ReactionParams(_Base):
        reactants: list[str] = Field(..., min_length=1, description="反应物 SMILES")
        products: list[str] = Field(..., min_length=1, description="产物 SMILES")
        coefficients: bool = Field(True, description="显示原子数（由 SMILES 算，见 reaction() 的说明）")
        arrow: Literal["->", "=>", "<->"] = "->"
        conditions: str | None = Field(None, description="箭头旁的条件，如 '\\\\Delta'、'cat. Pd'")
        caption: str | None = None
        width_per_mol: int = 220
        height: int = 200

    class FlowNode(_Base):
        id: str
        label: str | None = None
        shape: Literal["box", "ellipse", "diamond", "circle", "note", "folder"] = "box"
        kind: Literal["default", "start", "end", "decision", "data", "store", "warn"] = "default"
        group: str | None = Field(None, description="同 group 的节点会被 dot 聚成一个 cluster")

    class FlowEdge(_Base):
        source: str
        target: str
        label: str | None = None
        style: Literal["solid", "dashed", "dotted", "bold"] = "solid"
        kind: Literal["default", "pos", "neg", "muted"] = "default"

    class FlowParams(_Base):
        nodes: list[FlowNode] = Field(..., min_length=1)
        edges: list[FlowEdge] = Field(default_factory=list)
        title: str | None = None
        direction: Literal["TB", "LR", "BT", "RL"] = "TB"
        theme: Literal["light", "dark"] = "light"

    # ── sequence（时序图）──────────────────────────────────────────────────────
    class Participant(_Base):
        """一个泳道（参与者 / lifeline）。"""
        id: str = Field(..., description="泳道标识（消息里用这个引用）")
        label: str | None = Field(None, description="泳道顶端方框里的显示名，缺省用 id")

    class SeqMessage(_Base):
        """一条消息（带箭头的横向连线）。"""
        source: str = Field(..., description="发出方 participant.id")
        target: str = Field(..., description="接收方 participant.id；与 source 相同 = 自调用")
        label: str | None = Field(None, description="消息文本，如 'POST /login'")
        style: Literal["solid", "dashed", "dotted"] = Field("solid", description="虚线 = 异步 / 返回")
        kind: Literal["default", "pos", "neg", "muted"] = Field(
            "default", description="语义色（只作用于箭头描边，不填色块）")

    class SeqActivation(_Base):
        """激活块：在某个泳道上从 `start` 号消息到 `end` 号消息画一条粗竖条（0 基，含两端）。"""
        participant: str
        start: int = Field(0, ge=0)
        end: int = Field(0, ge=0)

    class SeqNote(_Base):
        """便签：贴在某泳道旁（`participant` 缺省 = 画布中间），位置在第 `after` 号消息之后。"""
        text: str
        participant: str | None = None
        after: int = Field(0, ge=0, description="第几条消息之后（0 = 泳道头部区域）")

    class SequenceParams(_Base):
        """时序图：`participants` 定泳道顺序，`messages` 自上而下逐条画。

        设计口径（与其它 diagram 模板一致）：**坐标全由模板算**，模型只给顺序与文本；
        产物是自洽深色 SVG（背景 #0c0c0c，颜色取 kit/style.py，不依赖宿主），语义色只做箭头描边。
        """
        participants: list[Participant] = Field(..., min_length=1)
        messages: list[SeqMessage] = Field(..., min_length=1)
        activations: list[SeqActivation] = Field(default_factory=list)
        notes: list[SeqNote] = Field(default_factory=list)
        title: str | None = None
        theme: Literal["light", "dark"] = "light"

        @model_validator(mode="after")
        def _check_refs(self) -> "SequenceParams":
            """消息 / 激活块 / 便签引用的泳道必须存在；激活块的区间必须落在消息数内。

            这是“错误从渲染期提前到校验期”最划算的一条：拼错泳道 id 现在报字段级错误，
            而不是等到 SVG 出来才发现少了一条线。
            """
            ids = {p.id for p in self.participants}
            if len(ids) != len(self.participants):
                raise ValueError("participants 里有重复的 id")
            n = len(self.messages)
            for i, msg in enumerate(self.messages):
                for role, ref in (("source", msg.source), ("target", msg.target)):
                    if ref not in ids:
                        raise ValueError(
                            f"messages[{i}].{role}={ref!r} 不在 participants 里（已知：{sorted(ids)}）")
            for i, act in enumerate(self.activations):
                if act.participant not in ids:
                    raise ValueError(f"activations[{i}].participant={act.participant!r} 不在 participants 里")
                if act.start > act.end:
                    raise ValueError(f"activations[{i}] 的 start({act.start}) > end({act.end})")
                if act.end >= n:
                    raise ValueError(f"activations[{i}].end={act.end} 超出消息数 {n}")
            for i, note in enumerate(self.notes):
                if note.participant is not None and note.participant not in ids:
                    raise ValueError(f"notes[{i}].participant={note.participant!r} 不在 participants 里")
                if note.after > n:
                    raise ValueError(f"notes[{i}].after={note.after} 超出消息数 {n}")
            return self

    return {
        "circuit": CircuitParams,
        "force_diagram": ForceParams,
        "molecule": MoleculeParams,
        "reaction": ReactionParams,
        "graphviz_flow": FlowParams,
        "sequence": SequenceParams,
    }


def _chart_models() -> dict[str, Any]:
    """图表原型的参数模型。

    与 `charts.py` 里各自函数签名的**关键字部分逐字一致**：注册表路径是
    `model(**params)` → `fn(**model.model_dump())`，字段名对不上就会 `TypeError`。
    默认值也必须与函数默认值一致（否则“同参数两条路径出不同图”）。

    函数签名尾部的 `**kwargs` 逃生口在校验路径上**不可用**：契约优先 ——
    想加 layout 覆盖就把它写进模型。
    """
    from pydantic import BaseModel, ConfigDict, Field, model_validator

    class _Base(BaseModel):
        model_config = ConfigDict(extra="forbid")

    class LineParams(_Base):
        """折线：`y` 传“数组的数组”= 多条（名字取 `names`）。"""
        x: list[Any]
        y: list[Any] | list[list[Any]]
        names: list[str] | None = None
        title: str | None = None
        xaxis_title: str | None = None
        yaxis_title: str | None = None
        theme: str = Field("system", description="已废弃，固定为系统主题（任意取值被忽略）")
        dash_last: bool = False
        mode: str = "lines+markers"

    class BarParams(_Base):
        """柱状 / 条形（`horizontal=True`）、分组或堆叠（`stacked=True`）。"""
        x: list[Any]
        y: list[Any] | list[list[Any]]
        names: list[str] | None = None
        title: str | None = None
        xaxis_title: str | None = None
        yaxis_title: str | None = None
        horizontal: bool = False
        stacked: bool = False
        theme: str = Field("system", description="已废弃，固定为系统主题（任意取值被忽略）")

    class ScatterParams(_Base):
        """散点（可带气泡大小 / 颜色标量 / 一次趋势线）。"""
        x: list[Any]
        y: list[Any]
        name: str | None = None
        size: list[Any] | None = None
        color: list[Any] | None = None
        colorbar_title: str | None = None
        title: str | None = None
        xaxis_title: str | None = None
        yaxis_title: str | None = None
        theme: str = Field("system", description="已废弃，固定为系统主题（任意取值被忽略）")
        trendline: bool = False

    class AreaParams(_Base):
        """面积图（默认堆叠）。"""
        x: list[Any]
        y: list[Any] | list[list[Any]]
        names: list[str] | None = None
        title: str | None = None
        xaxis_title: str | None = None
        yaxis_title: str | None = None
        stacked: bool = True
        theme: str = Field("system", description="已废弃，固定为系统主题（任意取值被忽略）")

    class HeatmapParams(_Base):
        """热力图。`diverging=True` 时把色标中心钉在 0（相关系数 / 差值类）。"""
        z: list[list[Any]]
        x: list[Any] | None = None
        y: list[Any] | None = None
        title: str | None = None
        xaxis_title: str | None = None
        yaxis_title: str | None = None
        colorbar_title: str | None = None
        colorscale: str | None = None
        diverging: bool = True
        show_values: bool = False
        theme: str = Field("system", description="已废弃，固定为系统主题（任意取值被忽略）")

    class SurfaceParams(_Base):
        """3D 曲面（模板已把 scene 三面背景改成透明）。"""
        z: list[list[Any]]
        x: list[Any] | None = None
        y: list[Any] | None = None
        title: str | None = None
        colorbar_title: str | None = None
        colorscale: str | None = None
        theme: str = Field("system", description="已废弃，固定为系统主题（任意取值被忽略）")

    class SurfaceFuncParams(_Base):
        """3D 函数曲面：给 `z=f(x,y)` 表达式，模板自算网格（R6）。

        动机（R5 E2E 实测）：模型为 surface 手算 z 网格时 thinking 高达 8.3 万字符
        （96–185s 的时延大头）。给表达式让模板用 numpy 算，模型侧只剩一段话。
        """
        expr: str = Field(..., min_length=1,
                          description="z=f(x,y) 的 Python 表达式（numpy 以 `np.` 可用；"
                                      "变量只有 x/y，如 'np.sin(np.sqrt(x**2+y**2))'）")
        x_range: list[float] = Field(default_factory=lambda: [-10.0, 10.0],
                                     min_length=2, max_length=2, description="[min, max]")
        y_range: list[float] = Field(default_factory=lambda: [-10.0, 10.0],
                                     min_length=2, max_length=2, description="[min, max]")
        n: int = Field(41, ge=5, le=201, description="每轴采样点数")
        title: str | None = None
        xaxis_title: str | None = None
        yaxis_title: str | None = None
        zaxis_title: str | None = None
        colorbar_title: str | None = None
        colorscale: str | None = None
        theme: str = Field("system", description="已废弃，固定为系统主题（任意取值被忽略）")

    class GanttTask(_Base):
        """甘特图的一行。`start`/`end` 是 '2026-10-01' 这类字符串或 datetime。"""
        label: str
        start: Any
        end: Any
        category: str = "任务"

    class GanttParams(_Base):
        tasks: list[GanttTask]
        title: str | None = None
        xaxis_title: str | None = None
        theme: str = Field("system", description="已废弃，固定为系统主题（任意取值被忽略）")

    class SankeyLink(_Base):
        """桑基图的一条流：source/target 是 `nodes` 里的**索引**或名称。"""
        source: int | str
        target: int | str
        value: float

    class SankeyParams(_Base):
        nodes: list[str]
        links: list[SankeyLink]
        title: str | None = None
        theme: str = Field("system", description="已废弃，固定为系统主题（任意取值被忽略）")

    class PieParams(_Base):
        """饼图 / 环图（`donut=True`）。"""
        labels: list[Any]
        values: list[Any]
        title: str | None = None
        donut: bool = True
        theme: str = Field("system", description="已废弃，固定为系统主题（任意取值被忽略）")

    class TableParams(_Base):
        """表格（HTML 卡片）。`columns` 缺省 = rows 各键的并集（首次出现顺序）。"""
        rows: list[dict[str, Any]] = Field(..., min_length=1)
        title: str | None = None
        columns: list[str] | None = Field(None, description="显式列顺序/子集；缺省 = rows 键并集")
        theme: str = Field("system", description="已废弃，固定为系统主题（任意取值被忽略）")

    class ComparisonParams(_Base):
        """对比表：items × criteria；`highlight_best=True` 时每列最大数值加语义色描边。"""
        items: list[str] = Field(..., min_length=1)
        criteria: list[str] = Field(..., min_length=1)
        scores: dict[str, dict[str, Any]] = Field(default_factory=dict,
                                                  description="item → {criterion: value}（缺失显示 '—'）")
        title: str | None = None
        highlight_best: bool = True
        theme: str = Field("system", description="已废弃，固定为系统主题（任意取值被忽略）")

    class MetricsParams(_Base):
        """指标卡网格（HTML 卡片）：metrics 的键值 → 卡片。"""
        metrics: dict[str, Any] = Field(..., min_length=1)
        title: str | None = None
        columns: int = Field(3, ge=1, le=6)
        theme: str = Field("system", description="已废弃，固定为系统主题（任意取值被忽略）")

    class TimelineEvent(_Base):
        date: str
        event: str
        details: str | None = None

    class TimelineParams(_Base):
        events: list[TimelineEvent] = Field(..., min_length=1)
        title: str | None = None
        theme: str = Field("system", description="已废弃，固定为系统主题（任意取值被忽略）")

    class TreeEdge(_Base):
        parent: str
        child: str

    class TreeParams(_Base):
        """层级树。`data` = 嵌套 dict，或 `[{parent, child}]` 边列表（自动找根）。"""
        data: dict[str, Any] | list[TreeEdge]
        title: str | None = None
        root_name: str = "Root"
        theme: str = Field("system", description="已废弃，固定为系统主题（任意取值被忽略）")

    class DashboardComponent(_Base):
        """仪表盘里的一个组件：`metrics` / `chart` / `table`，`data` 是**该模板的同名入参**。"""
        type: Literal["metrics", "chart", "table"]
        data: dict[str, Any] = Field(default_factory=dict)
        title: str | None = None

    class DashboardParams(_Base):
        components: list[DashboardComponent] = Field(..., min_length=1)
        title: str | None = None
        layout: Literal["grid", "vertical"] = "vertical"
        theme: str = Field("system", description="已废弃，固定为系统主题（任意取值被忽略）")

    class GaugeParams(_Base):
        """仪表盘指针（Plotly Indicator）。`max_val` 必须 > `min_val`。"""
        value: float
        title: str | None = None
        min_val: float = 0
        max_val: float = 100
        unit: str = ""
        theme: str = Field("system", description="已废弃，固定为系统主题（任意取值被忽略）")

        @model_validator(mode="after")
        def _check_range(self) -> "GaugeParams":
            if self.max_val <= self.min_val:
                raise ValueError("max_val must be greater than min_val")
            return self

    class RadarSeries(_Base):
        name: str
        values: list[Any] = Field(..., min_length=3, description="每个 category 一个值（≥3）")

    class RadarParams(_Base):
        """雷达图（Plotly scatterpolar）。"""
        categories: list[str] = Field(..., min_length=3)
        series: list[RadarSeries] = Field(..., min_length=1)
        title: str | None = None
        theme: str = Field("system", description="已废弃，固定为系统主题（任意取值被忽略）")

    class WaterfallParams(_Base):
        """瀑布图：首项 absolute、末项 total、中间 relative（由本模板推导 measure）。"""
        labels: list[Any] = Field(..., min_length=2)
        values: list[Any] = Field(..., min_length=2)
        title: str | None = None
        theme: str = Field("system", description="已废弃，固定为系统主题（任意取值被忽略）")

    class FunnelParams(_Base):
        stages: list[str] = Field(..., min_length=1)
        values: list[Any] = Field(..., min_length=1)
        title: str | None = None
        theme: str = Field("system", description="已废弃，固定为系统主题（任意取值被忽略）")

    class CandlestickParams(_Base):
        """K 线（OHLC）；五个数组等长。"""
        dates: list[Any] = Field(..., min_length=1)
        open: list[Any] = Field(..., min_length=1)
        high: list[Any] = Field(..., min_length=1)
        low: list[Any] = Field(..., min_length=1)
        close: list[Any] = Field(..., min_length=1)
        title: str | None = None
        theme: str = Field("system", description="已废弃，固定为系统主题（任意取值被忽略）")

    class MultiSeries(_Base):
        name: str
        x: list[Any]
        y: list[Any]

    class MultiChartParams(_Base):
        """多系列图：每个系列自带 x/y（对比 `line` 的共享 x）。"""
        series: list[MultiSeries] = Field(..., min_length=1)
        title: str | None = None
        chart_type: Literal["line", "bar", "scatter"] = "line"
        xaxis_title: str | None = None
        yaxis_title: str | None = None
        theme: str = Field("system", description="已废弃，固定为系统主题（任意取值被忽略）")

    return {
        "line": LineParams,
        "bar": BarParams,
        "scatter": ScatterParams,
        "area": AreaParams,
        "heatmap": HeatmapParams,
        "surface": SurfaceParams,
        "surface_func": SurfaceFuncParams,
        "gantt": GanttParams,
        "sankey": SankeyParams,
        "pie_or_donut": PieParams,
        "table": TableParams,
        "comparison_table": ComparisonParams,
        "metrics_grid": MetricsParams,
        "timeline": TimelineParams,
        "tree": TreeParams,
        "dashboard": DashboardParams,
        "gauge": GaugeParams,
        "radar": RadarParams,
        "waterfall": WaterfallParams,
        "funnel": FunnelParams,
        "candlestick": CandlestickParams,
        "multi_chart": MultiChartParams,
    }


def _embed_models() -> dict[str, Any]:
    """2 个“卡片 / 外部引擎”型模板的参数模型（`embedded.py` 登记，media='html'）。

    与图表模型分开是因为它们的产物**不是** Plotly Figure：mindmap 是 markmap 的
    `type="text/template"` 片段，icn3d 是外部引擎 iframe（L-引擎线）。
    """
    from pydantic import BaseModel, ConfigDict, Field

    class _Base(BaseModel):
        model_config = ConfigDict(extra="forbid")

    class MindmapParams(_Base):
        """markmap 思维导图：`markdown` 用标题/嵌套列表表达层级。"""
        markdown: str = Field(..., min_length=1)
        title: str | None = None
        theme: Literal["light", "dark"] = "dark"

    class Icn3dParams(_Base):
        """iCn3D 3D 结构查看器（NIH）：query_type 决定 URL 参数。"""
        query: str = Field(..., min_length=1)
        query_type: Literal["name", "pdbid", "afid", "cid"] = "name"
        title: str | None = None

    return {"mindmap": MindmapParams, "icn3d": Icn3dParams}

@lru_cache(maxsize=1)
def models() -> dict[str, Any]:
    """全部模板 / 原型的模型。**只有这里依赖 pydantic，且必须缓存。**

    构造全部类约 **8.7 ms/次**；`/chart/run` 是每请求路径，不缓存等于每次渲染都重建全部类。
    返回值**只读**：调用方只 `model(name)` / `[name](...)` 取用，不得就地改。
    """
    return {**_diagram_models(), **_chart_models(), **_embed_models()}


def model(name: str) -> Any:
    """取单个模型类（不需要时不用 —— 消费者要的是 `model_json_schema()` 出来的 JSON）。"""
    try:
        return models()[name]
    except KeyError:
        raise KeyError(f"unknown template {name!r}; known: {', '.join(sorted(models()))}") from None


def validate(name: str, params: dict[str, Any] | None) -> Any:
    """用 pydantic 校验参数，返回模型实例（不合 schema 直接抛 ValidationError）。"""
    return model(name)(**(params or {}))
