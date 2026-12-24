"""ComponentModelConfig: component-owned model config.

No network beyond the loopback FakeModelServer, no real keys, no real URLs:
the example documents use reserved placeholder hosts.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from llm_fixtures import DUMMY_KEY, ListLog, chat_stream
from viz_core import vizconfig
from viz_core.llm import CallTag, ComponentModelConfig, Message, ModelClient, ModelConfigError
from viz_core.testing import FakeModelServer, FakeReply

ENV_VAR = "VIZ_TESTCOMP_CONFIG_DIR"
KEY_ENV = "VIZ_TESTCOMP_KEY"
JEV_KEY_ENV = "VIZ_TESTCOMP_JEV_KEY"
TAG = CallTag(stage="component_test")


def example_doc() -> dict[str, Any]:
    return {
        "_comment": "placeholder endpoints; copy to model.registry.json and fill in",
        "endpoints": {
            "llm": {"kind": "openai", "base_url": "https://llm-provider.invalid/v1",
                    "api_key_env": KEY_ENV, "connect_s": 0.5},
            "jev": {"kind": "jev", "base_url": "https://jev-provider.invalid/api/alpha",
                    "api_key_env": JEV_KEY_ENV},
        },
        "roles": {
            "writer": {"endpoint": "llm", "model": "placeholder-model", "api": "chat",
                       "effort": "none", "max_tokens": 100, "wall_s": 5.0, "idle_s": 2.0},
            "router": {"endpoint": "jev", "model": "placeholder/jev", "api": "decisions",
                       "wall_s": 2.0},
        },
    }


def write(path: Path, doc: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(doc if isinstance(doc, str) else json.dumps(doc), encoding="utf-8")
    return path


@pytest.fixture()
def default_dir(tmp_path: Path) -> Path:
    """A component's ``config/`` directory holding the committed example."""
    d = tmp_path / "component" / "config"
    write(d / "model.registry.example.json", example_doc())
    return d


# ── directory resolution ────────────────────────────────────────────────────

def test_default_dir_is_used_without_env_var(default_dir):
    write(default_dir / "model.registry.json", example_doc())
    cfg = ComponentModelConfig.load(default_dir, ENV_VAR, env={})
    assert cfg.path == default_dir.absolute() / "model.registry.json"
    assert cfg.role("writer").model == "placeholder-model"


def test_env_var_overrides_default_dir(tmp_path, default_dir):
    write(default_dir / "model.registry.json", example_doc())
    other = tmp_path / "deploy"
    doc = example_doc()
    doc["roles"]["writer"]["model"] = "deployed-model"
    write(other / "model.registry.json", doc)
    cfg = ComponentModelConfig.load(default_dir, ENV_VAR, env={ENV_VAR: str(other)})
    assert cfg.path == other.absolute() / "model.registry.json"
    assert cfg.role("writer").model == "deployed-model"


@pytest.mark.parametrize("value", ["", "   "])
def test_empty_env_var_falls_back_to_default(default_dir, value):
    write(default_dir / "model.registry.json", example_doc())
    cfg = ComponentModelConfig.load(default_dir, ENV_VAR, env={ENV_VAR: value})
    assert cfg.path == default_dir.absolute() / "model.registry.json"


def test_os_environ_is_the_default_env(tmp_path, default_dir, monkeypatch):
    other = tmp_path / "deploy"
    write(other / "model.registry.json", example_doc())
    monkeypatch.setenv(ENV_VAR, str(other))
    monkeypatch.setenv(KEY_ENV, DUMMY_KEY)
    monkeypatch.delenv(JEV_KEY_ENV, raising=False)
    cfg = ComponentModelConfig.load(default_dir, ENV_VAR)
    assert cfg.path.parent == other.absolute()
    assert cfg.key_configured("llm") is True
    assert cfg.key_configured("jev") is False


def test_env_var_name_is_required(default_dir):
    with pytest.raises(ModelConfigError, match="env_var"):
        ComponentModelConfig.load(default_dir, "", env={})


# ── missing file ────────────────────────────────────────────────────────────

def test_missing_file_names_path_env_var_and_example(default_dir):
    with pytest.raises(ModelConfigError) as info:
        ComponentModelConfig.load(default_dir, ENV_VAR, env={})
    msg = str(info.value)
    assert str(default_dir.absolute() / "model.registry.json") in msg
    assert ENV_VAR in msg
    assert str(default_dir.absolute() / "model.registry.example.json") in msg


