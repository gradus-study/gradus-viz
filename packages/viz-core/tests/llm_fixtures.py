"""Shared helpers for the viz_core.llm tests: fixture registries and SSE payloads.

Keys are dummy values set through ``monkeypatch.setenv``; every server is the
loopback ``FakeModelServer``.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from viz_core import vizconfig

DUMMY_KEY = "sk-test-dummy-0123456789"
KEY_ENV = "VIZ_TEST_LLM_KEY"
JEV_KEY_ENV = "VIZ_TEST_JEV_KEY"


def write_registry(tmp_path: Path, monkeypatch: Any, base: str, **role_overrides: Any) -> None:
    """Fixture registry pointing every endpoint at the fake server ``base``."""
    roles = {
        "chat_role": {"endpoint": "oa", "model": "m-chat", "api": "chat", "effort": "none",
                      "max_tokens": 100, "wall_s": 5.0, "idle_s": 2.0},
        "resp_role": {"endpoint": "oa", "model": "m-resp", "api": "responses", "effort": "low",
                      "max_tokens": 100, "wall_s": 5.0, "idle_s": 2.0},
        "msg_role": {"endpoint": "an", "model": "m-msg", "api": "messages",
                     "max_tokens": 100, "wall_s": 5.0, "idle_s": 2.0},
        "jev_role": {"endpoint": "jev", "model": "typesafe/jev-test", "api": "decisions",
                     "wall_s": 2.0},
    }
    for name, patch in role_overrides.items():
        roles[name] = {**roles.get(name, {}), **patch}
    doc = {
        "endpoints": {
            "oa": {"kind": "openai", "base_url": base + "/v1", "api_key_env": KEY_ENV,
                   "connect_s": 0.5},
            "an": {"kind": "anthropic", "base_url": base, "api_key_env": KEY_ENV,
                   "connect_s": 0.5},
            "jev": {"kind": "jev", "base_url": base + "/api/alpha", "api_key_env": JEV_KEY_ENV,
                    "user_agent": "gradus-viz-test/9"},
        },
        "roles": roles,
        "llm": {"base_url": "https://legacy.invalid/v1", "api_key_env": "LEGACY"},
    }
    path = tmp_path / "model.registry.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    monkeypatch.setenv("VIZ_REGISTRY_PATH", str(path))
    monkeypatch.setenv(KEY_ENV, DUMMY_KEY)
    monkeypatch.setenv(JEV_KEY_ENV, DUMMY_KEY)
    vizconfig.reset()


def chat_chunk(content: str | None = None, *, reasoning: str | None = None,
               finish: str | None = None, tool: bool = False) -> dict[str, Any]:
    delta: dict[str, Any] = {}
    if content is not None:
        delta["content"] = content
    if reasoning is not None:
        delta["reasoning_content"] = reasoning
    if tool:
        delta["tool_calls"] = [{"index": 0, "id": "c1", "type": "function",
                                "function": {"name": "f", "arguments": "{}"}}]
    return {"id": "x", "object": "chat.completion.chunk", "created": 1, "model": "m-chat",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def chat_usage(prompt: int, completion: int, reasoning: int = 0, cached: int = 0) -> dict[str, Any]:
    return {"id": "x", "object": "chat.completion.chunk", "created": 1, "model": "m-chat",
            "choices": [],
            "usage": {"prompt_tokens": prompt, "completion_tokens": completion,
                      "total_tokens": prompt + completion,
                      "completion_tokens_details": {"reasoning_tokens": reasoning},
                      "prompt_tokens_details": {"cached_tokens": cached}}}


def chat_stream(*texts: str, finish: str = "stop", usage: tuple[int, int] = (11, 7)) -> list[dict[str, Any]]:
    out = [chat_chunk(t) for t in texts]
    out.append(chat_chunk(finish=finish))
    out.append(chat_usage(*usage))
    return out


def resp_completed(status: str = "completed", reason: str | None = None) -> dict[str, Any]:
    response: dict[str, Any] = {
        "id": "r1", "object": "response", "created_at": 1, "model": "m-resp", "status": status,
        "output": [],
        "usage": {"input_tokens": 21, "output_tokens": 9, "total_tokens": 30,
                  "input_tokens_details": {"cached_tokens": 4},
                  "output_tokens_details": {"reasoning_tokens": 5}},
    }
    if reason:
        response["incomplete_details"] = {"reason": reason}
    etype = "response.completed" if status == "completed" else "response.incomplete"
    return {"type": etype, "sequence_number": 9, "response": response}


def resp_text(delta: str, seq: int = 1) -> dict[str, Any]:
    return {"type": "response.output_text.delta", "sequence_number": seq, "item_id": "i1",
            "output_index": 0, "content_index": 0, "delta": delta, "logprobs": []}


def resp_reasoning(delta: str, seq: int = 1) -> dict[str, Any]:
    return {"type": "response.reasoning_text.delta", "sequence_number": seq, "item_id": "i0",
            "output_index": 0, "content_index": 0, "delta": delta}


def msg_stream(*texts: str, stop: str = "end_turn", thinking: str = "") -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [
        {"type": "message_start", "message": {
            "id": "msg1", "type": "message", "role": "assistant", "model": "m-msg",
            "content": [], "stop_reason": None, "stop_sequence": None,
            "usage": {"input_tokens": 31, "output_tokens": 1, "cache_read_input_tokens": 6}}},
    ]
    if thinking:
        out.append({"type": "content_block_start", "index": 0,
                    "content_block": {"type": "thinking", "thinking": "", "signature": ""}})
        out.append({"type": "content_block_delta", "index": 0,
                    "delta": {"type": "thinking_delta", "thinking": thinking}})
        out.append({"type": "content_block_stop", "index": 0})
    out.append({"type": "content_block_start", "index": 1,
                "content_block": {"type": "text", "text": ""}})
    for t in texts:
        out.append({"type": "content_block_delta", "index": 1,
                    "delta": {"type": "text_delta", "text": t}})
    out.append({"type": "content_block_stop", "index": 1})
    out.append({"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None},
                "usage": {"output_tokens": 13}})
    out.append({"type": "message_stop"})
    return out


class ListLog:
    """CallLog that keeps rows in memory."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def write(self, row: Any) -> None:
        self.rows.append(dict(row))
