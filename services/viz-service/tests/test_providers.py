"""Provider discovery: an unavailable provider never stops the service."""
from __future__ import annotations

import sys
import types

from test_batch import Env
from viz_service import providers as providers_mod
from viz_service.providers import ProviderRow, build_providers


class Exploding:
    def __init__(self, deps=None):
        raise ValueError("bad manifest")


class Healthy:
    name = "fine"
    channels = ("fine",)

    def __init__(self, deps=None):
        pass


def _registry(monkeypatch, *rows):
    monkeypatch.setattr(providers_mod, "PROVIDER_REGISTRY", tuple(rows))


def test_constructor_failure_marks_only_that_slot(monkeypatch):
    module = types.ModuleType("fake_provider_mod")
    module.Exploding, module.Healthy = Exploding, Healthy
    monkeypatch.setitem(sys.modules, module.__name__, module)
    _registry(monkeypatch,
              ProviderRow("broken", (module.__name__,), ("Exploding",)),
              ProviderRow("fine", (module.__name__,), ("Healthy",)))
    bundle = build_providers(None)
    assert [s.available for s in bundle.status] == [False, True]
    assert [p.name for p in bundle.providers] == ["fine"]


def test_import_failure_is_reported_and_the_service_starts(monkeypatch, tmp_path):
    _registry(monkeypatch, ProviderRow("gone", ("no_such_package.provider",), ("Provider",)))
    bundle = build_providers(None)
    assert bundle.providers == ()
    env = Env(tmp_path)
    env.deps = type(env.deps)(**{**env.deps.__dict__, "providers": bundle})
    (row,) = env.client().get("/").json()["providers"]
    assert row["slot"] == "gone" and row["available"] is False
    assert "ModuleNotFoundError" in row["error"]
