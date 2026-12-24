#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""registry.py —— 模板 / 原型的**唯一注册表**（`/chart/run`、文档、两个 CLI 都从这里取）。

`/chart/run` 要的“名字 → 渲染器 + 参数契约”、`TEMPLATES`、demo 名单、`--list` 都由它派生，
新增一个模板只登记一次。

**显式登记，不做 import 期装饰器魔法，也不做 pkgutil 自动发现**：
服务端要能**不触发副作用地枚举**模板，而且条目的顺序是 CLI 输出的一部分
（`charts.py --list` 的字符串、`TEMPLATES` 的顺序），显式 `register(Template(...))` 才可审计。

三件事在这里定死：
  ① `Template.model()` **延迟解析**契约类 ⇒ 本模块 + `diagrams.py` + `charts.py` 的 import
     **零第三方依赖**（宿主没装 pydantic/plotly 也能 `import registry` 看目录）；
  ② `render()` 是唯一执行入口：`params → 校验 → 渲染 → 交付`，**校验失败抛 ValidationError，不是 500**；
  ③ `catalog()` 只给 JSON Schema，不把 pydantic 类泄漏给消费者。
"""
from __future__ import annotations
import importlib
import os
import sys
from dataclasses import dataclass, field
from typing import Any, Callable, Literal


class SvgAuditError(AssertionError):
    """Unclean svg from a template; ``items`` = [{kind, objects, ratio, detail}]."""

    def __init__(self, items: list[dict[str, Any]]) -> None:
        super().__init__(f"template produced unclean svg: {items}")
        self.items = items

Kind = Literal["diagram", "chart", "embed"]
Media = Literal["svg", "html", "text"]
_CHART_ORDER: list[str] = []      # 图表原型的登记顺序（`--list` 输出与它一致）


@dataclass(frozen=True)
class Variant:
    """同一份 schema 的**另一种交付形态**（如 `reaction` 的 `katex` 文本）。

    变体继承同一份参数契约（`ReactionParams`），拼错的键照样在校验期报错，不会被静默吞掉。
    """
    media: Media
    render: Callable[[Any], Any]


@dataclass(frozen=True)
class Template:
    """一个模板 / 图表原型。

    `render` 收的是**已校验的契约模型实例**（`contracts.validate` 的产物），返回
    `svg: str`（`media="svg"`）/ `go.Figure`（`media="html"`）/ 文本（`media="text"`）。
    """
    name: str
    kind: Kind
    media: Media
    render: Callable[[Any], Any]
    demo: dict[str, Any] = field(default_factory=dict)
    desc: str = ""
    demo_theme: str = "system"         # 只为 chart 的 demo 产物服务（write_html 的 theme）
    variants: dict[str, Variant] = field(default_factory=dict)

    def model(self) -> Any:
        """契约模型类。**延迟解析**：`contracts` 会把 pydantic 的 import 压到 `models()` 里。"""
        from contracts import model as _contract
        return _contract(self.name)

    def json_schema(self) -> dict[str, Any]:
        return self.model().model_json_schema()


REGISTRY: dict[str, Template] = {}


def register(t: Template) -> Template:
    """登记一个模板（重名直接报错 —— 静默覆盖会让“新增模板只改一处”的收益归零）。"""
    if t.name in REGISTRY:
        raise ValueError(f"duplicate template {t.name!r}")
    REGISTRY[t.name] = t
    if t.kind == "chart":
        _CHART_ORDER.append(t.name)
    return t


def get(name: str) -> Template:
    """按名字取条目。**首次 miss 时补一次 `_ensure_loaded`** —— 否则
    `registry.render("line", …)` 这种“只 import registry”的调用（`/chart/run` 的形状）
    会因为 `charts.py` 还没被 import 而报“unknown template”。
    命中时零开销；真的不认识的名字仍抛 KeyError，并把已知名单带上。
    """
    tpl = REGISTRY.get(name)
    if tpl is None:
        _ensure_loaded_all()
        tpl = REGISTRY.get(name)
    if tpl is None:
        raise KeyError(f"unknown template {name!r}; known: {', '.join(sorted(REGISTRY))}")
    return tpl


def _ensure_loaded_all() -> None:
    """三个实现模块都确保 import 过（给“按名字取”的路径用）。"""
    _ensure_loaded("diagram")
    _ensure_loaded("chart")
    _ensure_loaded("embed")


def by_kind(kind: Kind) -> list[Template]:
    """按登记顺序返回某一类。**与 import 顺序无关**：先 import `charts` 也不会打乱 `TEMPLATES`。
    `chart` 用 `_CHART_ORDER`（它自己的登记顺序）；`diagram` / `embed` 用注册表插入顺序即可。"""
    _ensure_loaded(kind)
    order = _CHART_ORDER if kind == "chart" else [n for n in REGISTRY if REGISTRY[n].kind == kind]
    return [REGISTRY[n] for n in order]


def catalog() -> list[dict[str, Any]]:
    """`[{name, kind, media, desc, schema, variants}]` —— `/route`、skill 文档、`/chart/run` 的取用口。

    `schema` 一律是 **JSON Schema**（`model_json_schema()`），不暴露 pydantic 类。
    """
    out: list[dict[str, Any]] = []
    for t in by_kind("diagram") + by_kind("chart") + by_kind("embed"):
        out.append({
            "name": t.name,
            "kind": t.kind,
            "media": t.media,
            "desc": t.desc,
            "schema": t.json_schema(),
            "variants": {k: v.media for k, v in t.variants.items()},
        })
    return out


@dataclass(frozen=True)
class RenderResult:
    """一次渲染的产物。`payload` 是 svg 字符串 / HTML 字符串 / 文本。"""
    name: str
    kind: Kind
    media: Media
    payload: str
    bytes: int
    problems: list[dict[str, Any]] = field(default_factory=list)


def _ensure_loaded(kind: Kind) -> None:
    """把该类模板的**实现模块** import 进来（它自己 `register(...)` 自己的条目）。

    这一步**只为“枚举”服务**：两个模块的模块级 import 全是 stdlib，所以没有第三方副作用
    （pydantic / plotly / schemdraw … 都还在函数里）。已 import 过就是 no-op。

    ⚠ 两个坑都处理了：
      ① `diagrams.py` 在**自己 import 期间**调到这里时，`sys.modules` 里是半初始化的模块
         —— 直接返回即可（不重入）；
      ② 以**脚本身份**运行时（`python3 diagrams.py --demo`），模块名是 `__main__`、`sys.modules`
         里没有 `diagrams`，`import diagrams` 会把同一个文件**再执行一遍**（模板重复登记、
         当场 `ValueError`）—— 所以先认领：把 `__main__` 登记成同名模块。
    """
    mod = {"chart": "charts", "embed": "embedded"}.get(kind, "diagrams")
    if mod in sys.modules:
        return
    main_file = getattr(sys.modules.get("__main__"), "__file__", "") or ""
    if os.path.basename(main_file) == f"{mod}.py":
        sys.modules[mod] = sys.modules["__main__"]
        return
    importlib.import_module(mod)


def kw_render(fn: Callable[..., Any]) -> Callable[[Any], Any]:
    """把 `fn(a, b, *, c=...)` 适配成注册表要的 `fn(model) -> out`（模型 → 关键字参数）。
    为什么需要：`molecule(smiles, *, …)` 与图表原型的**公开签名**（调用方直接在用）
    与注册表的统一形状不一致 —— 该改适配器，不该为了统一去改每个签名。
    """

    def _render(obj: Any) -> Any:
        return fn(**obj.model_dump())

    return _render


def render(name: str, params: dict[str, Any] | None = None, *, variant: str | None = None,
           path: str | None = None, theme: str | None = None, height: int = 560,
           full_html: bool = True, div_id: str | None = None) -> RenderResult:
    """唯一的执行入口：`params → 模型校验 → 渲染 → 交付`。

    · 参数不合 schema → `pydantic.ValidationError`（带字段路径），**不是 500**；
    · `media="svg"`：模板出口已过 `_finish_svg`（unify + 深色自洽主题 + check_self_contained_svg），这里再确认一次；
    · `media="html"`：交给 `charts.write_html`（`theme` 缺省用该条目的 `demo_theme`）；
    · `media="text"`：原样返回（如 `reaction` 的 `katex` 变体）。
    """
    t = get(name)
    obj = t.model()(**(params or {}))
    media, fn = t.media, t.render
    if variant is not None:
        if variant not in t.variants:
            raise KeyError(f"template {name!r} has no variant {variant!r}; "
                           f"known: {', '.join(t.variants) or '(none)'}")
        media, fn = t.variants[variant].media, t.variants[variant].render
    out = fn(obj)
    if media == "svg":
        import unify_svg
        problems: list[dict[str, Any]] = unify_svg.check_self_contained_svg(out)
        if problems:   # 与模板出口同一条判据：注册表里漏了 _finish_svg 的条目要立刻可见
            raise SvgAuditError(problems)
        return RenderResult(name, t.kind, media, out, len(out.encode("utf-8")), problems)
    if media == "html":
        import charts
        html = charts.write_html(out, path, theme=theme or t.demo_theme, height=height,
                                 full_html=full_html, div_id=div_id)
        return RenderResult(name, t.kind, media, html, len(html.encode("utf-8")), [])
    assert isinstance(out, str), f"{name!r} ({media}) must render to str, got {type(out).__name__}"
    return RenderResult(name, t.kind, media, out, len(out.encode("utf-8")), [])
