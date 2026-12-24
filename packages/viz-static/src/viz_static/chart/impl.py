"""chart 通道实现 —— P 线的渲染与自检（`kit/` 是唯一的模板来源）。

分工：
- 本模块**只做**“给模板名 + 参数 → 出产物 → 落作业目录 → 跑 PFAST → 组卡片”；
- “选哪个模板”由 `render/template_router.py` 决定（模型看不到模板清单）；
- 产物**必须落到调用方给的 `<jobid>`**（作业目录由调用方建好，服务端只复用）。

三个不变量：
1. **参数不合 schema → 400 + 字段路径**，不是 500（`kit.registry.render` 的承诺，这里翻译成结构化错误）；
2. **审计失败 = HTTP 200 + `ok=false`**；
3. **卡片产物自包含**（`card.compose` 保证），因为宿主拿不到 `<jobid>/` 工作目录。

kit 的导入方式：kit 是**扁平模块**（`import registry` / `import charts`），不是包 —— 所以这里
把 `VIZ_KIT_DIR`（缺省为包内 `viz_static/kit`）插进 `sys.path`。
"""

from __future__ import annotations

import functools
import json
import os
import time
from pathlib import Path
from typing import Any, Mapping

from viz_static import card as card_mod
from viz_static.chart import pfast as pfast_mod
from viz_static.chart.sanitize import SchemaSanitizer, deref as _deref  # noqa: F401
from viz_static.render.params_errors import ParamsErrorSummary
from viz_static.public_refs import PlotlyReferenceRewriter
from viz_static.publish import PublicAssetError
from viz_core.deps import Deps

# ── kit 装载（扁平模块 → sys.path 注入）───────────────────────────────────────

_KIT: Any = None
_KIT_DIR: str = ""
_CATALOG_CACHE: list[dict[str, Any]] | None = None

# Runtime kit lives beside this package: ``src/viz_static/kit``.  VIZ_KIT_DIR
# still overrides it for deployments that mount the flat kit modules elsewhere.
_DEFAULT_KIT_DIR = str(Path(__file__).resolve().parents[1] / "kit")


def kit_dir(env: Mapping[str, str] | None = None) -> str:
    e = os.environ if env is None else env
    return (e.get("VIZ_KIT_DIR") or _DEFAULT_KIT_DIR).strip() or _DEFAULT_KIT_DIR


def kit() -> Any:
    """import 并返回 kit 的 `registry` 模块（幂等）。import 失败在调用期抛出，不是启动期。"""
    global _KIT, _KIT_DIR
    if _KIT is not None:
        return _KIT
    path = kit_dir()
    if path not in os.sys.path:
        os.sys.path.insert(0, path)
    import registry as _registry  # type: ignore  # noqa: PLC0415  （刻意延迟：启动不依赖 kit）

    _registry.SvgAuditError  # noqa: B018  缺名时在加载处立刻报错，不留到 except 子句里
    _KIT_DIR = path
    _KIT = _registry
    return _KIT


def catalog(force: bool = False) -> list[dict[str, Any]]:
    """全部模板的 `{name, kind, media, desc, schema}`（发现模式 / 路由 / 诊断共用）。

    ⚠ **带缓存**：`kit.catalog()` 会为 30 个模板各生成一次 `model_json_schema()`（纯 CPU），
    而一次渲染里 `candidates` / `_kind_of` / `diagnostics` 都要用 —— 不缓存就是每次重算。
    模板集在进程生命周期内不变（进了镜像），所以缓存是安全的。
    """
    global _CATALOG_CACHE
    if _CATALOG_CACHE is None or force:
        _CATALOG_CACHE = kit().catalog()
    return _CATALOG_CACHE


def kind_map() -> dict[str, str]:
    return {str(entry["name"]): str(entry["kind"]) for entry in catalog()}


def template_names() -> list[str]:
    return [str(c["name"]) for c in catalog()]


