"""Service-level MCP tools and their single registry.

Only four model-facing tools are registered here.  Rendering policy is not in
this module: each handler builds a small common request and delegates to the
injected router/provider runtime.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from .deps import Deps, make_render_request
from .status import service_status

AsyncTool = Callable[..., Awaitable[str]]
ToolBuilder = Callable[[Deps], AsyncTool]


@dataclass(frozen=True)
class ServiceToolSpec:
    name: str
    build: ToolBuilder


def _json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _ensure_jobid(deps: Deps, jobid: str) -> str:
    """Create the job directory at the service boundary when the caller has none.

    The service owns the creation; a caller may supply a valid id for debugging.
    """
    text = str(jobid or "").strip()
    if text or deps.jobs is None:
        return text
    create = getattr(deps.jobs, "create", None)
    if not callable(create):
        return text
    try:
        job = create()
        return str(getattr(job, "name", "") or job)
    except Exception:  # noqa: BLE001 - provider will return its own structured error
        return text


async def _render_json(deps: Deps, *, brief: str, context_ref: str = "",
                       data_ref: str = "", facts: str = "", title: str = "",
                       jobid: str = "", options: dict[str, Any] | None = None) -> str:
    jobid = _ensure_jobid(deps, jobid)
    request, error = make_render_request(
        brief=brief, context_ref=context_ref, data_ref=data_ref, facts=facts,
        title=title, jobid=jobid, options=options)
    if request is None:
        return _json_text({"ok": False, "error": "contract_unavailable", "message": error})
    return _json_text(await deps.dispatcher.dispatch(request))


def build_viz_render_tool(deps: Deps) -> AsyncTool:
    async def viz_render(brief: str, context_ref: str = "", data_ref: str = "",
                         facts: str = "", title: str = "", jobid: str = "") -> str:
        """Render one visualization from a brief and opaque references.

        `context_ref` points to an immutable server-side snapshot; `data_ref`
        points to a file/data source.  Neither carries raw chat history or file
        bytes in the tool arguments.  `jobid` is an optional debug/legacy handle.
        """
        return await _render_json(
            deps, brief=brief, context_ref=context_ref, data_ref=data_ref,
            facts=facts, title=title, jobid=jobid)

    return viz_render


def build_viz_escape_code_tool(deps: Deps) -> AsyncTool:
    async def viz_escape_code(brief: str, code: str, context_ref: str = "",
                              data_ref: str = "", title: str = "",
                              jobid: str = "") -> str:
        """Optional escape hatch after a provider returns `escape_needs_code`.

        The public schema stays small: provider-specific escape parameters live
        inside the request `options` object, never as top-level MCP fields.
        """
        return await _render_json(
            deps, brief=brief, context_ref=context_ref, data_ref=data_ref,
            title=title, jobid=jobid, options={"escape": True, "code": code})

    return viz_escape_code


def build_viz_status_tool(deps: Deps) -> AsyncTool:
    async def viz_status() -> str:
        """Service diagnostics: provider availability, jobs/file source, MCP tools."""
        return _json_text(service_status(deps, SERVICE_TOOL_NAMES))

    return viz_status


def build_viz_file_size_tool(deps: Deps) -> AsyncTool:
    async def viz_file_size(file_id: str) -> str:
        """Return byte size + source metadata for a file id; never file content."""
        if deps.files is None:
            return _json_text({"ok": False, "file_id": file_id,
                               "error": "file_source_unavailable"})
        try:
            detail = deps.files.read(file_id).describe()
        except Exception as exc:  # noqa: BLE001 - tool surface returns JSON
            return _json_text({"ok": False, "file_id": file_id,
                               "error": "%s: %s" % (type(exc).__name__, str(exc)[:200])})
        if not isinstance(detail, dict):
            return _json_text({"ok": False, "file_id": file_id,
                               "error": "bad_file_descriptor"})
        return _json_text({
            "ok": True,
            "file_id": file_id,
            "bytes": detail.get("bytes_len"),
            "source": detail.get("source"),
            "content_kind": detail.get("content_kind"),
            "filename": detail.get("filename"),
            "owui_status": detail.get("owui_status"),
        })

    return viz_file_size


SERVICE_TOOLS: tuple[ServiceToolSpec, ...] = (
    ServiceToolSpec("viz_render", build_viz_render_tool),
    ServiceToolSpec("viz_escape_code", build_viz_escape_code_tool),
    ServiceToolSpec("viz_status", build_viz_status_tool),
    ServiceToolSpec("viz_file_size", build_viz_file_size_tool),
)
SERVICE_TOOL_NAMES: tuple[str, ...] = tuple(spec.name for spec in SERVICE_TOOLS)


__all__ = [
    "ServiceToolSpec", "SERVICE_TOOLS", "SERVICE_TOOL_NAMES",
    "build_viz_render_tool", "build_viz_escape_code_tool",
    "build_viz_status_tool", "build_viz_file_size_tool",
]
