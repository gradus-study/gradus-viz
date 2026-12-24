"""Tests for ``tools/e2e_smoke.py``.

Unit tests (default, no network, no browser): the secret filter and the verdict table.
The real smoke test is skipped unless ``VIZ_E2E=1``: it makes real model calls and needs Chromium
plus a model key in the environment.  Run: ``VIZ_E2E=1 pytest services/viz-service/tests/test_e2e_smoke.py``.

The script writes ``results.json`` with a ``verdicts`` list (every check of every item: acceptance,
render, publish, iframe load, sandbox origin, external requests, CSP, console, render criteria,
diagram visibility, CSP-listener positive control, cancel) and a per-kind ``kinds`` table (attempts,
failures, failure reasons).  The wrapper fails with one line per failing check.
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "e2e_smoke.py"
needs_e2e = pytest.mark.skipif(os.environ.get("VIZ_E2E") != "1",
                               reason="real end-to-end smoke; set VIZ_E2E=1")


@pytest.fixture(scope="module")
def smoke():
    spec = importlib.util.spec_from_file_location("e2e_smoke_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_secret_filter_keeps_json_valid_and_leaves_no_secret(smoke):
    flt = smoke.LogFilter(("hunter2secret",))
    data = {"error": "Missing Bearer token", "x": 'api_key="zzz1234"',
            "nested": [{"msg": "Authorization: Bearer abc.def.ghi", "n": 3, "ok": True, "none": None}],
            "env": "value hunter2secret here", "sk": "sk-abcdefgh12345678"}
    text = json.dumps(flt.clean_obj(data), ensure_ascii=False, indent=2)
    back = json.loads(text)  # still valid JSON
    for leaked in ("zzz1234", "abc.def.ghi", "hunter2secret", "sk-abcdefgh12345678"):
        assert leaked not in text
    assert back["nested"][0]["n"] == 3 and back["nested"][0]["ok"] is True
    assert "<redacted>" in back["x"]


def test_secret_filter_old_serialized_approach_was_unsafe(smoke):
    """Documents why the filter runs on values: on serialized JSON it breaks the document."""
    flt = smoke.LogFilter(())
    broken = flt.clean(json.dumps({"error": "Missing Bearer token", "k": 1}))
    with pytest.raises(ValueError):
        json.loads(broken)


def test_kind_table_and_verdicts_report_failed_attempts(smoke):
    def item(label, status, err=None):
        return {"label": label, "category": "diagram", "accepted_status": "pending", "final_status": status,
                "error": err, "wall_s": 1.0, "state": {}, "browser": {}}
    items = [item("diagram", "failed", {"code": "gate_failed", "message": "boom"}), item("diagram_retry1", "ready")]
    table = smoke.Verdicts.kind_table(items)
    assert table["diagram"]["attempts"] == 2 and table["diagram"]["failures"] == 1
    assert "gate_failed" in table["diagram"]["failure_reasons"][0]
    rows = smoke.Verdicts.compute({"items": items})
    row = next(r for r in rows if r["check"] == "no_failed_attempts" and r["item"] == "diagram")
    assert row["ok"] is False  # a later passing retry does not hide the failed attempt


def test_contrast_fraction_flags_black_strokes_on_dark_host(smoke):
    from PIL import Image

    def png(colour):
        img = Image.new("RGB", (100, 100), smoke.HOST_BG)
        for x in range(100):
            img.putpixel((x, 50), colour)
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return buf.getvalue()
    assert smoke.contrast_fraction(png((0, 0, 0)), smoke.HOST_BG, smoke.MIN_CONTRAST) < 0.001
    assert smoke.contrast_fraction(png((255, 255, 255)), smoke.HOST_BG, smoke.MIN_CONTRAST) >= 0.01


def test_request_allowed_only_proxy_origin(smoke):
    origin = "http://127.0.0.1:5000"
    assert smoke.request_allowed(origin + "/host/x", origin)
    assert smoke.request_allowed("blob:null/abc", origin)
    assert not smoke.request_allowed("http://127.0.0.1:5001/x", origin)
    assert not smoke.request_allowed("http://127.0.0.1:5000@evil.example/x", origin)


def test_proxy_stop_does_not_hang_when_never_started(smoke):
    proxy = smoke.ProxyServer(smoke.FAKE_TOKEN)
    proxy.stop()  # would block forever in shutdown() if serve_forever never ran


def test_reap_recorded_kills_a_survivor_in_its_own_group(smoke):
    proc = subprocess.Popen(["sleep", "60"], start_new_session=True)
    try:
        start = smoke._proc_table()[proc.pid][1]
        smoke.reap_recorded({proc.pid: (start, "sleep")}, 2.0)
        assert proc.wait(timeout=5) is not None
    finally:
        proc.kill()


@needs_e2e
def test_e2e_smoke_every_verdict_passes(tmp_path):
    done = subprocess.run([sys.executable, str(SCRIPT), "--out", str(tmp_path)],
                          capture_output=True, text=True, timeout=45 * 60)
    results_file = tmp_path / "results.json"
    assert results_file.exists(), "no results.json (rc=%d): %s" % (done.returncode, done.stderr[-500:])
    results = json.loads(results_file.read_text())
    failures = ["%s [%s]: %s" % (v["check"], v["item"], v["detail"])
                for v in results["verdicts"] if v["ok"] is not True]
    if results.get("aborted"):
        failures.append("aborted: %s" % results["aborted"])
    assert not failures, "failed checks (rc=%d):\n%s" % (done.returncode, "\n".join(failures))
    assert done.returncode == 0
