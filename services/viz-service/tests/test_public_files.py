"""``GET /viz-public/{path}`` and the Content-Security-Policy header.

Temp directories and a fake token only.
"""
from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

from test_batch import Env
from viz_service.settings import DEFAULT_ARTIFACT_CSP, ServiceSettings
from viz_service.wiring import build_app

VERSION = "0123456789ab"


def _public_env(tmp_path, configured=True):
    root = tmp_path / "public"
    base = root / "vizstatic" / VERSION
    (base / "web" / "data").mkdir(parents=True)
    (base / "assets" / "models").mkdir(parents=True)
    (base / "web" / "viewer.js").write_text("export const v = 1;")
    (base / "web" / "data" / "heart_part.json").write_text('{"slug": "heart"}')
    (base / "assets" / "models" / "heart.glb").write_bytes(b"glTF\x02\x00\x00\x00")
    return Env(tmp_path, public_root=str(root) if configured else ""), root


def _url(rel):
    return "/viz-public/vizstatic/%s/%s" % (VERSION, rel)


@pytest.mark.parametrize("rel,ctype,body", [
    ("web/viewer.js", "text/javascript", b"export const v = 1;"),
    ("web/data/heart_part.json", "application/json", b'{"slug": "heart"}'),
    ("assets/models/heart.glb", "model/gltf-binary", b"glTF\x02\x00\x00\x00"),
])
def test_public_file_content_type_and_headers(tmp_path, rel, ctype, body):
    env, _root = _public_env(tmp_path)
    r = env.client().get(_url(rel))
    assert r.status_code == 200 and r.content == body
    assert r.headers["content-type"].split(";")[0] == ctype
    h = r.headers
    assert h["content-security-policy"] == env.settings.csp_header
    assert h["x-content-type-options"] == "nosniff"
    assert h["referrer-policy"] == "no-referrer"
    assert h["access-control-allow-origin"] == "*"
    assert h["cross-origin-resource-policy"] == "cross-origin"
    assert h["cache-control"] == "public, max-age=31536000, immutable"


def test_public_route_is_404_without_public_root(tmp_path):
    env, _root = _public_env(tmp_path, configured=False)
    assert env.client().get(_url("web/viewer.js")).status_code == 404
    assert env.client().get("/").json()["public_files"] == {"configured": False}


def test_public_route_requires_the_service_token(tmp_path):
    env, _root = _public_env(tmp_path)
    with TestClient(build_app(env.deps)) as anon:
        assert anon.get(_url("web/viewer.js")).status_code == 401
        assert anon.get(_url("web/viewer.js"),
                        headers={"Authorization": "Bearer wrong"}).status_code == 401


@pytest.mark.parametrize("rel", [
    "..%2fsecret.txt", "%2e%2e/secret.txt", "%2e%2e%2f%2e%2e%2fsecret.txt",
    "a/../../secret.txt", "%2fetc%2fpasswd", "/etc/passwd", "a%5c..%5cb", "a\\b",
    "x%00.html", "a//viewer.js", "%252e%252e/x",
    "web", "web/", "link-out", "dir-out/x.txt", "dir-out", "link-in-dir/deep.txt",
    "nothing.js", ""])
def test_public_unsafe_paths_are_404(tmp_path, rel):
    env, root = _public_env(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.txt").write_text("secret")
    (outside / "secret.txt").write_text("secret")
    base = root / "vizstatic" / VERSION
    os.symlink(outside / "secret.txt", base / "link-out")
    os.symlink(outside, base / "dir-out")
    os.symlink(outside, base / "web" / "link-in-dir")
    (base / "link-in-dir").mkdir()
    os.symlink(outside / "secret.txt", base / "link-in-dir" / "deep.txt")
    r = env.client().get("/viz-public/vizstatic/%s/%s" % (VERSION, rel))
    assert r.status_code == 404 and b"secret" not in r.content
    for bare in ("/viz-public/%s" % rel, "/viz-public/"):
        assert env.client().get(bare).status_code in (404, 307)


def test_public_symlinked_root_is_not_served_and_nothing_is_created(tmp_path):
    outside = tmp_path / "outside"
    (outside / "vizstatic").mkdir(parents=True)
    (outside / "vizstatic" / "a.js").write_text("secret")
    link = tmp_path / "link-root"
    os.symlink(outside, link)
    env = Env(tmp_path, public_root=str(link))
    assert env.client().get("/viz-public/vizstatic/a.js").status_code == 404
    missing = Env(tmp_path / "m", public_root=str(tmp_path / "does-not-exist"))
    assert missing.client().get("/viz-public/vizstatic/a.js").status_code == 404
    assert not (tmp_path / "does-not-exist").exists()


def test_public_root_may_be_a_symlink_but_inner_symlinks_stay_rejected(tmp_path):
    real = tmp_path / "real"
    (real / "vizstatic" / VERSION / "web").mkdir(parents=True)
    (real / "vizstatic" / VERSION / "web" / "viewer.js").write_text("ok")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "s.js").write_text("secret")
    os.symlink(outside / "s.js", real / "vizstatic" / VERSION / "web" / "inner.js")
    link = tmp_path / "mount"
    os.symlink(real, link)
    settings = ServiceSettings.from_env({"VIZ_PUBLIC_ROOT": str(link)})
    assert settings.public_root == str(real.resolve())
    c = Env(tmp_path / "e", public_root=settings.public_root).client()
    assert c.get(_url("web/viewer.js")).content == b"ok"
    assert c.get(_url("web/inner.js")).status_code == 404


def test_public_root_comes_from_the_environment():
    settings = ServiceSettings.from_env({"VIZ_PUBLIC_ROOT": " /srv/pub "})
    assert settings.public_root == "/srv/pub"
    assert ServiceSettings.from_env({}).public_root == ""


def _directives(csp):
    out = {}
    for part in csp.split(";"):
        name, _, rest = part.strip().partition(" ")
        if name:
            out[name] = rest.split()
    return out


def test_default_csp_is_same_origin_with_inline_scripts():
    d = _directives(DEFAULT_ARTIFACT_CSP)
    assert d["default-src"] == ["'self'", "'unsafe-inline'", "'unsafe-eval'", "data:", "blob:"]
    assert d["connect-src"] == ["'self'"]
    assert d["form-action"] == ["'none'"] and d["base-uri"] == ["'none'"]
    assert d["object-src"] == ["'none'"]


def test_default_header_adds_frame_ancestors_and_override_wins():
    default = ServiceSettings.from_env({}).csp_header
    assert default.startswith("default-src 'self'") and default.endswith("frame-ancestors 'none'")
    custom = ServiceSettings.from_env({"VIZ_ARTIFACT_CSP": "default-src 'none'"})
    assert custom.csp_header == ("default-src 'none'; frame-src https://www.ncbi.nlm.nih.gov; "
                                 "frame-ancestors 'none'")


def test_public_route_uses_the_overridden_csp(tmp_path):
    env, _root = _public_env(tmp_path)
    env = Env(tmp_path, public_root=env.settings.public_root, artifact_csp="default-src 'none'")
    r = env.client().get(_url("web/viewer.js"))
    assert r.headers["content-security-policy"] == ("default-src 'none'; frame-src https://www.ncbi.nlm.nih.gov; "
                                 "frame-ancestors 'none'")