# ── kind / channel 映射（模板路由与兜底回落都要用）────────────────────────────

# 通道表：通道名的**唯一**来源。一行 = (jev 通道, kit 的 kind 元组, 兜底模板)。
# 行顺序就是对外顺序（`StaticProvider.channels` → `/capabilities`、`/chart/templates`），
# 改顺序等于改输出。engine 对应 kit 的 embed 类；兜底模板用于 jev 给的模板与 data
# 形状冲突、或路由不确定时。
STATIC_CHANNELS: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("chart", ("chart",), "line"),
    ("diagram", ("diagram",), "graphviz_flow"),
    ("engine", ("embed",), "mindmap"),
)
# 下面三个名字是既有调用方的公开常量，值/类型/顺序与表一一对应，保留原名
# （provider.py 的 CHANNEL_KINDS 也从同一张表派生）。
# kit 的 `kind` → jev 的通道名（供“通道默认模板”用）
KIND_CHANNEL = {kind: channel for channel, kinds, _ in STATIC_CHANNELS for kind in kinds}
# 通道 → 兜底模板
CHANNEL_DEFAULT = {channel: default for channel, _, default in STATIC_CHANNELS}
# P 线服务的通道，顺序即对外顺序
P_LINE_CHANNELS = tuple(channel for channel, _, _ in STATIC_CHANNELS)

# 模板 → `what` 里的关键词提示（**确定性预筛**：命中越多的越靠前）。
# 这是“模型不知道模板名”与“必须选对模板”之间的桥：模型自然会说“折线图 / 时序图 / 电路图”。
#
# ⚠ 分两档，权重不同（“用折线图对比三年营收”应当先选折线图，而不是对比常用的柱状图）：
#   · **图型名（强，+5）**：模型直接说了图型名时，它就是最强信号（"折线图" ≫ "对比"）；
#   · **语境词（弱，+1）**：描述用途的词（对比 / 趋势 / 占比）只作辅助，不能压过图型名。
TEMPLATE_HINTS: dict[str, tuple[str, ...]] = {          # 强：图型名
    "line": ("折线", "曲线图", "line chart"),
    "bar": ("柱状", "条形", "柱形", "bar chart", "column chart"),
    "scatter": ("散点", "scatter"),
    "area": ("面积图", "area chart"),
    "heatmap": ("热力", "热图", "相关矩阵", "heatmap"),
    "surface": ("三维曲面", "3d 曲面", "3d曲面", "曲面图", "surface",
                # “三维归一化方向图曲面”里 "三维曲面"/"曲面图" 都不是连续子串，
                # 所以把“方向图”（天线/电磁语境里对 3D 曲面的强图型指称）和单独的
                # “曲面”也列进强档。
                "曲面", "方向图", "辐射方向图", "radiation pattern"),
    "surface_func": ("函数曲面", "3d 函数", "三维函数", "曲面方程", "surface function"),
    "gantt": ("甘特", "gantt"),
    "sankey": ("桑基", "sankey"),
    "pie_or_donut": ("饼图", "环图", "饼状图", "pie chart", "donut"),
    "table": ("表格", "数据表", "table"),
    "comparison_table": ("对比表", "比较表", "comparison table"),
    "metrics_grid": ("指标卡", "kpi", "metrics"),
    "timeline": ("时间线", "里程碑", "timeline"),
    "tree": ("树形", "树状", "目录树", "组织结构图", "tree"),
    "dashboard": ("仪表盘", "看板", "dashboard"),
    "gauge": ("仪表盘指针", "仪表图", "达成率", "gauge"),
    "radar": ("雷达图", "radar"),
    "waterfall": ("瀑布图", "waterfall"),
    "funnel": ("漏斗", "funnel"),
    "candlestick": ("k线", "K线", "蜡烛图", "candlestick"),
    "multi_chart": ("组合图", "多子图", "multi chart"),
    "circuit": ("电路图", "电路原理", "串联", "并联", "circuit"),
    "force_diagram": ("受力分析", "受力图", "矢量图", "force diagram"),
    "molecule": ("结构式", "分子结构", "smiles", "molecule"),
    "reaction": ("反应式", "化学方程式", "反应方程", "reaction"),
    "graphviz_flow": ("流程图", "流程", "依赖图", "拓扑图", "状态机", "框图", "flowchart"),
    "sequence": ("时序图", "时序", "泳道", "交互序列", "消息序列", "sequence", "lifeline"),
    "mindmap": ("脑图", "思维导图", "mindmap"),
    "icn3d": ("3d 分子", "三维分子", "蛋白结构", "icn3d"),
}

