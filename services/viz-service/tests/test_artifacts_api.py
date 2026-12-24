"""Artifact state, file serving, delete, cancel, listing and restart recovery.

Fake runtime only; artifact roots are temp directories and the token is fake.
"""
from __future__ import annotations

import os
import threading
import time
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from test_batch import AUTH, Env, aid, batch, item, wait_until
from viz_service import batch as batch_mod
from viz_service.artifact_store import ArtifactStore
from viz_service.artifacts_api import split_safe_path
from viz_service.settings import DEFAULT_ARTIFACT_CSP, ServiceSettings
from viz_service.wiring import build_app

RECORD = {"status": "ready", "error": None, "entry_url": "index.html",
          "poster_url": None, "media_type": "text/html", "renderer": "html",
          "capability": "static", "aspect_ratio": 1.5, "alt_text": "alt",
          "gate": {"ok": True, "problems": []}}
FILE_KEYS = {"Content-Security-Policy", "X-Content-Type-Options", "Referrer-Policy",
             "Cache-Control", "Access-Control-Allow-Origin", "Cross-Origin-Resource-Policy"}


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def plain(env):
    """Client without lifespan: rows made beforehand are not touched by recovery."""
    return TestClient(build_app(env.deps), headers=AUTH)


def register(env, n):
    env.store.register_batch("k%d" % n, "h%d" % n, [aid(n)])
    return aid(n)


def make_ready(env, n, files=None):
    artifact_id = register(env, n)
    staging = env.store.new_staging(artifact_id)
    for rel, data in (files or {"index.html": b"<html>x</html>"}).items():
        target = staging / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    assert env.store.publish_ready(artifact_id, staging, dict(RECORD))
    return artifact_id


def make_failed(env, n, code="render_failed"):
    artifact_id = register(env, n)
    env.store.mark_failed(artifact_id, code, "boom")
    return artifact_id


def url(artifact_id, rel=""):
    return "/artifacts/%s/files/%s" % (artifact_id, rel)


# -- state ---------------------------------------------------------------------
def test_get_ready_pending_failed_and_unknown(env):
    ready = make_ready(env, 1)
    pending = register(env, 2)
    failed = make_failed(env, 3, "gate_failed")
    with nullcontext(plain(env)) as c:
        r = c.get("/artifacts/" + ready)
        assert r.status_code == 200
        body = r.json()
        assert body["artifact_id"] == ready and body["status"] == "ready"
        assert body["entry_url"] == "index.html" and body["gate"] == {"ok": True, "problems": []}
        assert body["error"] is None and "created_at" in body
        p = c.get("/artifacts/" + pending).json()
        assert (p["status"], p["error"]) == ("pending", None)
        f = c.get("/artifacts/" + failed).json()
        assert f["status"] == "failed" and f["error"] == {"code": "gate_failed", "message": "boom"}
        for bad in (aid(99), "not-an-id", "A" * 32, "0" * 31):
            r = c.get("/artifacts/" + bad)
            assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"


def test_get_output_has_no_local_path(env, tmp_path):
    ready = make_ready(env, 1)
    failed = make_failed(env, 2)
    with nullcontext(plain(env)) as c:
        for artifact_id in (ready, failed):
            assert str(tmp_path) not in c.get("/artifacts/" + artifact_id).text
        assert str(tmp_path) not in c.get("/artifacts").text


def test_pending_past_timeout_turns_failed(env):
    pending = register(env, 1)
    env.store._clock = lambda: datetime.now(timezone.utc) + timedelta(seconds=1000)
    with nullcontext(plain(env)) as c:
        body = c.get("/artifacts/" + pending).json()
    assert body["status"] == "failed" and body["error"]["code"] == "timeout"


