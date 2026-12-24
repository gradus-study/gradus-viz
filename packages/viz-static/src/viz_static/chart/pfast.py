"""PFAST —— P 线产物的**脚本自检**。

为什么不跑浏览器审计：P 线产物由**引擎排版**（plotly / schemdraw / graphviz / matplotlib …），
纯静态无动画、数据由脚本内生成（模型零手数）——浏览器级审计的三大靶标（溢出 / 动画 / 交互）
在 P 线不存在。残余风险只剩“产物本身坏了”，全部在产物落盘瞬间可判：

| 项 | 判据 | 适用 |
|---|---|---|
| `sz_ok` | `2000 < 字节数 < 1_000_000`（CDN 引用产物典型 20–200KB；>1MB 必是 inline bundle） | 全部 |
| `plotly_public` | 产物**真的引了公共基址下的本地 Plotly 文件**（`<script src="<基址>plotly-<版本>.min.js">`；路径等于当前包版本的公共文件，不是 CDN，不是裸字串，见 `_PLOTLY_SCRIPT_RE`） | plotly 图 |
| `no_external` | 没有任何 `http://` / `https://` 的 `<script src>`、`<link href>`、`<iframe src>`、CSS `@import` / `url()` 外部引用（`NO_EXTERNAL_EXEMPT` 名单内的模板除外，现仅 `icn3d`） | 全部 |
| `ht` | 产物有**显式像素高度**（`"height":` 后跟三位以上数字）—— 100% 链会在自适应 iframe 里塌缩 | plotly 图 |
| `svg_present` | 有 `<svg>` | 静态矢量图 |
| `svg_clean` | **开头无 `<?xml ...?>` / `<!DOCTYPE svg>`** —— 内联进 HTML 会被宿主解析器吞掉 | 静态矢量图 |
| `styled` | HTML 片段/引擎模板自带样式（`<style` 或 `style=`） | HTML 片段 / embed |

**分账的理由**：把 `plotly_public`/`ht` 套到 table/dashboard 这类 HTML 片段上会**恒 FAIL**（它们本来
就没有 plotly 画布）——那是把“不适用”误报成“不合格”，比不检更坏。所以不适用的项**不进判据**，
但仍如实记录成 `null`（可解释：`applicable` 里能看到这一项本轮没参与判定）。

**审计失败 ≠ HTTP 错误**（调用方靠 `ok=false` + `problems` 拿原因）。
"""

from __future__ import annotations

import re
from typing import Any

# 显式像素高度。2D ≥560 / 3D ≥620 的下限由 `charts.write_html` 保证；
# 这里只核“有没有显式像素”，不重复管下限（下限是生成侧的事，检测侧重复会漂移）。
#
# ⚠ **两种合法形态都要认**：
#   ① plotly layout 键 —— `"height":560`（`charts.write_html` 给顶层图走这条）；
#   ② 容器 CSS —— `height:320px`（`dashboard` 的内嵌子图走这条：像素高度给在外层容器，
#      内层 plotly div 是 `height:100%`，实际高度 = 320px，**同样不会塌缩**）。
#   要防的是**塌缩**（`height:100%` 一路传到顶没有像素锚点），不是“必须写在 layout 里”。
_HEIGHT_RE = re.compile(r'"height"\s*:\s*\d{3,}|height\s*:\s*\d{3,}px', re.IGNORECASE)
_XML_HEADER_RE = re.compile(r"^\s*<\?xml[^>]*\?>|^\s*<!DOCTYPE", re.IGNORECASE)

# ⚠ **plotly 图的判据是“真的引了 plotly 脚本”，不能是裸字符串**：
#   内联脚本或注释里也可能出现 ``plotly-graph-div`` / `include_plotlyjs='cdn'`，按裸子串判会把
#   table / dashboard / 脑图这类 HTML 片段误当成 plotly 图，再让 `plotly_public`/`ht` 两项恒 FAIL。
#   所以判据取**真实的 script 标签**：`<script ... src="...plotly...">`。`table` 无、`line` 有。
_PLOTLY_SCRIPT_RE = re.compile(r"<script[^>]+src\s*=\s*[\"'][^\"']*plotly", re.IGNORECASE)