# 弱：语境词（描述用途，不指定图型）。只作同分时的辅助，**不能压过图型名**。
TEMPLATE_CONTEXT: dict[str, tuple[str, ...]] = {
    "line": ("趋势", "走势", "随时间", "变化"),
    "bar": ("对比", "排行", "比较"),
    "scatter": ("相关性", "分布关系"),
    "area": ("累积", "堆叠"),
    "heatmap": ("矩阵", "相关性矩阵"),
    "surface": ("辐射", "波瓣", "主瓣", "旁瓣", "天线", "增益"),   # 电磁/天线语境词
    "surface_func": ("数学函数", "函数图像"),
    "pie_or_donut": ("占比", "份额", "构成"),
    "gantt": ("排期", "工期", "项目计划"),
    "sankey": ("流向", "能量流", "流转"),
    "timeline": ("大事记", "演进"),
    "funnel": ("转化率", "转化"),
    "candlestick": ("股价", "行情"),
    "waterfall": ("增减", "归因"),
    "gauge": ("进度", "完成度"),
    "radar": ("多维对比", "能力对比"),
    "table": ("清单", "列表"),
    "comparison_table": ("优缺点", "方案对比"),
    "tree": ("层级", "分类结构"),
    "graphviz_flow": ("步骤", "链路", "依赖"),
    "sequence": ("往返", "交互过程", "调用过程"),
    "circuit": ("电阻", "电容"),
    "force_diagram": ("受力",),
    "molecule": ("分子式",),
    "reaction": ("化学",),
    "mindmap": ("概念树", "知识结构"),
}

_STRONG_W = 5
_WEAK_W = 1


def _shape_keys(data: Any) -> set[str]:
    """模型给的 `data` 里出现过的键（JSON object 的顶层键；数组/标量给空集）。"""
    if isinstance(data, Mapping):
        return {str(k) for k in data}
    return set()


def strong_matches(what: str) -> list[str]:
    """**只按图型名（强档）**命中的模板，按名字长度降序（更具体的胜出）。

    用途与 `candidates` 不同：这是“**用户点名了图型**”的判据（`render/impl.py` 用它决定
    要不要推翻 jev 的通道判断）。所以它：
      · 不看语境词（`对比` / `趋势` 这些不足以推翻通道判断）；
      · 不做 `data` 形状加成（有没有 data 不影响“用户说了什么图型”）。

    用户点名图型时，点名优先于通道分类的结果。
    """
    text = (what or "").lower()
    scored: list[tuple[int, str]] = []
    for name, kws in TEMPLATE_HINTS.items():
        best = max((len(kw) for kw in kws if kw.lower() in text), default=0)
        if best:
            scored.append((best, name))
    scored.sort(key=lambda kv: (-kv[0], kv[1]))   # 命中词更长（更具体）的胜出；同长按名字
    return [name for _length, name in scored]