# -- files ---------------------------------------------------------------------
def test_file_content_type_and_headers(env):
    files = {"index.html": b"<html>x</html>", "a/app.js": b"1", "m.mjs": b"2",
             "d.json": b"{}", "i.svg": b"<svg/>", "p.png": b"\x89PNG", "j.JPG": b"j",
             "s.css": b"a{}", "f.woff2": b"w", "o.glb": b"g", "o.gltf": b"{}", "x.bin": b"b",
             "noext": b"n"}
    ready = make_ready(env, 1, files)
    expected = {"index.html": "text/html", "a/app.js": "text/javascript",
                "m.mjs": "text/javascript", "d.json": "application/json",
                "i.svg": "image/svg+xml", "p.png": "image/png", "j.JPG": "image/jpeg",
                "s.css": "text/css", "f.woff2": "font/woff2", "o.glb": "model/gltf-binary",
                "o.gltf": "model/gltf+json", "x.bin": "application/octet-stream",
                "noext": "application/octet-stream"}
    with nullcontext(plain(env)) as c:
        for rel, ctype in expected.items():
            r = c.get(url(ready, rel))
            assert r.status_code == 200 and r.content == files[rel], rel
            assert r.headers["content-type"].split(";")[0] == ctype, rel
            assert {k.lower() for k in FILE_KEYS} <= set(r.headers), rel
        h = c.get(url(ready, "index.html")).headers
    assert h["content-security-policy"] == (DEFAULT_ARTIFACT_CSP + "; frame-src https://www.ncbi.nlm.nih.gov"
                                                 "; frame-ancestors 'none'")
    assert h["x-content-type-options"] == "nosniff"
    assert h["referrer-policy"] == "no-referrer"
    assert h["cache-control"] == "private, max-age=86400"
    assert h["access-control-allow-origin"] == "*"
    assert h["cross-origin-resource-policy"] == "cross-origin"
    assert "https://" not in DEFAULT_ARTIFACT_CSP


def test_headers_come_from_settings(tmp_path):
    env = Env(tmp_path, artifact_csp="default-src 'none'",
              frame_ancestors="https://app.example 'self'")
    ready = make_ready(env, 1)
    with nullcontext(plain(env)) as c:
        h = c.get(url(ready, "index.html")).headers
    assert h["content-security-policy"] == (
        "default-src 'none'; frame-src https://www.ncbi.nlm.nih.gov; "
        "frame-ancestors https://app.example 'self'")


def test_settings_from_env_csp_and_ancestors():
    s = ServiceSettings.from_env({"VIZ_SERVICE_TOKEN": "t", "VIZ_ARTIFACT_ROOT": "/tmp/xa",
                                  "VIZ_WORKDIR": "/tmp/xj/jobs",
                                  "VIZ_FRAME_ANCESTORS": " http://localhost:3000   'self' "})
    assert s.frame_ancestors == "http://localhost:3000 'self'"
    assert s.artifact_csp == DEFAULT_ARTIFACT_CSP
    d = ServiceSettings.from_env({"VIZ_SERVICE_TOKEN": "t", "VIZ_ARTIFACT_ROOT": "/tmp/xa",
                                  "VIZ_WORKDIR": "/tmp/xj/jobs"})
    assert d.csp_header.endswith("frame-ancestors 'none'")
    base = {"VIZ_SERVICE_TOKEN": "t", "VIZ_ARTIFACT_ROOT": "/tmp/xa", "VIZ_WORKDIR": "/tmp/xj/jobs"}
    for bad in ({"VIZ_ARTIFACT_CSP": "default-src 'self'; frame-ancestors *"},
                {"VIZ_FRAME_ANCESTORS": "a; script-src *"},
                {"VIZ_FRAME_ANCESTORS": "'none' https://a.example"}):
        with pytest.raises(ValueError):
            ServiceSettings.from_env({**base, **bad})
    assert ServiceSettings.from_env({**base, "VIZ_ARTIFACT_CSP": "default-src 'none'"
                                     }).artifact_csp == "default-src 'none'"


_BASE_ENV = {"VIZ_SERVICE_TOKEN": "t", "VIZ_ARTIFACT_ROOT": "/tmp/xa",
             "VIZ_WORKDIR": "/tmp/xj/jobs"}


def test_frame_src_default_and_other_directives_unchanged():
    d = ServiceSettings.from_env(_BASE_ENV)
    assert d.frame_sources == "https://www.ncbi.nlm.nih.gov"
    assert d.csp_header == (DEFAULT_ARTIFACT_CSP + "; frame-src https://www.ncbi.nlm.nih.gov"
                            "; frame-ancestors 'none'")
    directives = {x.split()[0]: x for x in d.csp_header.split("; ")}
    for name in ("default-src", "connect-src", "frame-ancestors"):
        assert name in directives
    assert directives["connect-src"] == "connect-src 'self'"
    assert directives["frame-ancestors"] == "frame-ancestors 'none'"
    assert "ncbi" not in directives["default-src"]


