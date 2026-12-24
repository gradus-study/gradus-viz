"""Uvicorn entry point: ``uvicorn viz_service.main:api``."""

from __future__ import annotations

from .deps import build_deps
from .wiring import build_app

api = build_app(build_deps())

__all__ = ["api"]