def candidates(what: str, data: Any = None, limit: int = 8) -> list[str]:
    """**确定性预筛**：按 `what` 关键词命中（强/弱两档）+ `data` 形状兼容性给候选模板排序。

    为什么要有这一层（而不是直接把 30 个模板丢给 jev 选）：
      · 30 个候选的单选问题会拉低 jev 判准率（降幅【待补】）；
      · 大部分时候模型的话里已经有“折线图 / 时序图”这类**图型名**，命中是确定性的、零成本；
      · 预筛**不替代** jev：命中唯一就直接用，命中多个/零个才去问 jev（见 `render/impl.py`）。
    """
    text = (what or "").lower()
    keys = _shape_keys(data)
    scored: list[tuple[int, str]] = []
    for entry in catalog():
        name = str(entry["name"])
        score = 0
        for kw in TEMPLATE_HINTS.get(name, ()):       # 强档：图型名
            if kw.lower() in text:
                score += _STRONG_W
        for kw in TEMPLATE_CONTEXT.get(name, ()):     # 弱档：语境词
            if kw.lower() in text:
                score += _WEAK_W
        if score and keys:                            # 形状兼容加成（有 data 时才判）
            props = set(((entry.get("schema") or {}).get("properties") or {}).keys())
            required = set(((entry.get("schema") or {}).get("required") or []))
            if required and required <= keys:
                score += 2
            elif props & keys:
                score += 1
            elif required - keys:
                score -= 2                            # 连必填都缺 ⇒ 明显不匹配
        if score > 0:
            scored.append((score, name))
    # 排序：分数降序；同分时**图型名更长的优先**（"折线图" vs "折线" 这类更具体的胜出），
    # 再同则按名字（稳定、可复现）。
    def _best_hit(n: str) -> int:
        return max((len(kw) for kw in TEMPLATE_HINTS.get(n, ()) if kw.lower() in text), default=0)

    scored.sort(key=lambda kv: (-kv[0], -_best_hit(kv[1]), kv[1]))
    return [n for _s, n in scored[:limit]]


def _sanitize(value: Any, schema: Any, path: str, adjusted: list[str],
              root: Mapping[str, Any]) -> Any:
    """**按 JSON Schema 净化模型给的语义值**（递归，实现见 `chart/sanitize.py`）。

    为什么必须有这一层：模型**看不到模板契约**，会按常识发明字段名、枚举值与嵌套形状，
    而契约是 `extra="forbid"` + 严格字面量 ⇒ 一次“善意的不精确”就是一次 400。
    净化只做能**无损猜回意图**的事；**必填**字段一律不猜。
    """
    return SchemaSanitizer(root, adjusted).run(value, schema, path)


def fit_params(name: str, data: Any, params: Any = None) -> tuple[dict[str, Any], list[str]]:
    """把**模型给的语义 `data`** 按模板 schema 净化成可用参数。返回 `(params, adjusted)`。

    契约边界：
      · `data`（语义输入）→ **宽松**：按 schema 净化（丢弃多余键 / 修形状 / 让默认值生效）；
      · `params`（调试面显式入参）→ **严格**：原样交给 `extra="forbid"`，写错就该报错。
    必填缺失**不在这里补**：调用方拿 schema 的 `required` 给模型一句"还缺哪些键"的中文提示。
    """
    schema = catalog_schema(name)
    adjusted: list[str] = []
    cleaned = _sanitize(data if isinstance(data, Mapping) else {}, schema, "data", adjusted, schema)
    merged: dict[str, Any] = dict(cleaned) if isinstance(cleaned, Mapping) else {}
    if isinstance(params, Mapping):
        merged.update(params)          # 显式入参：不净化（严格）
    return merged, adjusted


def catalog_schema(name: str) -> dict[str, Any]:
    for entry in catalog():
        if str(entry["name"]) == name:
            return dict(entry.get("schema") or {})
    return {}