def test_missing_file_in_override_dir_names_that_path(tmp_path, default_dir):
    write(default_dir / "model.registry.json", example_doc())  # must not be used
    other = tmp_path / "empty"
    other.mkdir()
    with pytest.raises(ModelConfigError) as info:
        ComponentModelConfig.load(default_dir, ENV_VAR, env={ENV_VAR: str(other)})
    msg = str(info.value)
    assert str(other.absolute() / "model.registry.json") in msg
    assert ENV_VAR in msg
    assert str(default_dir.absolute() / "model.registry.example.json") in msg


def test_legacy_registry_path_is_not_consulted(tmp_path, default_dir, monkeypatch):
    legacy = write(tmp_path / "legacy.json", example_doc())
    monkeypatch.setenv("VIZ_REGISTRY_PATH", str(legacy))
    vizconfig.reset()
    with pytest.raises(ModelConfigError, match="not found"):
        ComponentModelConfig.load(default_dir, ENV_VAR, env={})
    vizconfig.reset()


# ── invalid content ─────────────────────────────────────────────────────────

def test_env_var_pointing_at_a_file_has_its_own_error(tmp_path, default_dir):
    write(default_dir / "model.registry.json", example_doc())  # must not be used
    target = write(tmp_path / "model.registry.json", example_doc())
    with pytest.raises(ModelConfigError) as info:
        ComponentModelConfig.load(default_dir, ENV_VAR, env={ENV_VAR: str(target)})
    msg = str(info.value)
    assert "must name a directory" in msg and "is a file" in msg
    assert f"env {ENV_VAR}={target}" in msg


def test_load_errors_name_env_origin(tmp_path, default_dir):
    other = tmp_path / "deploy"
    write(other / "model.registry.json", patched("roles", "writer", {"max_tokens": 0}))
    with pytest.raises(ModelConfigError, match="max_tokens") as info:
        ComponentModelConfig.load(default_dir, ENV_VAR, env={ENV_VAR: str(other)})
    assert f"(env {ENV_VAR}={other})" in str(info.value)
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ModelConfigError, match="not found") as info:
        ComponentModelConfig.load(default_dir, ENV_VAR, env={ENV_VAR: str(empty)})
    assert f"env {ENV_VAR}={empty}" in str(info.value)


def test_load_errors_name_default_origin(default_dir):
    with pytest.raises(ModelConfigError, match="not found") as info:
        ComponentModelConfig.load(default_dir, ENV_VAR, env={})
    assert f"default {default_dir.absolute()}" in str(info.value)
    write(default_dir / "model.registry.json", "{")
    with pytest.raises(ModelConfigError, match="invalid JSON") as info:
        ComponentModelConfig.load(default_dir, ENV_VAR, env={})
    assert f"(default {default_dir.absolute()})" in str(info.value)


def test_non_utf8_file_names_the_file(default_dir):
    path = default_dir / "model.registry.json"
    path.write_bytes(b'{"_c": "' + bytes([0xFF, 0xFE]) + b'"}')
    with pytest.raises(ModelConfigError, match="not valid UTF-8") as info:
        ComponentModelConfig.load(default_dir, ENV_VAR, env={})
    assert str(path.absolute()) in str(info.value)
    with pytest.raises(ModelConfigError, match="not valid UTF-8"):
        ComponentModelConfig.from_file(path)


def test_unreadable_path_names_the_file_and_reason(tmp_path):
    with pytest.raises(ModelConfigError, match="cannot read") as info:
        ComponentModelConfig.from_file(tmp_path / "absent.json")
    assert str((tmp_path / "absent.json").absolute()) in str(info.value)
    assert "No such file" in str(info.value)


def test_constructor_is_private():
    with pytest.raises(TypeError, match="private"):
        ComponentModelConfig()


def test_bad_json_names_the_file(default_dir):
    path = write(default_dir / "model.registry.json", '{"endpoints": {,}')
    with pytest.raises(ModelConfigError) as info:
        ComponentModelConfig.load(default_dir, ENV_VAR, env={})
    assert str(path.absolute()) in str(info.value)
    assert "invalid JSON" in str(info.value)


@pytest.mark.parametrize("doc,needle", [
    ([], "top level must be a JSON object"),
    ({"roles": {}}, "'endpoints' must be a JSON object"),
    ({"endpoints": {}, "roles": []}, "'roles' must be a JSON object"),
    ({"endpoints": {}, "roles": {}, "llm": {}}, "unknown top-level key 'llm'"),
])
def test_bad_shape_is_rejected(default_dir, doc, needle):
    path = write(default_dir / "model.registry.json", doc)
    with pytest.raises(ModelConfigError, match=needle) as info:
        ComponentModelConfig.load(default_dir, ENV_VAR, env={})
    assert str(path.absolute()) in str(info.value)


