"""Artifact read, file, delete, cancel and list routes.

* ``GET /artifacts/{id}``              render state (404 for unknown or invalid ids)
* ``GET /artifacts/{id}/files/{path}`` file of a *ready* artifact, with the embedding headers
* ``DELETE /artifacts/{id}``           cancel any in-flight render, delete row and files
* ``POST /artifacts/{id}/cancel``      pending -> failed/cancelled
* ``GET /artifacts?status=&limit=``    diagnostics list
* ``GET /viz-public/{path}``           versioned public files under ``VIZ_PUBLIC_ROOT``
                                       (same path safety and headers, immutable cache)

Authentication is the service-wide bearer middleware.  File requests come from
the main application's proxy with the service token (iframe sub-requests carry no
``Authorization`` header); the browser never
talks to this service directly.  Nothing here returns a local path.

The file route never calls ``ArtifactStore.files_dir`` (which creates the
directory); it resolves the path read-only.
"""

from __future__ import annotations

import asyncio
import os
import re
import stat
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from .artifact_store import STATUS_PENDING, STATUS_READY, ArtifactState
from .batch import BatchService
from .deps import Deps
from .settings import ServiceSettings

_ID_RE = re.compile(r"[0-9a-f]{32}")
_STATUSES = ("pending", "ready", "failed")
DEFAULT_LIST_LIMIT = 100
MAX_LIST_LIMIT = 1000
_CONTENT_TYPES = (
    (".html", "text/html"), (".htm", "text/html"),
    (".js", "text/javascript"), (".mjs", "text/javascript"),
    (".json", "application/json"), (".svg", "image/svg+xml"),
    (".png", "image/png"), (".jpg", "image/jpeg"), (".jpeg", "image/jpeg"),
    (".css", "text/css"), (".woff2", "font/woff2"),
    (".glb", "model/gltf-binary"), (".gltf", "model/gltf+json"),
)
_DEFAULT_TYPE = "application/octet-stream"


def error_response(status: int, code: str, message: str = "",
                   **extra: Any) -> JSONResponse:
    return JSONResponse(status_code=status, content={
        "error": {"code": code, "message": message or code}, **extra})


def state_view(state: ArtifactState) -> dict[str, Any]:
    """Viz-side fields of an artifact: the stored record plus status and error."""
    error = ({"code": state.error_code, "message": state.error_message}
             if state.status == "failed" else None)
    view: dict[str, Any] = dict(state.record) if state.status == STATUS_READY else {}
    view.update(artifact_id=state.artifact_id, status=state.status, error=error)
    view.setdefault("created_at", state.created_at)
    view.setdefault("updated_at", state.updated_at)
    return view


def summary_view(state: ArtifactState) -> dict[str, Any]:
    error = ({"code": state.error_code, "message": state.error_message}
             if state.status == "failed" else None)
    return {"artifact_id": state.artifact_id, "status": state.status, "error": error,
            "created_at": state.created_at, "updated_at": state.updated_at}


def content_type(path: Path) -> str:
    return dict(_CONTENT_TYPES).get(path.suffix.lower(), _DEFAULT_TYPE)


def split_safe_path(rel: str) -> list[str] | None:
    """Path segments, or None when any segment could leave the artifact directory."""
    if not rel or "\\" in rel or "\x00" in rel:
        return None
    parts = rel.split("/")
    for part in parts:
        for seen in (part, unquote(part)):  # a second decoding must not reveal anything
            if seen in ("", ".", "..") or "/" in seen or "\\" in seen or "\x00" in seen:
                return None
    return parts


def resolve_regular_file(base: Path, parts: list[str]) -> Path | None:
    """The regular file ``base/parts`` with no symlink on the way, else None."""
    try:
        if not stat.S_ISDIR(os.lstat(base).st_mode):
            return None
        current, mode = base, 0
        for part in parts:
            current = current / part
            mode = os.lstat(current).st_mode
            if stat.S_ISLNK(mode):
                return None
        real = current.resolve(strict=True)
    except (OSError, ValueError):
        return None
    if not stat.S_ISREG(mode) or base.resolve() not in real.parents:
        return None
    return real


def file_headers(settings: ServiceSettings) -> dict[str, str]:
    return {
        "Content-Security-Policy": settings.csp_header,
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "private, max-age=86400",
        # Opaque-origin iframes load module scripts and fetch with CORS, no credentials.
        "Access-Control-Allow-Origin": "*",
        "Cross-Origin-Resource-Policy": "cross-origin",
    }


def public_file_headers(settings: ServiceSettings) -> dict[str, str]:
    """File headers for versioned public files: the directory name carries the version."""
    return {**file_headers(settings),
            "Cache-Control": "public, max-age=31536000, immutable"}


