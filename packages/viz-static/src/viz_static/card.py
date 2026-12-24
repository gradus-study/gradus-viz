"""卡片壳 —— **唯一来源**。

`chart/impl.py` 用本模块把卡片写到 `<jobid>/card.html`；卡片壳（配色变量、全屏、自适应）只有这一份源。
注意：artifact 交付的是 `payload.html`，`card.html` 没有进入 artifact。

三条硬约束：
1. **片段自带 `:root{--fg/--bg/--muted/--grid}` + `prefers-color-scheme` 双主题**。
   iframe 内拿不到宿主 CSS 变量（变量不穿透文档边界）⇒ 宿主变量只能作**别名增强**
   （`var(--fg, var(--color-text-primary, #495057))`），不能只写宿主变量。
2. **必须自带不透明背景**（`body{background:var(--bg)}`，双主题各给值）。iframe 画布默认白，
   `background:transparent` 在深色宿主下会露白底，浅色文字直接不可读。
3. **产物必须自包含**：卡片 HTML 里不许出现对 `<jobid>/` 本地文件的引用 ——
   宿主只能拿到 artifact 目录里的文件，`<jobid>/` 工作目录不对宿主公开。
   只允许两个面：公共基址下的本地 Plotly 文件（`/viz-public/vizstatic/<版本>/`）、
   `/cache/viz-assets/`（Open WebUI 自托管的静态资产）。

配色值**不在本文件硬编码**：从 `kit/palette/viz_palette.json` 读（唯一事实源；plotly 模板
与静态 SVG 共用同一张表）。kit 不可 import 时退到同值兜底（保证卡片永远出得来）。
"""

from __future__ import annotations

import re
from typing import Any

# 内联嵌入前必须剥掉的文档头。kit 的 `_finish_svg` 已经剥过一次，
# 这里再剥一次是**防御性**的：卡片是最后一站，任何上游漏网都不该让用户看到空白。
_XML_HEADER_RE = re.compile(r"^\s*<\?xml[^>]*\?>\s*", re.IGNORECASE)
_DOCTYPE_RE = re.compile(r"^\s*<!DOCTYPE[^>]*>\s*", re.IGNORECASE)


def _strip_doc_header(svg: str) -> str:
    prev = None
    out = svg
    while out != prev:
        prev = out
        out = _XML_HEADER_RE.sub("", out, count=1)
        out = _DOCTYPE_RE.sub("", out, count=1)
    return out

# ── 配色（读 kit 的单一事实源；读不到就用同值兜底）─────────────────────────────

_FALLBACK = {
    "light": {"bg": "#ffffff", "fg": "#495057", "muted": "#adb5bd", "grid": "#f0f1f2"},
    "dark": {"bg": "#212529", "fg": "#dee2e6", "muted": "#8a9096", "grid": "#303438"},
}
_FONT_FALLBACK = ("system-ui, -apple-system, \"Segoe UI\", Roboto, \"Helvetica Neue\", "
                  "\"Noto Sans SC\", \"PingFang SC\", \"Microsoft YaHei\", sans-serif")


def _palette() -> tuple[dict[str, dict[str, str]], str]:
    """(light/dark 四色, 宿主字体栈)。kit 不在 sys.path 时走兜底（卡片仍能出）。"""
    try:
        from unify_svg import load_palette  # type: ignore
        pal = load_palette()
        modes = {m: {k: str(pal[m][k]) for k in ("bg", "fg", "muted", "grid")}
                 for m in ("light", "dark")}
        return modes, str(pal["font"]["family"])
    except Exception:  # noqa: BLE001 —— 卡片是交付物，宁可用兜底色也别不出卡
        return _FALLBACK, _FONT_FALLBACK


def _root_vars(modes: dict[str, dict[str, str]]) -> str:
    """双主题变量定义（见模块说明的硬约束 1）。

    ⚠ 不写 `--fg:var(--fg)` 这种“宿主增强”——那是**自引用**，CSS 里会造成循环依赖
    （computed-value time 变 invalid ⇒ 文字颜色退成继承值）。宿主增强的正确形态是
    **使用点**的兜底链：`var(--fg, var(--color-text-primary, #495057))`（见 `_CHROME`）。
    """
    lt, dk = modes["light"], modes["dark"]
    return (
        ":root{color-scheme:light dark;"
        f"--bg:{lt['bg']};--fg:{lt['fg']};--muted:{lt['muted']};--grid:{lt['grid']}}}"
        "@media (prefers-color-scheme:dark){:root{"
        f"--bg:{dk['bg']};--fg:{dk['fg']};--muted:{dk['muted']};--grid:{dk['grid']}}}}}"
    )