def _nested_missing(schema: Mapping[str, Any], params: Mapping[str, Any]) -> list[str]:
    """下钻一层嵌套必填：数组元素对象 / $ref 内联对象的 required。

    只查顶层会放行 `forces` 在场、而 `ForceParams.forces[].name/angle` 缺失的参数，
    结果是 pydantic ValidationError（invalid_params），模型拿到英文堆栈修不动。
    这里报出 `forces[0].name` 这样的**路径**，进模型可照做的提示。
    """
    out: list[str] = []
    defs = schema.get("$defs") or {}
    props = schema.get("properties") or {}
    for key, val in params.items():
        prop = props.get(key)
        if not isinstance(prop, Mapping):
            continue
        sub: Mapping[str, Any] | None = None
        items = prop.get("items")
        if isinstance(val, list) and isinstance(items, Mapping):
            ref = str(items.get("$ref") or "")
            if ref:
                sub = defs.get(ref.rsplit("/", 1)[-1])  # type: ignore[arg-type]
            elif isinstance(items.get("properties"), Mapping):
                sub = items                              # type: ignore[assignment]
        elif isinstance(val, Mapping):
            ref = str(prop.get("$ref") or "")
            if ref:
                sub = defs.get(ref.rsplit("/", 1)[-1])  # type: ignore[arg-type]
        if not isinstance(sub, Mapping):
            continue
        for rk in sub.get("required") or []:
            if isinstance(val, list):
                for i, item in enumerate(val):
                    if isinstance(item, Mapping) and rk not in item:
                        out.append("%s[%d].%s" % (key, i, rk))
            elif rk not in val:
                out.append("%s.%s" % (key, rk))
    return out


def missing_required(name: str, params: Mapping[str, Any]) -> list[str]:
    """还缺哪些必填键（给模型一句可照做的中文提示；含嵌套路径如 `forces[0].name`）。"""
    schema = catalog_schema(name) or {}
    required = list(schema.get("required") or [])
    top = [k for k in required if k not in params]
    return top + _nested_missing(schema, params)


def default_for(channel: str) -> str:
    return CHANNEL_DEFAULT.get(channel, "line")


# ── PFAST + 落盘 ──────────────────────────────────────────────────────────────