def parse_list_query(request: Request) -> tuple[str | None, int] | JSONResponse:
    status = request.query_params.get("status")
    if status is not None and status not in _STATUSES:
        return error_response(400, "invalid_request", "status must be pending, ready or failed")
    raw = request.query_params.get("limit")
    try:
        limit = DEFAULT_LIST_LIMIT if raw is None else int(raw)
    except ValueError:
        limit = 0
    if limit < 1:
        return error_response(400, "invalid_request", "limit must be a positive integer")
    return status, min(limit, MAX_LIST_LIMIT)


class ArtifactRoutes:
    """Handlers bound to the store and the batch service (for task cancellation)."""

    def __init__(self, deps: Deps, batch: BatchService) -> None:
        self._deps = deps
        self._batch = batch

    def _unavailable(self) -> JSONResponse | None:
        if self._deps.artifacts is None:
            return error_response(503, "store_unavailable", "artifact store is not configured")
        return None

    async def _state(self, artifact_id: str) -> ArtifactState | None:
        if not _ID_RE.fullmatch(artifact_id):
            return None
        return await asyncio.to_thread(self._deps.artifacts.get, artifact_id)

    async def get(self, artifact_id: str) -> Response:
        if (down := self._unavailable()) is not None:
            return down
        state = await self._state(artifact_id)
        if state is None:
            return error_response(404, "not_found")
        return JSONResponse(state_view(state))

    async def file(self, artifact_id: str, path: str) -> Response:
        if (down := self._unavailable()) is not None:
            return down
        state = await self._state(artifact_id)
        parts = split_safe_path(path)
        if state is None or state.status != STATUS_READY or parts is None:
            return error_response(404, "not_found")
        base = self._deps.artifacts.files_path(artifact_id)
        real = await asyncio.to_thread(resolve_regular_file, base, parts)
        if real is None:
            return error_response(404, "not_found")
        return FileResponse(real, media_type=content_type(real),
                            headers=file_headers(self._deps.settings))

    async def public_file(self, path: str) -> Response:
        """``GET /viz-public/{path}``: a regular file under ``VIZ_PUBLIC_ROOT``."""
        root = self._deps.settings.public_root
        parts = split_safe_path(path)
        if not root or parts is None:
            return error_response(404, "not_found")
        real = await asyncio.to_thread(resolve_regular_file, Path(root), parts)
        if real is None:
            return error_response(404, "not_found")
        return FileResponse(real, media_type=content_type(real),
                            headers=public_file_headers(self._deps.settings))

    async def delete(self, artifact_id: str) -> Response:
        if (down := self._unavailable()) is not None:
            return down
        if await self._state(artifact_id) is None:
            return error_response(404, "not_found")
        self._batch.cancel_inflight(artifact_id)
        await asyncio.to_thread(self._deps.artifacts.delete, artifact_id)
        return Response(status_code=204)

    async def cancel(self, artifact_id: str) -> Response:
        if (down := self._unavailable()) is not None:
            return down
        state = await self._state(artifact_id)
        if state is None:
            return error_response(404, "not_found")
        done = state.status == STATUS_PENDING and await asyncio.to_thread(
            self._deps.artifacts.mark_failed, artifact_id, "cancelled", "cancelled by caller")
        if done:
            self._batch.cancel_inflight(artifact_id)
        current = await self._state(artifact_id)
        if current is None:
            return error_response(404, "not_found")
        if not done:
            return error_response(409, "not_pending", "artifact is not pending",
                                  artifact=state_view(current))
        return JSONResponse(state_view(current))

    async def list_items(self, request: Request) -> Response:
        if (down := self._unavailable()) is not None:
            return down
        parsed = parse_list_query(request)
        if isinstance(parsed, JSONResponse):
            return parsed
        states = await asyncio.to_thread(
            self._deps.artifacts.list_states, parsed[0], parsed[1])
        return JSONResponse({"items": [summary_view(s) for s in states]})


def register_artifact_routes(api: FastAPI, deps: Deps, batch: BatchService) -> ArtifactRoutes:
    """Add the artifact routes to the application."""
    routes = ArtifactRoutes(deps, batch)
    api.add_api_route("/artifacts", routes.list_items, methods=["GET"])
    api.add_api_route("/artifacts/{artifact_id}", routes.get, methods=["GET"])
    api.add_api_route("/artifacts/{artifact_id}", routes.delete, methods=["DELETE"])
    api.add_api_route("/artifacts/{artifact_id}/cancel", routes.cancel, methods=["POST"])
    api.add_api_route("/artifacts/{artifact_id}/files/{path:path}", routes.file,
                      methods=["GET"])
    api.add_api_route("/viz-public/{path:path}", routes.public_file, methods=["GET"])
    return routes


__all__ = ["ArtifactRoutes", "register_artifact_routes"]
