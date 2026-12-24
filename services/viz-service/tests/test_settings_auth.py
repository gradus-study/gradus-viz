"""ServiceSettings and bearer-token protection (fake tokens only)."""
from __future__ import annotations

import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from viz_service.deps import Deps, build_deps
from viz_service.providers import ProviderBundle
from viz_service.settings import ServiceSettings
from viz_service.wiring import build_app

TOKEN = "fake-token-Zq81xYtest"
AUTH = {"Authorization": "Bearer " + TOKEN}


def _app(**settings):
    return build_app(Deps(providers=ProviderBundle(), settings=ServiceSettings(**settings)))


def test_defaults():
    s = ServiceSettings.from_env({"VIZ_WORKDIR": "/data/jobs"})
    assert s.auth_mode == "required" and s.auth_token == ""
    assert s.artifact_root == "/data/viz_artifacts"
    assert (s.batch_static_concurrency, s.batch_max_items, s.pending_timeout_s) == (4, 3, 600)
    assert ServiceSettings.from_env({}).artifact_root == "/var/lib/viz/viz_artifacts"


def test_valid_values():
    s = ServiceSettings.from_env({
        "VIZ_SERVICE_AUTH": "off", "VIZ_SERVICE_TOKEN": TOKEN, "VIZ_ARTIFACT_ROOT": "/x/a",
        "VIZ_BATCH_STATIC_CONCURRENCY": "6", "VIZ_BATCH_MAX_ITEMS": "5", "VIZ_PENDING_TIMEOUT_S": "12.5"})
    assert (s.auth_mode, s.auth_token, s.artifact_root) == ("off", TOKEN, "/x/a")
    assert (s.batch_static_concurrency, s.batch_max_items, s.pending_timeout_s) == (6, 5, 12.5)


@pytest.mark.parametrize("name,value", [
    ("VIZ_SERVICE_AUTH", "maybe"),
    ("VIZ_BATCH_STATIC_CONCURRENCY", "0"), ("VIZ_BATCH_STATIC_CONCURRENCY", "x"), ("VIZ_BATCH_STATIC_CONCURRENCY", "-1"),
    ("VIZ_BATCH_MAX_ITEMS", "0"), ("VIZ_BATCH_MAX_ITEMS", "2.5"),
    ("VIZ_PENDING_TIMEOUT_S", "0"), ("VIZ_PENDING_TIMEOUT_S", "abc"), ("VIZ_PENDING_TIMEOUT_S", "-3"),
])
def test_invalid_values_name_the_variable(name, value):
    with pytest.raises(ValueError) as err:
        ServiceSettings.from_env({name: value, "VIZ_SERVICE_TOKEN": TOKEN})
    assert name in str(err.value) and TOKEN not in str(err.value)


def test_repr_hides_token():
    s = ServiceSettings.from_env({"VIZ_SERVICE_TOKEN": TOKEN})
    assert TOKEN not in repr(s) and TOKEN not in str(s)


def test_build_deps_carries_settings():
    deps = build_deps(env={"VIZ_SERVICE_TOKEN": TOKEN})
    assert deps.settings.auth_token == TOKEN


def test_required_with_token(caplog):
    client = TestClient(_app(auth_token=TOKEN))
    with caplog.at_level(logging.DEBUG):
        bare = client.get("/")
        assert bare.status_code == 401
        assert bare.json() == {"ok": False, "status": "unauthorized"}
        assert bare.headers["www-authenticate"] == "Bearer"
        wrong = client.get("/", headers={"Authorization": "Bearer fake-wrong"})
        assert wrong.status_code == 401
        assert client.post("/render", json={"brief": "x"}).status_code == 401
        assert client.get("/mcp/").status_code == 401
        assert client.post("/mcp/", json={}).status_code == 401
        good = client.get("/", headers=AUTH)
        assert good.status_code == 200 and good.json()["auth"] == "required"
        assert client.get("/health").status_code == 200
        assert client.options("/render").status_code == 401
        assert client.options("/mcp/").status_code == 401
    for resp in (bare, wrong, good):
        assert TOKEN not in resp.text
    assert TOKEN not in good.text and TOKEN not in caplog.text


def test_required_without_token_refuses_to_start():
    with pytest.raises(RuntimeError) as err:
        _app()
    assert "VIZ_SERVICE_TOKEN" in str(err.value) and "VIZ_SERVICE_AUTH=off" in str(err.value)


def test_off_allows_and_reports(caplog):
    with caplog.at_level(logging.WARNING, logger="viz_service"):
        client = TestClient(_app(auth_mode="off"))
    assert "NOT authenticated" in caplog.text
    resp = client.get("/")
    assert resp.status_code == 200 and resp.json()["auth"] == "off"


def test_real_cors_preflight_still_answered_by_cors():
    app = build_app(Deps(providers=ProviderBundle(), cors_origins=("http://o.test",),
                         settings=ServiceSettings(auth_token=TOKEN)))
    resp = TestClient(app).options("/render", headers={
        "Origin": "http://o.test", "Access-Control-Request-Method": "POST"})
    assert resp.status_code == 200


def test_artifact_root_is_outside_job_prune_scope(tmp_path):
    jobs = tmp_path / "jobs"
    s = ServiceSettings.from_env({"VIZ_WORKDIR": str(jobs)})
    root = Path(s.artifact_root)
    assert root == tmp_path / "viz_artifacts"
    assert jobs.resolve() not in root.resolve().parents and root.resolve() != jobs.resolve()
    assert root.resolve() not in jobs.resolve().parents
    assert not root.exists()  # field only; the store creates the directory


def test_token_is_stripped_and_blank_token_fails_closed():
    assert ServiceSettings.from_env({"VIZ_SERVICE_TOKEN": "  " + TOKEN + "\n"}).auth_token == TOKEN
    blank = ServiceSettings.from_env({"VIZ_SERVICE_TOKEN": "   \n"})
    assert blank.auth_token == ""
    with pytest.raises(RuntimeError):
        _app(auth_token=blank.auth_token)


def test_artifact_root_inside_job_base_rejected(tmp_path):
    jobs = tmp_path / "jobs"
    for root in (jobs, jobs / "art"):
        with pytest.raises(ValueError) as err:
            ServiceSettings.from_env({"VIZ_WORKDIR": str(jobs), "VIZ_ARTIFACT_ROOT": str(root)})
        assert "VIZ_ARTIFACT_ROOT" in str(err.value)
    ok = ServiceSettings.from_env({"VIZ_WORKDIR": str(jobs), "VIZ_ARTIFACT_ROOT": str(tmp_path / "a")})
    assert ok.artifact_root == str(tmp_path / "a")
