"""P-line provider: static charts/diagrams/engines with PFAST and deterministic audit.

The router owns channel selection.  This provider receives a ``RenderContext`` and
executes the current P-line behavior: template choice, explicit template, custom
autocode/code escape, compute, data_ref, PFAST, and HTML audit.  It imports only
``viz_core``.

Provider-specific debug knobs live under ``RenderRequest.options``; public model
tools only carry the common request fields.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from viz_core.catalog import CategorySpec, Problem
from viz_core.context import ContextSnapshot, read_request
from viz_core.deps import Deps
from viz_core.render import (Artifact, Presentation, RenderContext,
                             RenderRequest, RenderResult)

from viz_static.chart.impl import (
    KIND_CHANNEL,
    P_LINE_CHANNELS,
    STATIC_CHANNELS,
    catalog,
    catalog_schema,
    candidates,
    default_for,
    fit_params,
    kind_map,
    missing_required,
    render_to_job,
    run_code,
    strong_matches,
)
from viz_static.render import template_router

REQUEST_FILE = "request.json"
# jev 通道 → 该通道可用的 kit kind（从 chart/impl.py 的通道表派生）
CHANNEL_KINDS = {channel: kinds for channel, kinds, _ in STATIC_CHANNELS}


# ── request.json + context helpers ───────────────────────────────────────────


def _write_routing(job: Path, routing: Mapping[str, Any]) -> None:
    """Append the routing decision to request.json (best effort; never blocks a render)."""
    req = read_request(job)
    req["routing"] = dict(routing)
    try:
        (job / REQUEST_FILE).write_text(
            json.dumps(req, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def _data_shape_note(data: Any) -> str:
    if not isinstance(data, dict) or not data:
        return ""
    keys = list(data.keys())
    z = data.get("z")
    if isinstance(z, list) and z and isinstance(z[0], list):
        shape = "z 为 %dx%d 矩阵" % (len(z), len(z[0]))
    else:
        sizes = []
        for k in ("x", "y"):
            v = data.get(k)
            if isinstance(v, list):
                sizes.append("%s[%d]" % (k, len(v)))
        shape = " ".join(sizes) if sizes else "键值对象"
    return "【调用方已带数据】keys=%s（%s）" % (keys[:8], shape)


def _state_for_flat(req: Mapping[str, Any], what: str, facts: str, data: Any) -> str:
    lines: list[str] = []
    prev_user = str((req or {}).get("prev_user") or "").strip()
    prev_assistant = str((req or {}).get("prev_assistant") or "").strip()
    user_text = str((req or {}).get("user_text") or "").strip()
    if prev_user or prev_assistant:
        lines.append("【对话前文】")
        if prev_user:
            lines.append("- 用户：" + prev_user[:2000])
        if prev_assistant:
            lines.append("- 助手：" + prev_assistant[:2000])
    merged = user_text or what
    if what and user_text and what not in user_text:
        merged = f"{user_text}\n（要讲清的图：{what}）"
    lines.append("【本轮请求】" + merged[:2000])
    if facts:
        lines.append("【必须落在图上的事实】" + facts[:1000])
    shape = _data_shape_note(data)
    if shape:
        lines.append(shape)
    lines.append(template_router.META_CRITERION)
    return "\n".join(lines)


# ── template selection: flat main path + keyword fallback ────────────────────


async def pick_template(what: str, facts: str, channel: str, data: Any,
                        ctx_state: str = "") -> tuple[str, dict[str, Any]]:
    """Choose a template; never raise (worst case: channel default)."""
    names = [str(c["name"]) for c in catalog()]
    descs = {str(c["name"]): str(c.get("desc") or "") for c in catalog()}
    state = ctx_state or _state_for_flat({}, what, facts, data)
    label, sub = await template_router.choose_flat(state, names, descs)
    info: dict[str, Any] = {"channel": channel, "state_chars": len(state), **sub}
    if label == "custom":
        return "custom", {**info, "escape": True}
    if label:
        return label, info
    return await _pick_by_keywords(what, facts, channel, data, info, descs)


async def _pick_by_keywords(what: str, facts: str, channel: str, data: Any,
                            info: dict[str, Any], descs: dict[str, str]
                            ) -> tuple[str, dict[str, Any]]:
    kinds = CHANNEL_KINDS.get(channel, ("chart",))
    pooled = candidates(what, data, limit=30)
    pool = [n for n in pooled if _kind_of(n) in kinds]
    info["fallback"] = {"pool": pool}
    if not pool:
        named = strong_matches(what)[:8]
        if named:
            info["fallback"]["rescue"] = {"from_channel": channel, "pool": named}
            pool = named
        else:
            return default_for(channel), {**info, "via": "channel_default", "why": "预筛无候选"}
    if len(pool) == 1:
        return pool[0], {**info, "via": "prefilter_single"}
    chosen, sub = await template_router.choose(what, facts, pool, descs)
    info.update(sub)
    if chosen:
        return chosen, {**info, "via": "jev"}
    fallback = pool[0] if (sub.get("error") in ("no_key", "no_endpoint")) else default_for(channel)
    return fallback, {**info, "via": "fallback", "fallback": fallback}


def _kind_of(name: str) -> str:
    return kind_map().get(str(name), "")


def explicit_p_line(what: str, channel: str) -> str:
    """The static channel of the chart type the text names; "" when it names none.

    Wording that also asks for animation does not matter: no channel animates, so
    the named chart is still the closest answer.
    """
    if channel in P_LINE_CHANNELS:
        return ""
    hits = strong_matches(what or "")
    if not hits:
        return ""
    mapped = KIND_CHANNEL.get(_kind_of(hits[0]), "")
    return mapped if mapped in P_LINE_CHANNELS else ""


# ── deterministic audit ──────────────────────────────────────────────────────


def _suppress_offscreen_layout_false_positive(audit: dict[str, Any]) -> dict[str, Any]:
    _svg_tags = {"svg", "g", "path", "rect", "circle", "line", "text"}
    detail = audit.get("detail") or {}
    per_scheme = detail.get("per_scheme") or {}
    for scheme in per_scheme.values():
        if not isinstance(scheme, dict) or scheme.get("verdict") != "FAIL":
            continue
        sverdicts = scheme.get("verdicts") or {}
        if sverdicts.get("layout") != "FAIL":
            continue
        lay = (scheme.get("detail") or {}).get("layout") or {}
        culprits = lay.get("culprits") or []
        doc_overflow_x = int(lay.get("docOverflowX") or 0)
        reasons: list[str] = []
        if culprits and all(float(c.get("right", 1)) <= 0 for c in culprits):
            reasons.append("plotly 离屏测量克隆（全部 culprit 右缘 ≤ 0）")
        if doc_overflow_x == 0 and culprits and all(
                str(c.get("tag", "")) in _svg_tags for c in culprits):
            reasons.append("SVG 内部裁剪（docOverflowX=0，溢出组被 svg overflow 裁剪）")
        if reasons:
            sverdicts["layout"] = "WARN"
            scheme["verdict"] = ("WARN" if "FAIL" not in
                                 [str(v).upper() for v in sverdicts.values()] else "FAIL")
            scheme.setdefault("detail", {}).setdefault("layout", {})["suppressed"] = \
                "；".join(reasons) + " → WARN"
    fail_left = [s for s in per_scheme.values()
                 if isinstance(s, dict) and str(s.get("verdict")).upper() == "FAIL"]
    if not fail_left and audit.get("overall") == "FAIL":
        audit["overall"] = "WARN"
    top = audit.get("verdicts") or {}
    for check in list(top):
        states = [str((s.get("verdicts") or {}).get(check) or "").upper()
                  for s in per_scheme.values() if isinstance(s, dict)]
        if states and "FAIL" not in states and "WARN" in states:
            top[check] = "WARN"
    return audit


async def _audit_static(deps: Deps, jobid: str) -> dict[str, Any]:
    try:
        from viz_static.audit_html.impl import AuditRequest, run_audit
        res = await run_audit(deps, AuditRequest(
            path="%s/payload.html" % jobid,
            checks=("layout", "content", "contrast", "console")))
        return _suppress_offscreen_layout_false_positive(res.to_json())
    except Exception as exc:  # noqa: BLE001 - audit failure is non-blocking
        return {"ok": None, "error": "%s: %s" % (type(exc).__name__, str(exc)[:160])}


def _audit_findings(audit: Mapping[str, Any]) -> list[dict[str, str]]:
    """Structured form of the audit failures: one ``static.<check>`` finding per FAIL."""
    findings: list[dict[str, str]] = []
    verdicts = audit.get("verdicts") or {}
    hints = audit.get("hint") or {}
    for name, verdict in verdicts.items():
        if str(verdict).upper() == "FAIL":
            findings.append({
                "code": "static.%s" % name,
                "message": "%s 未过：%s" % (name, hints.get(name, "看 detail 里的探针输出"))})
    return findings


def _audit_problems(audit: Mapping[str, Any]) -> list[str]:
    return [f["message"] for f in _audit_findings(audit)]


def _run_failure(out: Mapping[str, Any]) -> tuple[list[str], list[dict[str, str]]]:
    """Problems/findings for a failed custom-code run.

    Structured information already on ``out`` (e.g. PFAST failures) is kept as is;
    only a bare run failure falls back to ``static.run_failed``.
    """
    if out.get("findings") or out.get("problems"):
        return ([str(p) for p in out.get("problems") or ()],
                list(out.get("findings") or ()))
    stderr = str(out.get("stderr") or "")[-200:]
    text = str(out.get("stderr_tail") or stderr or out.get("message") or "执行失败")[:200]
    return [text], [{"code": "static.run_failed", "message": text}]


async def _escape_custom(deps: Deps, *, jobid: str, job: Path, code: str,
                         expect: dict[str, Any] | None, t0: float,
                         note: dict[str, Any]) -> dict[str, Any]:
    out = await run_code(deps, jobid=jobid, plot_py=code, expect=expect)
    if not out.get("ok"):
        _write_routing(job, {**note, "result": "escape_failed",
                             "message": out.get("message", "")})
        run_problems, run_findings = _run_failure(out)
        return {**out, "problems": run_problems, "findings": run_findings,
                "channel": "chart", "seconds_total": round(time.time() - t0, 1)}
    audit = await _audit_static(deps, jobid)
    _write_routing(job, {**note, "result": "escape", "audit": audit})
    if audit.get("ok") is False:
        return {**out, "audit": audit, "audit_skipped": True, "channel": "chart",
                "seconds_total": round(time.time() - t0, 1)}
    problems = _audit_problems(audit)
    if problems:
        return {**out, "ok": False, "error": "audit_failed", "audit": audit,
                "problems": problems, "findings": _audit_findings(audit),
                "message": ("代码已执行、PFAST 通过，但确定性审计发现问题："
                            + "；".join(problems)[:400]
                            + "。请修复后用同样的 `code` 参数重试。"),
                "seconds_total": round(time.time() - t0, 1)}
    response = {**out, "audit": audit, "channel": "chart",
                "seconds_total": round(time.time() - t0, 1)}
    response.pop("detail", None)
    return response


# ── main P-line execution (returns a plain dict) ─────────────────────────────


class _CustomCodeLoop:
    """Two-attempt autocode loop: write code, run it, audit it, feed problems back."""

    def __init__(self, deps: Deps, jobid: str, expect: dict[str, Any] | None,
                 persona: str, state: str) -> None:
        self.deps = deps
        self.jobid = jobid
        self.expect = expect
        self.persona = persona
        self.state = state
        self.stages: list[dict[str, Any]] = []
        self.problems: list[str] = []
        self.last_findings: list[dict[str, str]] = []

    def _finish(self, out: dict[str, Any], audit: dict[str, Any], t0: float,
                skipped: bool) -> dict[str, Any]:
        extra: dict[str, Any] = {"audit_skipped": True} if skipped else {}
        response = {**out, "audit": audit, **extra, "escape_stages": self.stages,
                    "channel": "chart", "seconds_total": round(time.time() - t0, 1)}
        response.pop("detail", None)
        return response

    async def run(self, t0: float) -> dict[str, Any] | None:
        """Final response on success or skipped audit; ``None`` when both attempts fail."""
        from viz_static.render.autocode import autocode
        for attempt in (1, 2):
            code_src, code_note = await autocode(
                self.state, problems=self.problems or None, persona=self.persona)
            stage: dict[str, Any] = {"attempt": attempt,
                                     "codegen_ms": code_note.get("elapsed_ms"),
                                     "codegen_ok": code_src is not None}
            if not code_src:
                stage["outcome"] = str(code_note.get("error") or "no_code")
                self.stages.append(stage)
                break
            t_run = time.time()
            out = await run_code(self.deps, jobid=self.jobid, plot_py=code_src,
                                 expect=self.expect)
            stage["run_s"] = round(time.time() - t_run, 1)
            if not out.get("ok"):
                stage["outcome"] = "run_failed: " + str(out.get("message") or "")[:120]
                self.problems, self.last_findings = _run_failure(out)
                self.stages.append(stage)
                continue
            audit = await _audit_static(self.deps, self.jobid)
            stage["audit_ms"] = audit.get("elapsed_ms")
            stage["audit_overall"] = audit.get("overall")
            stage_problems = _audit_problems(audit)
            if audit.get("ok") is False:
                stage["outcome"] = "audit_skipped"
                self.stages.append(stage)
                return self._finish(out, audit, t0, skipped=True)
            if stage_problems:
                stage["outcome"] = "audit_failed"
                self.problems = stage_problems
                self.last_findings = _audit_findings(audit)
                self.stages.append(stage)
                continue
            stage["outcome"] = "ok"
            self.stages.append(stage)
            return self._finish(out, audit, t0, skipped=False)
        return None


async def run_static_render(deps: Deps, *, jobid: str, what: str, facts: str = "",
                            title: str = "", data: Any = None, data_ref: str = "",
                            compute: str = "", code: str = "", template: str = "",
                            channel: str = "", params: dict[str, Any] | None = None,
                            theme: str | None = None, height: int = 560,
                            expect: dict[str, Any] | None = None,
                            create_job: bool = False,
                            persona: str = "", ctx_state: str = "",
                            request: Mapping[str, Any] | None = None,
                            ) -> dict[str, Any]:
    """Execute the current P-line behavior; always returns a structured dict."""
    t0 = time.time()
    try:
        job = deps.jobs.resolve(jobid, create=create_job)
    except ValueError as exc:
        return {"ok": False, "jobid": jobid, "error": "bad_jobid", "message": str(exc)}
    req = dict(request or read_request(job))
    what = (what or "").strip()
    facts = (facts or "").strip()
    if code.strip():
        return await _escape_custom(
            deps, jobid=jobid, job=job, code=code, expect=expect, t0=t0,
            note={"via": "explicit_code"})
    if channel in ("none", ""):
        _write_routing(job, {"result": "none", "channel": channel})
        return {"ok": False, "jobid": jobid, "channel": "none",
                "message": ("没有选出要画的图（通道=none）。"
                            "如果你确实需要图，请把 `what` 写得更具体（要展示什么数据/结构）。"),
                "seconds": round(time.time() - t0, 1)}
    if channel not in P_LINE_CHANNELS:
        return {"ok": False, "jobid": jobid, "channel": channel,
                "error": "unsupported_channel",
                "message": "static provider only renders chart/diagram/engine"}
    route_note: dict[str, Any] = {"via": "provider", "channel": channel}
    if template.strip():
        route_note = {"via": "explicit_template", "channel": channel}
    chosen, pick_note = (template.strip(), {"via": "explicit_template", "channel": channel}) \
        if template.strip() else await pick_template(what, facts, channel, data, ctx_state)
    if chosen == "custom":
        loop = _CustomCodeLoop(deps, jobid, expect, persona,
                               ctx_state or _state_for_flat(req, what, facts, data))
        response = await loop.run(t0)
        if response is not None:
            return response
        stages, problems, last_findings = loop.stages, loop.problems, loop.last_findings
        _write_routing(job, {**route_note, "pick": pick_note, "result": "escape_failed",
                             "escape_autocode": stages})
        return {"ok": False, "jobid": jobid, "channel": channel, "error": "escape_needs_code",
                "message": ("自动写码两次未产出合格交互图表"
                            + ("：" + "；".join(s.get("outcome", "") for s in stages)[:300]
                               if stages else "")
                            + "。若你是模型，可再调一次 viz_render 并给 `code` 参数。"),
                "problems": problems if last_findings else [],
                "findings": last_findings,
                "next": "escape_needs_code",
                "routing": {**route_note, "pick": pick_note, "escape_autocode": stages},
                "seconds_total": round(time.time() - t0, 1)}
    if compute.strip():
        from viz_static.render.compute import run_compute
        cres = await run_compute(deps, job=job, source=compute)
        route_note["compute"] = {k: v for k, v in cres.items() if k != "data"}
        if not cres.get("ok"):
            _write_routing(job, {**route_note, "result": "compute_failed"})
            return {"ok": False, "jobid": jobid, "channel": channel,
                    "error": "compute_failed",
                    "message": cres.get("message", "compute 执行失败"),
                    "stderr_tail": cres.get("stderr_tail", ""),
                    "stdout_tail": cres.get("stdout_tail", ""),
                    "compute_error": cres.get("error", ""),
                    "seconds_total": round(time.time() - t0, 1)}
        data = {**(cres.get("data") or {}), **(data or {})}
    data_note: dict[str, Any] = {}
    if data_ref and data is None:
        from viz_core.files.dir_source import CsvTableBinder, DirFileReader
        try:
            path, blob = DirFileReader(job).read(data_ref)
            bound, preview = CsvTableBinder().bind(path.name, blob)
            data = bound
            data_note = {"data_ref": data_ref, "file": path.name, "preview": preview}
            route_note["data_file"] = data_note
        except Exception as exc:  # noqa: BLE001
            _write_routing(job, {**route_note, "data_ref_error": str(exc)[:300]})
            return {"ok": False, "jobid": jobid, "channel": channel,
                    "error": "data_ref_unreadable",
                    "message": ("data_ref=%r 读不了/绑不上：%s"
                                "（直读支持 csv/tsv/xlsx；其他格式请先用终端工具把表格"
                                "转成 CSV 写到本作业目录 table/ 下，再引用它）"
                                % (data_ref, str(exc)[:200])),
                    "seconds_total": round(time.time() - t0, 1)}
    call = _RenderCall(deps, jobid, chosen, theme, height, facts, expect, ctx_state, persona,
                       title, data_ref)
    af_params: dict[str, Any] | None = None
    if data is None and not params and chosen != "custom":
        from viz_static.render.autofit import autofit
        af, af_note = await autofit(chosen, catalog_schema(chosen), ctx_state, facts,
                                    persona=persona)
        route_note["autofit"] = {**af_note, "ok": af is not None}
        if af:
            data = af_params = af
    merged, adjusted = call.merge(data, params)
    missing = missing_required(chosen, merged)
    if missing:
        _write_routing(job, {**route_note, "pick": pick_note, "template": chosen,
                             "missing_required": missing, "adjusted": adjusted})
        return {"ok": False, "jobid": jobid, "channel": channel, "name": chosen,
                "error": "missing_required", "missing": missing,
                "message": ("模板 %s 还缺这些数据字段：%s。请在 `data` 里补上它们"
                            "（键名照抄；值给数组或数值）。" % (chosen, "、".join(missing))),
                "seconds_total": round(time.time() - t0, 1)}
    out, adjusted = await call.run(merged, adjusted, af_params, route_note)
    _write_routing(job, {**route_note, "pick": pick_note, "template": chosen,
                         "adjusted": adjusted, "ok": bool(out.get("ok"))})
    out["channel"] = channel
    out["jobid"] = jobid
    out["routing"] = {**route_note, "pick": pick_note}
    if adjusted:
        out["adjusted_keys"] = adjusted
    out["seconds_total"] = round(time.time() - t0, 1)
    return out


@dataclass(frozen=True)
class _RenderCall:
    """一次模板渲染的固定入参；autofit 产参被校验拒绝时做**一次**修复回合。"""

    deps: Deps
    jobid: str
    name: str
    theme: str | None
    height: int
    summary: str
    expect: dict[str, Any] | None
    ctx_state: str
    persona: str
    title: str
    data_ref: str

    async def _render(self, params: dict[str, Any]) -> dict[str, Any]:
        return await self.deps.gate.run_blocking(
            _render_blocking, self.deps, self.jobid, self.name, params, self.theme,
            self.height, self.summary, self.expect)

    def merge(self, data: Any, params: Any) -> tuple[dict[str, Any], list[str]]:
        """净化 `data`、叠加显式 `params`，补 title / data_ref。"""
        merged, adjusted = fit_params(self.name, data, params)
        if self.title and not merged.get("title"):
            merged["title"] = self.title
        if self.data_ref:
            merged.setdefault("data_ref", self.data_ref)
        return merged, adjusted

    async def run(self, merged: dict[str, Any], adjusted: list[str],
                  fitted: dict[str, Any] | None, route_note: dict[str, Any],
                  ) -> tuple[dict[str, Any], list[str]]:
        """渲染；`fitted`（autofit 原始产物）被校验拒绝时，把字段级清单发回模型重试一次。"""
        out = await self._render(merged)
        problems = out.get("param_errors") or []
        if not (fitted and out.get("invalid_params") and problems):
            return out, adjusted
        from viz_static.render.autofit import RepairRequest, autofit_repair
        repaired, note = await autofit_repair(
            RepairRequest(self.name, catalog_schema(self.name), self.ctx_state, self.summary,
                          fitted, tuple(problems)), persona=self.persona)
        route_note["autofit_repair"] = {**note, "ok": repaired is not None,
                                        "first_errors": len(problems)}
        if not repaired:
            return out, adjusted
        merged2, adjusted2 = self.merge(repaired, None)
        if missing_required(self.name, merged2):
            return out, adjusted
        return await self._render(merged2), adjusted2


def _render_blocking(deps: Deps, jobid: str, name: str, params: dict[str, Any],
                     theme: str | None, height: int, summary: str,
                     expect: dict[str, Any] | None) -> dict[str, Any]:
    return render_to_job(deps, jobid=jobid, name=name, params=params, theme=theme,
                         height=height, summary=summary, expect=expect)


# ── Provider implementation ──────────────────────────────────────────────────


def _artifact(out: Mapping[str, Any]) -> Artifact:
    media = str(out.get("media") or "")
    kind = {"svg": "svg", "html": "html"}.get(media, "html")
    return Artifact(kind=kind, presentation=Presentation.INLINE_HTML.value,
                    media_type={"svg": "image/svg+xml", "html": "text/html"}.get(media, ""),
                    filename=("payload." + ("svg" if media == "svg" else "html")) if media else "",
                    bytes=int(out.get("bytes") or 0), metadata={
                        "jobid": str(out.get("jobid") or ""),
                        "name": str(out.get("name") or ""),
                        "seconds": out.get("seconds"),
                        "pfast": out.get("pfast") or {},
                    })


def _to_result(out: Mapping[str, Any], request: RenderRequest, t0: float) -> RenderResult:
    problems = out.get("problems") or []
    artifact = _artifact(out)
    return RenderResult(
        ok=bool(out.get("ok")),
        artifact_id=request.jobid,
        jobid=request.jobid,
        kind=str(out.get("kind") or ""),
        presentation=Presentation.INLINE_HTML.value,
        title=str(out.get("title") or request.title or ""),
        metadata={"artifact": artifact, "jobid": request.jobid,
                  "seconds_total": out.get("seconds_total"),
                  "adjusted_keys": out.get("adjusted_keys") or [],
                  "missing": out.get("missing") or []},
        problems=tuple(str(p) for p in problems),
        findings=tuple(Problem(code=str(f["code"]), message=str(f["message"]))
                       for f in out.get("findings") or ()),
        next=str(out.get("next") or ""),
        error=str(out.get("error") or ""),
        message=str(out.get("message") or ""),
        channel=str(out.get("channel") or ""),
        name=str(out.get("name") or ""),
        media=str(out.get("media") or ""),
        bytes=int(out["bytes"]) if out.get("bytes") is not None else None,
        pfast=out.get("pfast"),
        routing=out.get("routing") or {},
    )


CAPABILITIES_FILE = Path(__file__).with_name("capabilities.json")


def load_capabilities(path: Path = CAPABILITIES_FILE) -> tuple[CategorySpec, ...]:
    """Load category declarations from the package data file; fail loudly."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            raise ValueError("top level must be a list of category objects")
        return tuple(CategorySpec.from_dict(item) for item in raw)
    except (OSError, ValueError, TypeError) as exc:
        raise ValueError("invalid static capabilities file %s: %s: %s"
                         % (path, type(exc).__name__, exc)) from exc


