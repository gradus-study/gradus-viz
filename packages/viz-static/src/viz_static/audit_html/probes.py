"""Chromium 侧探针源码。

这些字符串是探针的**测量口径**，改一个字符就可能让"测出来的数"与宿主页里的真实行为对不上；
要改就用真实产物重跑比对。

⚠ **两条不能动的东西**：

1. `_RATCHET_HARNESS` / `_COUPLING_HARNESS` 复刻宿主页的 iframe 高度公式
   `contentWindow.document.body.scrollHeight + 20`（Open WebUI 的写法），
   并带事件驱动重测（MutationObserver）+ 轮询兜底。
   **严禁改用 `documentElement.scrollHeight`** —— 它有"下限 = 视口高度"特性，用它测会**假阴性**。
2. `_CONTRAST_JS` 读的是**渲染后**的真实颜色（`getComputedStyle` 解析 `fill`/`stroke`、`url(#id)`
   渐变取首个 `stop-color`、沿祖先找首个不透明底色算 WCAG 比值）——在源码层算验不了
   "渲染出来到底是什么色"。

**两条已知局限**：
① 渐变 `fill: url(#id)` 的匹配只认**不带引号**的写法，而浏览器 `getComputedStyle` 返回的是
   `url("#id")`（带引号）⇒ text 元素的渐变 fill 解析不出来；
② `parse()` 只认 `rgb()/rgba()`，`stop-color="#fbfbfb"` 这类 **hex / 颜色名**解析不出来。
"""

from __future__ import annotations
import json

# ---------- iframe 高度棘轮 / 视口耦合：**复刻宿主公式**的 harness ----------
# 宿主页的 iframe 自适应公式 = contentWindow.document.body.scrollHeight + 20,
# 且常见 MutationObserver 事件驱动重测。
# 若片段根容器用 height:100% / 100vh 视口耦合高度, 则:
#   h(n+1) = body.scrollHeight(h(n)) + slack  → 单向棘轮, 交互型 setInterval
#   改 DOM 时每 tick +slack, 表现为"点播放后窗口不断拉长"。
# 注意: documentElement.scrollHeight 有"下限=视口高度"特性, 用它测会假阴性;
#       两测试的 harness 只测 body.scrollHeight。

_RATCHET_HARNESS = r"""<!DOCTYPE html>
<html><head><meta charset="utf-8">
<style>
  html,body { margin:0; padding:0; }
  .msg-wrap { padding: 6px 0; }
  iframe { width:100%; border:0; display:block; }
</style></head>
<body>
<div class="msg-wrap"><iframe id="uut" height="300"></iframe></div>
<script>
(function(){
  const UUT = __UUT__;
  const SLACK = __SLACK__;
  const f = document.getElementById('uut');
  window.__h = { moFires: 0 };
  function docOf() { try { const d = f.contentDocument; return (d && d.body) ? d : null; } catch(e) { return null; } }
  // 复刻 OWUI HTMLToken.svelte 原式: body.scrollHeight + slack
  function remeasure() {
    const d = docOf(); if (!d) return;
    const h = d.body.scrollHeight + SLACK;
    if (h > 0) f.height = h;
  }
  f.srcdoc = UUT;
  f.addEventListener('load', () => {
    remeasure();
    try {  // 事件驱动重测(OWUI wrapper/插件常见风格)
      new MutationObserver(() => { window.__h.moFires++; remeasure(); })
        .observe(docOf().body, { subtree: true, attributes: true, childList: true, characterData: true });
    } catch (e) {}
  });
  setInterval(remeasure, 1000);  // 轮询兜底(poll 型宿主风格, 空闲也能抓棘轮)
})();
</script>
</body></html>"""

_COUPLING_HARNESS = r"""<!DOCTYPE html>
<html><head><meta charset="utf-8">
<style>
  html,body { margin:0; padding:0; }
  iframe { width:100%; border:0; display:block; }
</style></head>
<body>
<iframe id="uut" height="400"></iframe>
<script>
(function(){
  const UUT = __UUT__;
  const f = document.getElementById('uut');
  f.srcdoc = UUT;
  window.__applyHeight = (h) => { f.height = h; };  // 外部强制档位, 宿主不读内容
})();
</script>
</body></html>"""


def _js_safe_json(s: str) -> str:
    """直接产出 JS 字符串字面量(json.dumps 产物即合法 JS 字符串, 勿再包引号或套 JSON.parse;
    JSON.parse 是多余一层且会把 HTML 片段当 JSON 文档解析, 必然报错)。全量 \\u003C 转义 '<',
    防止片段里的 </script><!-- 提前闭合宿主脚本。"""
    return json.dumps(s).replace("<", "\\u003C")


_READY_JS = r"""(() => { try { const d = document.getElementById('uut').contentDocument; return !!(d && d.body && d.body.children.length > 0); } catch(e) { return false; } })()"""


# ---------- 白名单探针 ----------
# 探针固化为 server 端白名单函数，模型只传事实参数（anchors/forbidden），不用每次重写同一套 JS，
# 也不引入探针本身的方差。

