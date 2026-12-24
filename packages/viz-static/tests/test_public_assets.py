"""Public files (publish, version), Plotly rewriting, PFAST `plotly_public` and
`no_external`, no external requests in a CSP-restricted browser, no Desmos template."""

from __future__ import annotations

import asyncio
import hashlib
import http.server
import json
import shutil
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from viz_core.deps import Deps, build_deps  # noqa: E402
from viz_core.execution import ExecutionGate  # noqa: E402
from viz_core.jobs import JobStore, new_job_name  # noqa: E402
from viz_static import card as card_mod  # noqa: E402
from viz_static.chart import impl as chart_impl  # noqa: E402
from viz_static.chart import pfast as pfast_mod  # noqa: E402
from viz_static.public_refs import PlotlyReferenceRewriter  # noqa: E402
from viz_static.publish import PublicAssetError, PublicBundle  # noqa: E402
from viz_static.settings import DEFAULT_PUBLIC_BASE, Settings  # noqa: E402

chart_impl.kit()

RDKIT_TEMPLATES = ("molecule", "reaction")     # need rdkit system libs, absent on some dev boxes
CSP = "default-src 'self' 'unsafe-inline' data: blob:"


def _deps(tmp: Path) -> Deps:
    env = {"VIZ_WORKDIR": str(tmp), "VIZ_FILE_SOURCE": "db",
           "VIZ_OWUI_DB_PATH": str(tmp / "nonexistent.db")}
    built = build_deps(env)
    return Deps(jobs=JobStore(base=tmp, ttl_s=3600), gate=ExecutionGate(2, 10.0),
                files=built.files, cors_origins=())


def _plotly_demo(deps: Deps) -> str:
    out = chart_impl.render_to_job(deps, jobid=new_job_name(), name="line",
                                   params=dict(__import__("registry").get("line").demo))
    assert out["ok"] is True, out
    return out


# ── 1. publish ────────────────────────────────────────────────────────────────
def test_publish_layout_manifest_and_version(tmp_path: Path) -> None:
    bundle = PublicBundle()
    out = bundle.export(tmp_path / "pub")
    assert out == tmp_path / "pub" / bundle.version and len(bundle.version) == 12
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["version"] == bundle.version
    assert manifest["plotly_js"] == bundle.plotly_version
    listed = {f["path"]: f["sha256"] for f in manifest["files"]}
    assert f"plotly-{bundle.plotly_version}.min.js" in listed
    for name in ("d3.min.js", "markmap-view.js", "markmap-lib.js",
                 "LICENSE-d3", "LICENSE-markmap-view", "LICENSE-markmap-lib",
                 "THIRD_PARTY_LICENSES.txt"):
        assert f"markmap/{name}" in listed, name
    assert "LICENSE-plotly.js.txt" in listed
    third = (out / "markmap" / "THIRD_PARTY_LICENSES.txt").read_text(encoding="utf-8")
    for lib in ("js-yaml 4.1.0", "@gera2ld/jsx-dom 2.2.2", "cheerio 1.0.0-rc.12", "htmlparser2 8.0.2",
                "parse5 7.3.0", "remarkable 2.0.1", "domhandler 5.0.3", "domutils 3.2.2", "entities 4.5.0",
                "css-select 5.2.2", "css-what 6.2.2", "nth-check 2.1.1", "boolbase 1.0.0",
                "npm2url 0.2.4", "d3-flextree 2.1.2"):
        assert lib in third, lib
    assert "Permission is hereby granted" in (out / "LICENSE-plotly.js.txt").read_text(encoding="utf-8")
    on_disk = sorted(p.relative_to(out).as_posix() for p in out.rglob("*")
                     if p.is_file() and p.name != "manifest.json")
    assert on_disk == sorted(listed)
    for rel, sha in listed.items():
        assert hashlib.sha256((out / rel).read_bytes()).hexdigest() == sha, rel