def patched(section: str, name: str, patch: dict[str, Any]) -> dict[str, Any]:
    doc = example_doc()
    doc[section][name].update(patch)
    return doc


@pytest.mark.parametrize("doc,needle", [
    (patched("endpoints", "llm", {"kind": "gemini"}), "kind must be one of"),
    (patched("endpoints", "llm", {"base_url": "llm-provider.invalid/v1"}), "absolute http"),
    (patched("endpoints", "llm", {"api_key_env": ""}), "api_key_env"),
    (patched("roles", "writer", {"api": "decisions"}), "does not match endpoint kind"),
    (patched("roles", "writer", {"max_tokens": 0}), "max_tokens"),
    (patched("roles", "writer", {"idle_s": 0.1}), "idle_s must be >= endpoint connect_s"),
    (patched("roles", "writer", {"endpoint": "nowhere"}), "endpoint 'nowhere': not registered"),
    (patched("roles", "router", {"wall_s": 61}), "wall_s must be <= 60"),
])
def test_every_role_and_endpoint_is_validated_at_load(default_dir, doc, needle):
    """Validation is eager: an illegal entry fails the load, even if never looked up."""
    path = write(default_dir / "model.registry.json", doc)
    with pytest.raises(ModelConfigError, match=needle) as info:
        ComponentModelConfig.load(default_dir, ENV_VAR, env={})
    assert str(path.absolute()) in str(info.value)


def test_unknown_role_lookup_names_the_file(default_dir):
    path = write(default_dir / "model.registry.json", example_doc())
    cfg = ComponentModelConfig.load(default_dir, ENV_VAR, env={})
    with pytest.raises(ModelConfigError, match="role 'missing': not registered") as info:
        cfg.role("missing")
    assert str(path.absolute()) in str(info.value)


def test_keys_come_from_env_and_are_never_in_repr(default_dir):
    write(default_dir / "model.registry.json", example_doc())
    cfg = ComponentModelConfig.load(default_dir, ENV_VAR, env={KEY_ENV: f"  {DUMMY_KEY} "})
    assert cfg.api_key("llm") == DUMMY_KEY
    assert cfg.key_configured("llm") is True
    assert cfg.api_key("jev") == "" and cfg.key_configured("jev") is False
    assert DUMMY_KEY not in repr(cfg)


# ── example-file validator ──────────────────────────────────────────────────

def test_check_example_accepts_placeholder_example(default_dir):
    cfg = ComponentModelConfig.check_example(default_dir / "model.registry.example.json",
                                             roles=("writer", "router"))
    assert set(cfg.role_names()) == {"writer", "router"}


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1.invalid", "api.example.com",
                                  "x.example", "model.test", "example.org"])
def test_check_example_accepts_reserved_hosts(tmp_path, host):
    doc = patched("endpoints", "llm", {"base_url": f"https://{host}/v1"})
    path = write(tmp_path / "model.registry.example.json", doc)
    ComponentModelConfig.check_example(path)


@pytest.mark.parametrize("host", ["api.deepseek.com", "dashscope.aliyuncs.com",
                                  "openrouter.ai", "127.0.0.1", "notexample.com"])
def test_check_example_rejects_real_hosts(tmp_path, host):
    doc = patched("endpoints", "llm", {"base_url": f"https://{host}/v1"})
    path = write(tmp_path / "model.registry.example.json", doc)
    with pytest.raises(ModelConfigError, match="not a placeholder") as info:
        ComponentModelConfig.check_example(path)
    assert str(path.absolute()) in str(info.value)


@pytest.mark.parametrize("url", [
    "https://user:secret@x.invalid/v1",
    "https://token@provider.example/v1",
    "https://:secret@localhost/v1",
    "https://@x.invalid/v1",
])
def test_check_example_rejects_base_url_userinfo(tmp_path, url):
    doc = patched("endpoints", "llm", {"base_url": url})
    path = write(tmp_path / "model.registry.example.json", doc)
    with pytest.raises(ModelConfigError, match="userinfo") as info:
        ComponentModelConfig.check_example(path)
    msg = str(info.value)
    assert str(path.absolute()) in msg
    assert "endpoint 'llm'" in msg
    assert "secret" not in msg
    assert "token" not in msg
    assert "user:secret" not in msg


def test_check_example_accepts_plain_placeholder_base_url(tmp_path):
    doc = patched("endpoints", "llm", {"base_url": "https://provider.invalid/v1"})
    path = write(tmp_path / "model.registry.example.json", doc)
    cfg = ComponentModelConfig.check_example(path)
    assert cfg.endpoint("llm").base_url == "https://provider.invalid/v1"