def test_frame_sources_custom_empty_and_invalid():
    c = ServiceSettings.from_env({**_BASE_ENV, "VIZ_FRAME_SOURCES":
                                  " https://a.example  https://b.example:8443 'self' "})
    assert c.frame_sources == "https://a.example https://b.example:8443 'self'"
    assert "; frame-src https://a.example https://b.example:8443 'self'; " in c.csp_header
    off = ServiceSettings.from_env({**_BASE_ENV, "VIZ_FRAME_SOURCES": ""})
    assert off.csp_header.endswith("; frame-src 'none'; frame-ancestors 'none'")
    assert "ncbi" not in off.csp_header
    for bad in ("http://a.example", "*", "https://a.example/path", "a.example",
                "https://a.example; script-src *", "'none' https://a.example",
                "https://", "data:"):
        with pytest.raises(ValueError) as ei:
            ServiceSettings.from_env({**_BASE_ENV, "VIZ_FRAME_SOURCES": bad,
                                      "VIZ_SERVICE_TOKEN": "secret-token-value"})
        assert "secret-token-value" not in str(ei.value)


def test_frame_src_appended_to_override_and_conflict_rejected():
    o = ServiceSettings.from_env({**_BASE_ENV, "VIZ_ARTIFACT_CSP": "default-src 'none'"})
    assert o.csp_header == ("default-src 'none'; frame-src https://www.ncbi.nlm.nih.gov; "
                            "frame-ancestors 'none'")
    for bad in ("default-src 'self'; frame-src *", "default-src 'self'; FRAME-SRC 'none'"):
        with pytest.raises(ValueError):
            ServiceSettings.from_env({**_BASE_ENV, "VIZ_ARTIFACT_CSP": bad})


def test_non_ready_and_unknown_files_are_404_and_no_directory_created(env):
    pending = register(env, 1)
    failed = make_failed(env, 2)
    files = env.store.root / "files"
    before = sorted(p.name for p in files.iterdir())
    with nullcontext(plain(env)) as c:
        for artifact_id in (pending, failed, aid(77), "bad"):
            assert c.get(url(artifact_id, "index.html")).status_code == 404
    assert sorted(p.name for p in files.iterdir()) == before
    assert not (files / pending).exists() and not (files / aid(77)).exists()


@pytest.mark.parametrize("rel", [
    "..%2fstate.sqlite", "%2e%2e/state.sqlite", "%2e%2e%2f%2e%2e%2fstate.sqlite",
    "a/../../state.sqlite", "%2fetc%2fpasswd", "/etc/passwd", "a%5c..%5cb", "a\\b",
    "x%00.html", "a//index.html", "%252e%252e/x",
    "sub", "sub/", "link-out", "dir-out/x.txt", "dir-out", "link-in-dir/deep.txt",
    "nothing.html", ""])
def test_unsafe_or_unservable_paths_are_404(env, tmp_path, rel):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.txt").write_text("secret")
    (outside / "secret.txt").write_text("secret")
    ready = make_ready(env, 1, {"index.html": b"ok", "sub/inner.txt": b"i"})
    base = env.store.root / "files" / ready
    os.symlink(outside / "secret.txt", base / "link-out")
    os.symlink(outside, base / "dir-out")
    (base / "real").mkdir()
    os.symlink(outside, base / "real" / "link-in-dir")
    (base / "link-in-dir").mkdir()
    os.symlink(outside / "secret.txt", base / "link-in-dir" / "deep.txt")
    with nullcontext(plain(env)) as c:
        r = c.get(url(ready, rel))
    assert r.status_code == 404
    assert b"secret" not in r.content


def test_symlinked_artifact_directory_is_not_served(env, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "index.html").write_text("secret")
    ready = make_ready(env, 1)
    base = env.store.root / "files" / ready
    import shutil
    shutil.rmtree(base)
    os.symlink(outside, base)
    with nullcontext(plain(env)) as c:
        assert c.get(url(ready, "index.html")).status_code == 404


def test_split_safe_path_unit():
    assert split_safe_path("a/b.js") == ["a", "b.js"]
    for bad in ("", "..", "a/..", "/a", "a//b", "a\\b", "a\x00", "%2e%2e", "a/%2E%2E/b",
                "a%2fb", "."):
        assert split_safe_path(bad) is None, bad