_AUDIT_DOC_PREFIX = (
    '<!DOCTYPE html><html><head><meta charset="utf-8"></head>'
    '<body style="margin:0">'
)
_AUDIT_DOC_SUFFIX = "</body></html>"


def _as_audit_document(viz_html: str) -> str:
    """裸片段 → 完整文档；已是完整文档（P线产物）则原样。"""
    from viz_static.audit_html.public_files import PublicFileRoutes  # noqa: PLC0415

    viz_html = PublicFileRoutes().localize(viz_html)   # 公共文件基址 → 审计浏览器能解析的源
    low = viz_html.lstrip()[:200].lower()
    if low.startswith("<!doctype") or "<html" in low:
        return viz_html
    return _AUDIT_DOC_PREFIX + viz_html + _AUDIT_DOC_SUFFIX


_LAYOUT_JS = r"""(() => {
  const els = document.querySelectorAll('body *');
  if (els.length === 0) return {elements: 0, verdict: 'EMPTY', culprits: []};
  const over = [...els].filter(e => {
    const r = e.getBoundingClientRect();
    return r.right > innerWidth + 1 || r.left < -1;
  }).map(e => { const r = e.getBoundingClientRect();
    return {tag: e.tagName, cls: String(e.className).slice(0,40),
            right: Math.round(r.right), left: Math.round(r.left)}; });
  return {
    elements: els.length,
    verdict: over.length ? 'FAIL' : 'PASS',
    docOverflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    culprits: over.slice(0,5)
  };
})()"""

_ANIM_SAMPLE_JS = r"""(() => {
  if (window.__VIZ && typeof window.__VIZ.tick === 'number') {
    return {source: 'VIZ.tick', tick: window.__VIZ.tick, scene: window.__VIZ.scene, step: window.__VIZ.step};
  }
  // 伪影修复：排除 display:none 子树（含 media-query 隐藏的主题分流副本）
  // 注：SVG 元素无 offsetParent（undefined≠null，天然通过），仅误伤 position:fixed 动画元素（罕见）
  const els = [...document.querySelectorAll('*')].filter(e =>
    e.offsetParent !== null && getComputedStyle(e).animationName !== 'none');
  if (!els.length) return {source: 'none', animatable: 0, tick: null};
  const e = els[0], cs = getComputedStyle(e);
  let deg = null; const m = cs.transform;
  if (m && m !== 'none') {
    const n = m.match(/-?[\d.]+/g);
  if (n && n.length >= 4) deg = ((Math.round(Math.atan2(+n[1], +n[0]) * 180 / Math.PI)) % 360 + 360) % 360;
  }
  return {source: 'transform', animatable: els.length, anim: cs.animationName,
          sel: e.id ? '#'+e.id : e.tagName.toLowerCase(), deg: deg,
          t: Math.round(performance.now())};
})()"""


def _content_js(anchors, forbidden) -> str:
    import json as _json
    # innerText 只收集已渲染文本：display:none（双主题分流副本）天然排除，无需额外过滤
    return (
        "(() => {const t=document.body.innerText;"
        f"const A={_json.dumps(anchors, ensure_ascii=False)};"
        f"const F={_json.dumps(forbidden, ensure_ascii=False)};"
        "return {miss:A.filter(x=>!t.includes(x)), viol:F.filter(x=>t.includes(x))};})()"
    )


