"""Diagnostics for HTTP ``GET /`` and MCP ``viz_status`` (never returns secrets)."""

from __future__ import annotations

import os
import platform
from typing import Any, Sequence

SERVICE = "viz-service"
PHASE = "refactor-v1"
MCP_ENDPOINT = "/mcp/"


def _safe_describe(value: Any) -> Any:
    describe = getattr(value, "describe", None)
    if callable(describe):
        try:
            got = describe()
            return got if isinstance(got, (dict, list, str, int, float, bool)) else str(got)
        except Exception as exc:  # noqa: BLE001
            return {"available": True, "describe_error": "%s: %s" % (
                type(exc).__name__, str(exc)[:120])}
    return {"available": value is not None}


def _artifacts_status(deps: Any) -> dict[str, Any]:
    store = getattr(deps, "artifacts", None)
    if store is None:
        return {"available": False, "root": "", "recovered": 0}
    out = {"available": True, "root": str(store.root), "recovered": store.recovered}
    error = getattr(store, "recover_error", "")
    if error:
        out["error"] = error
    return out


def _prompts_status() -> dict[str, str]:
    return {
        "override_dir": os.getenv("VIZ_PROMPTS_DIR", "config/prompts"),
        "mode": "override-only; provider defaults live in packages/<provider>/src/viz_*/prompts/",
    }


def _embed_status(deps: Any) -> dict[str, Any]:
    ancestors = deps.settings.frame_ancestors
    out: dict[str, Any] = {"frame_ancestors": ancestors or "'none'"}
    if not ancestors:
        out["warning"] = "VIZ_FRAME_ANCESTORS is not set; artifact files cannot be embedded"
    return out


def _recover_errors(deps: Any) -> list[str]:
    error = getattr(getattr(deps, "artifacts", None), "recover_error", "")
    return ["artifacts: recover: " + error] if error else []


def service_status(deps: Any, tool_names: Sequence[str]) -> dict[str, Any]:
    """Facts only: package/provider availability, prompt override dir, tool list."""
    jobs = deps.jobs
    job_base = str(getattr(jobs, "base", "") or os.getenv("VIZ_WORKDIR", ""))
    return {
        "ok": True,
        "service": SERVICE,
        "phase": PHASE,
        "auth": deps.settings.auth_mode,
        "python": platform.python_version(),
        "runtime": {
            "available": deps.runtime is not None,
            "type": type(deps.runtime).__name__ if deps.runtime is not None else "",
        },
        "providers": [
            {
                "slot": item.slot,
                "available": item.available,
                "source": item.source,
                "name": item.name,
                "channels": list(item.channels),
                "error": item.error,
            }
            for item in deps.providers.status
        ],
        "core_errors": list(deps.core_errors) + _recover_errors(deps),
        "artifacts": _artifacts_status(deps),
        "embed": _embed_status(deps),
        "public_files": {"configured": bool(deps.settings.public_root)},
        "file_source": _safe_describe(deps.files),
        "jobs": {"base": job_base, "available": jobs is not None},
        "prompts": _prompts_status(),
        "mcp": {
            "endpoint": MCP_ENDPOINT,
            "transport": "streamable-http (stateless, json_response)",
            "tools": list(tool_names),
        },
        "env_switches": {
            "VIZ_WORKDIR": job_base,
            "VIZ_FILE_SOURCE": str(os.getenv("VIZ_FILE_SOURCE", "")),
            "VIZ_PROMPTS_DIR": str(os.getenv("VIZ_PROMPTS_DIR", "config/prompts")),
            "VIZ_PERSONA": str(os.getenv("VIZ_PERSONA", "")),
            "VIZ_EXTRA_ALLOWED_ORIGINS": list(deps.cors_origins),
        },
    }


__all__ = ["SERVICE", "PHASE", "MCP_ENDPOINT", "service_status"]