def test_version_follows_content(tmp_path: Path) -> None:
    base = PublicBundle()
    vendor = tmp_path / "vendor"
    shutil.copytree(base.vendor_dir, vendor)
    plotly_copy = tmp_path / "plotly.min.js"
    shutil.copyfile(base.plotly_path, plotly_copy)

    first = PublicBundle(plotly_js=plotly_copy, vendor_dir=vendor).version
    again = PublicBundle(plotly_js=plotly_copy, vendor_dir=vendor).version
    assert first == again == base.version            # same content, same version

    target = vendor / "markmap" / "markmap-view.js"
    data = bytearray(target.read_bytes())
    data[-1] ^= 0x01                                  # change one byte
    target.write_bytes(bytes(data))
    changed = PublicBundle(plotly_js=plotly_copy, vendor_dir=vendor).version
    assert changed != first

    data[-1] ^= 0x01
    target.write_bytes(bytes(data))                   # restore: version returns
    assert PublicBundle(plotly_js=plotly_copy, vendor_dir=vendor).version == first

    big = bytearray(plotly_copy.read_bytes())
    big[-1] ^= 0x01
    plotly_copy.write_bytes(bytes(big))               # a Plotly byte changes the version too
    assert PublicBundle(plotly_js=plotly_copy, vendor_dir=vendor).version != first


# ── 2. Plotly rewriting ───────────────────────────────────────────────────────
def test_kit_plotly_product_uses_public_file(tmp_path: Path) -> None:
    deps = _deps(tmp_path / "jobs")
    out = _plotly_demo(deps)
    job = deps.jobs.resolve(out["jobid"])
    payload = (job / "payload.html").read_text(encoding="utf-8")
    bundle = PublicBundle()
    expected = DEFAULT_PUBLIC_BASE.replace("{version}", bundle.version) + bundle.plotly_name
    assert f'src="{expected}"' in payload
    assert "cdn.plot.ly" not in payload
    assert "cdn.plot.ly" not in (job / "card.html").read_text(encoding="utf-8")
    assert out["pfast"]["checks"]["plotly_public"] is True
    assert out["pfast"]["checks"]["no_external"] is True