# 对比度探针：静态矢量图的真盲区——布局/console 全 PASS 但配色不可见
# （如白卡片 + 浅灰分子键）。逐可见形状/文本算 WCAG 对比度：沿祖先找首个不透明底色，
# 比值 <2.0 判 FAIL（等于隐形）。bg_painted_by_fragment=false 提示依赖宿主底色（风险）。
_CONTRAST_JS = r"""(() => {
  const NONRENDER=new Set(['defs','mask','clippath','marker','pattern','symbol',
                           'lineargradient','radialgradient','filter']);
  function inNonRender(el){ let e=el.parentElement;
    while(e && e.tagName.toLowerCase()!=='svg'){
      if(NONRENDER.has(e.tagName.toLowerCase())) return true; e=e.parentElement; }
    return false; }
  function parse(c){ if(!c) return null; const m=String(c).match(/rgba?\(([^)]+)\)/); if(!m) return null;
    const p=m[1].split(',').map(x=>parseFloat(x));
    return {r:p[0],g:p[1],b:p[2],a:p.length>3?p[3]:1}; }
  function lum(c){ const f=v=>{v/=255; return v<=0.03928? v/12.92 : Math.pow((v+0.055)/1.055,2.4);};
    return 0.2126*f(c.r)+0.7152*f(c.g)+0.0722*f(c.b); }
  function ratio(f,b){ const L1=lum(f),L2=lum(b); const hi=Math.max(L1,L2),lo=Math.min(L1,L2);
    return (hi+0.05)/(lo+0.05); }
  function effBg(el){ let e=el.parentElement;
    while(e){ const bc=parse(getComputedStyle(e).backgroundColor);
      if(bc && bc.a>0.1) return {c:bc, src:e.tagName.toLowerCase()+(e.className?('.'+String(e.className).split(' ')[0]):'')};
      e=e.parentElement; }
    return {c:{r:255,g:255,b:255,a:1}, src:'browser-default'}; }
  // url(#id) 渐变/引用 → 第一站 stop-color；无 ref 直接解 rgba
  function resolvePaint(val, root){
    if(!val || val==='none') return null;
    const m=String(val).match(/url\(#([^)]+)\)/);
    if(m){ const g=root.querySelector('#'+CSS.escape(m[1])); if(!g) return null;
      const stop=g.querySelector('stop'); if(!stop) return null;
      return parse(stop.getAttribute('stop-color')||''); }
    return parse(val); }
  const NO_FILL=new Set(['line','polyline']);   // 这两类不渲染 fill（默认 black 是坑）
  const svgRoot=document.querySelector('svg');
  const nodes=[...document.querySelectorAll(
    'svg path,svg line,svg polygon,svg polyline,svg circle,svg rect,svg ellipse,svg text')];
  const offenders=[]; let minR=Infinity; let shapeN=0; let fragBg=false;
  for(const el of nodes){
    if(inNonRender(el)) continue;            // 排除 defs/mask 内模板元素（非渲染）
    const r=el.getBoundingClientRect(); if(r.width<1||r.height<1) continue;
    const tag=el.tagName.toLowerCase(); const cs=getComputedStyle(el); const items=[];
    if(tag==='text'){
      // 真色在 <tspan>（父 text 的 fill 是未使用回退值，如白底白 halo）
      const ts=[...el.querySelectorAll('tspan')];
      if(ts.length){ for(const t of ts) items.push({kind:'text', fg:resolvePaint(getComputedStyle(t).fill, svgRoot)}); }
      else items.push({kind:'text', fg:resolvePaint(cs.fill, svgRoot)});
    } else {
      // 有**不透明填充**的形状 = 容器/底块（信息在文字与连线里），跳过其 stroke——
      // 否则白底+浅灰边框（如 #cbd5e1↔白 1.48）这类装饰描边会被误判为隐形。
      // line/polyline 不渲染 fill（默认 black），必须当纯描边处理。
      const f=resolvePaint(cs.fill, svgRoot);
      const isContainer = f && f.a>0.1 && !NO_FILL.has(tag);
      if(!isContainer){
        const sw=parseFloat(cs.strokeWidth||'0');
        if(cs.stroke && cs.stroke!=='none' && sw>0) items.push({kind:'stroke', fg:resolvePaint(cs.stroke, svgRoot)});
      }
    }
    for(const it of items){
      if(!it.fg || it.fg.a<0.1) continue;
      shapeN++;
      const bg=effBg(el);
      if(bg.src!=='browser-default') fragBg=true;
      const cr=ratio(it.fg, bg.c); if(cr<minR) minR=cr;
      if(cr<2.0) offenders.push({tag, cls:String(el.getAttribute('class')||'').slice(0,24),
        kind:it.kind, fg:'rgb('+it.fg.r+','+it.fg.g+','+it.fg.b+')',
        bg:'rgb('+bg.c.r+','+bg.c.g+','+bg.c.b+')', bg_src:bg.src, ratio:Math.round(cr*100)/100});
    }
  }
  if(!isFinite(minR)) minR=null;
  return {min_ratio:minR, offenders:offenders.slice(0,6), offender_n:offenders.length,
          shapes:shapeN, bg_painted_by_fragment:fragBg,
          verdict:(shapeN===0?'n/a':(offenders.length?'FAIL':'PASS'))};
})()"""


# pw_eval(probe=...) 的白名单映射：单发表达式型探针（anim/interact/content 需编排，走专tools）
_PROBE_JS = {"layout": _LAYOUT_JS, "contrast": _CONTRAST_JS}


_INTERACT_FIND_JS = r"""(() => {
  const cand = document.querySelectorAll(
    'button, [role="button"], .tab, input[type="range"], details > summary, [class*="step"]');
  return {count: cand.length, first: cand.length ? {
    tag: cand[0].tagName, id: cand[0].id || '', cls: String(cand[0].className).slice(0,40)
  } : null};
})()"""


_INTERACT_DIFF_JS = r"""(() => {
  const key = (window.__VIZ) ? JSON.stringify([window.__VIZ.scene, window.__VIZ.step, window.__VIZ.tick])
                             : null;
  return {domLen: document.body.innerHTML.length, key: key};
})()"""


__all__ = [
    "_RATCHET_HARNESS",
    "_COUPLING_HARNESS",
    "_js_safe_json",
    "_READY_JS",
    "_AUDIT_DOC_PREFIX",
    "_AUDIT_DOC_SUFFIX",
    "_as_audit_document",
    "_LAYOUT_JS",
    "_ANIM_SAMPLE_JS",
    "_content_js",
    "_CONTRAST_JS",
    "_PROBE_JS",
    "_INTERACT_FIND_JS",
    "_INTERACT_DIFF_JS",
]