def test_check_example_requires_listed_roles(default_dir):
    with pytest.raises(ModelConfigError, match="role 'planner': not registered"):
        ComponentModelConfig.check_example(default_dir / "model.registry.example.json",
                                           roles=("writer", "planner"))


@pytest.mark.parametrize("value", ["sk-placeholder-0123", "lower_case", "1STARTS_WITH_DIGIT",
                                   "HAS-DASH", "HAS SPACE"])
def test_check_example_rejects_non_variable_api_key_env(tmp_path, value):
    path = write(tmp_path / "model.registry.example.json",
                 patched("endpoints", "llm", {"api_key_env": value}))
    with pytest.raises(ModelConfigError, match="api_key_env must be an environment variable name"):
        ComponentModelConfig.check_example(path)


def test_check_example_rejects_invalid_content(tmp_path):
    path = write(tmp_path / "model.registry.example.json",
                 patched("roles", "writer", {"api": "completions"}))
    with pytest.raises(ModelConfigError, match="api must be one of"):
        ComponentModelConfig.check_example(path)


def test_check_example_needs_no_keys(default_dir, monkeypatch):
    monkeypatch.delenv(KEY_ENV, raising=False)
    cfg = ComponentModelConfig.check_example(default_dir / "model.registry.example.json")
    assert cfg.key_configured("llm") is False


# ── ModelClient end to end ──────────────────────────────────────────────────

def test_model_client_runs_on_component_config(tmp_path, default_dir, monkeypatch):
    """Example → fake-server registry in an override dir → ModelClient(config=...).

    The root registry points at a missing file to prove it is not consulted.
    """
    monkeypatch.setenv("VIZ_REGISTRY_PATH", str(tmp_path / "no-such-registry.json"))
    vizconfig.reset()
    with FakeModelServer() as srv:
        deploy = tmp_path / "deploy"
        srv.registry_from_example(default_dir / "model.registry.example.json", deploy)
        env = {ENV_VAR: str(deploy), KEY_ENV: DUMMY_KEY, JEV_KEY_ENV: DUMMY_KEY}
        cfg = ComponentModelConfig.load(default_dir, ENV_VAR, env=env)
        assert cfg.endpoint("llm").base_url == srv.url + "/v1"
        log = ListLog()
        client = ModelClient(log=log, config=cfg)
        client.check(cfg.role_names())
        srv.push(FakeReply(frames=FakeReply.sse(chat_stream("Hel", "lo"), done=True)),
                 FakeReply.json(200, {"answers": {"channel": {"choice": "chart"}}}))
        reply = asyncio.run(client.complete(
            "writer", (Message("system", "S"), Message("user", "U")), tag=TAG))
        decision = asyncio.run(client.decide("router", {"state": "x"}, tag=TAG))
    vizconfig.reset()
    assert reply.ok and reply.text == "Hello" and reply.endpoint == "llm"
    assert reply.model == "placeholder-model"
    assert decision.ok and decision.answers == {"channel": {"choice": "chart"}}
    chat_req, jev_req = srv.requests
    assert chat_req.path == "/v1/chat/completions"
    assert chat_req.body["model"] == "placeholder-model"
    assert {k.lower(): v for k, v in chat_req.headers.items()}["authorization"] == "Bearer " + DUMMY_KEY
    assert jev_req.path == "/api/alpha/decisions"
    assert jev_req.body["model"] == "placeholder/jev"
    assert DUMMY_KEY not in json.dumps(log.rows)


def test_model_client_reports_missing_key_from_config_env(tmp_path, default_dir):
    with FakeModelServer() as srv:
        deploy = tmp_path / "deploy"
        srv.registry_from_example(default_dir / "model.registry.example.json", deploy)
        cfg = ComponentModelConfig.load(default_dir, ENV_VAR, env={ENV_VAR: str(deploy)})
        reply = asyncio.run(ModelClient(config=cfg).complete(
            "writer", (Message("user", "U"),), tag=TAG))
    assert not reply.ok and reply.error == "llm_config_missing"
    assert KEY_ENV in reply.detail and reply.attempts == 0
    assert srv.requests == []


def test_model_client_unknown_role_raises_config_error(default_dir):
    write(default_dir / "model.registry.json", example_doc())
    cfg = ComponentModelConfig.load(default_dir, ENV_VAR, env={})
    with pytest.raises(ModelConfigError, match="not registered"):
        ModelClient(config=cfg).check(["writer", "missing"])
