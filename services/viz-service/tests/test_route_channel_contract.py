"""Cross-package contract: every routes.json channel has a real provider.

The router package cannot import concrete providers, so the shell is the only
place that can check the route manifest against the providers it registers.
"""
from __future__ import annotations

from pathlib import Path

from viz_core.deps import build_deps
from viz_router.classify import prompts
from viz_router.router import unserved_route_channels

from viz_service.providers import build_providers


def test_every_route_channel_is_served_by_a_real_provider(tmp_path: Path):
    deps = build_deps({"VIZ_WORKDIR": str(tmp_path / "jobs"),
                       "VIZ_FILE_SOURCE": "db",
                       "VIZ_OWUI_DB_PATH": str(tmp_path / "nonexistent.db")})
    bundle = build_providers(deps)
    assert all(status.available for status in bundle.status), bundle.status

    routes = {str(route.get("channel") or "") for route in prompts.route_manifest()}
    assert routes == {"none", "chart", "diagram", "engine"}
    assert unserved_route_channels(bundle.providers) == frozenset()