# 外部引用：只认 http(s):// 开头的 script src / link href / iframe src / CSS @import 与 url()。
# SVG 命名空间 `xmlns="http://www.w3.org/2000/svg"` 不是引用，不会命中这些形式。
_EXTERNAL_RES = tuple(re.compile(pat, re.IGNORECASE) for pat in (
    r"<script\b[^>]*?\bsrc\s*=\s*[\"']\s*https?://",
    r"<link\b[^>]*?\bhref\s*=\s*[\"']\s*https?://",
    r"<iframe\b[^>]*?\bsrc\s*=\s*[\"']\s*https?://",
    r"@import\s*(?:url\(\s*)?[\"']?\s*https?://",
    r"\burl\(\s*[\"']?\s*https?://",
))
# 显式豁免名单（外部 iframe 引擎，CSP 白名单另行处理）。只有 icn3d。
NO_EXTERNAL_EXEMPT: tuple[str, ...] = ("icn3d",)
_SCRIPT_SRC_RE = re.compile(r"<script\b[^>]*?\bsrc\s*=\s*\"([^\"]*)\"", re.IGNORECASE)

# 字节下限：见 `_SZ_MIN` 的说明（按媒体分档，不得把 plotly 的下限套到 SVG 上）。
SZ_MIN_TEXT = 1
SZ_MIN_SVG = 300
SZ_MIN_FRAGMENT = 1000
SZ_MIN_PLOTLY = 2000
SZ_MAX = 1_000_000          # >1MB 基本是 plotly bundle 被内联

_SZ_MIN: dict[str, int] = {
    "svg": SZ_MIN_SVG,
    "text": SZ_MIN_TEXT,
    "html_fragment": SZ_MIN_FRAGMENT,
    "html_plotly": SZ_MIN_PLOTLY,
}

# 媒体 → 参与判定的项（其余如实记 null）
_APPLICABLE: dict[str, tuple[str, ...]] = {
    "svg": ("sz_ok", "svg_present", "svg_clean", "no_external"),
    "html_plotly": ("sz_ok", "plotly_public", "ht", "no_external"),
    "html_fragment": ("sz_ok", "styled", "no_external"),
    "text": ("sz_ok", "no_external"),
}


def media_class(media: str, payload: str) -> str:
    """把 `media` 细分成“判定套用的类别”。

    `media="html"` 有两种产物：**plotly 图**（真引了 plotly 脚本、有画布高度）与
    **HTML 片段/引擎模板**（table / dashboard / mindmap …，自带头部样式、不引 plotly）。
    二者判据不同，必须先分开 —— 判据见 `_PLOTLY_SCRIPT_RE` 的说明（**不能**用裸子串）。
    """
    if media == "svg":
        return "svg"
    if media == "text":
        return "text"
    return "html_plotly" if _PLOTLY_SCRIPT_RE.search(payload) else "html_fragment"


def check(media: str, payload: str, *, expect: dict[str, Any] | None = None,
          template: str | None = None) -> dict[str, Any]:
    """跑一轮 PFAST。返回 `{ok, cls, checks: {项: true|false|null}, problems: [...], sz}`。

    `expect`（可选）= 逃逸口的数据流比对（脚本打印的 manifest）：给了就在这里比
    trace 的 `name` / 点数 `n` / `xmin` / `xmax`，不一致记 `manifest_mismatch`。
    `template`（可选）= 模板名；在 `NO_EXTERNAL_EXEMPT` 内的模板 `no_external` 记 null（豁免）。
    """
    cls = media_class(media, payload)
    exempt = template in NO_EXTERNAL_EXEMPT
    sz = len(payload.encode("utf-8"))
    floor = _SZ_MIN[cls]
    checks: dict[str, Any] = {
        # 不适用的项记 null（可解释），不适用的项不进 ok 判定
        "sz": sz,
        "sz_min": floor,
        "sz_ok": floor <= sz <= SZ_MAX,
        "plotly_public": None,
        "no_external": None,
        "ht": None,
        "svg_present": None,
        "svg_clean": None,
        "styled": None,
    }
    checks.update(_class_checks(cls, payload, exempt))
    applicable = [k for k in _APPLICABLE[cls] if not (exempt and k == "no_external")]
    problems: list[dict[str, Any]] = [
        {"kind": key, "detail": _DETAIL.get(key, key)}
        for key in applicable if checks.get(key) is False]

    if expect:
        mismatch = _manifest_mismatch(payload, expect)
        if mismatch:
            problems.append({"kind": "manifest_mismatch", "detail": mismatch})

    return {
        "ok": not problems,
        "cls": cls,
        "sz": sz,
        "checks": checks,
        "problems": problems,
        "applicable": applicable,
    }


