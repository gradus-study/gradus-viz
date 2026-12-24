"""Provider result -> VizArtifactV1 fields and file materialization.

Temp directories only; no real render.  Results are built in the shape of
``viz_static/provider.py`` ``_to_result``.
"""
from __future__ import annotations

import os

import pytest
from viz_core.catalog import CategorySpec, Problem
from viz_core.render import RenderResult

import json
import time

from viz_service import projection as proj
from viz_service.projection import (DEFAULT_MAX_BYTES, ArtifactMaterializer, FinalizeRequest,
                                    MaterializeError, ProjectionOptions, scrub)
from viz_service.settings import ServiceSettings

AID = "a" * 32
JOBNAME = "20261109T010203Z-deadbeef"


def _spec(capability: str, media_type: str, renderer: str, category: str) -> CategorySpec:
    return CategorySpec(
        category=category, title="t", applies=("x",), not_applies=(), facts_needed=("f",),
        example="e", channel="chart", capability=capability, media_type=media_type,
        renderer=renderer, status="available")


SVG_SPEC = _spec("static", "image/svg+xml", "svg", "image")
HTML_SPEC = _spec("static", "text/html", "html", "chart")
SVG = "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 4 3'><rect width='4' height='3'/></svg>"


def materialize(result, dest, *, job_dir, max_bytes=DEFAULT_MAX_BYTES):
    return ArtifactMaterializer(max_bytes).materialize(result, dest, job_dir=job_dir)


def finalize(result, spec, request, max_bytes=DEFAULT_MAX_BYTES):
    record = ArtifactMaterializer(max_bytes).finalize(result, spec, request)
    json.dumps(record, allow_nan=False)  # every record must be strict-JSON safe
    return record


def project(result, spec, *, artifact_id, alt_text, files=(), aspect_ratio=None):
    record = proj.project(result, spec, ProjectionOptions(
        artifact_id, alt_text, tuple(files), aspect_ratio))
    json.dumps(record, allow_nan=False)
    return record


@pytest.fixture
def job(tmp_path):
    path = tmp_path / "jobs" / JOBNAME
    path.mkdir(parents=True)
    return path


@pytest.fixture
def dest(tmp_path):
    return tmp_path / "art" / "files" / AID


def _static(media: str, **kw) -> RenderResult:
    return RenderResult(ok=kw.pop("ok", True), artifact_id=JOBNAME, jobid=JOBNAME,
                        title="图", media=media, channel="chart", **kw)


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _strings(k)
            yield from _strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings(v)


def _assert_no_paths(record, *needles):
    for text in _strings(record):
        assert not text.startswith("/"), text
        assert "/tmp" not in text and "/home" not in text, text
        assert JOBNAME not in text, text
        for n in needles:
            assert str(n) not in text, text


# -- happy paths -------------------------------------------------------


def test_static_svg(job, dest):
    (job / "payload.svg").write_text(SVG)
    (job / "manifest.json").write_text("{}")
    result = _static("svg", bytes=len(SVG))
    req = FinalizeRequest(AID, "一张图", job, dest)
    record = finalize(result, SVG_SPEC, req)
    assert record == {
        "artifact_id": AID, "source": "viz", "status": "ready", "error": None,
        "capability": "static", "media_type": "image/svg+xml", "renderer": "svg",
        "entry_url": "index.html", "poster_url": None, "aspect_ratio": 1.3333,
        "alt_text": "一张图", "facts_used": "", "gate": {"ok": True, "problems": []},
        "public_files_version": None}
    assert sorted(os.listdir(dest)) == ["index.html", "payload.svg"]
    assert (dest / "payload.svg").read_text() == SVG
    assert "payload.svg" in (dest / "index.html").read_text()
    assert materialize(result, dest.parent / "again", job_dir=job) == [
        "index.html", "payload.svg"]
    _assert_no_paths(record, job, dest)


