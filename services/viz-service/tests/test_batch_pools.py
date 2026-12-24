"""The render pool of ``POST /render/batch`` (fake provider only)."""
from __future__ import annotations

import pytest

from test_batch import Env, aid, batch, item, wait_until
from viz_service.settings import ServiceSettings


def test_default_and_env_validation():
    s = ServiceSettings.from_env({"VIZ_SERVICE_AUTH": "off"})
    assert s.batch_static_concurrency == 4
    s = ServiceSettings.from_env({"VIZ_SERVICE_AUTH": "off", "VIZ_BATCH_STATIC_CONCURRENCY": "7"})
    assert s.batch_static_concurrency == 7
    for bad in ("0", "-1", "x", "2.5"):
        with pytest.raises(ValueError):
            ServiceSettings.from_env({"VIZ_SERVICE_AUTH": "off",
                                      "VIZ_BATCH_STATIC_CONCURRENCY": bad})


def test_every_category_shares_the_pool(tmp_path):
    env = Env(tmp_path, batch_static_concurrency=2, batch_queue_depth=5)
    with env.client() as c:
        c.post("/render/batch", json=batch(
            [item(1, "chart", facts="SLOW"), item(2, "diagram", facts="SLOW"),
             item(3, "chart", facts="SLOW")]))
        env.wait([aid(1), aid(2), aid(3)])
    assert env.runtime.peak == 2 and len(env.runtime.calls) == 3


def test_health_reports_the_pool(tmp_path):
    env = Env(tmp_path, batch_static_concurrency=1, batch_queue_depth=2)
    with env.client() as c:
        health = c.get("/health").json()
        assert health["ok"] is True
        assert health["pools"] == {
            "static": {"slots": 1, "inflight": 0, "running": 0, "queued": 0, "limit": 3}}
        c.post("/render/batch", json=batch(
            [item(1, facts="HANG"), item(2, facts="HANG")]))
        wait_until(lambda: c.get("/health").json()["pools"]["static"]["running"] == 1)
        pool = c.get("/health").json()["pools"]["static"]
        assert pool["inflight"] == 2 and pool["queued"] == 1
