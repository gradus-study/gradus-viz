"""GET /capabilities and the shared catalog cache.

Fake providers (plus the real viz-static declarations); temp directories and a
fake bearer token only.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from viz_core.catalog import CategorySpec
from viz_core.jobs import JobStore

from viz_service import batch as batch_mod
from viz_service.artifact_store import ArtifactStore
from viz_service.deps import Deps, JobContextSource
from viz_service.providers import PROVIDER_REGISTRY, register_providers
from viz_service.settings import ServiceSettings
from viz_service.wiring import build_app

TOKEN = "fake-test-token"
AUTH = {"Authorization": "Bearer " + TOKEN}


def spec(category, channel="diagram", template="", status="available",
         capability="static", renderer="html"):
    return CategorySpec(
        category=category, title=category.title(), applies=("x",), not_applies=(),
        facts_needed=("f",), example="e", channel=channel, capability=capability,
        media_type="text/html", renderer=renderer, status=status, template=template)


class Declaring:
    name = "declaring"
    channels = ("diagram", "engine")

    def __init__(self, specs):
        self._specs = tuple(specs)

    def capabilities(self):
        return self._specs


class Silent:
    """A provider that does not implement CapabilityProvider."""
    name = "silent"
    channels = ("other",)


class Unnamed:
    channels = ("x",)

    def capabilities(self):
        return ()


def make_client(tmp_path, *providers, auth=True):
    settings = ServiceSettings(auth_mode="required", auth_token=TOKEN,
                               artifact_root=str(tmp_path / "art"))
    jobs = JobStore(base=tmp_path / "jobs")
    deps = Deps(runtime=object(), jobs=jobs, context=JobContextSource(jobs),
                providers=register_providers(*providers), settings=settings,
                artifacts=ArtifactStore(settings.artifact_root, pending_timeout_s=30.0))
    return TestClient(build_app(deps), headers=AUTH if auth else {})


BASE = (spec("diagram"), spec("diagram", "engine", template="mindmap"),
        spec("chart", "chart"), spec("geogebra", "engine", status="planned",
                                     capability="engine"))


def test_categories_channels_and_order(tmp_path):
    with make_client(tmp_path, Declaring(BASE), Silent()) as c:
        r = c.get("/capabilities")
    assert r.status_code == 200
    body = r.json()
    assert [(s["category"], s["template"]) for s in body["categories"]] == [
        ("diagram", ""), ("diagram", "mindmap"), ("chart", "")]
    assert CategorySpec.from_dict(body["categories"][0]) == BASE[0]
    assert body["channels"] == [{"provider": "declaring", "channels": ["diagram", "engine"]},
                                {"provider": "silent", "channels": ["other"]}]
    assert len(body["catalog_version"]) == 16


def test_planned_only_with_include_planned(tmp_path):
    with make_client(tmp_path, Declaring(BASE)) as c:
        default = c.get("/capabilities").json()
        planned = c.get("/capabilities", params={"include_planned": "1"}).json()
    assert "geogebra" not in [s["category"] for s in default["categories"]]
    assert [s["category"] for s in planned["categories"]] == [
        "diagram", "diagram", "chart", "geogebra"]
    assert planned["catalog_version"] == default["catalog_version"]


def test_provider_without_name_uses_class_name(tmp_path):
    with make_client(tmp_path, Unnamed()) as c:
        body = c.get("/capabilities").json()
    assert body["channels"] == [{"provider": "Unnamed", "channels": ["x"]}]
    assert body["categories"] == []


def test_catalog_version_stable_and_changes(tmp_path):
    versions = []
    for specs in (BASE, BASE, BASE[:2], BASE[:2] + (spec("chart", "chart", capability="engine"),)):
        with make_client(tmp_path, Declaring(specs)) as c:
            versions.append(c.get("/capabilities").json()["catalog_version"])
            assert c.get("/capabilities").json()["catalog_version"] == versions[-1]
    assert versions[0] == versions[1]
    assert len({versions[0], versions[2], versions[3]}) == 3


def test_shares_cache_with_batch(tmp_path, monkeypatch):
    calls = []
    real = batch_mod.merge_catalog
    monkeypatch.setattr(batch_mod, "merge_catalog",
                        lambda providers: calls.append(1) or real(providers))
    with make_client(tmp_path, Declaring(BASE)) as c:
        c.get("/capabilities")
        c.get("/capabilities", params={"include_planned": "1"})
        r = c.post("/render/batch", json={
            "idempotency_key": "k", "session_id": "s", "turn_id": "t", "owner": "u",
            "items": [{"key": "a", "artifact_id": "%032x" % 1, "category": "nope",
                       "what": "w", "facts": "f", "audience": "x"}]})
        assert r.status_code == 202
        app = c.app
    assert len(calls) == 1
    assert app.state.batch._catalog_cache is app.state.catalog


def test_merge_conflict_is_503_without_paths(tmp_path):
    clash = Declaring([spec("diagram")])
    other = Declaring([spec("diagram")])
    other.name = "/home/someone/secret/plugin"
    with make_client(tmp_path, clash, other) as c:
        r = c.get("/capabilities")
    assert r.status_code == 503
    error = r.json()["error"]
    assert error["code"] == "catalog_unavailable"
    assert "/home" not in error["message"] and "secret" not in error["message"]


def test_no_provider_is_503(tmp_path):
    with make_client(tmp_path) as c:
        r = c.get("/capabilities")
    assert r.status_code == 503 and r.json()["error"]["code"] == "catalog_unavailable"


def test_requires_token(tmp_path):
    with make_client(tmp_path, Declaring(BASE), auth=False) as c:
        assert c.get("/capabilities").status_code == 401
        assert c.get("/capabilities", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_real_static_provider_declarations(tmp_path):
    static = pytest.importorskip("viz_static.provider")
    provider = static.StaticProvider(None)
    with make_client(tmp_path, provider) as c:
        default = c.get("/capabilities").json()
        planned = c.get("/capabilities", params={"include_planned": "1"}).json()
    keys = [(s["category"], s["template"]) for s in default["categories"]]
    assert len(keys) == 4 and {k[0] for k in keys} == {"diagram", "chart", "structure3d"}
    assert ("diagram", "") in keys and ("diagram", "mindmap") in keys
    assert ("chart", "") in keys and ("structure3d", "icn3d") in keys
    assert all(s["status"] == "available" for s in default["categories"])
    assert "geogebra" not in [s["category"] for s in default["categories"]]
    assert "geogebra" in [s["category"] for s in planned["categories"]]
    assert default["channels"] == [{"provider": "viz-static",
                                    "channels": list(provider.channels)}]


def test_registry_rows_are_data():
    assert [row.name for row in PROVIDER_REGISTRY] == ["static"]
    for _name, modules, classes in PROVIDER_REGISTRY:
        assert modules and classes


def test_batch_with_no_provider_is_503_and_writes_nothing(tmp_path):
    with make_client(tmp_path) as c:
        r = c.post("/render/batch", json={
            "idempotency_key": "k", "session_id": "s", "turn_id": "t", "owner": "u",
            "items": [{"key": "a", "artifact_id": "%032x" % 1, "category": "chart",
                       "what": "w", "facts": "f", "audience": "x"}]})
        assert r.status_code == 503
        assert r.json()["error"]["code"] == "catalog_unavailable"
        assert c.app.state.batch._deps.artifacts.get("%032x" % 1) is None


BATCH_BODY = {
    "idempotency_key": "k", "session_id": "s", "turn_id": "t", "owner": "u",
    "items": [{"key": "a", "artifact_id": "%032x" % 1, "category": "chart",
               "what": "w", "facts": "f", "audience": "x"}]}


def test_mutating_a_returned_result_does_not_change_the_cache(tmp_path):
    with make_client(tmp_path, Declaring(BASE)) as c:
        before = c.get("/capabilities").json()
        cache = c.app.state.catalog
        grouped = cache.available_by_category()
        with pytest.raises(TypeError):
            grouped["injected"] = ()
        assert isinstance(grouped["diagram"], tuple)
        assert isinstance(cache.merged(), tuple)
        with pytest.raises(AttributeError):
            grouped["diagram"].append(BASE[2])
        after = c.get("/capabilities").json()
    assert after == before
    assert after["catalog_version"] == before["catalog_version"]


def test_provider_runtime_error_is_503_on_both_routes_and_retries(tmp_path):
    class Broken(Declaring):
        broken = True

        def capabilities(self):
            if self.broken:
                raise RuntimeError("cannot read /home/someone/secret/catalog.json")
            return super().capabilities()

    provider = Broken(BASE)
    with make_client(tmp_path, provider) as c:
        r1 = c.get("/capabilities")
        r2 = c.post("/render/batch", json=BATCH_BODY)
        for r in (r1, r2):
            assert r.status_code == 503
            error = r.json()["error"]
            assert error["code"] == "catalog_unavailable"
            assert "/home" not in error["message"] and "secret" not in error["message"]
        provider.broken = False
        again = c.get("/capabilities")
        assert again.status_code == 200
        assert c.post("/render/batch", json=BATCH_BODY).status_code == 202
