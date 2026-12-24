"""Opaque request context: job snapshots and the request.json helpers.

Core owns only the data shape. It does not know which provider will use the
context or what the fields mean.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Protocol

REQUEST_FILE = "request.json"


@dataclass(frozen=True)
class ContextSnapshot:
    """Opaque, immutable-enough view of a caller context reference."""

    ref: str = ""
    data: Mapping[str, Any] = field(default_factory=dict, repr=False)

    def is_empty(self) -> bool:
        return not self.ref and not self.data


class ContextSource(Protocol):
    """Resolve an opaque context_ref into a snapshot. Implemented by the service."""

    def load(self, ref: str) -> ContextSnapshot | None:
        ...


def read_request(job: str | Path) -> dict[str, Any]:
    """Read ``<job>/request.json``; malformed/missing files degrade to ``{}``."""
    path = Path(job) / REQUEST_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 - context is best effort
        return {}


def context_from_request(job: str | Path) -> ContextSnapshot:
    """Build the standard snapshot from a job's request.json."""
    path = Path(job)
    return ContextSnapshot(ref=str(path), data=read_request(path))


def messages_for_jev(req: Mapping[str, Any], brief: str = "") -> list[dict[str, str]]:
    """Project a request.json snapshot into the three-turn message list the Jev client reads."""
    out: list[dict[str, str]] = []
    prev_user = str(req.get("prev_user") or "").strip()
    prev_assistant = str(req.get("prev_assistant") or "").strip()
    user_text = str(req.get("user_text") or "").strip()
    if prev_user:
        out.append({"role": "user", "content": prev_user[:4000]})
    if prev_assistant:
        out.append({"role": "assistant", "content": prev_assistant[:4000]})
    merged = user_text or str(brief or "").strip()
    if brief and user_text and brief not in user_text:
        merged = f"{user_text}\n（要讲清的图：{brief}）"
    out.append({"role": "user", "content": merged[:4000]})
    return out