class StaticProvider:
    """Concrete P-line provider (chart/diagram/engine)."""

    name = "viz-static"
    channels = P_LINE_CHANNELS

    def __init__(self, deps: Deps) -> None:
        self.deps = deps

    def capabilities(self) -> tuple[CategorySpec, ...]:
        """Category declarations for the planner."""
        return load_capabilities()

    def override(self, request: RenderRequest,
                 snapshot: ContextSnapshot | None = None,
                 *, classified_channel: str = "") -> str | None:
        """Return a static channel when the brief explicitly names a static chart.

        The router may call this after classification. ``explicit_p_line`` does the
        same check for callers that know the classified channel.
        """
        classified = str(classified_channel or "")
        if not classified:
            # Compatibility: some callers put the classification into the request options.
            classified = str((request.options or {}).get("classified_channel") or "")
        forced = explicit_p_line(request.brief, classified)
        return forced or None

    async def render(self, ctx: RenderContext) -> RenderResult:
        t0 = time.time()
        request = ctx.request
        options = dict(request.options or {})
        snapshot = ctx.snapshot
        request_data = dict(snapshot.data) if snapshot is not None else {}
        out = await run_static_render(
            self.deps,
            jobid=request.jobid,
            what=request.brief,
            facts=request.facts,
            title=request.title,
            data=options.get("data"),
            data_ref=request.data_ref or str(options.get("data_ref") or ""),
            compute=str(options.get("compute") or ""),
            code=str(options.get("code") or ""),
            template=str(options.get("template") or ""),
            channel=str(ctx.channel or options.get("channel") or "chart"),
            params=options.get("params"),
            theme=options.get("theme"),
            height=int(options.get("height") or 560),
            expect=options.get("expect"),
            create_job=bool(options.get("create_job")),
            persona=str(options.get("persona") or ""),
            request=request_data,
        )
        return _to_result(out, request, t0)