def test_custom_code_plotly_product_uses_public_file(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VIZ_STATIC_PUBLIC_BASE", "/pub/s/{version}")
    deps = _deps(tmp_path / "jobs")
    src = (
        "import json, os\n"
        "import plotly.graph_objects as go\n"
        "fig = go.Figure(go.Scatter(x=[1, 2, 3], y=[1, 4, 9]))\n"
        "fig.update_layout(width=800, height=520)\n"
        "html = fig.to_html(include_plotlyjs='cdn', full_html=False)\n"
        "open(os.path.join(os.environ['VIZ_JOB_DIR'], 'out.html'), 'w', encoding='utf-8').write(html)\n"
        "print(json.dumps({'name': 'demo', 'media': 'html'}))\n"
    )
    jid = new_job_name()
    out = asyncio.run(chart_impl.run_code(deps, jobid=jid, plot_py=src))
    assert out["ok"] is True, out
    payload = (deps.jobs.resolve(jid) / "payload.html").read_text(encoding="utf-8")
    bundle = PublicBundle()
    assert f'src="/pub/s/{bundle.version}/{bundle.plotly_name}"' in payload   # env override
    assert "cdn.plot.ly" not in payload
    assert out["pfast"]["checks"]["plotly_public"] is True


def test_public_base_override_and_trailing_slash() -> None:
    assert Settings.from_env({}).public_base("abc") == "/viz-public/vizstatic/abc/"
    got = Settings.from_env({"VIZ_STATIC_PUBLIC_BASE": "https://x.test/v/{version}"}).public_base("abc")
    assert got == "https://x.test/v/abc/"


def test_rewriter_rejects_other_versions_and_forms() -> None:
    rw = PlotlyReferenceRewriter()
    ver = rw.bundle.plotly_version
    good = ('<script charset="utf-8" src="https://cdn.plot.ly/plotly-%s.min.js" '
            'integrity="sha256-abcDEF123+/=" crossorigin="anonymous"></script>' % ver)
    assert rw.url in rw.rewrite(good) and "cdn.plot.ly" not in rw.rewrite(good)
    with pytest.raises(PublicAssetError):
        rw.rewrite(good.replace(ver, "1.2.3"))                     # version mismatch
    with pytest.raises(PublicAssetError):
        rw.rewrite('<script src="https://cdn.plot.ly/plotly-latest.min.js"></script>')   # other form
    assert rw.rewrite("<p>no plotly here</p>") == "<p>no plotly here</p>"


def test_rewriter_ignores_text_that_only_mentions_the_cdn() -> None:
    rw = PlotlyReferenceRewriter()
    text = "<p>Plotly is served from cdn.plot.ly or https://cdn.plot.ly/plotly-4.0.0.min.js</p><!-- cdn.plot.ly -->"
    assert rw.rewrite(text) == text
    with pytest.raises(PublicAssetError):                # a real foreign CDN script tag still fails
        rw.rewrite('<script src="//cdn.plot.ly/plotly-latest.min.js"></script>')


def test_render_reports_finding_when_plotly_version_differs(tmp_path: Path, monkeypatch) -> None:
    deps = _deps(tmp_path / "jobs")
    real = PlotlyReferenceRewriter.rewrite

    def broken(self, html):                     # product as if made by another plotly.js version
        return real(self, html.replace(self.bundle.plotly_version, "0.0.1"))

    monkeypatch.setattr(PlotlyReferenceRewriter, "rewrite", broken)
    out = chart_impl.render_to_job(deps, jobid=new_job_name(), name="line",
                                   params=dict(__import__("registry").get("line").demo))
    assert out["ok"] is False
    assert any(f["code"] == "static.public.plotly_rewrite" for f in out["findings"]), out


# ── 3. PFAST ──────────────────────────────────────────────────────────────────
def _plotly_page(script_src: str, extra: str = "") -> str:
    return ('<html><body><script src="%s"></script>%s<div class="plotly-graph-div" '
            'style="height:560px"></div>"height":560%s</body></html>' % (script_src, extra, "x" * 2500))


def test_pfast_plotly_public_positive_and_negative() -> None:
    url = PlotlyReferenceRewriter().url
    good = pfast_mod.check("html", _plotly_page(url))
    assert good["checks"]["plotly_public"] is True and good["ok"], good
    cdn = pfast_mod.check("html", _plotly_page("https://cdn.plot.ly/plotly-4.0.0.min.js"))
    assert cdn["checks"]["plotly_public"] is False and not cdn["ok"], cdn
    assert cdn["checks"]["no_external"] is False
    assert any(p["kind"] == "plotly_public" for p in cdn["problems"])
    other = pfast_mod.check("html", _plotly_page(url.replace(".min.js", "-old.min.js")))
    assert other["checks"]["plotly_public"] is False                # path must equal the current one


@pytest.mark.parametrize("media,payload", [
    ("html", '<style>a{}</style>' + "x" * 1100 + '<script src="https://evil.test/a.js"></script>'),
    ("html", '<style>a{}</style>' + "x" * 1100 + '<link rel="stylesheet" href="http://evil.test/a.css">'),
    ("html", '<style>a{}</style>' + "x" * 1100 + '<iframe src="https://evil.test/f"></iframe>'),
    ("html", '<style>a{background:url("https://evil.test/i.png")}</style>' + "x" * 1100),
    ("html", '<style>@import "https://evil.test/a.css";a{}</style>' + "x" * 1100),
    ("svg", '<svg xmlns="http://www.w3.org/2000/svg"><style>a{fill:url(https://evil.test/p)}</style>'
            + "x" * 400 + "</svg>"),
])
def test_pfast_no_external_negative(media: str, payload: str) -> None:
    r = pfast_mod.check(media, payload)
    assert r["checks"]["no_external"] is False and not r["ok"], r
    assert any(p["kind"] == "no_external" for p in r["problems"])


def test_pfast_no_external_positive_and_icn3d_exempt() -> None:
    svg = '<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1">' + "<g/>" * 120 + "</svg>"
    r = pfast_mod.check("svg", svg)                   # the SVG namespace is not a reference
    assert r["checks"]["no_external"] is True and r["ok"], r

    iframe = ('<style>a{}</style><div style="x">' + "x" * 1100 +
              '<iframe src="https://www.ncbi.nlm.nih.gov/Structure/icn3d/?pdbid=1TUP"></iframe></div>')
    plain = pfast_mod.check("html", iframe)
    assert plain["checks"]["no_external"] is False and not plain["ok"]
    exempt = pfast_mod.check("html", iframe, template="icn3d")
    assert exempt["checks"]["no_external"] is None and exempt["ok"], exempt
    assert "no_external" not in exempt["applicable"]
    assert pfast_mod.NO_EXTERNAL_EXEMPT == ("icn3d",)
    other = pfast_mod.check("html", iframe, template="mindmap")
    assert other["checks"]["no_external"] is False


def test_no_external_treats_absolute_public_base_as_internal(monkeypatch) -> None:
    monkeypatch.setenv("VIZ_STATIC_PUBLIC_BASE", "https://files.example.test/vs/{version}/")
    bundle = PublicBundle()
    url = PlotlyReferenceRewriter().url
    assert url == f"https://files.example.test/vs/{bundle.version}/{bundle.plotly_name}"
    page = pfast_mod.check("html", _plotly_page(url))
    assert page["checks"]["no_external"] is True and page["checks"]["plotly_public"] is True, page
    foreign = pfast_mod.check("html", _plotly_page(url, '<script src="https://other.example.test/x.js"></script>'))
    assert foreign["checks"]["no_external"] is False                 # another host is still external
    sibling = pfast_mod.check("html", _plotly_page(url, '<script src="https://files.example.test/other/x.js"></script>'))
    assert sibling["checks"]["no_external"] is False                 # same host, outside the base


def test_all_templates_have_no_external_references_except_icn3d() -> None:
    import registry
    bad = []
    for entry in registry.catalog():
        try:
            res = registry.render(entry["name"], registry.get(entry["name"]).demo)
        except ImportError:
            if entry["name"] not in RDKIT_TEMPLATES:        # only the known optional dependency may skip
                raise
            continue
        except Exception as exc:                            # noqa: BLE001
            if not (entry["name"] == "graphviz_flow" and type(exc).__name__ == "ExecutableNotFound"):
                raise                                       # only a missing `dot` binary may skip
            continue
        payload = str(res.payload)
        if str(res.media) == "html":
            payload = PlotlyReferenceRewriter().rewrite(payload)    # the pipeline's post-processing
        r = pfast_mod.check(str(res.media), payload, template=entry["name"])
        if r["checks"]["no_external"] is False:
            bad.append(entry["name"])
    assert bad == [], bad


# ── 4. browser: no external request under a CSP ───────────────────────────────
class _Handler(http.server.SimpleHTTPRequestHandler):
    def end_headers(self) -> None:
        self.send_header("Content-Security-Policy", CSP)
        super().end_headers()

    def log_message(self, *args) -> None:  # silence
        pass


def _serve(directory: Path):
    handler = lambda *a, **kw: _Handler(*a, directory=str(directory), **kw)  # noqa: E731
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def test_browser_renders_plotly_and_mindmap_without_external_requests(tmp_path: Path) -> None:
    sync_api = pytest.importorskip("playwright.sync_api")
    import registry

    site = tmp_path / "site"
    PublicBundle().export(site / "viz-public" / "vizstatic")
    rewriter = PlotlyReferenceRewriter()
    line = rewriter.rewrite(str(registry.render("line", registry.get("line").demo).payload))
    mind = str(registry.render("mindmap", registry.get("mindmap").demo).payload)
    assert "cdn.plot.ly" not in line and "cdn.jsdelivr.net" not in mind
    (site / "line.html").write_text(card_mod.compose("html", line, title="line", summary=""), encoding="utf-8")
    (site / "mindmap.html").write_text(card_mod.compose("html", mind, title="mm", summary=""), encoding="utf-8")

    server, thread = _serve(site)
    origin = f"http://127.0.0.1:{server.server_address[1]}"
    requests: dict[str, list[str]] = {"line": [], "mindmap": []}
    result: dict[str, object] = {}
    try:
        with sync_api.sync_playwright() as play:
            try:
                browser = play.chromium.launch(
                    channel="chromium-headless-shell",
                    args=["--no-sandbox", "--disable-gpu", "--disable-software-rasterizer"])
            except sync_api.Error as exc:
                pytest.skip(f"Chromium not launchable: {exc}")
            try:
                for name in ("line", "mindmap"):
                    page = browser.new_page(viewport={"width": 1280, "height": 900})
                    errors: list[str] = []
                    page.on("request", lambda r, n=name: requests[n].append(r.url))
                    page.on("console", lambda m, e=errors: m.type == "error" and e.append(m.text))
                    page.on("pageerror", lambda e, errs=errors: errs.append(str(e)))
                    page.goto(f"{origin}/{name}.html", wait_until="load")
                    if name == "line":
                        page.wait_for_selector(".main-svg", timeout=15000)
                        result[name] = page.locator(".main-svg").count()
                    else:
                        page.wait_for_selector("svg .markmap-node", timeout=15000)
                        result[name] = page.locator("svg .markmap-node").count()
                    result[name + "_errors"] = errors
                    page.close()
            finally:
                browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=5)

    for name, urls in requests.items():
        external = [u for u in urls if not u.startswith(origin) and not u.startswith("data:")
                    and not u.startswith("blob:")]
        assert external == [], (name, external)
        assert any("/viz-public/vizstatic/" in u for u in urls), (name, urls)
        assert result[name + "_errors"] == [], (name, result[name + "_errors"])
    assert result["line"] >= 1                       # Plotly drew its SVG layers
    assert result["mindmap"] == 6                    # the demo markdown has 6 headings; markmap drew them all
    (tmp_path / "requests.json").write_text(json.dumps(requests, indent=2), encoding="utf-8")


