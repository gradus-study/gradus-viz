#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""embedded.py —— 卡片 / 外部引擎型模板（`media="html"`，**不是** SVG，也不是 Plotly Figure）。

第三个工种（`kind="embed"`）：产物是**一段 HTML 片段**，由 `charts.write_html` 套上
`.viz-plot` 外壳 + 静态系统主题 CSS 变量。两个模板：

    mindmap  markmap（本地 bundle，公共文件）把 `type="text/template"` 里的 markdown 变成可缩放思维导图
    icn3d    NIH iCn3D 3D 结构查看器（iframe）

为什么单独一个模块而不是塞进 charts.py：它们是**外部引擎**（iframe / 本地 JS bundle），渲染不需要
plotly，产物也不含 `go.Figure`。登记到注册表后 `catalog()` / `/chart/run` 一视同仁。

确定性（golden 网要求）：这里的渲染**只拼字符串、不发网络请求**（iCn3D 的 `name` 走引擎
自己的 `?query=` 搜索，服务端不做 PubChem 解析 —— 那会让产物随上游变化）。

配色：只用 `palette/viz_palette.json` 的色值；卡片文字一律前景色。

来源与署名：mindmap / icn3d 两个模板是重新实现，其集成细节（markmap 版本、嵌入 URL、
查询参数）沿用自 Open WebUI 社区的 MIT 工具（作者 @G30：Mind Map Builder、iCn3D Viewer；
https://openwebui.com/u/g30）。许可与署名见根 ACKNOWLEDGEMENTS.md。
"""
from __future__ import annotations

import html
import os
from typing import Any
from urllib.parse import quote

from registry import Template, kw_render, register
from unify_svg import load_palette

_EMBED_CSS = (
    "<style>"
    ".viz-embed{box-sizing:border-box;width:100%;max-width:1100px;color:var(--fg,#495057);font-family:inherit}"
    ".viz-embed .viz-title{font-size:15px;font-weight:700;margin:14px 0 10px}"
    ".viz-embed .viz-frame{width:100%;border:1px solid var(--grid,#f0f1f2);border-radius:10px;overflow:hidden}"
    ".viz-embed iframe{border:0;width:100%;height:100%;display:block;background:transparent}"
    ".viz-embed .viz-note{font-size:12px;opacity:.78;margin-top:6px}"
    ".viz-embed .markmap{width:100%;height:100%}"
    "</style>"
)


def _esc(v: Any) -> str:
    return html.escape("" if v is None else str(v))


def _embed_card(title: str | None, inner: str, *, note: str | None = None) -> str:
    head = f'<div class="viz-title">{_esc(title)}</div>' if title else ""
    tail = f'<div class="viz-note">{_esc(note)}</div>' if note else ""
    return f'{_EMBED_CSS}<div class="viz-embed">{head}{inner}{tail}</div>'


# ── mindmap（markmap）─────────────────────────────────────────────────────────


_MARKMAP_RENDER_JS = (
    "(function(){var mm=window.markmap;"
    "var st=document.createElement('style');st.textContent=mm.globalCSS;document.head.appendChild(st);"
    "document.querySelectorAll('.viz-embed .markmap').forEach(function(el){"
    "var lines=(el.textContent||'').split('\\n'),ind=Infinity;"
    "lines.forEach(function(l){var sp=l.match(/^\\s*/)[0].length;if(sp<l.length)ind=Math.min(ind,sp);});"
    "var md=lines.map(function(l){return l.slice(ind);}).join('\\n').trim();"
    "var res=new mm.Transformer().transform(md);"
    "el.innerHTML='<svg style=\"width:100%;height:100%\"></svg>';"
    "var inst=mm.Markmap.create(el.firstChild,{embedGlobalCSS:false});"
    "inst.setData(res.root,mm.deriveOptions(res.frontmatter&&res.frontmatter.markmap));inst.fit();});})();"
)


def _markmap_base() -> str:
    """Public base URL of the markmap bundles (`<public base>markmap/`)."""
    from viz_static.public_refs import default_bundle  # noqa: PLC0415  （kit 平铺加载，延迟导入）
    from viz_static.settings import Settings  # noqa: PLC0415

    return Settings.from_env().public_base(default_bundle().version) + "markmap/"


def mindmap(markdown: str, *, title: str | None = None, theme: str = "dark") -> str:
    """markmap 思维导图。`markdown` 用 `#`/`##` 标题或嵌套列表表达层级。

    markmap 自己按容器的 CSS `color` 上色（它不认 palette 变量），所以这里显式把
    选中主题的 bg/fg（palette 的 `light`/`dark` 列）描到框架元素上。
    脚本全部来自公共文件（d3、markmap-view、markmap-lib 的本地 bundle），页面不发外部请求；
    渲染步骤与 markmap-autoloader 0.16.0 的 `render` 相同（同一 markdown 得到同一层级结构），
    只是不加载运行时按需的 CDN 资产（代码高亮、数学公式）。
    """
    t = load_palette()[theme if theme in ("light", "dark") else "dark"]
    safe = str(markdown).replace("</script>", "<\\/script>")
    base = _markmap_base()
    frame = (
        f'<div class="viz-frame markmap" style="height:520px;background:{t["bg"]};color:{t["fg"]}">'
        f'<script type="text/template">\n{safe}\n</script></div>'
        f'<script src="{base}d3.min.js"></script>'
        f'<script src="{base}markmap-view.js"></script>'
        f'<script src="{base}markmap-lib.js"></script>'
        f"<script>{_MARKMAP_RENDER_JS}</script>"
    )
    return _embed_card(title, frame, note="滚轮缩放 / 拖拽平移 / 点击节点折叠")


# ── icn3d ────────────────────────────────────────────────────────────────────


def icn3d(query: str, *, query_type: str = "name", title: str | None = None) -> str:
    """NIH iCn3D 3D 结构查看器 iframe。

    `query_type`：`name`（→ `?query=`，由引擎自己搜索）/ `pdbid` / `afid` / `cid`。
    ⚠ `name` 不会先解析成 CID：本模板**不做网络请求**（确定性 + 服务端零外呼），
    名字能否命中以 iCn3D 的搜索为准 —— 要精确请传 `query_type="cid"`。
    """
    q = str(query).strip()
    if query_type == "cid":
        param = f"cid={quote(q)}"
    elif query_type == "pdbid":
        param = f"pdbid={quote(q.upper())}"
    elif query_type == "afid":
        param = f"afid={quote(q.upper())}"
    else:
        param = f"query={quote(q)}"
    src = (f"https://www.ncbi.nlm.nih.gov/Structure/icn3d/?{param}"
           "&showcommand=0&mobilemenu=1&showtitle=0")
    frame = (f'<div class="viz-frame" style="height:520px;background:#000">'
             f'<iframe src="{src}" allow="xr-spatial-tracking; fullscreen" loading="lazy"></iframe></div>')
    return _embed_card(title, frame, note=f"iCn3D · {query_type}={q} · Powered by NIH")


# ── 注册表（唯一登记点）───────────────────────────────────────────────────────
# `kind="embed"`（第三类）：`registry.by_kind("embed")` / `catalog()` 会带上它们；
# `_ensure_loaded("embed")` 按需 import 本模块（import 期零第三方依赖）。

register(Template(
    name="mindmap", kind="embed", media="html", render=kw_render(mindmap),
    desc="思维导图（markmap，markdown 层级）",
    demo={"markdown": "# 可视化链路\n## P 线\n### 图表原型\n### 示意图模板\n## L 线\n### Manim\n",
          "title": "思维导图", "theme": "dark"},
))

register(Template(
    name="icn3d", kind="embed", media="html", render=kw_render(icn3d),
    desc="iCn3D 3D 结构查看器（NIH；name / pdbid / afid / cid）",
    demo={"query": "1TUP", "query_type": "pdbid", "title": "p53 结构"},
))


# ── 自检入口（与 charts.py --out 一致，验收用）─────────────────────────────────


def render_all_demos(outdir: str) -> dict[str, str]:
    """给 2 个 embed 模板各出一份 HTML 片段。返回 {名字: 文件路径}。"""
    import registry as _registry

    os.makedirs(outdir, exist_ok=True)
    out: dict[str, str] = {}
    for tpl in _registry.by_kind("embed"):
        res = _registry.render(tpl.name, tpl.demo)
        path = os.path.join(outdir, f"embed_{tpl.name}.html")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(res.payload)
        out[tpl.name] = path
    return out


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="卡片 / 引擎型模板 demo")
    ap.add_argument("--out", default="./embed_demo")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()
    if args.list:
        import registry as _registry
        print(" ".join(t.name for t in _registry.by_kind("embed")))
    else:
        for k, v in render_all_demos(args.out).items():
            print(f"{k:10s} {os.path.getsize(v):8d} bytes  {v}")