async def run_viz_render(deps: Deps, *, jobid: str, what: str, facts: str = "",
                         anchors: str = "", discipline: str = "", title: str = "",
                         data: Any = None, data_ref: str = "", compute: str = "",
                         code: str = "", template: str = "",
                         channel_override: str = "", params: dict[str, Any] | None = None,
                         theme: str | None = None, height: int = 560,
                         expect: dict[str, Any] | None = None,
                         create_job: bool = False) -> dict[str, Any]:
    """Compatibility wrapper around ``run_static_render``."""
    channel = str(channel_override or "chart")
    return await run_static_render(
        deps, jobid=jobid, what=what, facts=facts, title=title, data=data,
        data_ref=data_ref, compute=compute, code=code, template=template,
        channel=channel, params=params, theme=theme, height=height,
        expect=expect, create_job=create_job)


def diagnostics(deps: Deps | None = None) -> dict[str, Any]:
    try:
        entries = catalog()
    except Exception as exc:  # noqa: BLE001
        from viz_static.chart.impl import kit_dir
        return {"chart": {"kit_dir": kit_dir(), "loaded": False,
                          "error": f"{type(exc).__name__}: {exc}"[:200]}}
    by_kind: dict[str, int] = {}
    for entry in entries:
        by_kind[str(entry["kind"])] = by_kind.get(str(entry["kind"]), 0) + 1
    from viz_static.chart.impl import kit_dir
    return {"chart": {"kit_dir": kit_dir(), "loaded": True,
                      "templates": len(entries), "by_kind": by_kind,
                      "escape_hatch_default": "off"}}


__all__ = ["StaticProvider", "load_capabilities", "run_static_render", "run_viz_render", "pick_template",
           "explicit_p_line", "diagnostics"]
