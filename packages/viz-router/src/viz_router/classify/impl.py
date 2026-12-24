"""`run_classify`: Jev closed-set channel decision (transport + parsing only)."""
from __future__ import annotations

from typing import Any, Iterable, Mapping

from viz_core import vizconfig

from .prompts import channel_labels, channel_questions


def _messages_of(payload: Mapping[str, Any]) -> list[dict[str, str]]:
    """Normalize MCP/HTTP messages to the ``[{role, content}]`` shape."""
    out: list[dict[str, str]] = []
    for m in payload.get("messages") or []:
        if isinstance(m, Mapping):
            role = str(m.get("role") or "user")
            content = m.get("content")
            if isinstance(content, list):
                content = " ".join(
                    str(c.get("text") or "") for c in content if isinstance(c, Mapping))
            out.append({"role": role, "content": str(content or "")})
    return out


async def run_classify(messages: Iterable[Mapping[str, Any]], what: str = "") -> dict[str, Any]:
    """Return {ok, configured, channel, confidence, answered, ...}; never raises."""
    router = vizconfig.jev_router()
    if not router.key_configured():
        return {"ok": False, "configured": False, "error": "jev key not configured",
                "channel": "none"}
    msgs = _messages_of({"messages": list(messages)})
    if what:
        msgs.append({"role": "user", "content": what})
    try:
        decision = router.decide(
            messages=msgs,
            questions=channel_questions(),
            valid_labels=channel_labels(),
            answer_key="channel",
        )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "configured": True,
                "error": "%s: %s" % (type(exc).__name__, str(exc)[:200]),
                "channel": "none"}
    out: dict[str, Any] = {"ok": True, "configured": True}
    out.update(decision.as_dict())
    return out
