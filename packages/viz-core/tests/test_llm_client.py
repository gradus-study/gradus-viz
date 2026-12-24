"""viz_core.llm.ModelClient against the loopback FakeModelServer.

No real network, no real keys: the registry is a per-test fixture and the key
is a dummy value set through monkeypatch.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from llm_fixtures import (
    DUMMY_KEY,
    KEY_ENV,
    ListLog,
    chat_chunk,
    chat_stream,
    msg_stream,
    resp_completed,
    resp_reasoning,
    resp_text,
    write_registry,
)
from viz_core.llm import MODEL_ERRORS, CallTag, Message, ModelClient, ModelConfigError
from viz_core.testing import FakeModelServer, FakeReply

PROMPT = "PROMPT-BODY-MUST-NOT-BE-LOGGED"
MSGS = (Message("system", "SYSTEM-BODY"), Message("user", PROMPT))
TAG = CallTag(stage="storyboard", sp_version="sb-4.0")
TOOL_KEYS = ("tools", "tool_choice", "functions", "parallel_tool_calls")


@pytest.fixture(scope="module", autouse=True)
def warm_sdks() -> None:
    """Import the SDK modules once so lazy imports do not count against the
    sub-second test timeouts."""
    import openai.resources.chat  # noqa: F401
    import openai.resources.responses  # noqa: F401
    import openai.types.chat  # noqa: F401
    import openai.types.responses  # noqa: F401
    try:  # optional extra; the messages cases skip without it
        import anthropic.resources.messages  # noqa: F401
        import anthropic.types  # noqa: F401
    except ImportError:
        pass


def need_sdk(role: str) -> None:
    """``anthropic`` is an optional extra: skip only the messages cases."""
    if role == "msg_role":
        pytest.importorskip("anthropic")


@pytest.fixture()
def srv(tmp_path, monkeypatch):
    with FakeModelServer() as server:
        write_registry(tmp_path, monkeypatch, server.url)
        yield server


def sse(payloads: list[dict[str, Any]], **kw: Any) -> FakeReply:
    named = kw.pop("named", False)
    done = kw.pop("done", not named)
    return FakeReply(frames=FakeReply.sse(payloads, named=named, done=done), **kw)


def run(role: str, *, log: ListLog | None = None, cancel=None, **kw: Any):
    client = ModelClient(log=log, cancel=cancel)
    return asyncio.run(client.complete(role, MSGS, tag=TAG, **kw))


def error_reply(status: int, text: str = "boom") -> FakeReply:
    return FakeReply.json(status, {"error": {"message": text, "type": "x"}})


# ── normal streams ──────────────────────────────────────────────────────────

def test_chat_stream_text_usage_and_request_shape(srv):
    frames = [chat_chunk(reasoning="THINKING-NOT-TEXT"), *chat_stream("Hel", "lo")]
    frames[-1]["usage"]["completion_tokens_details"]["reasoning_tokens"] = 3
    frames[-1]["usage"]["prompt_tokens_details"]["cached_tokens"] = 2
    srv.push(sse(frames))
    reply = run("chat_role")
    assert reply.ok and reply.error == ""
    assert reply.text == "Hello"
    assert "THINKING" not in reply.text
    assert reply.finish_reason == "stop"
    assert (reply.prompt_tokens, reply.completion_tokens) == (11, 7)
    assert (reply.reasoning_tokens, reply.cached_tokens) == (3, 2)
    assert reply.attempts == 1 and reply.role == "chat_role" and reply.endpoint == "oa"
    assert reply.started_at <= reply.first_event_at <= reply.ended_at
    req = srv.requests[0]
    assert req.path == "/v1/chat/completions"
    body = req.body
    assert body["stream"] is True and body["stream_options"] == {"include_usage": True}
    assert body["max_tokens"] == 100 and body["model"] == "m-chat"
    assert body["reasoning_effort"] == "none"
    assert "temperature" not in body
    assert not any(k in body for k in TOOL_KEYS)
    headers = {k.lower(): v for k, v in req.headers.items()}
    assert headers["user-agent"] == "gradus-viz/0.1"
    assert headers["x-stainless-retry-count"] == "0"


def test_responses_stream_excludes_reasoning(srv):
    srv.push(sse([resp_reasoning("THINKING"), resp_text("a", 2), resp_text("b", 3),
                  resp_completed()], named=True))
    reply = run("resp_role")
    assert reply.ok and reply.text == "ab" and reply.finish_reason == "stop"
    assert (reply.prompt_tokens, reply.completion_tokens) == (21, 9)
    assert (reply.reasoning_tokens, reply.cached_tokens) == (5, 4)
    body = srv.requests[0].body
    assert srv.requests[0].path == "/v1/responses"
    assert body["stream"] is True and body["reasoning"] == {"effort": "low"}
    assert body["max_output_tokens"] == 100
    assert not any(k in body for k in TOOL_KEYS)


def test_messages_request_never_sends_temperature(srv):
    need_sdk("msg_role")
    srv.push(sse(msg_stream("ok"), named=True))
    assert run("msg_role").ok
    assert "temperature" not in srv.requests[0].body


def test_messages_stream_excludes_thinking_and_splits_system(srv):
    need_sdk("msg_role")
    srv.push(sse(msg_stream("x", "y", thinking="THINKING"), named=True))
    reply = run("msg_role")
    assert reply.ok and reply.text == "xy" and reply.finish_reason == "stop"
    assert (reply.prompt_tokens, reply.completion_tokens, reply.cached_tokens) == (31, 13, 6)
    body = srv.requests[0].body
    assert srv.requests[0].path == "/v1/messages"
    assert body["system"] == "SYSTEM-BODY"
    assert body["messages"] == [{"role": "user", "content": PROMPT}]
    assert body["stream"] is True and "thinking" not in body
    assert not any(k in body for k in TOOL_KEYS)


def test_json_mode_and_temperature(srv, tmp_path, monkeypatch):
    write_registry(tmp_path, monkeypatch, srv.url,
                   chat_role={"json_mode": True, "effort": "low", "temperature": 0.2},
                   resp_role={"json_mode": True})
    srv.push(sse(chat_stream("{}")), sse([resp_text("{}"), resp_completed()], named=True))
    assert run("chat_role").ok
    assert run("resp_role").ok
    chat, resp = srv.requests[0].body, srv.requests[1].body
    assert chat["response_format"] == {"type": "json_object"}
    assert chat["temperature"] == 0.2 and chat["reasoning_effort"] == "low"
    assert chat["messages"][-1]["content"].endswith("只输出 JSON。")
    assert resp["text"] == {"format": {"type": "json_object"}}
    assert resp["input"][-1]["content"].endswith("只输出 JSON。")


def test_call_max_tokens_overrides_role(srv):
    srv.push(sse(chat_stream("ok")))
    assert run("chat_role", max_tokens=7).ok
    assert srv.requests[0].body["max_tokens"] == 7


def test_complete_sync_outside_and_inside_a_loop(srv):
    srv.push(sse(chat_stream("one")), sse(chat_stream("two")))
    client = ModelClient()
    assert client.complete_sync("chat_role", MSGS, tag=TAG).text == "one"

    async def inside() -> str:
        return client.complete_sync("chat_role", MSGS, tag=TAG).text

    assert asyncio.run(inside()) == "two"


# ── resend before the first event ───────────────────────────────────────────

@pytest.mark.parametrize("first", [
    error_reply(429),
    error_reply(503),
    FakeReply(hangup=True),
    FakeReply(delay_s=2.5, frames=FakeReply.sse(chat_stream("late"), done=True)),
    FakeReply(frames=()),                     # HTTP 200, no bytes
], ids=["429", "503", "hangup", "idle-before-first", "no-bytes"])
def test_resend_once_then_success(srv, first, tmp_path, monkeypatch):
    write_registry(tmp_path, monkeypatch, srv.url, chat_role={"idle_s": 1.0})
    log = ListLog()
    srv.push(first, sse(chat_stream("fine")))
    reply = run("chat_role", log=log)
    assert reply.ok, reply
    assert reply.text == "fine" and reply.attempts == 2
    assert len(srv.requests) == 2
    assert [r["status"] for r in log.rows] == ["retry", "ok"]
    assert log.rows[0]["call_id"] == log.rows[1]["call_id"] == reply.call_id


def test_resend_still_failing_is_no_first_token(srv):
    log = ListLog()
    srv.push(error_reply(500), error_reply(502))
    reply = run("chat_role", log=log)
    assert not reply.ok and reply.error == "llm_no_first_token"
    assert reply.attempts == 2 and len(srv.requests) == 2
    assert [r["status"] for r in log.rows] == ["retry", "llm_no_first_token"]


@pytest.mark.parametrize("status", [400, 401, 404])
def test_other_4xx_is_http_error_without_resend(srv, status):
    srv.push(error_reply(status), sse(chat_stream("never")))
    reply = run("chat_role")
    assert reply.error == "llm_http_error"
    assert str(status) in reply.detail
    assert len(srv.requests) == 1 and reply.attempts == 1


# ── failures after the first event ──────────────────────────────────────────

def test_reset_mid_stream_is_stream_broken_with_partial(srv):
    frames = chat_stream("par", "tial", "-rest")
    srv.push(sse(frames, reset_after=2, gap_s=0.15), sse(chat_stream("never")))
    reply = run("chat_role")
    assert reply.error == "llm_stream_broken"
    assert reply.partial_text == "partial" and reply.text == ""
    assert len(srv.requests) == 1


def test_clean_eof_mid_stream_is_stream_broken(srv):
    srv.push(sse([resp_text("half"), resp_completed()], named=True, end_after=1))
    reply = run("resp_role")
    assert reply.error == "llm_stream_broken" and reply.partial_text == "half"


def test_idle_after_first_event(srv, tmp_path, monkeypatch):
    write_registry(tmp_path, monkeypatch, srv.url, chat_role={"idle_s": 1.0})
    srv.push(sse(chat_stream("a", "b"), stall_after=1, stall_s=3.0), sse(chat_stream("never")))
    reply = run("chat_role")
    assert reply.error == "llm_idle_timeout"
    assert len(srv.requests) == 1


def test_wall_timeout_counts_the_resend(srv, tmp_path, monkeypatch):
    write_registry(tmp_path, monkeypatch, srv.url, chat_role={"idle_s": 1.0, "wall_s": 1.5})
    log = ListLog()
    late = FakeReply(delay_s=4.0, frames=FakeReply.sse(chat_stream("late"), done=True))
    srv.push(late, late)
    reply = run("chat_role", log=log)
    assert reply.error == "llm_wall_timeout"
    assert reply.attempts == 2 and len(srv.requests) == 2
    assert reply.ended_at - reply.started_at < 3.0
    assert [r["status"] for r in log.rows] == ["retry", "llm_wall_timeout"]


def test_wall_timeout_during_a_slow_stream(srv, tmp_path, monkeypatch):
    write_registry(tmp_path, monkeypatch, srv.url, chat_role={"idle_s": 1.0, "wall_s": 1.5})
    srv.push(sse(chat_stream(*["x"] * 30), gap_s=0.2))
    reply = run("chat_role")
    assert reply.error == "llm_wall_timeout"
    assert len(srv.requests) == 1


@pytest.mark.parametrize("role,reply", [
    ("chat_role", sse(chat_stream("cut", finish="length"))),
    ("resp_role", sse([resp_text("cut"), resp_completed("incomplete", "max_output_tokens")],
                      named=True)),
    ("msg_role", sse(msg_stream("cut", stop="max_tokens"), named=True)),
])
def test_length_is_a_failure(srv, role, reply):
    need_sdk(role)
    srv.push(reply)
    out = run(role)
    assert out.error == "llm_length" and out.finish_reason == "length" and not out.ok


def test_wall_spent_before_resend_logs_a_terminal_row(srv, tmp_path, monkeypatch):
    """First send idles out exactly when the wall clock does (idle == wall):
    no resend happens, but the call log still ends with a terminal row."""
    write_registry(tmp_path, monkeypatch, srv.url, chat_role={"idle_s": 1.0, "wall_s": 1.0})
    log = ListLog()
    srv.push(FakeReply(delay_s=3.0, frames=FakeReply.sse(chat_stream("late"), done=True)))
    reply = run("chat_role", log=log)
    assert reply.error == "llm_wall_timeout" and reply.attempts == 1
    assert len(srv.requests) == 1
    # one row per actual send; the only send carries the final status
    assert [(r["attempt"], r["status"]) for r in log.rows] == [(1, "llm_wall_timeout")]


def test_wall_spent_between_sends_skips_the_resend(srv, monkeypatch):
    """Deterministic cover for the "wall spent before the resend" branch: the
    first send fails resendably (no bytes) and the clock is then moved past the
    deadline, as a send finishing exactly at the deadline would do."""
    import time as _time

    from viz_core.llm.client import _CallRun

    original = _CallRun.send

    async def send_then_expire(self, adapter):
        att = await original(self, adapter)
        self.deadline = _time.monotonic() - 1.0
        return att

    monkeypatch.setattr(_CallRun, "send", send_then_expire)
    log = ListLog()
    srv.push(FakeReply(frames=()), sse(chat_stream("never")))
    reply = run("chat_role", log=log)
    assert reply.error == "llm_wall_timeout" and reply.attempts == 1
    assert "before the resend" in reply.detail
    assert len(srv.requests) == 1
    assert [(r["attempt"], r["status"]) for r in log.rows] == [(1, "llm_wall_timeout")]


def test_done_without_finish_reason_is_stream_broken(srv):
    """Chosen outcome: a chat stream that reaches [DONE] without any
    finish_reason never saw a terminal event, so it counts as a broken stream
    (not success); the received text is kept as partial_text."""
    srv.push(sse([chat_chunk("half"), chat_chunk(" text")]))   # sse() appends [DONE]
    reply = run("chat_role")
    assert reply.error == "llm_stream_broken" and not reply.ok
    assert reply.partial_text == "half text"


def test_empty_text(srv):
    srv.push(sse([chat_chunk(reasoning="only thinking"), chat_chunk(finish="stop")]))
    reply = run("chat_role")
    assert reply.error == "llm_empty"


@pytest.mark.parametrize("role,reply", [
    ("chat_role", sse([chat_chunk("a"), chat_chunk(tool=True), chat_chunk(finish="tool_calls")])),
    ("resp_role", sse([{"type": "response.output_item.added", "sequence_number": 1,
                        "output_index": 0,
                        "item": {"type": "function_call", "id": "f", "call_id": "c",
                                 "name": "f", "arguments": ""}},
                       resp_completed()], named=True)),
    ("msg_role", sse([*msg_stream()[:1],
                      {"type": "content_block_start", "index": 0,
                       "content_block": {"type": "tool_use", "id": "t", "name": "f", "input": {}}},
                      *msg_stream()[-2:]], named=True)),
])
def test_tool_call_event_is_bad_response(srv, role, reply):
    need_sdk(role)
    srv.push(reply)
    out = run(role)
    assert out.error == "llm_bad_response" and not out.ok


def test_cancel_between_events_raises(srv):
    srv.push(sse(chat_stream(*["x"] * 10), gap_s=0.05))
    checks = {"n": 0}

    def cancel() -> bool:
        checks["n"] += 1
        return checks["n"] > 3

    with pytest.raises(asyncio.CancelledError):
        run("chat_role", cancel=cancel)
    assert len(srv.requests) == 1


def test_cancel_while_waiting_on_a_silent_stream(srv, tmp_path, monkeypatch):
    """Cancel turns true while the read is blocked: the call ends with
    CancelledError well before the idle limit."""
    import time as _time

    write_registry(tmp_path, monkeypatch, srv.url, chat_role={"idle_s": 3.0, "wall_s": 10.0})
    srv.push(sse(chat_stream("a", "b"), stall_after=1, stall_s=8.0))
    t0 = _time.monotonic()

    def cancel() -> bool:
        return _time.monotonic() - t0 > 0.5

    with pytest.raises(asyncio.CancelledError):
        run("chat_role", cancel=cancel)
    assert _time.monotonic() - t0 < 2.0
    assert len(srv.requests) == 1


def test_sdk_construction_error_is_config_missing(srv, monkeypatch):
    import openai

    def broken(*args, **kwargs):
        raise ValueError("bad base_url\nAuthorization: Bearer " + DUMMY_KEY)

    monkeypatch.setattr(openai, "AsyncOpenAI", broken)
    log = ListLog()
    reply = run("chat_role", log=log)
    assert reply.error == "llm_config_missing" and not reply.ok
    assert "construction failed" in reply.detail and DUMMY_KEY not in reply.detail
    assert [(r["attempt"], r["status"]) for r in log.rows] == [(1, "llm_config_missing")]
    assert not srv.requests


def test_missing_key_is_config_missing_without_sending(srv, monkeypatch):
    monkeypatch.delenv(KEY_ENV)
    reply = run("chat_role")
    assert reply.error == "llm_config_missing" and not srv.requests
    assert KEY_ENV in reply.detail


def test_unknown_role_and_decisions_role_raise(srv):
    with pytest.raises(ModelConfigError):
        run("nope")
    with pytest.raises(ModelConfigError):
        run("jev_role")
    with pytest.raises(ModelConfigError):
        run("chat_role", max_tokens=0)


def test_check_validates_roles(srv):
    ModelClient().check(["chat_role", "resp_role", "msg_role", "jev_role"])
    with pytest.raises(ModelConfigError):
        ModelClient().check(["chat_role", "missing"])


# ── call log and secrets ────────────────────────────────────────────────────

ROW_FIELDS = {"call_id", "stage", "role", "endpoint", "model", "sp_version", "started_at",
              "first_event_at", "ended_at", "prompt_tokens", "completion_tokens",
              "reasoning_tokens", "cached_tokens", "finish_reason", "status"}


def test_call_log_rows_have_fields_and_no_secrets(srv):
    log = ListLog()
    srv.push(error_reply(429), sse(chat_stream("REPLY-BODY")))
    reply = run("chat_role", log=log)
    assert reply.ok and len(log.rows) == 2
    for row in log.rows:
        assert ROW_FIELDS <= set(row)
        assert row["stage"] == "storyboard" and row["sp_version"] == "sb-4.0"
    dumped = json.dumps(log.rows)
    for secret in (DUMMY_KEY, PROMPT, "SYSTEM-BODY", "REPLY-BODY", "Bearer", "authorization"):
        assert secret not in dumped
    assert log.rows[1]["prompt_tokens"] == 11 and log.rows[1]["first_event_at"] > 0


def test_broken_log_sink_does_not_fail_the_call(srv):
    class Boom:
        def write(self, row):
            raise RuntimeError("disk full")

    srv.push(sse(chat_stream("fine")))
    assert run("chat_role", log=Boom()).ok


def test_http_error_detail_is_scrubbed(srv):
    body = ("bad request\nAuthorization: Bearer %s\napi_key=%s\nx-api-key: %s\nreason: nope"
            % (DUMMY_KEY, DUMMY_KEY, DUMMY_KEY))
    srv.push(FakeReply(status=400, body=body.encode(), content_type="text/plain"))
    reply = run("chat_role")
    assert reply.error == "llm_http_error"
    assert DUMMY_KEY not in reply.detail
    assert "Authorization" not in reply.detail and "api_key" not in reply.detail
    assert len(reply.detail) <= 200


def test_openai_style_api_key_message_is_scrubbed(srv):
    masked = DUMMY_KEY[:6] + "****" + DUMMY_KEY[-4:]
    body = {"error": {"message": "Incorrect API key provided: %s. You can find your "
                                 "API key at the dashboard." % masked,
                      "type": "invalid_request_error", "code": "invalid_api_key"}}
    srv.push(FakeReply.json(401, body))
    reply = run("chat_role")
    assert reply.error == "llm_http_error" and "401" in reply.detail
    assert "Incorrect API key" not in reply.detail and masked not in reply.detail


def test_redactor_drops_spaced_api_key_lines():
    from viz_core.llm.types import Redactor

    text = "status 401\nIncorrect API key provided: sk-abc****wxyz\nretry later"
    out = Redactor.scrub(text)
    assert "API key" not in out and "sk-abc" not in out
    assert out == "status 401 | retry later"


def test_model_errors_closed_set():
    assert MODEL_ERRORS == ("llm_config_missing", "llm_no_first_token", "llm_http_error",
                            "llm_stream_broken", "llm_idle_timeout", "llm_wall_timeout",
                            "llm_length", "llm_bad_response", "llm_empty")
