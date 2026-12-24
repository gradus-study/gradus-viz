"""ModelClient.decide and the VizRouter delegate."""
from __future__ import annotations

import asyncio
import json

import pytest

from llm_fixtures import DUMMY_KEY, JEV_KEY_ENV, ListLog, write_registry
from viz_core.jev import VizRouter
from viz_core.llm import CallTag, DecisionReply, ModelClient, ModelConfigError
from viz_core.llm.decisions import DecisionTransport
from viz_core.testing import FakeModelServer, FakeReply

TAG = CallTag(stage="jev_channel")
BODY = {"state": "STATE-TEXT", "questions": {"channel": {"type": "choice"}}}
ANSWERS = {"answers": {"channel": {"choice": "chart"}}}


@pytest.fixture()
def sleeps(monkeypatch):
    calls: list[float] = []
    monkeypatch.setattr(DecisionTransport, "sleep", staticmethod(calls.append))
    return calls


@pytest.fixture()
def srv(tmp_path, monkeypatch):
    with FakeModelServer() as server:
        write_registry(tmp_path, monkeypatch, server.url)
        yield server


def decide(log=None, **kw) -> DecisionReply:
    return asyncio.run(ModelClient(log=log).decide("jev_role", BODY, tag=TAG, **kw))


def test_decide_success_wire_and_headers(srv, sleeps):
    srv.push(FakeReply.json(200, ANSWERS))
    log = ListLog()
    reply = decide(log=log, headers={"TypeSafe-Danger-Zone-Images": "true"})
    assert reply.ok and reply.answers == ANSWERS["answers"] and reply.error == ""
    req = srv.requests[0]
    assert req.path == "/api/alpha/decisions"
    assert req.body == {**BODY, "model": "typesafe/jev-test"}
    headers = {k.lower(): v for k, v in req.headers.items()}
    assert headers["user-agent"] == "gradus-viz-test/9"
    assert headers["authorization"] == "Bearer " + DUMMY_KEY
    assert headers["typesafe-danger-zone-images"] == "true"
    assert sleeps == []
    assert [r["status"] for r in log.rows] == ["ok"]
    dumped = json.dumps(log.rows)
    assert DUMMY_KEY not in dumped and "STATE-TEXT" not in dumped


def test_decide_backs_off_on_429_5xx_and_rate_limit_body(srv, sleeps):
    log = ListLog()
    srv.push(FakeReply.json(429, {"error": "slow"}),
             FakeReply.json(503, {"error": "down"}),
             FakeReply.json(200, {"error": {"message": "Rate limit exceeded"}}),
             FakeReply.json(200, ANSWERS))
    reply = decide(log=log)
    assert reply.ok
    assert sleeps == [6, 12, 18]
    assert len(srv.requests) == 4
    assert [r["status"] for r in log.rows] == ["retry", "retry", "retry", "ok"]


def test_decide_exhausted_retries(srv, sleeps):
    srv.push(*[FakeReply.json(429, {"error": "slow"})] * 4)
    reply = decide()
    assert not reply.ok and reply.error == "http_429"
    assert sleeps == [6, 12, 18, 24] and len(srv.requests) == 4


def test_decide_non_retry_status_fails_at_once(srv, sleeps):
    srv.push(FakeReply.json(400, {"error": "bad"}), FakeReply.json(200, ANSWERS))
    reply = decide()
    assert reply.error == "http_400" and len(srv.requests) == 1 and sleeps == []


def test_decide_bad_shape(srv, sleeps):
    srv.push(FakeReply.json(200, {"unexpected": True}))
    reply = decide()
    assert reply.error == "bad_shape" and sleeps == []


def test_decide_exception_backoff_then_no_response(srv, sleeps):
    srv.push(*[FakeReply(hangup=True)] * 4)
    reply = decide()
    assert reply.error == "no_response"
    assert sleeps == [3, 6, 9] and len(srv.requests) == 4