def test_static_html_copies_entry_and_local_dependency(job, dest):
    (job / "payload.html").write_text(
        "<html><script src='lib/p.js'></script><link href='https://x/y.css'>"
        "<a href='#anchor'>a</a><script>var s='<i src=\"nothere.js\">'</script>"
        "<script src='/abs.js'></script><img src='data:image/png;base64,AA'></html>")
    (job / "lib").mkdir()
    (job / "lib" / "p.js").write_text("1")
    (job / "manifest.json").write_text("{}")
    (job / "request.json").write_text("{}")
    result = _static("html")
    files = materialize(result, dest, job_dir=job)
    assert files == ["index.html", "lib/p.js"]
    record = finalize(result, HTML_SPEC, FinalizeRequest(AID, "a", job, dest / "again"))
    assert record["status"] == "ready" and record["entry_url"] == "index.html"
    assert record["media_type"] == "text/html" and record["renderer"] == "html"


def test_aspect_ratio_from_metadata(job, dest):
    (job / "payload.svg").write_text("<svg></svg>")  # artifact has none: metadata used
    result = _static("svg", metadata={"width": 400, "height": 200})
    assert finalize(result, SVG_SPEC, FinalizeRequest(AID, "a", job, dest))["aspect_ratio"] == 2.0


def test_aspect_ratio_sources(job, dest, tmp_path):
    def ratio(name, text, spec, media):
        d = tmp_path / name
        d.mkdir()
        (d / ("payload." + media)).write_text(text)
        return finalize(_static(media), spec,
                        FinalizeRequest(AID, "a", d, tmp_path / ("o" + name)))["aspect_ratio"]
    assert ratio("v", "<svg viewBox='0 0 800 400'></svg>", SVG_SPEC, "svg") == 2.0
    assert ratio("w", "<svg width='300px' height='200'></svg>", SVG_SPEC, "svg") == 1.5
    assert ratio("n", "<svg></svg>", SVG_SPEC, "svg") == 1.7778
    fig = '{"data":[],"layout":{"width":900,"height":300}}'
    assert ratio("p", "<script>Plotly.newPlot('d', %s)</script>" % fig, HTML_SPEC, "html") == 3.0
    np_ = "<script>Plotly.newPlot('d',[{\"x\":[1]}],{\"width\":500,\"height\":250},{})</script>"
    assert ratio("q", np_, HTML_SPEC, "html") == 2.0
    assert ratio("r", "<script>Plotly.newPlot('d',[],{\"title\":\"t\"})</script>",
                 HTML_SPEC, "html") == 1.7778


# -- gate problems -----------------------------------------------------------


def test_findings_take_priority_over_problems():
    result = _static("html", ok=False, problems=("layout 未过：x",), error="audit_failed",
                     findings=(Problem("static.layout", "layout 未过：x"),))
    record = project(result, HTML_SPEC, artifact_id=AID, alt_text="a")
    assert record["gate"] == {"ok": False, "problems": [
        {"code": "static.layout", "message": "layout 未过：x"}]}
    assert record["error"]["code"] == "gate_failed"


def test_legacy_problems_become_legacy_code():
    result = _static("html", ok=False, problems=("a 未过", "b 未过"))
    record = project(result, HTML_SPEC, artifact_id=AID, alt_text="a")
    assert record["gate"]["problems"] == [{"code": "legacy", "message": "a 未过"},
                                          {"code": "legacy", "message": "b 未过"}]
    assert record["error"]["code"] == "gate_failed" and record["status"] == "failed"


def test_render_failed_without_gate_information():
    result = _static("", ok=False, error="missing_required", message="缺字段 x")
    record = project(result, HTML_SPEC, artifact_id=AID, alt_text="a")
    assert record["error"] == {"code": "render_failed",
                               "message": "missing_required: 缺字段 x"}
    assert record["gate"] == {"ok": False, "problems": []}
    assert record["status"] == "failed"


def test_findings_of_a_ready_result_stay_visible(job, dest):
    (job / "payload.svg").write_text(SVG)
    result = _static("svg", findings=(Problem("static.hint", "标签较密"),))
    record = finalize(result, SVG_SPEC, FinalizeRequest(AID, "a", job, dest))
    assert record["status"] == "ready" and record["error"] is None
    assert record["gate"] == {"ok": True, "problems": [
        {"code": "static.hint", "message": "标签较密"}]}