def _class_checks(cls: str, payload: str, exempt: bool) -> dict[str, Any]:
    """The per-class check values plus `no_external` (absent when the template is exempt)."""
    out: dict[str, Any] = {}
    if cls == "svg":
        out["svg_present"] = "<svg" in payload.lower()
        out["svg_clean"] = bool(payload.strip()) and not _XML_HEADER_RE.match(payload)
    elif cls == "html_plotly":
        out["plotly_public"] = _plotly_public(payload)   # 真引了公共 Plotly 文件才算（见上）
        out["ht"] = bool(_HEIGHT_RE.search(payload))
    elif cls == "html_fragment":
        out["styled"] = ("<style" in payload) or ("style=" in payload)
    if not exempt:
        scanned = _without_public_base(payload)
        out["no_external"] = not any(rx.search(scanned) for rx in _EXTERNAL_RES)
    return out


def _without_public_base(payload: str) -> str:
    """References under an absolute (http/https) public base are internal: drop that prefix."""
    from viz_static.settings import Settings
    prefix = Settings.from_env().public_base_template.split("{version}", 1)[0]
    return payload.replace(prefix, "/") if prefix.lower().startswith(("http://", "https://")) else payload


def _plotly_public(payload: str) -> bool:
    """Some `<script src>` equals the public Plotly URL of the current package version."""
    from viz_static.public_refs import PlotlyReferenceRewriter
    from viz_static.publish import PublicAssetError
    try:
        expected = PlotlyReferenceRewriter().url
    except PublicAssetError:
        return False
    return any(m.group(1) == expected for m in _SCRIPT_SRC_RE.finditer(payload))


def kit_findings(problems: list[dict[str, Any]], prefix: str = "kit") -> list[dict[str, str]]:
    """Structured findings from problems ``{kind, detail[, objects, ratio]}``.

    Built directly from the dicts (no string parsing): code ``<prefix>.<kind>``.
    """
    out: list[dict[str, str]] = []
    for p in problems:
        detail = str(p.get("detail") or p.get("kind") or "")
        objects = p.get("objects")
        if objects:
            detail = "%s（对象：%s）" % (detail, "、".join(str(o) for o in objects))
        out.append({"code": "%s.%s" % (prefix, p["kind"]), "message": detail})
    return out


_DETAIL = {
    "sz_ok": f"产物字节数越界（下限按媒体分档：svg {SZ_MIN_SVG} / HTML 片段 {SZ_MIN_FRAGMENT} / "
              f"plotly {SZ_MIN_PLOTLY}；上限 {SZ_MAX}，>1MB 基本是 plotly bundle 被内联）",
    "plotly_public": "产物没有引用公共基址下的本地 Plotly 文件（路径须等于当前包版本的公共 Plotly 文件；不许 CDN，不许内联 bundle）",
    "no_external": "产物含外部资源引用（http(s) 的 script src / link href / iframe src / CSS @import / url()），页面 CSP 会拦下",
    "ht": "产物没有显式像素高度（D6e：100% 链会在自适应 iframe 里把画布高度塌缩）",
    "svg_present": "产物里没有 <svg>",
    "svg_clean": "产物开头带 <?xml?> / <!DOCTYPE svg>（内联进 HTML 时会被宿主解析器吞掉，D6f）",
    "styled": "HTML 片段没带任何样式（<style> 或 style=），在宿主里会变成裸文本",
}


def _manifest_mismatch(payload: str, expect: dict[str, Any]) -> str:
    """逃逸口的数据流比对（脚本打印的 manifest）：**只比对给了的键**。

    `expect` 形如 `{"traces": [{"name": "sin", "n": 100, "xmin": 0, "xmax": 1}]}`。
    产物是 plotly 的 layout JSON（`data` 数组里带 `name` 与 `x`）——比对用尽力而为的解析，
    解析不出来就**不判**（manifest 是辅助证据，不是硬门）。
    """
    traces = expect.get("traces")
    if not isinstance(traces, list) or not traces:
        return ""
    out: list[str] = []
    for tr in traces:
        if not isinstance(tr, dict):
            continue
        name = tr.get("name")
        if name and f'"name":"{name}"' not in payload.replace(" ", ""):
            out.append(f"trace {name!r} 不在产物里")
            continue
        n = tr.get("n")
        if isinstance(n, int) and n > 0:
            # plotly 把 x 数组序列化成 "x":[a,b,c...]；数逗号即可（尽力而为）
            m = re.search(r'"x":\[(.*?)\]', payload, re.DOTALL)
            if m:
                got = len([p for p in m.group(1).split(",") if p.strip()])
                if got != n:
                    out.append(f"trace {tr.get('name')!r} 点数 {got} != expect {n}")
    return "；".join(out)


__all__ = ["check", "media_class", "SZ_MIN_SVG", "SZ_MIN_FRAGMENT",
           "SZ_MIN_PLOTLY", "SZ_MIN_TEXT", "SZ_MAX"]