def test_mindmap_same_markdown_same_hierarchy_in_browser(tmp_path: Path) -> None:
    """The demo markdown has 1 root, 2 children, 3 grandchildren: the drawn tree has that shape."""
    sync_api = pytest.importorskip("playwright.sync_api")
    import registry

    site = tmp_path / "site"
    PublicBundle().export(site / "viz-public" / "vizstatic")
    md = "# 根\n## A\n### a1\n### a2\n## B\n### b1\n"
    mind = str(registry.render("mindmap", {"markdown": md}).payload)
    (site / "m.html").write_text(card_mod.compose("html", mind, title="m", summary=""), encoding="utf-8")
    server, thread = _serve(site)
    try:
        with sync_api.sync_playwright() as play:
            try:
                browser = play.chromium.launch(
                    channel="chromium-headless-shell",
                    args=["--no-sandbox", "--disable-gpu", "--disable-software-rasterizer"])
            except sync_api.Error as exc:
                pytest.skip(f"Chromium not launchable: {exc}")
            try:
                page = browser.new_page()
                page.goto(f"http://127.0.0.1:{server.server_address[1]}/m.html", wait_until="load")
                page.wait_for_selector("svg .markmap-node", timeout=15000)
                depths = page.eval_on_selector_all(
                    "svg .markmap-node",
                    "els => els.map(e => e.getAttribute('data-depth')).sort()")
                texts = page.eval_on_selector_all(
                    "svg .markmap-node", "els => els.map(e => e.textContent.trim()).sort()")
            finally:
                browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=5)
    assert depths == ["1", "2", "2", "3", "3", "3"], depths   # data-depth = heading level
    assert texts == sorted(["根", "A", "a1", "a2", "B", "b1"]), texts


# ── 5. No Desmos template ─────────────────────────────────────────────────────
def test_desmos_is_gone(tmp_path: Path) -> None:
    import registry
    import contracts  # kit module; sys.path is set by chart_impl.kit()
    assert "desmos" not in contracts.models() and not hasattr(contracts.models, "DesmosParams")
    assert "desmos" not in [c["name"] for c in registry.catalog()]
    assert "desmos" not in json.dumps(registry.catalog(), ensure_ascii=False).lower()
    with pytest.raises(KeyError, match="unknown template 'desmos'"):
        registry.get("desmos")
    out = chart_impl.render_to_job(_deps(tmp_path / "jobs"), jobid=new_job_name(),
                                   name="desmos", params={"equations": ["y=x^2"]})
    assert out["ok"] is False and "未知模板" in out["message"] and "desmos" in out["message"], out
    assert "desmos" not in chart_impl.template_names()
    assert "desmos" not in chart_impl.TEMPLATE_HINTS and "desmos" not in chart_impl.TEMPLATE_CONTEXT
