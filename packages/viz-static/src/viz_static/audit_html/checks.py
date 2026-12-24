"""探针**测量层**：在 chromium 页面上跑七项探针并给出判定。

分工：本模块只管"怎么测、怎么判"，**不**管入参从哪来、谁来串行、结果怎么回包
（那些在 `impl.py` / `http.py` / `tools.py`）。

三条纪律：

1. **测量口径不顺手重排**：探针 JS 在 `probes.py`；本模块里也有内联 JS（棘轮触发/诊断、耦合档位读取
   与 CSSOM 扫描）。阈值：`max_growth=40` / 单调占比 ≥0.6 /
   `slack=20` / `tolerance=30`。**棘轮 harness 只测 `body.scrollHeight`**（用 `documentElement`
   有视口下限 ⇒ 假阴性）。
2. **返回的是探针的对外形状**（模型读的就是这些键：`layout.culprits` / `contrast.offenders[].fg`
   / `ratchet.trigger.growth` …）。这是**契约**不是"内部临时 dict"，所以不做二次包装。
3. 失败抛 `AuditError`（闭集机器码）或 `BrowserError`；调用方负责归一成
   `ok=false`（HTTP 200 / MCP `{"ok":false,"error":…}`）。
"""

from __future__ import annotations

import asyncio
from typing import Any, Mapping, Sequence

from viz_static.audit_html.browser import BrowserSession
from viz_static.audit_html.probes import (
    _ANIM_SAMPLE_JS,
    _CONTRAST_JS,
    _COUPLING_HARNESS,
    _INTERACT_DIFF_JS,
    _INTERACT_FIND_JS,
    _LAYOUT_JS,
    _RATCHET_HARNESS,
    _READY_JS,
    _as_audit_document,
    _content_js,
    _js_safe_json,
)

# 检查项：静态四项**按主题**各跑一遍；动态四项在"当前主题"上跑一遍。
# `pw_audit_all` 的七项 = 静态里去掉 contrast，加动态四项（保持对外一致）。
STATIC_CHECKS = ("layout", "content", "contrast", "console")
DYNAMIC_CHECKS = ("anim", "interact", "coupling", "ratchet")
ALL_CHECKS = STATIC_CHECKS + DYNAMIC_CHECKS
DEFAULT_SCHEMES = ("dark", "light")
# 主题名闭集（`page.emulate_media(color_scheme=…)` 认的值）。
SCHEMES = ("dark", "light")


class AuditError(Exception):
    """审计侧**可归类**的失败：`code` ∈ `contracts.AUDIT_ERROR_CODES`（人类可读的原因在 `message`）。"""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message or code
async def load_document(session: BrowserSession, html: str, *, settle_s: float = 0.5) -> int:
    """载入片段（裸片段自动包成完整文档）并返回**载入阶段的 console 错误数**。

    先 `about:blank` 再 `set_content`：常驻会话里，上一份文档若是"点击后自己起 `setInterval`
    的片段"（棘轮测试的典型形状），那些定时器会在**新文档载入期间**继续往 page 的 console
    监听器里写 —— 于是下一份片段的 console 判定会收到**别人的错误**。显式导航一次即可丢掉旧文档。
    """
    page = await session.page()
    session.clear_logs()
    try:
        await page.goto("about:blank")
    except Exception:  # 导航失败不该让审计挂掉（下一步 set_content 会有更明确的错）
        pass
    await page.set_content(_as_audit_document(html), wait_until="load")
    await asyncio.sleep(settle_s)
    return session.error_count()


# 判定权重：FAIL > EMPTY > WARN > PASS > n/a（"跨主题取最坏"用这个比）。
_RANK = {"FAIL": 0, "EMPTY": 1, "WARN": 2, "PASS": 3, "n/a": 4}


def _worst(current: str, new: str) -> str:
    return current if _RANK.get(current, 9) <= _RANK.get(new, 9) else new


def _content_verdict(content: Mapping[str, Any]) -> str:
    return "PASS" if not content["miss"] and not content["viol"] else "FAIL"


