"""Load Jev decision assets owned by viz-router; never inline route policy here."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from viz_core.prompts import PromptLoader

_PACKAGE_ROOT = Path(__file__).resolve().parents[1]
def loader(env: Mapping[str, str] | None = None) -> PromptLoader:
    return PromptLoader(_PACKAGE_ROOT, env)


def route_manifest(env: Mapping[str, str] | None = None) -> tuple[dict[str, Any], ...]:
    data = loader(env).read_json("jev/routes.json", {"routes": []})
    routes = data.get("routes") if isinstance(data, dict) else []
    return tuple(dict(r) for r in routes or () if isinstance(r, dict))


def channel_labels(env: Mapping[str, str] | None = None) -> tuple[str, ...]:
    return tuple(str(r.get("channel") or "") for r in route_manifest(env)
                 if str(r.get("channel") or ""))


def channel_criteria(env: Mapping[str, str] | None = None) -> dict[str, str]:
    return {str(r["channel"]): str(r.get("description") or "")
            for r in route_manifest(env) if r.get("channel")}


def channel_questions(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    data = loader(env).read_json("jev/channel/questions.json", {})
    if not isinstance(data, dict):
        return {}
    out = dict(data)
    choice = dict(out.get("channel") or {})
    choice["criteria"] = channel_criteria(env)
    out["channel"] = choice
    return out


def template_prompt(mode: str, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    data = loader(env).read_json("jev/%s/questions.json" % mode, {})
    return dict(data) if isinstance(data, dict) else {}


__all__ = [
    "channel_criteria", "channel_labels", "channel_questions", "loader",
    "route_manifest", "template_prompt",
]
