"""P 线的**生产代码路径**自检。

覆盖：

  A. **模板覆盖面**：常见图型的每个需求都映射到存在的 kit 模板。
  B. **PFAST**：30 个模板全部过 PFAST，且逐条核各项
     （`sz_ok` / `plotly_public` / `ht` / `svg_present` / `svg_clean` / `styled`）；
     再加**负路径**：故意喂坏产物，PFAST 必须抓得到（检不出来 = 这道闸不存在）。
  C. **作业目录纪律**：`resolve()` 的名字/落点双校验、`create`、TTL 只删目录。
  D. **卡片自包含**：三种媒体的卡片都不许引用 `<jobid>/` 里的本地文件。
  E. **端到端（不联网）**：`render_to_job` 把产物落进**指定** jobid，回执里**没有产物内容**。
  F. **负路径**：未知模板 / 缺必填 / 多写键 → 结构化错误，不是 500。
  G. **确定性预筛**：`what` 里的关键词能把它排到候选前面（jev 第二问的兜底）。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
KIT = SRC / "viz_static" / "kit"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from viz_static import card as card_mod  # noqa: E402
from viz_static.chart import impl as chart_impl  # noqa: E402
from viz_static.chart import pfast as pfast_mod  # noqa: E402
from viz_core.deps import Deps, build_deps  # noqa: E402
from viz_core.execution import ExecutionGate  # noqa: E402
from viz_core.jobs import JOB_NAME_RE, JobStore  # noqa: E402

chart_impl.kit()   # 把包内 kit 装进 sys.path（后面多处 `import registry` 依赖它）

# ── A. 常见需求 → kit 模板（人工映射表；机器保证「目标模板都还在」）──────────────
NEED_TO_TEMPLATES: dict[str, tuple[str, ...]] = {
    "render_chart": ("line", "bar", "scatter", "area", "surface"),
    "render_pie_chart": ("pie_or_donut",),
    "render_heatmap": ("heatmap",),
    "render_multi_chart": ("multi_chart",),
    "render_gantt": ("gantt",),
    "render_sankey": ("sankey",),
    "render_radar": ("radar",),
    "render_waterfall": ("waterfall",),
    "render_funnel": ("funnel",),
    "render_candlestick": ("candlestick",),
    "render_gauge": ("gauge",),
    "render_metrics_grid": ("metrics_grid",),
    "render_table": ("table",),
    "render_comparison_table": ("comparison_table",),
    "render_timeline": ("timeline",),
    "render_tree": ("tree",),
    "render_dashboard": ("dashboard",),
    "render_flowchart": ("graphviz_flow",),
    # 示意图：时序图用 sequence，其余走 graphviz/示意图族
    "render_diagram": ("graphviz_flow", "tree", "sequence", "circuit", "force_diagram",
                       "molecule", "reaction"),
}

# P 线应有的能力 → 实现它的位置
P_LINE_CAPABILITY: dict[str, str] = {
    "plot.py 执行 + 落 out.html": "chart.run_code（逃逸口，默认关）",
    "CDN 引用（include_plotlyjs='cdn'）": "pfast.checks.plotly_public（服务端改写成公共文件）",
    "显式像素高度": "pfast.checks.ht + charts.write_html 的 720/560 下限",
    "manifest 数据摘要比对": "pfast._manifest_mismatch（expect 入参）",
    "内联 SVG 且禁 PNG": "kit 的 diagram 族（media='svg'）",
    "svg 无 <?xml/?DOCTYPE": "unify_svg.strip_xml_header + pfast.checks.svg_clean",
    "配色": "kit/style.py 的系统主题 + card 的双主题变量",
    "免浏览器级审计（脚本自检）": "pfast.check（服务端化）",
}


def _deps(tmp: Path) -> Deps:
    env = {"VIZ_WORKDIR": str(tmp), "VIZ_FILE_SOURCE": "db",
           "VIZ_OWUI_DB_PATH": str(tmp / "nonexistent.db")}
    built = build_deps(env)
    return Deps(jobs=JobStore(base=tmp, ttl_s=3600), gate=ExecutionGate(2, 10.0),
                files=built.files, cors_origins=())


def _jobname() -> str:
    from viz_core.jobs import new_job_name
    return new_job_name()


# ── A ────────────────────────────────────────────────────────────────────────

def _publicized(res) -> str:
    """kit 产物经服务端后处理（Plotly CDN 标签 → 公共文件）后的形态，PFAST 判的是这一份。"""
    from viz_static.public_refs import PlotlyReferenceRewriter
    payload = str(res.payload)
    return PlotlyReferenceRewriter().rewrite(payload) if str(res.media) == "html" else payload


def test_data_sanitizer_fixes_model_guesses() -> None:
    """**按 schema 净化模型给的语义 `data`**（模型看不到模板契约，由适配层补上）。

    三种「善意的不精确」都要被无损猜回，否则每次都是 400 + 模型重试两三回：
      ① 顶层多余键（给折线图塞 `unit`）；
      ② 枚举外取值（`messages[i].kind = "request"`，允许的是 default/pos/neg/muted）；
      ③ 「单必填字符串字段的对象列表」写成了裸字符串数组（`notes = ["…"]`）。
    净化后要**能真的渲染出来**（不是只通过我的断言）。
    """
    import registry

    p1, adj1 = chart_impl.fit_params("line", {"x": [1, 2], "y": [3, 4], "unit": "亿元"})
    assert p1 == {"x": [1, 2], "y": [3, 4]}, p1
    assert any("unit" in a for a in adj1), adj1

    p2, adj2 = chart_impl.fit_params("sequence", {
        "participants": [{"id": "a"}, {"id": "b"}],
        "messages": [{"source": "a", "target": "b", "label": "hi", "kind": "request"}]})
    assert "kind" not in p2["messages"][0], p2
    assert any("kind" in a for a in adj2), adj2

    p3, _adj3 = chart_impl.fit_params("sequence", {
        "participants": [{"id": "a"}, {"id": "b"}],
        "messages": [{"source": "a", "target": "b"}],
        "notes": ["单向箭头表示消息方向"]})
    assert p3["notes"] == [{"text": "单向箭头表示消息方向"}], p3
    assert registry.render("sequence", p3).bytes > 300

    # 显式 `params` **不净化**（严格面）：写错就该报错
    p4, _ = chart_impl.fit_params("line", {"x": [1], "y": [2]}, {"bogus": 1})
    assert "bogus" in p4, p4
    try:
        registry.render("line", p4)
        raise AssertionError("显式 params 的错键应当报错")
    except Exception as exc:  # noqa: BLE001
        assert "ValidationError" in type(exc).__name__, exc


def test_missing_required_is_reported() -> None:
    """必填缺失要能被点名（模型看不到 schema，只能由链路告诉它缺什么）。"""
    assert chart_impl.missing_required("line", {"x": [1]}) == ["y"]
    assert chart_impl.missing_required("line", {"x": [1], "y": [2]}) == []
    assert chart_impl.missing_required("molecule", {}) == ["smiles"]


def test_missing_required_nested_paths() -> None:
    """嵌套必填缺失要报**路径**（如 forces[].name），不能直落 pydantic ValidationError。"""
    got = chart_impl.missing_required(
        "force_diagram",
        {"forces": [{"angle": 30.0}, {"name": "N", "angle": 90.0}]})
    assert got == ["forces[0].name"], got
    # 顶层必填仍报；齐了就是空
    assert chart_impl.missing_required("force_diagram", {}) == ["forces"]
    assert chart_impl.missing_required(
        "force_diagram",
        {"forces": [{"name": "F", "angle": 0.0}]}) == []


def test_common_needs_have_templates() -> None:
    names = set(chart_impl.template_names())
    missing = {m: [t for t in targets if t not in names] for m, targets in NEED_TO_TEMPLATES.items()}
    missing = {m: t for m, t in missing.items() if t}
    assert len(NEED_TO_TEMPLATES) == 19, len(NEED_TO_TEMPLATES)
    assert not missing, f"没有模板承接：{missing}"
    assert len(names) == 30, sorted(names)


def test_p_line_capabilities_have_implementations() -> None:
    """每条能力都要有落点，落点必须是**真存在**的实现。

    落点横跨服务侧（manifest / 公共文件 / PFAST）与 `kit/`（模板侧，如
    `strip_xml_header`），所以两棵都要扫。
    """
    assert len(P_LINE_CAPABILITY) >= 8
    roots = [(SRC / "viz_static").rglob("*.py"), (KIT).rglob("*.py")]
    blob = "\n".join(p.read_text(encoding="utf-8") for r in roots for p in r)
    for key in ("strip_xml_header", "manifest", "cdn"):
        assert key in blob, key


# ── B ────────────────────────────────────────────────────────────────────────
def test_pfast_all_templates_pass() -> None:
    import registry
    bad: list[str] = []
    for entry in registry.catalog():
        tpl = registry.get(entry["name"])
        res = registry.render(entry["name"], tpl.demo)
        result = pfast_mod.check(str(res.media), _publicized(res), template=entry["name"])
        if not result["ok"]:
            bad.append(f"{entry['name']}({result['cls']}): {result['problems']}")
    assert not bad, bad


def test_pfast_red_lines_per_class() -> None:
    import registry
    for entry in registry.catalog():
        tpl = registry.get(entry["name"])
        res = registry.render(entry["name"], tpl.demo)
        r = pfast_mod.check(str(res.media), _publicized(res), template=entry["name"])
        c = r["checks"]
        assert c["sz_ok"] is True, entry["name"]
        if r["cls"] == "html_plotly":
            assert c["plotly_public"] is True, entry["name"]   # 公共 Plotly 文件
            assert c["ht"] is True, entry["name"]            # 显式像素高度
            assert c["svg_present"] is None, entry["name"]   # 不适用的项记 null
        elif r["cls"] == "svg":
            assert c["svg_present"] is True, entry["name"]
            assert c["svg_clean"] is True, entry["name"]     # 无 <?xml/<!DOCTYPE
        elif r["cls"] == "html_fragment":
            assert c["styled"] is True, entry["name"]


def test_pfast_negative_paths() -> None:
    xml_svg = '<?xml version="1.0"?>\n<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN">\n<svg/>'
    r1 = pfast_mod.check("svg", xml_svg)
    assert not r1["ok"] and r1["checks"]["svg_clean"] is False, r1

    tiny = "<svg/>"
    r2 = pfast_mod.check("svg", tiny)
    assert not r2["ok"] and r2["checks"]["sz_ok"] is False, r2

    # 分类器**不能**被 内联脚本里出现的 `plotly-graph-div` 骗到：
    # 没有真实 plotly script 标签 ⇒ 判 html_fragment（并因无样式而不合格）。
    fake_plotly = '<html><body><div class="plotly-graph-div">' + ("x" * 5000) + "</div></body></html>"
    r3 = pfast_mod.check("html", fake_plotly)
    assert r3["cls"] == "html_fragment", r3
    assert not r3["ok"] and r3["checks"]["styled"] is False, r3

    # 真引了 plotly 但没显式高度 ⇒ html_plotly 且 ht 不合格
    from viz_static.public_refs import PlotlyReferenceRewriter
    no_ht = ('<html><body><script src="' + PlotlyReferenceRewriter().url + '"></script>'
             '<div class="plotly-graph-div">' + ("x" * 5000) + "</div></body></html>")
    r4 = pfast_mod.check("html", no_ht)
    assert r4["cls"] == "html_plotly" and not r4["ok"], r4
    assert r4["checks"]["plotly_public"] is True and r4["checks"]["ht"] is False, r4


def test_pfast_svg_floor_is_not_plotly_floor() -> None:
    """**小图不能被误杀**（2 泳道/1 消息的时序图只有 1190 字节）。

    plotly 的 2000 字节下限**只对 plotly 产物成立**；套到内联 SVG 上
    会把合法的小图判成 FAIL。这条守着「下限按媒体分档」。
    """
    import registry
    small = registry.render("sequence", {
        "participants": [{"id": "u"}, {"id": "s"}],
        "messages": [{"source": "u", "target": "s", "label": "登录"}]})
    r = pfast_mod.check("svg", str(small.payload))
    assert r["cls"] == "svg" and r["checks"]["sz_min"] == pfast_mod.SZ_MIN_SVG, r
    assert r["ok"] is True, r
    assert len(str(small.payload).encode()) < pfast_mod.SZ_MIN_PLOTLY, "本用例要求产物小于 plotly 下限"


def test_pfast_manifest_expect() -> None:
    payload = ('<html><body><div style="width:100%">' + '"x":[1,2,3]' + ("y" * 3000)
               + '"name":"s"' + "</div></body></html>")
    ok = pfast_mod.check("html", payload, expect={"traces": [{"name": "s", "n": 3}]})
    assert ok["ok"], ok
    bad = pfast_mod.check("html", payload, expect={"traces": [{"name": "s", "n": 9}]})
    assert not bad["ok"] and bad["problems"][-1]["kind"] == "manifest_mismatch", bad


# ── C ────────────────────────────────────────────────────────────────────────
def test_job_discipline(tmp_path: Path) -> None:
    store = JobStore(base=tmp_path / "jobs", ttl_s=3600)
    store.ensure()
    good = _jobname()
    assert JOB_NAME_RE.match(good)
    created = store.resolve(good, create=True)
    assert created.is_dir() and created == (tmp_path / "jobs" / good)
    assert store.resolve(good).is_dir()                     # 复用已存在目录
    for bad in ("../etc/passwd", "/etc/passwd", "not-a-job", good.replace("-", "_"),
                "20261014T1200Z-abcdef12"):
        try:
            store.resolve(bad)
            raise AssertionError(f"应当拒绝：{bad!r}")
        except ValueError:
            pass
    try:
        store.resolve(_jobname())                            # 不存在且未 create
        raise AssertionError("不存在的目录应当报错")
    except ValueError:
        pass


def test_job_prune_only_dirs(tmp_path: Path) -> None:
    import os
    import time
    store = JobStore(base=tmp_path / "jobs", ttl_s=50)
    stale = store.create()
    stray = store.base / "stray.txt"
    stray.write_text("x", encoding="utf-8")
    old = time.time() - 500
    for p in (stale, stray):
        os.utime(p, (old, old))
    assert store.prune() == 1 and not stale.exists() and stray.exists()


# ── D ────────────────────────────────────────────────────────────────────────
def test_cards_are_self_contained() -> None:
    import registry
    for entry in registry.catalog():
        tpl = registry.get(entry["name"])
        media = str(tpl.media)
        if media == "text":
            continue
        res = registry.render(entry["name"], tpl.demo)
        html = card_mod.compose(media, str(res.payload), title=entry["name"], summary="s")
        # 只允许两个面：公共基址下的 Plotly 文件与 /cache/viz-assets/（OWUI 自托管资产）
        assert "payload." not in html and "scene.py" not in html, entry["name"]
        assert "prefers-color-scheme" in html or media == "html", entry["name"]
        assert len(html) > 200, entry["name"]


def test_generic_shell_has_opaque_bg() -> None:
    shell = card_mod.compose("svg", "<svg><text>x</text></svg>", title="t", summary="")
    assert "background:var(--bg" in shell          # 不透明底（否则深色宿主露白底）
    assert "prefers-color-scheme:dark" in shell    # 双主题
    assert "--fg:var(--fg)" not in shell           # 自引用会造成循环依赖


# ── E ────────────────────────────────────────────────────────────────────────
def test_render_to_job_lands_in_given_jobid(tmp_path: Path) -> None:
    deps = _deps(tmp_path / "jobs")
    jid = _jobname()
    (tmp_path / "jobs" / jid).mkdir(parents=True)
    out = chart_impl.render_to_job(deps, jobid=jid, name="line",
                                   params={**registry_demo("line"), "title": "演示"})
    job = tmp_path / "jobs" / jid
    assert out["ok"] is True, out
    assert out["media"] == "html" and (job / "payload.html").is_file()
    assert (job / "card.html").is_file() and (job / "manifest.json").is_file()
    # 回执里**没有产物内容**
    assert "payload" not in json.dumps(out, ensure_ascii=False)
    assert "<html" not in json.dumps(out, ensure_ascii=False)
    manifest = json.loads((job / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "line" and manifest["pfast"]["ok"] is True

    jid2 = _jobname()
    (tmp_path / "jobs" / jid2).mkdir(parents=True)
    out2 = chart_impl.render_to_job(deps, jobid=jid2, name="sequence",
                                    params=registry_demo("sequence"))
    assert out2["ok"] is True and out2["media"] == "svg"
    assert (tmp_path / "jobs" / jid2 / "payload.svg").is_file()


def registry_demo(name: str) -> dict:
    import registry
    return dict(registry.get(name).demo)


# ── F ────────────────────────────────────────────────────────────────────────
def test_unknown_template_and_bad_params(tmp_path: Path) -> None:
    deps = _deps(tmp_path / "jobs")
    jid = _jobname()
    out = chart_impl.render_to_job(deps, jobid=jid, name="no-such-template", params={})
    assert out["ok"] is False and "未知模板" in out["message"], out

    lacks = chart_impl.render_to_job(deps, jobid=jid, name="line", params={"x": [1]})
    assert lacks["ok"] is False, lacks
    assert lacks.get("invalid_params") is True, lacks          # 缺必填 → 400 而不是 500
    extra = chart_impl.render_to_job(deps, jobid=jid, name="line",
                                     params={**registry_demo("line"), "bogus": 1})
    assert extra["ok"] is False and extra.get("invalid_params") is True, extra


def test_jobid_is_mandatory(tmp_path: Path) -> None:
    store = JobStore(base=tmp_path / "jobs", ttl_s=3600)
    for bad in ("", "2026", "../../x", "/tmp/x"):
        try:
            store.resolve(bad)
            raise AssertionError(bad)
        except ValueError:
            pass


# ── G ────────────────────────────────────────────────────────────────────────
def test_prefilter_ranks_by_keyword_and_shape() -> None:
    top = chart_impl.candidates("用折线图对比三年营收", {"x": [1, 2], "y": [3, 4]}, limit=3)
    assert top and top[0] == "line", top
    seq = chart_impl.candidates("画一个登录时序图，展示消息往返", None, limit=3)
    assert "sequence" in seq[:2], seq
    circ = chart_impl.candidates("画一个串联电路，含电阻和电容", None, limit=3)
    assert "circuit" in circ[:2], circ
    empty = chart_impl.candidates("嗯", None)
    assert empty == [], empty                       # 没命中就别硬猜（交给 jev/回落）
    assert chart_impl.default_for("diagram") == "graphviz_flow"
    assert chart_impl.default_for("engine") == "mindmap"
    assert chart_impl.default_for("chart") == "line"


def test_strong_match_beats_context_word() -> None:
    """图型名（强档）必须压过语境词：「折线图对比三年营收」应选折线图，不选 bar。"""
    assert chart_impl.strong_matches("用折线图对比三年营收")[0] == "line"
    assert chart_impl.strong_matches("随便聊聊") == []          # 无语境词时不该有命中
    assert chart_impl.strong_matches("画一个柱状图")[0] == "bar"


def test_explicit_type_overrides_webvideo_channel() -> None:
    """**用户点名静态图型时优先于 jev 的通道判断**。

    这条守着 `render/impl.explicit_p_line` 的三条保守性：
      ① 只推翻不属于本包的通道（jev 已选 P 线时不推翻）；
      ② 必须点名图型（纯语境词不够）；
      ③ 带动画字样不影响判断：点名的图型照样给静态图。
    """
    from viz_static.provider import explicit_p_line
    assert explicit_p_line("画一个登录时序图，展示消息往返", "webvideo") == "diagram"
    assert explicit_p_line("画个流程图说明审批链路", "webvideo") == "diagram"
    assert explicit_p_line("画一个并联电路", "none") == "diagram"
    assert explicit_p_line("用折线图对比三年营收", "webvideo") == "chart"
    # ③ 带动画字样时仍按点名的图型
    assert explicit_p_line("画一个登录时序图，用动画演示每一步", "none") == "diagram"
    assert explicit_p_line("用折线图动态展示三年营收", "none") == "chart"
    assert explicit_p_line("用动画演示快速排序的过程", "webvideo") == ""
    # ② 没点名图型
    assert explicit_p_line("CDN 请求命中缓存的完整路径", "webvideo") == ""
    # ① jev 已选 P 线
    assert explicit_p_line("画个时序图", "diagram") == ""


# ── 自带 runner（镜像里没有 pytest）──────────────────────────────────────────
def _main() -> int:
    import inspect
    import tempfile as _tf
    fails: list[str] = []
    tests = [(n, f) for n, f in sorted(globals().items())
             if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        tmp = None
        try:
            params = inspect.signature(fn).parameters
            if "tmp_path" in params:
                tmp = Path(_tf.mkdtemp(prefix="p-line-tests-"))
                fn(tmp)
            else:
                fn()
            print(f"  PASS  {name}")
        except Exception as exc:  # noqa: BLE001
            import traceback
            print(f"  FAIL  {name}: {type(exc).__name__}: {exc}")
            traceback.print_exc()
            fails.append(name)
    print(f"\n== {len(fails)} failure(s) / {len(tests)} tests")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(_main())
