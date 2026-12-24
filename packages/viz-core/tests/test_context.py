"""Opaque context + request.json helpers."""
from __future__ import annotations

import json
from pathlib import Path

from viz_core.context import (
    ContextSnapshot,
    context_from_request,
    messages_for_jev,
    read_request,
)


def test_read_request_missing_and_bad_json_degrade_to_empty(tmp_path: Path):
    assert read_request(tmp_path) == {}
    (tmp_path / "request.json").write_text("{broken", encoding="utf-8")
    assert read_request(tmp_path) == {}


def test_context_snapshot_and_messages_projection(tmp_path: Path):
    payload = {"prev_user": "上一问", "prev_assistant": "上一答", "user_text": "本轮"}
    (tmp_path / "request.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    snap = context_from_request(tmp_path)
    assert isinstance(snap, ContextSnapshot)
    assert snap.data["user_text"] == "本轮"
    msgs = messages_for_jev(snap.data, "图意")
    assert msgs[:2] == [
        {"role": "user", "content": "上一问"},
        {"role": "assistant", "content": "上一答"},
    ]
    assert msgs[2]["role"] == "user"
    assert msgs[2]["content"].endswith("（要讲清的图：图意）")