def _write_text(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _public_refs_failure(jobid: str, name: str, exc: Exception, t0: float) -> dict[str, Any]:
    """The Plotly CDN reference could not be rewritten to the public file: a finding, not a pass."""
    detail = str(exc)
    return {"ok": False, "jobid": jobid, "name": name, "kind": "",
            "message": f"公共文件改写失败：{detail[:1500]}",
            "problems": [{"kind": "plotly_rewrite", "detail": detail}],
            "findings": [{"code": "static.public.plotly_rewrite", "message": detail}],
            "seconds": round(time.time() - t0, 1)}


def _params_invalid(jobid: str, name: str, exc: Any, t0: float) -> dict[str, Any]:
    """pydantic 校验失败 → 结构化 finding `static.params_invalid` + 短的字段级清单。

    消息不含 pydantic 原文、URL 与输入值；`param_errors` 给修复回合用（最多 8 项）。
    """
    summary = ParamsErrorSummary(exc.errors())
    message = summary.message(name)
    return {"ok": False, "jobid": jobid, "name": name, "kind": "",
            "invalid_params": True, "error": "params_invalid", "message": message,
            "findings": [{"code": "static.params_invalid", "message": message}],
            "param_errors": summary.items(8),
            "seconds": round(time.time() - t0, 1)}


def render_to_job(
    deps: Deps,
    *,
    jobid: str,
    name: str,
    params: dict[str, Any] | None = None,
    variant: str | None = None,
    theme: str | None = None,
    height: int = 560,
    summary: str = "",
    expect: dict[str, Any] | None = None,
    write_card: bool = True,
) -> dict[str, Any]:
    """同步部分：渲染 → 落盘 → PFAST → 组卡。**永不抛未预料异常**（调用方包 gate）。

    返回 `{ok, jobid, name, media, bytes, sz, title, pfast, problems, message?}`（**无产物内容**：
    产物代码不进模型上下文）。
    """
    t0 = time.time()
    reg = kit()
    svg_audit_error = reg.SvgAuditError
    job = deps.jobs.resolve(jobid, create=True)

    try:
        result = reg.render(name, params or {}, variant=variant, theme=theme, height=height)
    except KeyError as exc:                      # 模板名不认识
        return {"ok": False, "jobid": jobid, "name": name, "kind": "",
                "message": f"未知模板：{exc}", "seconds": round(time.time() - t0, 1)}
    except svg_audit_error as exc:             # 结构化的 kit 审计失败 → kit.<kind>
        items = list(exc.items)
        return {"ok": False, "jobid": jobid, "name": name, "kind": "",
                "message": f"AssertionError: {str(exc)[:1500]}",
                "problems": items, "findings": pfast_mod.kit_findings(items),
                "seconds": round(time.time() - t0, 1)}
    except Exception as exc:                     # noqa: BLE001 —— ValidationError 也走这里
        kind = type(exc).__name__
        if kind == "ValidationError":
            return _params_invalid(jobid, name, exc, t0)
        return {"ok": False, "jobid": jobid, "name": name, "kind": "", "invalid_params": False,
                "message": f"{kind}: {str(exc)[:1500]}", "seconds": round(time.time() - t0, 1)}

    media = str(result.media)
    payload = str(result.payload)
    if media == "html":
        try:
            payload = PlotlyReferenceRewriter().rewrite(payload)
        except PublicAssetError as exc:
            return _public_refs_failure(jobid, name, exc, t0)
    title = ""
    if isinstance(params, Mapping):
        title = str(params.get("title") or "")

    # 落盘：产物 + PFAST 快照（排障看这两个文件）
    ext = {"svg": "svg", "html": "html", "text": "txt"}.get(media, "txt")
    _write_text(job / f"payload.{ext}", payload)

    pfast = pfast_mod.check(media, payload, expect=expect, template=name)
    _write_text(job / "manifest.json",
                json.dumps({"name": name, "media": media, "variant": variant, "theme": theme,
                            "title": title, "summary": summary,
                            "pfast": pfast, "expect": expect or {}},
                           ensure_ascii=False, indent=2))

    if write_card and media in ("svg", "html"):
        _write_text(job / "card.html", card_mod.compose(media, payload, title=title, summary=summary))

    return {
        "ok": bool(pfast["ok"]),
        "jobid": jobid,
        "name": name,
        "kind": str(result.kind),
        "media": media,
        "bytes": int(result.bytes),
        "sz": pfast["sz"],
        "title": title,
        "pfast": pfast,
        "problems": pfast["problems"],
        "findings": pfast_mod.kit_findings(pfast["problems"], "static.pfast"),
        "seconds": round(time.time() - t0, 1),
    }


# ── 逃逸口：`plot.py` 代码执行（**默认关闭**）─────────────────────────────────

_ESCAPE_DEFAULT_TIMEOUT_S = 120


async def run_code(
    deps: Deps,
    *,
    jobid: str,
    plot_py: str,
    expect: dict[str, Any] | None = None,
    timeout_s: int | None = None,
) -> dict[str, Any]:
    """**逃逸口**：把模型给的 `plot.py` 跑起来。

    为什么保留：模板族覆盖不到的图（自定义布局、特殊变换）必须还有这条路。但**默认关闭**：
    主路径只走模板，代码执行是旁路 —— 少一条“模型写代码”的路，就少一类不可控面。

    约定：
      · 脚本自己写 `out.html`（`include_plotlyjs='cdn'`，显式高度；服务端后处理把 CDN 标签改成公共文件）；
      · 脚本自己 `print` 一份 manifest JSON（每 trace 的 name/n/xmin/xmax）——作为 `expect` 的比对源；
      · 退出后由**服务端**跑 PFAST。
    """
    import sys

    from viz_core.proc import run_process

    t0 = time.time()
    job = deps.jobs.resolve(jobid, create=True)
    src = (plot_py or "").strip()
    if not src:
        return {"ok": False, "jobid": jobid, "message": "逃逸口需要 plot_py（自包含 plotly 源码）"}
    if "out.html" not in src:
        return {"ok": False, "jobid": jobid,
                "message": "plot.py 必须写出 out.html（`open(OUT,'w')` / `include_plotlyjs='cdn'`）"}

    script = job / "plot.py"
    _write_text(script, src)
    env = dict(os.environ)
    env["VIZ_JOB_DIR"] = str(job)
    env["PYTHONUNBUFFERED"] = "1"

    with_run = int(timeout_s or _ESCAPE_DEFAULT_TIMEOUT_S)
    # ⚠ `run_blocking(fn, *args)` 只收位置参数 ⇒ 用 partial 绑关键字
    res = await deps.gate.run_blocking(functools.partial(
        run_process, [sys.executable, "plot.py"], cwd=job,
        timeout_s=with_run, env=env, mem_limit_mb=None))

    out_file = job / "out.html"
    if res.exit_code != 0 or not out_file.is_file():
        return {
            "ok": False, "jobid": jobid, "exit_code": res.exit_code,
            "timed_out": bool(res.timed_out),
            "stdout": res.stdout[-2000:], "stderr": res.stderr[-2000:],
            "message": "plot.py 执行失败" + ("（超时）" if res.timed_out else ""),
            "seconds": round(time.time() - t0, 1),
        }

    payload = out_file.read_text(encoding="utf-8", errors="replace")
    try:
        payload = PlotlyReferenceRewriter().rewrite(payload)
    except PublicAssetError as exc:
        return _public_refs_failure(jobid, "plot_py", exc, t0)
    _write_text(job / "payload.html", payload)
    pfast = pfast_mod.check("html", payload, expect=expect, template="plot_py")
    _write_text(job / "manifest.json",
                json.dumps({"name": "plot_py", "media": "html", "escape": True,
                            "pfast": pfast, "expect": expect or {},
                            "stdout": res.stdout[-4000:]},
                           ensure_ascii=False, indent=2))
    _write_text(job / "card.html", card_mod.compose("html", payload, title="", summary=""))
    return {
        "ok": bool(pfast["ok"]), "jobid": jobid, "name": "plot_py", "kind": "chart",
        "media": "html", "bytes": len(payload.encode()), "sz": pfast["sz"],
        "pfast": pfast, "problems": pfast["problems"],
        "findings": pfast_mod.kit_findings(pfast["problems"], "static.pfast"),
        "stdout_tail": res.stdout[-600:],
        "seconds": round(time.time() - t0, 1),
    }


# ── 诊断 ──────────────────────────────────────────────────────────────────────


def diagnostics(deps: Deps | None = None) -> dict[str, Any]:
    """`GET /` 的片段：kit 目录 / 模板数 / 默认主题（**不报密钥**）。"""
    try:
        entries = catalog()
    except Exception as exc:  # noqa: BLE001 —— 诊断不中断
        return {"chart": {"kit_dir": kit_dir(), "loaded": False,
                          "error": f"{type(exc).__name__}: {exc}"[:200]}}
    by_kind: dict[str, int] = {}
    for entry in entries:
        by_kind[str(entry["kind"])] = by_kind.get(str(entry["kind"]), 0) + 1
    return {"chart": {"kit_dir": _KIT_DIR or kit_dir(), "loaded": True,
                      "templates": len(entries), "by_kind": by_kind,
                      "escape_hatch_default": "off"}}


__all__ = [
    "catalog", "template_names", "candidates", "strong_matches", "default_for", "kit", "kit_dir",
    "render_to_job", "run_code", "diagnostics", "KIND_CHANNEL", "CHANNEL_DEFAULT",
    "TEMPLATE_HINTS", "TEMPLATE_CONTEXT", "pfast_mod",
    "STATIC_CHANNELS", "P_LINE_CHANNELS",
]
