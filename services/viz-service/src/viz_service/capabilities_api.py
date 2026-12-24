"""``GET /capabilities``: the viz-side category and channel catalogue.

Read-only summary of what the registered providers declare; the service chooses
nothing.  Categories come from the shared ``CatalogCache`` (the same object
``POST /render/batch`` validates against).  Only ``status == "available"``
categories are listed unless ``include_planned=1`` (diagnostics).
``catalog_version`` hashes the available categories only, so a planned entry
never changes it.  Nothing here returns a local path.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .batch import CatalogCache, CatalogUnavailable
from .deps import Deps

_TRUE = ("1", "true", "yes")


def catalog_version(categories: list[dict[str, Any]]) -> str:
    """First 16 hex digits of SHA-256 over the canonical JSON of ``categories``."""
    canonical = json.dumps(categories, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def channel_listing(deps: Deps) -> list[dict[str, Any]]:
    """One ``{"provider", "channels"}`` row per registered provider, in order."""
    rows = []
    for provider in deps.providers.providers:
        name = str(getattr(provider, "name", "") or type(provider).__name__)
        channels = [str(c) for c in (getattr(provider, "channels", ()) or ())]
        rows.append({"provider": name, "channels": channels})
    return rows


def build_capabilities(deps: Deps, cache: CatalogCache,
                       include_planned: bool = False) -> dict[str, Any]:
    """The response body; raises ``CatalogUnavailable`` when no catalog can be built."""
    merged = cache.merged()
    available = [s.to_dict() for s in merged if s.status == "available"]
    shown = [s.to_dict() for s in merged
             if s.status == "available" or include_planned]
    return {"categories": shown, "channels": channel_listing(deps),
            "catalog_version": catalog_version(available)}


def register_capabilities_route(api: FastAPI, deps: Deps, cache: CatalogCache) -> None:
    @api.get("/capabilities")
    async def capabilities(request: Request) -> JSONResponse:
        flag = request.query_params.get("include_planned", "").lower() in _TRUE
        try:
            body = build_capabilities(deps, cache, flag)
        except CatalogUnavailable as exc:
            return JSONResponse(status_code=503, content={"error": {
                "code": "catalog_unavailable", "message": str(exc)}})
        return JSONResponse(content=body)


__all__ = ["build_capabilities", "catalog_version", "channel_listing",
           "register_capabilities_route"]
