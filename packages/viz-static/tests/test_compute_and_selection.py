"""模板选择、`surface_func`、`compute` 与代码逃逸口的回归测试。

覆盖四件事：
  ① 选模板：「…方向图曲面」预筛命中 surface + `pick_template` 跨通道抢救
     （jev 误判 diagram 时通道内零命中，不能退到 graphviz_flow）；
  ② kit 模板 `surface_func`（3D 函数曲面：表达式 → 模板自算网格）正负路径；
  ③ `compute`（viz_render 内置科学计算入口）：happy / 语法错 / 超时 / 无 JSON / 空串；
  ④ `viz_render(template=…, compute=…)` 显式模板全链路（不依赖 jev 配置）。
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from viz_core.deps import Deps, build_deps  # noqa: E402
from viz_core.jobs import JobStore, new_job_name  # noqa: E402
from viz_core.execution import ExecutionGate  # noqa: E402
from viz_static.chart import impl as chart_impl  # noqa: E402
from viz_static.render.compute import run_compute  # noqa: E402
from viz_static.provider import pick_template, run_viz_render  # noqa: E402

chart_impl.kit()          # 注入包内 kit 到 sys.path（后续 `import registry` 可用）


def _deps(tmp: Path) -> Deps:
    env = {"VIZ_WORKDIR": str(tmp), "VIZ_FILE_SOURCE": "db",
           "VIZ_OWUI_DB_PATH": str(tmp / "nonexistent.db")}
    built = build_deps(env)
    return Deps(jobs=JobStore(base=tmp, ttl_s=3600), gate=ExecutionGate(2, 10.0),
                files=built.files, cors_origins=())


# ── ① 路由缺陷 ────────────────────────────────────────────────────────────────
def test_surface_hints_hit_direction_pattern() -> None:
    """「三维归一化方向图曲面」这类拼接措辞必须命中 surface。

    词表只是回退路，但 `strong_matches` / `candidates` 是回退路的组件。
    """
    text = "画平板天线（8×8 均匀矩形阵）三维归一化方向图曲面，主瓣与旁瓣"
    assert chart_impl.strong_matches(text)[0] == "surface", chart_impl.strong_matches(text)
    assert "surface" in chart_impl.candidates(text, None, limit=8)


def test_pick_template_flat_main_path() -> None:
    """主路：flat choice（stub 掉网络）—— 3 轮上下文 state + 30+custom 候选。"""
    from viz_static.render import template_router as tr

    calls: list[dict] = []

    def fake_post(endpoint, model, key, state, questions, timeout):
        calls.append({"state": state, "questions": questions})
        return {"answers": {"template": {"choice": "surface", "confidence": 0.7},
                            "confidence": {"noul": 0.8}}}

    orig = tr._post
    tr._post = fake_post
    try:
        state = "【对话前文】\n- 用户：讲天线\n【本轮请求】画方向图曲面\n" + tr.META_CRITERION
        chosen, note = asyncio.run(pick_template("画方向图曲面", "", "diagram", None, state))
    finally:
        tr._post = orig
    assert chosen == "surface", (chosen, note)
    assert note.get("via") == "jev_flat", note
    q = calls[0]["questions"]["template"]
    assert "custom" in q["criteria"], q["criteria"].keys()
    assert len(q["criteria"]) == 31, len(q["criteria"])          # 30 模板 + custom
    assert "最希望看到哪种图" in calls[0]["state"]


def test_pick_template_flat_escape() -> None:
    """flat 选到 custom ⇒ 原样上抛（run_viz_render 层回 escape_needs_code）。"""
    from viz_static.render import template_router as tr

    def fake_post(endpoint, model, key, state, questions, timeout):
        return {"answers": {"template": {"choice": "custom", "confidence": 0.6}}}

    orig = tr._post
    tr._post = fake_post
    try:
        chosen, note = asyncio.run(pick_template("可拖动筛选的交互图表", "", "chart", None))
    finally:
        tr._post = orig
    assert chosen == "custom" and note.get("escape") is True, (chosen, note)


def test_pick_template_falls_back_to_keywords_on_jev_error() -> None:
    """jev 失败 ⇒ 词表回退：点名抢救在回退路里生效。"""
    from viz_static.render import template_router as tr

    def fake_post(endpoint, model, key, state, questions, timeout):
        return {"__error__": "http_500"}

    orig = tr._post
    tr._post = fake_post
    try:
        chosen, note = asyncio.run(pick_template(
            "画平板天线三维归一化方向图曲面", "", "diagram", None))
    finally:
        tr._post = orig
    assert chosen == "surface", (chosen, note)
    assert note.get("fallback", {}).get("rescue", {}).get("from_channel") == "diagram", note


# ── ② surface_func ───────────────────────────────────────────────────────────
def test_surface_func_demo_renders() -> None:
    import registry
    res = registry.render("surface_func", registry.get("surface_func").demo)
    assert res.media == "html" and res.bytes > 5000, (res.media, res.bytes)
    assert "plotly" in res.payload


def test_surface_func_antenna_expr() -> None:
    """天线语境的端到端表达式（8 元均匀阵方向图）。

    阵因子用 `np.sinc(4u)/np.sinc(u)` 恒等式（sinc(0)=1 自带零点极限），
    而不是 sin(Nψ/2)/(N sin(ψ/2)) 裸除式 —— 后者在零陷处 0/0 = nan（ nan 守卫会拦）。
    """
    import registry
    theta = "np.sin(np.sqrt(x**2 + y**2) * np.pi / 180)"
    params = {
        "expr": ("-20 * np.log10(np.maximum(np.abs("
                 f"np.sinc(4 * {theta}) / np.sinc({theta})"
                 "), 1e-4))"),
        "x_range": [0, 90], "y_range": [0, 360], "n": 61,
        "title": "8 元阵方向图", "zaxis_title": "dB",
    }
    res = registry.render("surface_func", params)
    assert res.media == "html" and res.bytes > 5000


def test_surface_func_negative() -> None:
    import registry
    for label, params in (
        ("未定义变量", {"expr": "x + z"}),          # 名字空间只有 np/x/y → NameError → 中文包装
        ("range 反向", {"expr": "x + y", "x_range": [5, -5]}),
        ("nan 域", {"expr": "np.sqrt(x - 100)", "x_range": [0, 10]}),
    ):
        try:
            registry.render("surface_func", params)
            raise AssertionError(f"{label}: 应该报错却出图了")
        except ValueError:
            pass                      # 契约/实现的中文可照做错误
    try:
        registry.render("surface_func", {"expr": "x + y", "n": 300})
        raise AssertionError("n 越界应该 ValidationError")
    except Exception as exc:          # noqa: BLE001 —— ValidationError 是 Exception 子类
        assert type(exc).__name__ == "ValidationError", type(exc).__name__


# ── ③ compute ────────────────────────────────────────────────────────────────
def test_run_compute_happy() -> None:
    with tempfile.TemporaryDirectory() as td:
        deps = _deps(Path(td))
        src = ("import json, numpy as np\n"
               "x = [1, 2, 3, 4]\n"
               "print('调试输出可以有')\n"
               "print(json.dumps({'x': x, 'y': [float(np.mean(x))] * 4, 'names': ['均值']}))\n")
        out = asyncio.run(run_compute(deps, job=Path(td), source=src))
        assert out["ok"] and out["data"]["y"] == [2.5] * 4, out
        assert out["keys"] == ["names", "x", "y"], out.get("keys")


def test_run_compute_errors() -> None:
    with tempfile.TemporaryDirectory() as td:
        deps = _deps(Path(td))
        job = Path(td)
        # 语法错 → compute_error + stderr 尾部
        out = asyncio.run(run_compute(deps, job=job, source="def broken(:\n"))
        assert out["ok"] is False and out["error"] == "compute_error", out
        assert out["stderr_tail"], out
        # 没有 JSON object → 可照做提示
        out = asyncio.run(run_compute(deps, job=job, source="print('hello')\n"))
        assert out["ok"] is False and out["error"] == "compute_no_json", out
        assert "json.dumps" in out["message"], out
        # 超时（sleep 30s > 5s 下限）→ compute_timeout
        out = asyncio.run(run_compute(deps, job=job, source="import time; time.sleep(30)\n",
                                      timeout_s=5))
        assert out["ok"] is False and out["error"] == "compute_timeout", out
        # 空串 → compute_empty
        out = asyncio.run(run_compute(deps, job=job, source="   "))
        assert out["ok"] is False and out["error"] == "compute_empty", out
        # 超长 → compute_too_large
        out = asyncio.run(run_compute(deps, job=job, source="x = 1\n" * 6000))
        assert out["ok"] is False and out["error"] == "compute_too_large", out


# ── ④ viz_render 显式模板 + compute 全链路 ───────────────────────────────────
def test_viz_render_with_compute_end_to_end() -> None:
    with tempfile.TemporaryDirectory() as td:
        deps = _deps(Path(td))
        jobid = new_job_name()
        src = ("import json\n"
               "print(json.dumps({'x': ['1月', '2月', '3月'], 'y': [100, 120, 90],\n"
               "                   'names': ['营收']}))\n")
        out = asyncio.run(run_viz_render(
            deps, jobid=jobid, what="用折线展示三个月营收", compute=src,
            template="line", create_job=True))
        assert out.get("ok"), out
        assert out.get("name") == "line", out
        assert out.get("routing", {}).get("compute", {}).get("ok"), out.get("routing")
        job = Path(td) / jobid
        assert (job / "compute.py").is_file() and (job / "payload.html").is_file()
        assert (job / "card.html").is_file()


def test_viz_render_compute_failure_is_actionable() -> None:
    with tempfile.TemporaryDirectory() as td:
        deps = _deps(Path(td))
        out = asyncio.run(run_viz_render(
            deps, jobid=new_job_name(), what="折线", compute="def broken(:\n",
            template="line", create_job=True))
        assert out.get("ok") is False and out.get("error") == "compute_failed", out
        assert "compute.py 非零退出" in out.get("message", ""), out
        assert out.get("stderr_tail"), out


# ── ④ 通用兜底链路：code → run_code → PFAST → 确定性审计 ─────────────────────
def test_escape_custom_code_end_to_end() -> None:
    """显式 `code` = 直接走 custom 逃逸：子进程出 HTML + PFAST + pw-audit 静态探针。"""
    import tempfile
    src = (
        "import json, os\n"
        "import plotly.graph_objects as go\n"
        "fig = go.Figure(go.Scatter(x=[1, 2, 3], y=[1, 4, 9]))\n"
        "fig.update_layout(width=800, height=520)\n"
        "html = fig.to_html(include_plotlyjs='cdn', full_html=False)\n"
        "out = os.path.join(os.environ['VIZ_JOB_DIR'], 'out.html')\n"
        "open(out, 'w', encoding='utf-8').write(html)\n"
        "print(json.dumps({'name': 'demo', 'media': 'html'}))\n"
    )
    with tempfile.TemporaryDirectory() as td:
        deps = _deps(Path(td))
        out = asyncio.run(run_viz_render(
            deps, jobid=new_job_name(), what="自定义交互图", code=src, create_job=True))
        assert out.get("ok") is True, out
        assert out.get("name") == "plot_py", out
        assert "audit" in out, out
        audit = out["audit"]
        assert audit.get("ok") is not False, audit          # 审计跑过（或跳过），不能 FAIL


def test_escape_bad_code_reports_chinese() -> None:
    """code 语法错 ⇒ ok=false + 中文可照做（闭环在调用方）。"""
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        deps = _deps(Path(td))
        out = asyncio.run(run_viz_render(
            deps, jobid=new_job_name(), what="x", code="def broken(:\n", create_job=True))
        assert out.get("ok") is False and out.get("channel") == "chart", out
        assert out.get("message"), out


# ── 自带 runner（镜像里没有 pytest）──────────────────────────────────────────
def _main() -> int:
    import traceback
    fails: list[str] = []
    tests = [(n, f) for n, f in sorted(globals().items())
             if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        try:
            fn()
            print(f"  PASS  {name}")
        except Exception as exc:  # noqa: BLE001
            print(f"  FAIL  {name}: {type(exc).__name__}: {exc}")
            traceback.print_exc()
            fails.append(name)
    print(f"\n== {len(fails)} failure(s) / {len(tests)} tests")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(_main())
