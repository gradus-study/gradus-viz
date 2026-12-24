"""vizconfig endpoint/role table and the deprecated accessors."""
from __future__ import annotations

import json

import pytest

from llm_fixtures import DUMMY_KEY, KEY_ENV, write_registry
from viz_core import vizconfig
from viz_core.vizconfig import ModelConfigError

BASE = "http://127.0.0.1:9"


@pytest.fixture(autouse=True)
def _reset():
    yield
    vizconfig.reset()


def test_endpoint_and_role_parse(tmp_path, monkeypatch):
    write_registry(tmp_path, monkeypatch, BASE)
    ep = vizconfig.endpoint("oa")
    assert (ep.kind, ep.base_url, ep.api_key_env, ep.connect_s) == ("openai", BASE + "/v1", KEY_ENV, 0.5)
    assert ep.user_agent == "gradus-viz/0.1"
    assert vizconfig.endpoint("jev").connect_s == 10.0
    assert vizconfig.endpoint("jev").user_agent == "gradus-viz-test/9"
    role = vizconfig.role("chat_role")
    assert (role.endpoint, role.model, role.api, role.max_tokens) == ("oa", "m-chat", "chat", 100)
    assert (role.wall_s, role.idle_s, role.effort, role.json_mode, role.temperature) == (
        5.0, 2.0, "none", False, None)
    jev = vizconfig.role("jev_role")
    assert (jev.api, jev.max_tokens, jev.wall_s, jev.idle_s) == ("decisions", 0, 2.0, 2.0)


def test_api_key_and_key_configured(tmp_path, monkeypatch):
    write_registry(tmp_path, monkeypatch, BASE)
    assert vizconfig.api_key("oa") == DUMMY_KEY
    assert vizconfig.key_configured("oa") is True
    monkeypatch.delenv(KEY_ENV)
    assert vizconfig.api_key("oa") == ""
    assert vizconfig.key_configured("oa") is False


@pytest.mark.parametrize("patch,needle", [
    ({"api": "messages"}, "does not match endpoint kind"),
    ({"api": "decisions"}, "does not match endpoint kind"),
    ({"api": "completions"}, "api must be one of"),
    ({"max_tokens": 0}, "max_tokens"),
    ({"max_tokens": None}, "max_tokens"),
    ({"max_tokens": True}, "max_tokens"),
    ({"effort": "medium"}, "effort"),
    ({"wall_s": 0}, "wall_s"),
    ({"idle_s": None}, "idle_s"),
    ({"idle_s": 0.4}, "idle_s must be >= endpoint connect_s"),
    ({"endpoint": "ghost"}, "not registered"),
    ({"model": ""}, "model"),
    ({"json_mode": "yes"}, "json_mode"),
    ({"temperature": "hot"}, "temperature"),
])
def test_chat_role_validation(tmp_path, monkeypatch, patch, needle):
    write_registry(tmp_path, monkeypatch, BASE, chat_role=patch)
    with pytest.raises(ModelConfigError, match=needle):
        vizconfig.role("chat_role")


@pytest.mark.parametrize("role,patch,needle", [
    ("msg_role", {"json_mode": True}, "json_mode"),
    ("msg_role", {"effort": "high"}, "effort"),
    ("msg_role", {"temperature": 0.2}, "temperature"),
    ("msg_role", {"api": "chat"}, "does not match"),
    ("jev_role", {"wall_s": 61}, "wall_s must be <= 60"),
    ("jev_role", {"max_tokens": 100}, "max_tokens must be 0"),
    ("jev_role", {"api": "chat"}, "does not match"),
])
def test_other_role_validation(tmp_path, monkeypatch, role, patch, needle):
    write_registry(tmp_path, monkeypatch, BASE, **{role: patch})
    with pytest.raises(ModelConfigError, match=needle):
        vizconfig.role(role)


def test_messages_effort_none_is_accepted(tmp_path, monkeypatch):
    write_registry(tmp_path, monkeypatch, BASE, msg_role={"effort": "none", "temperature": None})
    role = vizconfig.role("msg_role")
    assert role.effort == "none" and role.temperature is None


@pytest.mark.parametrize("patch,needle", [
    ({"kind": "gemini"}, "kind"),
    ({"base_url": ""}, "base_url"),
    ({"api_key_env": None}, "api_key_env"),
    ({"connect_s": -1}, "connect_s"),
    ({"base_url": "openrouter.ai/api/alpha"}, "absolute http"),
    ({"base_url": "ftp://example.invalid/v1"}, "absolute http"),
    ({"base_url": "https://"}, "absolute http"),
    ({"user_agent": ""}, "user_agent"),
])
def test_endpoint_validation(tmp_path, monkeypatch, patch, needle):
    write_registry(tmp_path, monkeypatch, BASE)
    path = tmp_path / "model.registry.json"
    doc = json.loads(path.read_text())
    doc["endpoints"]["oa"].update(patch)
    path.write_text(json.dumps(doc))
    vizconfig.reset()
    with pytest.raises(ModelConfigError, match=needle):
        vizconfig.endpoint("oa")


def test_unknown_names_raise(tmp_path, monkeypatch):
    write_registry(tmp_path, monkeypatch, BASE)
    with pytest.raises(ModelConfigError):
        vizconfig.endpoint("missing")
    with pytest.raises(ModelConfigError):
        vizconfig.role("missing")


def test_error_text_never_carries_the_key(tmp_path, monkeypatch):
    write_registry(tmp_path, monkeypatch, BASE, chat_role={"max_tokens": 0})
    with pytest.raises(ModelConfigError) as info:
        vizconfig.role("chat_role")
    assert DUMMY_KEY not in str(info.value)


def test_legacy_registry_without_endpoints_still_serves_old_accessors(tmp_path, monkeypatch):
    """viz-router and viz-static still read the deprecated ``llm``/``roles``/``jev`` blocks."""
    legacy = {
        "llm": {"base_url": "https://legacy.invalid/v1", "api_key_env": "LEGACY_KEY"},
        "roles": {"writer": {"model": "m", "effort": "none", "max_tokens": None,
                             "protocol": "responses"}},
        "jev": {"endpoint": "", "model": "", "api_key_env": "VIZ_TEST_LEGACY_JEV",
                "timeout": 45.0},
    }
    path = tmp_path / "legacy.json"
    path.write_text(json.dumps(legacy))
    monkeypatch.setenv("VIZ_REGISTRY_PATH", str(path))
    monkeypatch.delenv("VIZ_TEST_LEGACY_JEV", raising=False)
    vizconfig.reset()
    assert vizconfig.registry()["roles"]["writer"]["protocol"] == "responses"
    router = vizconfig.jev_router()
    assert router.timeout == 45.0 and router.api_key_env == "VIZ_TEST_LEGACY_JEV"
    assert vizconfig.jev_key_configured() is False
    with pytest.raises(ModelConfigError):
        vizconfig.role("writer")
