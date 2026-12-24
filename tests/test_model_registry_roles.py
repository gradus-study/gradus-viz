"""The committed model registry must pass viz_core's endpoint and role checks."""
from __future__ import annotations

import os
import unittest
from pathlib import Path

from viz_core import vizconfig

REGISTRY = Path(__file__).resolve().parents[1] / "config" / "model.registry.json"
# Role table: name -> (endpoint, api, wall_s).
CLIENT_ROLES = {
    "jev_channel": ("jev", "decisions", 45.0),
    "jev_template": ("jev", "decisions", 45.0),
}
ENDPOINTS = ("deepseek", "jev")


class RegistryRolesTest(unittest.TestCase):
    def setUp(self) -> None:
        self._old = os.environ.get("VIZ_REGISTRY_PATH")
        os.environ["VIZ_REGISTRY_PATH"] = str(REGISTRY)
        vizconfig.reset()

    def tearDown(self) -> None:
        if self._old is None:
            os.environ.pop("VIZ_REGISTRY_PATH", None)
        else:
            os.environ["VIZ_REGISTRY_PATH"] = self._old
        vizconfig.reset()

    def test_endpoints_parse(self) -> None:
        for name in ENDPOINTS:
            ep = vizconfig.endpoint(name)
            self.assertTrue(ep.base_url.startswith("https://"), name)
            self.assertTrue(ep.api_key_env, name)

    def test_client_roles_validate(self) -> None:
        for name, (endpoint, api, wall_s) in CLIENT_ROLES.items():
            role = vizconfig.role(name)
            self.assertEqual((role.endpoint, role.api, role.wall_s), (endpoint, api, wall_s), name)

    def test_retired_roles_absent(self) -> None:
        roles = vizconfig.registry().get("roles", {})
        for name in ("shot_writer", "shot_writer_repair", "shot_writer_escalate"):
            self.assertNotIn(name, roles)


if __name__ == "__main__":
    unittest.main()