def test_decide_without_key(srv, monkeypatch, sleeps):
    monkeypatch.delenv(JEV_KEY_ENV)
    reply = decide()
    assert reply.error == "no_key" and not srv.requests


def test_decide_rejects_non_decision_role(srv):
    with pytest.raises(ModelConfigError):
        asyncio.run(ModelClient().decide("chat_role", BODY, tag=TAG))


def test_patching_time_sleep_reaches_the_vizrouter_path(srv, monkeypatch):
    """Old jev.py looked up time.sleep per call; patching it must still work."""
    import time

    monkeypatch.setattr(DecisionTransport, "sleep", None)
    calls: list[float] = []
    monkeypatch.setattr(time, "sleep", calls.append)
    monkeypatch.setenv("VIZ_TEST_ROUTER_KEY", DUMMY_KEY)
    router = VizRouter(endpoint=srv.url + "/api/alpha/decisions", model="m",
                       api_key_env="VIZ_TEST_ROUTER_KEY", timeout=2.0)
    srv.push(FakeReply.json(429, {}), FakeReply.json(200, ANSWERS))
    assert router._post("s", {"q": {}}) == ANSWERS
    assert calls == [6]


@pytest.mark.parametrize("url,body", [
    ("openrouter.ai/api/alpha/decisions", {"state": "s"}),        # no scheme
    ("http://127.0.0.1:9/decisions", {"state": object()}),        # not serialisable
])
def test_transport_never_raises_on_a_bad_request(sleeps, url, body):
    out = DecisionTransport().post(url, body, {"Content-Type": "application/json"}, 1.0)
    assert out.kind == "exception" and out.attempts == () and sleeps == []


def test_vizrouter_bad_endpoint_returns_none(sleeps, monkeypatch):
    monkeypatch.setenv("VIZ_TEST_ROUTER_KEY", DUMMY_KEY)
    logs: list[str] = []
    router = VizRouter(endpoint="openrouter.ai/api/alpha/decisions", model="m",
                       api_key_env="VIZ_TEST_ROUTER_KEY", timeout=1.0, log=logs.append)
    assert router._post("s", {"q": {}}) is None
    assert router.ask_with_assets("s", {"q": {}}, {"img": "x"}) is None
    assert sleeps == [] and any("调用失败" in line for line in logs)
    assert all(DUMMY_KEY not in line for line in logs)


def test_decide_maps_a_bad_request_to_no_response(srv, sleeps, monkeypatch):
    """A body the transport cannot serialise reaches decide() as no_response."""
    reply = asyncio.run(ModelClient().decide("jev_role", {"state": object()}, tag=TAG))
    assert reply.error == "no_response" and not reply.ok and not srv.requests


def test_vizrouter_delegate_keeps_old_semantics(srv, sleeps, monkeypatch):
    monkeypatch.setenv("VIZ_TEST_ROUTER_KEY", DUMMY_KEY)
    logs: list[str] = []
    router = VizRouter(endpoint=srv.url + "/api/alpha/decisions", model="m",
                       api_key_env="VIZ_TEST_ROUTER_KEY", timeout=2.0, log=logs.append)
    srv.push(FakeReply.json(503, {}), FakeReply.json(200, ANSWERS))
    assert router._post("s", {"q": {}}) == ANSWERS
    assert sleeps == [6]
    srv.push(FakeReply.json(401, {}))
    assert router._post("s", {"q": {}}) == {"__error__": "http_401"}
    srv.push(FakeReply.json(200, {"nope": 1}))
    assert router._post("s", {"q": {}}) is None
    srv.push(FakeReply.json(401, {}))
    assert router.ask_with_assets("s", {"q": {}}, {"img": "x"}) is None
    srv.push(FakeReply.json(200, ANSWERS))
    assert router.ask_with_assets("s", {"q": {}}, {"img": "x"}) == ANSWERS
    headers = {k.lower(): v for k, v in srv.requests[-1].headers.items()}
    assert headers["typesafe-danger-zone-images"] == "true"
    assert all(DUMMY_KEY not in line for line in logs)