async def run_static(
    session: BrowserSession,
    *,
    html: str,
    anchors: Sequence[str],
    forbidden: Sequence[str],
    schemes: Sequence[str],
    checks: Sequence[str],
) -> dict[str, Any]:
    """静态四项逐主题各跑一遍。

    返回 `{"per_scheme": {...}, "verdicts": {...}}`；`verdicts` 是**跨主题取最坏**的汇总。
    """
    wanted = [c for c in checks if c in STATIC_CHECKS]
    if not wanted:
        return {"per_scheme": {}, "verdicts": {}}
    page = await session.page()
    per_scheme: dict[str, Any] = {}
    worst: dict[str, str] = {}
    for scheme in schemes:
        try:
            await page.emulate_media(color_scheme=scheme)
        except Exception:
            pass
        errors = await load_document(session, html, settle_s=0.4)
        layout = await page.evaluate(_LAYOUT_JS) if "layout" in wanted else None
        content = (
            await page.evaluate(_content_js(list(anchors), list(forbidden)))
            if "content" in wanted and (anchors or forbidden)
            else None
        )
        contrast = await page.evaluate(_CONTRAST_JS) if "contrast" in wanted else None
        verdicts = {
            "layout": str(layout.get("verdict")) if layout else "n/a",
            "content": "n/a" if content is None else _content_verdict(content),
            "contrast": str(contrast.get("verdict")) if contrast else "n/a",
            # console 也只在**被要求时**给判定：没要求就不该拿它的错误数去顶 PASS ——
            # 否则 checks=["contrast"] 也会回一个 console: PASS（报告了没测过的东西）。
            "console": ("PASS" if errors == 0 else "FAIL") if "console" in wanted else "n/a",
        }
        failed = any(v in ("FAIL", "EMPTY") for v in verdicts.values())
        per_scheme[scheme] = {
            "verdict": "FAIL" if failed else "PASS",
            "verdicts": verdicts,
            "detail": {
                "layout": layout,
                "content": content,
                "contrast": contrast,
                "console": {"errors": errors, "samples": session.errors()[:3]},
            },
        }
        for name, value in verdicts.items():
            worst[name] = _worst(worst.get(name, "n/a"), value)
    try:  # 收尾回 dark
        await page.emulate_media(color_scheme="dark")
    except Exception:
        pass
    return {"per_scheme": per_scheme, "verdicts": worst}


async def document_probe(session: BrowserSession, *, js: str) -> Any:
    """在当前页面上跑一条**单发表达式**探针（`pw_eval(probe=…)` / `pw_audit_layout` / `pw_audit_contrast`）。"""
    page = await session.page()
    return await page.evaluate(js)


# ---------------------------------------------------------------- 动态四项
async def anim_probe(session: BrowserSession, *, gap_ms: int = 600) -> dict[str, Any]:
    """两次采样比动画（优先 `__VIZ.tick`，否则比元素 transform）。"""
    page = await session.page()
    first = await page.evaluate(_ANIM_SAMPLE_JS)
    await asyncio.sleep(max(100, min(gap_ms, 5000)) / 1000)
    second = await page.evaluate(_ANIM_SAMPLE_JS)
    verdict = "n/a"
    delta: Any = None
    if first.get("source") == "VIZ.tick" and second.get("source") == "VIZ.tick":
        delta = second.get("tick", 0) - first.get("tick", 0)
        verdict = "PASS" if delta and delta > 0 else "FAIL"
    elif first.get("source") == "transform" and second.get("source") == "transform":
        delta = "deg" if first.get("deg") != second.get("deg") else "frozen"
        verdict = "PASS" if delta == "deg" else "FAIL"
    return {"verdict": verdict, "delta": delta, "sample_a": first, "sample_b": second}


async def interact_probe(session: BrowserSession, *, selector: str = "") -> dict[str, Any]:
    """点一个真实控件并比 DOM 长度 / `__VIZ` 状态 diff（无变化且无新错误 = FAIL；无控件 = n/a）。"""
    page = await session.page()
    if not selector:
        info = await page.evaluate(_INTERACT_FIND_JS)
        if not info.get("count"):
            return {"verdict": "n/a", "reason": "no_control"}
        first = info["first"]
        selector = f"#{first['id']}" if first.get("id") else str(first["tag"]).lower()
    session.clear_logs()
    before = await page.evaluate(_INTERACT_DIFF_JS)
    try:
        await page.click(selector, timeout=4000)
    except Exception as exc:
        return {"verdict": "n/a", "reason": f"click_failed:{exc}", "selector": selector}
    await asyncio.sleep(0.35)
    after = await page.evaluate(_INTERACT_DIFF_JS)
    new_errors = session.error_count()
    dom_changed = before.get("domLen") != after.get("domLen")
    state_changed = before.get("key") != after.get("key")
    return {
        "verdict": "FAIL" if (not dom_changed and not state_changed) or new_errors else "PASS",
        "selector": selector,
        "dom_changed": dom_changed,
        "state_changed": state_changed,
        "new_errors": new_errors,
    }


async def _load_harness(session: BrowserSession, doc: str) -> None:
    """载入双层 harness 并等片段就绪（两个 harness 测试的公共前半段）。"""
    page = await session.page()
    session.clear_logs()
    await page.set_content(doc, wait_until="load")
    await page.wait_for_function(_READY_JS, timeout=15000)