# -- auth ------------------------------------------------------------------------
def test_missing_or_wrong_token_is_401_everywhere(env):
    ready = make_ready(env, 1)
    with TestClient(build_app(env.deps)) as anon:
        assert anon.get(url(ready, "index.html")).status_code == 401
        assert anon.get("/artifacts/" + ready).status_code == 401
        assert anon.get("/artifacts").status_code == 401
        assert anon.delete("/artifacts/" + ready).status_code == 401
        assert anon.post("/artifacts/%s/cancel" % ready).status_code == 401
        assert anon.get(url(ready, "index.html"),
                        headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert (env.store.root / "files" / ready / "index.html").exists()


# -- delete ----------------------------------------------------------------------
def test_delete_ready_removes_row_and_files_and_keeps_batch(env):
    with env.client() as c:
        c.post("/render/batch", json=batch([item(1, "chart")]))
        env.wait([aid(1)])
        assert (env.store.root / "files" / aid(1) / "index.html").exists()
        assert c.delete("/artifacts/" + aid(1)).status_code == 204
        assert c.get("/artifacts/" + aid(1)).status_code == 404
        assert not (env.store.root / "files" / aid(1)).exists()
        assert c.delete("/artifacts/" + aid(1)).status_code == 404
        r = c.post("/render/batch", json=batch([item(1, "chart")]))  # idempotent replay
        assert r.status_code == 200 and r.json()["items"][0]["status"] == "failed"
        assert c.delete("/artifacts/bad").status_code == 404


def test_delete_pending_cancels_the_task(env):
    with env.client() as c:
        c.post("/render/batch", json=batch([item(1, facts="HANG")]))
        wait_until(lambda: env.runtime.active == 1)
        assert c.delete("/artifacts/" + aid(1)).status_code == 204
        wait_until(lambda: env.runtime.active == 0)
        assert env.store.get(aid(1)) is None
        assert c.app.state.batch.inflight == 0 or wait_until(
            lambda: c.app.state.batch.inflight == 0) is None
    assert not (env.store.root / "files" / aid(1)).exists()


class GatedFinalize:
    """Blocks the worker thread inside ``_finalize_and_publish`` until released."""

    def __init__(self, monkeypatch) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        original = batch_mod.BatchService._finalize_and_publish

        def gated(service, job, spec, result):
            self.entered.set()
            assert self.release.wait(10)
            return original(service, job, spec, result)

        monkeypatch.setattr(batch_mod.BatchService, "_finalize_and_publish", gated)


@pytest.mark.parametrize("action", ["delete", "cancel"])
def test_late_result_is_not_published(env, monkeypatch, action):
    gate = GatedFinalize(monkeypatch)
    with env.client() as c:
        c.post("/render/batch", json=batch([item(1, "chart")]))
        assert gate.entered.wait(5)
        if action == "delete":
            assert c.delete("/artifacts/" + aid(1)).status_code == 204
        else:
            assert c.post("/artifacts/%s/cancel" % aid(1)).status_code == 200
        gate.release.set()
        time.sleep(0.4)  # let the worker thread finish
        wait_until(lambda: not list((env.store.root / "staging").iterdir()))
    state = env.store.get(aid(1))
    if action == "delete":
        assert state is None
    else:
        assert (state.status, state.error_code) == ("failed", "cancelled")
    assert not (env.store.root / "files" / aid(1)).exists()


# -- cancel ----------------------------------------------------------------------
def test_cancel_pending_then_terminal_conflicts(env):
    with env.client() as c:
        c.post("/render/batch", json=batch([item(1, facts="HANG")]))
        wait_until(lambda: env.runtime.active == 1)
        r = c.post("/artifacts/%s/cancel" % aid(1))
        assert r.status_code == 200
        assert r.json()["status"] == "failed" and r.json()["error"]["code"] == "cancelled"
        wait_until(lambda: env.runtime.active == 0)
        again = c.post("/artifacts/%s/cancel" % aid(1))
        assert again.status_code == 409
        assert again.json()["error"]["code"] == "not_pending"
        assert again.json()["artifact"]["status"] == "failed"
        ready = make_ready(env, 2)
        r = c.post("/artifacts/%s/cancel" % ready)
        assert r.status_code == 409 and r.json()["artifact"]["status"] == "ready"
        failed = make_failed(env, 3)
        assert c.post("/artifacts/%s/cancel" % failed).status_code == 409
        assert c.post("/artifacts/%s/cancel" % aid(99)).status_code == 404
        assert c.post("/artifacts/nope/cancel").status_code == 404
    assert env.store.get(aid(2)).status == "ready"


# -- list ------------------------------------------------------------------------
def test_list_filters_and_limits(env):
    make_ready(env, 1)
    make_ready(env, 2)
    register(env, 3)
    make_failed(env, 4)
    with nullcontext(plain(env)) as c:
        items = c.get("/artifacts").json()["items"]
        assert len(items) == 4
        assert set(items[0]) == {"artifact_id", "status", "error", "created_at", "updated_at"}
        for status, count in (("ready", 2), ("pending", 1), ("failed", 1)):
            got = c.get("/artifacts", params={"status": status}).json()["items"]
            assert len(got) == count and {i["status"] for i in got} == {status}
        assert len(c.get("/artifacts?limit=2").json()["items"]) == 2
        assert len(c.get("/artifacts?limit=100000").json()["items"]) == 4
        assert c.get("/artifacts?status=weird").status_code == 400
        for bad in ("0", "-1", "x"):
            assert c.get("/artifacts?limit=" + bad).status_code == 400


def test_list_cap_is_1000(env):
    from viz_service import artifacts_api
    assert artifacts_api.MAX_LIST_LIMIT == 1000 and artifacts_api.DEFAULT_LIST_LIMIT == 100


# -- restart recovery ---------------------------------------------------------------------
def test_recover_removes_leftovers_and_keeps_ready(env, tmp_path):
    keep = make_ready(env, 1)
    leftover = register(env, 2)  # renamed but never committed: row still pending
    failed = make_failed(env, 3)
    root = env.store.root
    for artifact_id in (leftover, failed):
        (root / "files" / artifact_id).mkdir()
        (root / "files" / artifact_id / "index.html").write_text("x")
    (root / "files" / aid(50)).mkdir()  # directory without a row
    (root / "files" / aid(50) / "f").write_text("x")
    (root / "files" / "stray-file").write_text("x")
    stage = root / "staging" / (aid(2) + "-abc")
    stage.mkdir()
    (stage / "f").write_text("x")
    fresh = ArtifactStore(root)
    fresh.recover_on_start()
    assert sorted(p.name for p in (root / "files").iterdir()) == [keep]
    assert (root / "files" / keep / "index.html").exists()
    assert list((root / "staging").iterdir()) == []
    assert fresh.get(keep).status == "ready"
    assert fresh.get(leftover).error_code == "restarted"


def test_status_reports_missing_frame_ancestors(tmp_path):
    with nullcontext(plain(Env(tmp_path))) as c:
        embed = c.get("/").json()["embed"]
    assert embed["frame_ancestors"] == "'none'" and "VIZ_FRAME_ANCESTORS" in embed["warning"]
    configured = Env(tmp_path / "b", frame_ancestors="https://app.example")
    with nullcontext(plain(configured)) as c:
        assert c.get("/").json()["embed"] == {"frame_ancestors": "https://app.example"}


def test_delete_moves_files_to_trash_and_republish_survives(env, monkeypatch):
    import shutil
    first = make_ready(env, 1, {"index.html": b"old"})
    real = shutil.rmtree
    calls = []

    def republishing_rmtree(path, *a, **k):
        if "trash" in str(path) and not calls:
            calls.append(str(path))
            assert not (env.store.root / "files" / first).exists()  # moved under the lock
            env.store.register_batch("k-again", "h-again", [first])
            staging = env.store.new_staging(first)
            (staging / "index.html").write_bytes(b"new")
            assert env.store.publish_ready(first, staging, dict(RECORD))
        return real(path, *a, **k)

    monkeypatch.setattr("viz_service.artifact_store.shutil.rmtree", republishing_rmtree)
    assert env.store.delete(first)
    assert calls
    assert (env.store.root / "files" / first / "index.html").read_bytes() == b"new"
    assert list((env.store.root / "trash").iterdir()) == []


def test_recover_wipes_trash(env):
    leftover = env.store.root / "trash" / (aid(9) + "-abc")
    leftover.mkdir()
    (leftover / "f").write_text("x")
    ArtifactStore(env.store.root).recover_on_start()
    assert list((env.store.root / "trash").iterdir()) == []