def test_error_identifier_is_not_repeated_in_the_message():
    same = project(_static("", ok=False, error="boom", message="boom"), HTML_SPEC,
                   artifact_id=AID, alt_text="a")
    assert same["error"]["message"] == "boom"
    bare = project(_static("", ok=False, message="just text"), HTML_SPEC,
                   artifact_id=AID, alt_text="a")
    assert bare["error"]["message"] == "just text"


def test_failure_message_is_scrubbed(job):
    result = _static("", ok=False, message="boom at %s/payload.html in %s" % (job, JOBNAME),
                     problems=("see /var/lib/viz/jobs/%s/x.png" % JOBNAME,))
    record = project(result, HTML_SPEC, artifact_id=AID, alt_text="a")
    _assert_no_paths(record, job)
    assert scrub("ratio 1/2 and http://h/p") == "ratio 1/2 and http://h/p"


# -- materialization failures -----------------------------------------------


def test_symlink_rejected(job, dest, tmp_path):
    outside = tmp_path / "secret.svg"
    outside.write_text(SVG)
    os.symlink(outside, job / "payload.svg")
    with pytest.raises(MaterializeError):
        materialize(_static("svg"), dest, job_dir=job)
    record = finalize(_static("svg"), SVG_SPEC, FinalizeRequest(AID, "a", job, dest))
    assert record["status"] == "failed" and record["error"]["code"] == "render_failed"
    assert not dest.exists()


def test_symlinked_dependency_and_symlinked_dir_rejected(job, dest, tmp_path):
    outside = tmp_path / "o"
    outside.mkdir()
    (outside / "f").write_text("x")
    os.symlink(outside / "f", job / "link.txt")
    (job / "payload.html").write_text("<img src='link.txt'>")
    with pytest.raises(MaterializeError, match="symbolic"):
        materialize(_static("html"), dest, job_dir=job)
    os.symlink(outside, job / "linkdir")
    (job / "payload.html").write_text("<img src='linkdir/f'>")
    with pytest.raises(MaterializeError, match="outside"):
        materialize(_static("html"), dest, job_dir=job)


def test_missing_local_reference_fails(job, dest):
    (job / "payload.html").write_text("<img src='gone.png'>")
    with pytest.raises(MaterializeError, match="missing file"):
        materialize(_static("html"), dest, job_dir=job)
    record = finalize(_static("html"), HTML_SPEC, FinalizeRequest(AID, "a", job, dest))
    assert record["status"] == "failed" and record["error"]["code"] == "render_failed"


def test_html_dependency_escaping_job_dir_rejected(job, dest, tmp_path):
    (tmp_path / "jobs" / "leak.js").write_text("secret")
    (job / "payload.html").write_text("<script src='../leak.js'></script>")
    with pytest.raises(MaterializeError):
        materialize(_static("html"), dest, job_dir=job)
    assert not (dest / "leak.js").exists() and not (dest.parent / "leak.js").exists()


def test_size_limit(job, dest):
    (job / "payload.html").write_text("x" * 100)
    assert materialize(_static("html"), dest, job_dir=job, max_bytes=100) == ["index.html"]
    with pytest.raises(MaterializeError, match="size limit"):
        materialize(_static("html"), dest / "b", job_dir=job, max_bytes=99)
    record = finalize(_static("html"), HTML_SPEC,
                      FinalizeRequest(AID, "a", job, dest / "c"), max_bytes=10)
    assert record["error"]["code"] == "render_failed"
    assert "size limit" in record["error"]["message"]
    _assert_no_paths(record, job, dest)


def test_missing_and_empty_artifact_fail(job, dest):
    with pytest.raises(MaterializeError):
        materialize(_static("html"), dest, job_dir=job)
    with pytest.raises(MaterializeError):
        materialize(_static(""), dest, job_dir=job)
    (job / "payload.html").write_text("")
    with pytest.raises(MaterializeError):
        materialize(_static("html"), dest, job_dir=job)
    record = finalize(_static("html"), HTML_SPEC, FinalizeRequest(AID, "a", job, dest))
    assert record["status"] == "failed" and record["error"]["code"] == "render_failed"