async def ratchet_test(
    session: BrowserSession,
    *,
    html: str,
    trigger_selector: str = "",
    idle_ticks: int = 4,
    ticks: int = 8,
    interval_ms: int = 1500,
    slack: int = 20,
    max_growth: int = 40,
) -> dict[str, Any]:
    """棘轮检测：复刻宿主页 `body.scrollHeight + slack` 自适应 + 事件驱动重测的 harness。

    ⚠ **harness 只测 `body.scrollHeight`** —— 不能用 `documentElement.scrollHeight`（它有
    "下限 = 视口高度"特性，会把这个 bug 测成假阴性）。空闲或触发后高度单向增长
    （`> max_growth` 且单调占比 ≥ 0.6）⇒ `FAIL`；命中即片段含 `height:100%/100vh` 视口耦合高度。
    """
    page = await session.page()
    doc = _RATCHET_HARNESS.replace("__UUT__", _js_safe_json(html)).replace("__SLACK__", str(slack))
    await _load_harness(session, doc)
    await asyncio.sleep(0.4)

    async def sample() -> float:
        return await page.evaluate("document.getElementById('uut').getBoundingClientRect().height")

    # 阶段A: 空闲基线(不交互, 覆盖 poll 型宿主下"空闲也涨"的形态)
    idle = [round(await sample())]
    for _ in range(max(1, idle_ticks)):
        await asyncio.sleep(1.0)
        idle.append(round(await sample()))
    idle_growth = idle[-1] - idle[0]

    # 阶段B: 触发交互(优先用户指定选择器, 否则自动找播放类按钮)
    trigger_js = r"""(() => {
          const d = document.getElementById('uut').contentDocument;
          if (!d || !d.body) return 'NO_DOC';
          const SEL = __SEL__;
          let el = null;
          if (SEL) { el = d.querySelector(SEL); if (!el) return 'SEL_NOT_FOUND'; }
          if (!el) {
            el = d.querySelector('button[id*="play" i], button[class*="play" i], button[title*="play" i], button[title*="\u64ad\u653e" i], [role="button"][id*="play" i], button');
          }
          if (!el) return 'NO_BUTTON';
          el.click();
          return 'CLICKED:' + (el.id || el.className || el.tagName);
        })()""".replace("__SEL__", _js_safe_json(trigger_selector))
    trigger_info = await page.evaluate(trigger_js)

    series = [idle[-1]]
    deltas: list[int] = []
    for _ in range(max(2, ticks)):
        await asyncio.sleep(max(200, interval_ms) / 1000)
        height = round(await sample())
        deltas.append(height - series[-1])
        series.append(height)
    growth = series[-1] - series[0]
    positive = [d for d in deltas if d > 0.5]
    mono_ratio = round(len(positive) / max(1, len(deltas)), 2)
    positive.sort()
    per_tick = positive[len(positive) // 2] if positive else 0

    trigger_ratchet = growth > max_growth and mono_ratio >= 0.6
    idle_ratchet = idle_growth >= slack * 2
    verdict = "FAIL" if (trigger_ratchet or idle_ratchet) else ("WARN" if growth > max_growth else "PASS")

    diagnose = await page.evaluate(r"""(() => {
          const d = document.getElementById('uut').contentDocument;
          if (!d || !d.body) return null;
          const bs = getComputedStyle(d.body);
          let rootSel = null, rootH = null, rootCoupled = false;
          const cands = d.querySelectorAll('body > *');
          if (cands.length) {
            let best = cands[0], bh = 0;
            for (const c of cands) { const h = c.getBoundingClientRect().height; if (h > bh) { bh = h; best = c; } }
            rootSel = best.id ? '#' + best.id : ((typeof best.className === 'string' && best.className) ? '.' + best.className.split(' ')[0] : best.tagName);
            rootH = Math.round(bh);
            // 注意: getComputedStyle 会把 100%/100vh 解析成 px, 不能用 cs.height 判定;
            // 改用 CSSOM 规则回溯 + 内联样式双通道
            rootCoupled = (() => {
              const sus = [];
              const scan = (rules) => { for (const r of rules) { if (r.cssRules && r.cssRules.length) { try { scan(r.cssRules); } catch(e) {} }
                if (r.style) { const ds = []; for (let i = 0; i < r.style.length; i++) { const p = r.style[i]; ds.push(p + ':' + r.style.getPropertyValue(p)); } const t = ds.join(';'); if (/(^|[^\w-])(min-height|height)\s*:\s*(100%|100vh|100dvh|100svh)/i.test(t)) sus.push(r); } } };
              for (const s of d.styleSheets) { try { scan(s.cssRules); } catch(e) {} }
              for (const r of sus) { try { if (best.matches(r.selectorText)) return true; } catch(e) {} }
              const inl = (best.style.height || '') + '|' + (best.style.minHeight || '');
              return /(^|[^\w-])(min-height|height)\s*:\s*(100%|100vh|100dvh|100svh)/i.test(inl);
            })();
          }
          return { bodyHeight: bs.height, rootSel: rootSel, rootH: rootH, rootCoupled: rootCoupled, moFires: window.__h.moFires };
        })()""")

    hint = ""
    if verdict == "FAIL":
        hint = ("视口耦合棘轮: 片段根容器用了 height:100%/100vh 类视口耦合高度, 与宿主"
                " body.scrollHeight+20 自适应形成 h(n+1)=h(n)+slack 正反馈。修复: 根容器改"
                " height:auto+内容自然撑高, 弹性区域在固定高度外壳内用 flex+min-height:0。")
    return {
        "verdict": verdict,
        "idle": {"heights": idle, "growth": idle_growth},
        "trigger": {
            "info": trigger_info,
            "heights": series,
            "growth": growth,
            "monotonic_ratio": mono_ratio,
            "per_tick_median": per_tick,
        },
        "diagnose": diagnose,
        "hint": hint,
    }


async def coupling_test(
    session: BrowserSession,
    *,
    html: str,
    host_heights: str = "400,700,1000",
    tolerance: int = 30,
) -> dict[str, Any]:
    """视口耦合检测：宿主把 iframe 依次固定为多个高度档位（不读内容），每档读片段 `body.scrollHeight`。

    内容高度随宿主高度线性跟随（极差 > `tolerance`）⇒ `FAIL`（棘轮的必要条件）。静态 CSSOM
    扫描只作**参考证据**，判定以动态数据为准。
    """
    page = await session.page()
    doc = _COUPLING_HARNESS.replace("__UUT__", _js_safe_json(html))
    await _load_harness(session, doc)

    heights = []
    for token in str(host_heights).split(","):
        token = token.strip()
        if token:
            heights.append(int(token))
    if len(heights) < 2:
        heights = [400, 700, 1000]
    heights = sorted(set(heights))

    read_js = r"""(() => {
          const d = document.getElementById('uut').contentDocument;
          if (!d || !d.body) return null;
          let rootMax = 0;
          for (const c of d.body.children) { const r = c.getBoundingClientRect(); if (r.height > rootMax) rootMax = r.height; }
          return { hostH: document.getElementById('uut').getBoundingClientRect().height,
                   bodySH: d.body.scrollHeight, docSH: d.documentElement.scrollHeight, rootMax: Math.round(rootMax) };
        })()"""
    samples = []
    for height in heights:
        await page.evaluate(f"window.__applyHeight({height})")
        await asyncio.sleep(0.35)
        read = await page.evaluate(read_js)
        if read:
            samples.append(read)
    if not samples:
        raise AuditError("browser", "iframe 内容不可读或未加载")

    body_values = [s["bodySH"] for s in samples]
    coupling_delta = max(body_values) - min(body_values)
    host_delta = max(heights) - min(heights)
    verdict = "FAIL" if coupling_delta > tolerance else "PASS"

    scan_js = r"""(() => {
          const d = document.getElementById('uut').contentDocument;
          const out = [];
          if (!d) return out;
          const walk = (rules) => {
            for (const r of rules) {
              if (r.cssRules && r.cssRules.length) { try { walk(r.cssRules); } catch(e) {} }
              if (r.style) {
                const ds = [];
                for (let i = 0; i < r.style.length; i++) { const p = r.style[i]; ds.push(p + ':' + r.style.getPropertyValue(p)); }
                const t = ds.join(';');
                if (/(^|[^\w-])(min-height|height)\s*:\s*(100%|100vh|100dvh|100svh)/i.test(t)) out.push((r.selectorText || '') + ' { ' + t.slice(0, 70) + ' }');
              }
            }
          };
          for (const s of d.styleSheets) { try { walk(s.cssRules); } catch(e) {} }
          return out.slice(0, 10);
        })()"""
    static_hits = await page.evaluate(scan_js)

    hint = ""
    if verdict == "FAIL":
        hint = (f"内容高度随宿主 iframe 高度线性跟随(Δcontent={coupling_delta}px / Δhost={host_delta}px), "
                "即视口耦合高度; 一旦宿主自适应带正 slack(OWUI 为 +20)即构成棘轮。修复: "
                "html/body/根容器禁用 height:100%/100vh, 改 auto+min-height 固定值。")
    return {
        "verdict": verdict,
        "samples": samples,
        "coupling_delta": coupling_delta,
        "static_evidence": static_hits,
        "hint": hint,
    }


__all__ = [
    "ALL_CHECKS",
    "DEFAULT_SCHEMES",
    "DYNAMIC_CHECKS",
    "SCHEMES",
    "STATIC_CHECKS",
    "AuditError",
    "anim_probe",
    "coupling_test",
    "document_probe",
    "interact_probe",
    "load_document",
    "ratchet_test",
    "run_static",
]