# 全屏 + 自适应。用 ResizeObserver 兜底 —— 只靠 width:100% 会让高度在初始视口下塌缩。
_CHROME = """
<style>
html,body{margin:0;padding:0}
/* 硬约束②：不透明底 + 双主题各给值（transparent 在深色宿主下露白底，浅色文字不可读）。
   硬约束①的落地形态 = 使用点兜底链：拿不到我们的变量时才退到宿主变量。 */
body{background:var(--bg, #ffffff);color:var(--fg, var(--color-text-primary, #495057));
     font:15px/1.5 var(--VIZ_FONT, system-ui)}
.viz-card{position:relative;max-width:1100px;margin:0 auto;padding:8px}
.viz-card-head{display:flex;align-items:center;gap:8px;min-height:22px}
.viz-card-title{font-size:14px;font-weight:500;flex:1;
     color:var(--fg, var(--color-text-primary, #495057))}
.viz-card-btn{border:1px solid var(--muted, #adb5bd);background:transparent;
     color:var(--fg, var(--color-text-primary, #495057));
     border-radius:6px;font-size:12px;line-height:1;padding:4px 8px;cursor:pointer;opacity:.55}
.viz-card:hover .viz-card-btn{opacity:1}
.viz-card-body{display:block}
.viz-card-body > svg{display:block;width:100%;height:auto;max-height:72vh}
.viz-meta{margin-top:6px;font-size:12px;color:var(--muted, #adb5bd)}
.viz-card:fullscreen{max-width:none;padding:0;background:var(--bg, #ffffff)}
.viz-card:fullscreen .viz-card-body{height:calc(100vh - 40px);overflow:auto}
.viz-card:fullscreen .viz-card-body > svg{height:calc(100vh - 40px);max-height:none}
</style>
<script>
(function(){
  function boot(){
    var cards = document.querySelectorAll(".viz-card");
    for (var i = 0; i < cards.length; i++) (function(card){
      var btn = card.querySelector(".viz-card-btn");
      if (btn) btn.addEventListener("click", function(){
        try {
          if (document.fullscreenElement) document.exitFullscreen();
          else if (card.requestFullscreen) card.requestFullscreen();
        } catch (e) {}
      });
      // 自适应（G2）：v4 有自动缩放，这里由 CSS（width:100% + max-height）承担静态 SVG；
      // plotly 自己带 responsive:true。ResizeObserver 只用来标记「已按容器尺寸量过」。
      if (window.ResizeObserver) {
        new ResizeObserver(function(){ card.classList.add("viz-sized"); }).observe(card);
      }
    })(cards[i]);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
</script>
"""


def _toolbar(title: str, summary: str) -> str:
    t = (title or "").strip()
    s = (summary or "").strip()
    head = ('<div class="viz-card-head">'
            f'<span class="viz-card-title">{_esc(t)}</span>'
            '<button class="viz-card-btn" type="button" title="全屏">全屏</button></div>')
    if s:
        head += f'<div class="viz-meta">{_esc(s)}</div>'
    return head


def _esc(text: Any) -> str:
    return (str(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def _doc(title: str, body: str, modes: dict[str, dict[str, str]], fam: str) -> str:
    """自包含整页外壳（硬约束③：不引用 `<jobid>/` 里的任何本地文件）。"""
    return (
        "<!doctype html>\n<html lang=\"zh\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        f"<title>{_esc(title or '可视化卡片')}</title>"
        f"<style>{_root_vars(modes)}</style>"
        f"<style>:root{{--VIZ_FONT:{fam}}}</style>"
        "</head><body>\n" + body + "\n</body></html>\n"
    )


def compose(media: str, payload: str, *, title: str = "", summary: str = "") -> str:
    """按媒体类型装配 `card.html`（唯一入口）。

    media="svg"  → 静态矢量图：自带双主题变量 + 不透明底 + 全屏。
    media="html" → P 线图表 / 引擎模板：产物本身就是自包含整页（`charts.write_html(full_html=True)`
                   里已含 plotly 脚本与静态系统主题 CSS 变量），**直通**，只注入标题与全屏按钮。
    """
    modes, fam = _palette()
    if media == "html":
        return _inject_into_doc(payload, title=title, summary=summary)
    inner = (f'<div class="viz-card">{_toolbar(title, summary)}'
             f'<div class="viz-card-body">{_strip_doc_header(payload)}</div></div>')
    return _doc(title, _CHROME + inner, modes, fam)


def _inject_into_doc(payload: str, *, title: str, summary: str) -> str:
    """把标题 / 全屏按钮注进一个**已存在**的整页产物（`charts.write_html` 的输出）。

    用“有则注、无则跳过”的写法：产物结构如果将来变了，最坏情况是少一个标题，
    而不是把卡片搞坏（卡片是交付物，不做强断言）。
    """
    if "<title>" not in payload and "</head>" in payload:
        payload = payload.replace("</head>",
                                  f"<title>{_esc(title or '可视化卡片')}</title></head>", 1)
    body = f'<div class="viz-card">{_toolbar(title, summary)}</div>'
    chrome = _CHROME
    if "<body>" in payload:
        payload = payload.replace("<body>", "<body>\n" + chrome + body, 1)
    else:
        payload = chrome + body + payload
    return payload


__all__ = ["compose"]