def test_ready_without_entry_in_files_fails():
    record = project(_static("html"), HTML_SPEC, artifact_id=AID, alt_text="a",
                     files=["other.html"])
    assert record["status"] == "failed" and record["error"]["code"] == "render_failed"


def test_failed_result_does_not_touch_files(job, dest):
    record = finalize(_static("html", ok=False, message="x"), HTML_SPEC,
                      FinalizeRequest(AID, "a", job, dest))
    assert record["status"] == "failed" and not dest.exists()


# -- settings ----------------------------------------------------------------


def test_artifact_max_bytes_setting():
    assert ServiceSettings.from_env({"VIZ_SERVICE_AUTH": "off"}).artifact_max_bytes == 64 * 1024 * 1024
    env = {"VIZ_SERVICE_AUTH": "off", "VIZ_ARTIFACT_MAX_BYTES": "1234"}
    assert ServiceSettings.from_env(env).artifact_max_bytes == 1234
    for bad in ("0", "-1", "abc"):
        with pytest.raises(ValueError, match="VIZ_ARTIFACT_MAX_BYTES"):
            ServiceSettings.from_env({"VIZ_SERVICE_AUTH": "off", "VIZ_ARTIFACT_MAX_BYTES": bad})


# -- revision 2 --------------------------------------------------------------


def test_destination_must_be_empty_and_is_never_cleared(job, dest):
    (job / "payload.html").write_text("<p>new</p>")
    dest.mkdir(parents=True)
    (dest / "index.html").write_text("old")
    with pytest.raises(MaterializeError, match="not empty"):
        materialize(_static("html"), dest, job_dir=job)
    assert (dest / "index.html").read_text() == "old"
    record = finalize(_static("html"), HTML_SPEC, FinalizeRequest(AID, "a", job, dest))
    assert record["error"]["code"] == "render_failed" and record["status"] == "failed"
    (dest / "index.html").unlink()  # an existing empty directory is fine
    assert materialize(_static("html"), dest, job_dir=job) == ["index.html"]


def test_stale_file_cannot_mask_empty_payload(job, dest):
    (job / "payload.html").write_text("")
    dest.mkdir(parents=True)
    (dest / "index.html").write_text("old")
    with pytest.raises(MaterializeError):
        materialize(_static("html"), dest, job_dir=job)


def test_symlink_destination_never_written_through(job, tmp_path):
    (job / "payload.html").write_text("<p>x</p>")
    outside = tmp_path / "outside"
    outside.mkdir()
    link = tmp_path / "link"
    os.symlink(outside, link)
    with pytest.raises(MaterializeError, match="symbolic"):
        materialize(_static("html"), link, job_dir=job)
    assert list(outside.iterdir()) == []
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    os.symlink(outside / "target.txt", fresh / "index.html")  # dangling link inside dest
    with pytest.raises(MaterializeError):
        materialize(_static("html"), fresh, job_dir=job)
    assert list(outside.iterdir()) == []


def test_failure_removes_created_files_and_directories(job, tmp_path):
    (job / "payload.html").write_text("<img src='zzz/big.bin'>")
    (job / "zzz").mkdir()
    (job / "zzz" / "big.bin").write_bytes(b"x" * 1000)
    dest = tmp_path / "newroot" / "deep" / AID
    with pytest.raises(MaterializeError, match="size limit"):
        materialize(_static("html"), dest, job_dir=job, max_bytes=500)
    assert not (tmp_path / "newroot").exists()


def test_returned_list_has_only_this_call_paths(job, dest):
    (job / "payload.html").write_text("<p>x</p>")
    dest.mkdir(parents=True)
    assert materialize(_static("html"), dest, job_dir=job) == ["index.html"]


def test_hard_link_rejected(job, dest, tmp_path):
    outside = tmp_path / "secret.html"
    outside.write_text("<p>s</p>")
    os.link(outside, job / "payload.html")
    with pytest.raises(MaterializeError, match="hard"):
        materialize(_static("html"), dest, job_dir=job)


