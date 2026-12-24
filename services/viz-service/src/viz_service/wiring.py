"""FastAPI + MCP application wiring (thin protocol shell).

HTTP surface:
- ``GET /``       diagnostics (same payload as MCP ``viz_status``)
- ``GET /health`` liveness
- ``POST /render`` debug-only common render request (no provider-specific fields)
- ``POST /render/batch`` accept-and-return batch render (see ``batch.py``)
- ``GET/DELETE /artifacts/{id}``, ``GET /artifacts/{id}/files/{path}``,
  ``POST /artifacts/{id}/cancel``, ``GET /artifacts`` (see ``artifacts_api.py``)
- ``GET /capabilities`` category and channel catalogue (see ``capabilities_api.py``)
MCP surface: mounted at ``/mcp/`` with exactly four public tools.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .artifacts_api import register_artifact_routes
from .auth import BearerAuthMiddleware
from .batch import BatchService, CatalogCache, register_batch_route
from .capabilities_api import register_capabilities_route
from .deps import Deps, make_render_request
from .mcp_server import build_mcp
from .service import SERVICE_TOOL_NAMES
from .status import MCP_ENDPOINT, PHASE, SERVICE, service_status


async def _maybe_await(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


def _lifespan(deps: Deps, facade: Any) -> Any:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if deps.artifacts is not None:
            try:
                await asyncio.to_thread(deps.artifacts.recover_on_start)
            except Exception as exc:  # noqa: BLE001
                deps.artifacts.recover_error = "%s: %s" % (type(exc).__name__, str(exc)[:160])
                _LOG.error("artifact recovery failed: %s", deps.artifacts.recover_error)
        jobs = deps.jobs
        if jobs is not None:
            for name in ("ensure", "prune"):
                call = getattr(jobs, name, None)
                if callable(call):
                    await _maybe_await(call())
        try:
            async with facade.mcp.session_manager.run():
                yield
        finally:
            await app.state.batch.shutdown()

    return lifespan


async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=500, content={
        "ok": False, "status": "internal_error", "endpoint": request.url.path,
        "detail": "%s: %s" % (type(exc).__name__, str(exc)[:300])})


_LOG = logging.getLogger("viz_service")


def _check_auth_config(deps: Deps) -> None:
    settings = deps.settings
    if not settings.auth_required:
        _LOG.warning("VIZ_SERVICE_AUTH=off: service endpoints are NOT authenticated")
    elif not settings.auth_token:
        raise RuntimeError(
            "viz-service refuses to start without authentication: set VIZ_SERVICE_TOKEN "
            "or explicitly set VIZ_SERVICE_AUTH=off")
    if not settings.frame_ancestors:
        _LOG.warning("VIZ_FRAME_ANCESTORS is not set: artifact files are served with "
                     "frame-ancestors 'none' and cannot be embedded")
    if not settings.public_root:
        _LOG.warning("VIZ_PUBLIC_ROOT is not set: /viz-public/ answers 404 "
                     "(chart and mindmap pages cannot load their scripts)")


def _add_middleware(api: FastAPI, deps: Deps) -> None:
    if deps.settings.auth_required:
        api.add_middleware(BearerAuthMiddleware, token=deps.settings.auth_token)
    if deps.cors_origins:
        api.add_middleware(
            CORSMiddleware,
            allow_origins=list(deps.cors_origins),
            allow_methods=["GET", "POST"],
            allow_headers=["*"],
        )


def _add_basic_routes(api: FastAPI, deps: Deps) -> None:
    @api.get("/")
    async def root() -> dict[str, Any]:
        return service_status(deps, SERVICE_TOOL_NAMES)

    @api.get("/health")
    async def health() -> dict[str, Any]:
        batch = getattr(api.state, "batch", None)
        pools = batch.pool_status() if batch is not None else {}
        return {"ok": True, "service": SERVICE, "phase": PHASE, "pools": pools}


def _add_catalog_routes(api: FastAPI, deps: Deps) -> None:
    api.state.catalog = CatalogCache(deps)
    api.state.batch = register_batch_route(api, BatchService(deps, api.state.catalog))
    register_capabilities_route(api, deps, api.state.catalog)
    register_artifact_routes(api, deps, api.state.batch)


def build_app(deps: Deps) -> FastAPI:
    _check_auth_config(deps)
    facade = build_mcp(deps)
    api = FastAPI(
        title=SERVICE,
        version="0.2.0",
        summary="Thin viz_render protocol shell (FastAPI + MCP)",
        description=__doc__,
        lifespan=_lifespan(deps, facade),
    )
    api.state.mcp_facade = facade
    _add_middleware(api, deps)

    _add_basic_routes(api, deps)

    @api.post("/render")
    async def render_debug(payload: dict[str, Any] | None = None) -> dict[str, Any]:
        body = payload or {}
        request, error = make_render_request(
            brief=str(body.get("brief") or ""),
            context_ref=str(body.get("context_ref") or ""),
            data_ref=str(body.get("data_ref") or ""),
            facts=str(body.get("facts") or ""),
            title=str(body.get("title") or ""),
            jobid=str(body.get("jobid") or ""),
            options=body.get("options") if isinstance(body.get("options"), dict) else None,
        )
        if request is None:
            return {"ok": False, "error": "contract_unavailable", "message": error}
        return await deps.dispatcher.dispatch(request)

    _add_catalog_routes(api, deps)

    api.mount(MCP_ENDPOINT.rstrip("/"), facade.mcp.streamable_http_app())
    api.add_exception_handler(Exception, _unhandled)
    return api


__all__ = ["build_app"]
