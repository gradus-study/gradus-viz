"""Kit tests (golden hashes) run with the public base at its default, whatever the environment says."""
import pytest


@pytest.fixture(autouse=True)
def _default_public_base(monkeypatch):
    monkeypatch.delenv("VIZ_STATIC_PUBLIC_BASE", raising=False)