def test_pathological_aspect_inputs_degrade_to_no_dimensions(job, dest, tmp_path):
    cases = {
        "deep": '<p>x</p>"layout":{"a":' + "[" * 200000,
        "inf": '<p>x</p>"layout":{"width":1e999,"height":1e999}',
        "nan": '<p>x</p>"layout":{"width":NaN,"height":3}',
    }
    for name, text in cases.items():
        d = tmp_path / name
        d.mkdir()
        (d / "payload.html").write_text(text)
        record = finalize(_static("html"), HTML_SPEC,
                          FinalizeRequest(AID, "a", d, tmp_path / ("o" + name)))
        assert record["status"] == "ready" and record["aspect_ratio"] == 1.7778, name
    assert proj.svg_aspect('<svg viewBox="0 0 1e999 1e999">') is None
    assert proj.svg_aspect('<svg viewBox="0 0 1e999 1">') is None
    assert proj.html_aspect('{"layout":{"width":1e999,"height":3}}') is None
    inf_meta = _static("svg", metadata={"aspect_ratio": float("inf"), "duration": float("nan")})
    assert project(inf_meta, SVG_SPEC, artifact_id=AID, alt_text="a")["aspect_ratio"] == 1.7778


def test_huge_integers_fall_back(job, dest, tmp_path):
    big = 10 ** 400
    (job / "payload.html").write_text('<p>x</p>"layout":{"width":%d,"height":3}' % big)
    record = finalize(_static("html"), HTML_SPEC, FinalizeRequest(AID, "a", job, dest))
    assert record["status"] == "ready" and record["aspect_ratio"] == 1.7778
    res = _static("svg", metadata={"aspect_ratio": big, "width": big, "height": big,
                                   "duration": big})
    assert project(res, SVG_SPEC, artifact_id=AID, alt_text="a")["aspect_ratio"] == 1.7778


PROBE4 = {
    "newPlot-200k": "newPlot(" * 200000,
    "newPlot-spam": "newPlot(" * 5000,
    "newPlot-comma": "newPlot(a," * 5000,
    "layout-spam": '"layout":{' * 5000,
    "unclosed-script": "<script>" * 20000,
    "unclosed-comment": "<!--" * 20000,
    "svg-spam": "<svg " * 20000,
    "big-script": "<script>" + "x" * 3_000_000 + "</script>",
}


@pytest.mark.parametrize("name", sorted(PROBE4))
def test_scans_are_fast_on_pathological_input(name):
    text = PROBE4[name]
    start = time.time()
    proj.html_aspect(text)
    proj.svg_aspect(text)
    proj.local_refs(text)
    assert time.time() - start < 1.0, name


def test_scrub_file_urls_spaces_and_facts_used():
    assert scrub("open file:///home/u/my dir/x.py now") == "open <path> dir/x.py now"
    assert scrub("see file:///a/b.txt, ok") == "see <path> ok"
    assert scrub("at /tmp/a b/c.txt and more") == "at <path> and more"
    assert scrub("job %s done" % JOBNAME) == "job <job> done"
    res = _static("svg", metadata={"facts_used": "see /home/u/secret/x"})
    assert project(res, SVG_SPEC, artifact_id=AID, alt_text="a")["facts_used"] == "see <path>"


def test_reference_scan_rules(job, dest):
    (job / "my file.png").write_text("png")
    (job / "docs").mkdir()
    (job / "payload.html").write_text(
        "<!-- <a href='old-gone.html'> --><div data-src='nothere.js' xdata-href='n2'></div>"
        "<img src='my%20file.png'><A HREF='#frag'>f</A>")
    assert materialize(_static("html"), dest, job_dir=job) == ["index.html", "my file.png"]
    (job / "payload.html").write_text("<a href='docs/'>d</a>")
    with pytest.raises(MaterializeError):
        materialize(_static("html"), dest.parent / "d2", job_dir=job)
    (job / "payload.html").write_text("<img src='%2e%2e/x.png'>")
    with pytest.raises(MaterializeError, match="outside"):
        materialize(_static("html"), dest.parent / "d3", job_dir=job)
