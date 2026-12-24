"""Test path bootstrap for running the static package directly."""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve()
STATIC_SRC = HERE.parents[1] / "src"
CORE_SRC = HERE.parents[2] / "viz-core" / "src"
for path in (STATIC_SRC, CORE_SRC):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

# Deterministic offline config for the tests.  The real service sets
# VIZ_REGISTRY_PATH to the root config/model.registry.json.
import os
_FIXTURE = HERE.parent / "fixtures" / "model.registry.json"
os.environ.setdefault("VIZ_REGISTRY_PATH", str(_FIXTURE))
os.environ.setdefault("OPENROUTER_API_KEY", "test-key")
os.environ.setdefault("DEEPSEEK_API_KEY", "test-key")


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _default_public_base(monkeypatch):
    """Goldens and URL assertions run with VIZ_STATIC_PUBLIC_BASE unset; tests that need it set it."""
    monkeypatch.delenv("VIZ_STATIC_PUBLIC_BASE", raising=False)
