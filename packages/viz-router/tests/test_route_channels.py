"""routes.json channels vs the channels injected providers serve."""
from __future__ import annotations

import json
from pathlib import Path

from viz_router.router import Router, unserved_route_channels


class FakeProvider:
    def __init__(self, name: str, channels: tuple[str, ...]) -> None:
        self.name = name
        self.channels = channels


FULL = (
    FakeProvider("figures", ("chart", "diagram")),
    FakeProvider("tools", ("engine",)),
)


def test_all_package_route_channels_are_served():
    assert unserved_route_channels(FULL) == frozenset()


def test_missing_channel_is_reported_and_none_is_ignored():
    providers = (FULL[0], FakeProvider("no-engine", ("chart",)))
    assert unserved_route_channels(providers) == frozenset({"engine"})


def test_temp_route_manifest_overrides_the_package_file(tmp_path: Path, monkeypatch):
    override = tmp_path / "prompts"
    (override / "jev").mkdir(parents=True)
    routes = {
        "version": 1,
        "routes": [
            {"channel": "none", "label": "None", "description": "no picture"},
            {"channel": "fake_route", "label": "Fake", "description": "fake route",
             "capabilities": ["fake"], "priority": 1},
        ],
    }
    (override / "jev" / "routes.json").write_text(json.dumps(routes), encoding="utf-8")
    monkeypatch.setenv("VIZ_PROMPTS_DIR", str(override))

    assert unserved_route_channels(()) == frozenset({"fake_route"})
    assert unserved_route_channels((FakeProvider("fake", ("fake_route",)),)) == frozenset()


def test_explicit_routes_argument_accepts_manifests_and_names():
    manifests = [{"channel": "chart"}, {"channel": "none"}, {"channel": "engine"}]
    assert unserved_route_channels(FULL, manifests) == frozenset()
    assert unserved_route_channels(FULL, ["chart", "diagram", "engine", "none"]) == frozenset()
    assert unserved_route_channels(FULL, ["custom"]) == frozenset({"custom"})


def test_router_construction_stays_silent_about_missing_channels():
    # A missing provider is a request-time miss; building the router must not
    # raise or log just because a route channel is unserved.
    assert Router([]).providers == ()
    assert Router([FakeProvider("chart-only", ("chart",))]).provider_for("engine") is None
