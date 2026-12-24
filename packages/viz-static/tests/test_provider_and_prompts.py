"""Provider contract and prompt-asset checks."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from viz_core.deps import Deps, build_deps
from viz_core.execution import ExecutionGate
from viz_core.jobs import JobStore, new_job_name
from viz_core.render import Provider, RenderContext, RenderRequest
from viz_static.prompts import load_role_prompt
from viz_static.provider import StaticProvider


def _deps(tmp: Path) -> Deps:
    env = {"VIZ_WORKDIR": str(tmp), "VIZ_FILE_SOURCE": "db",
           "VIZ_OWUI_DB_PATH": str(tmp / "nonexistent.db")}
    built = build_deps(env)
    return Deps(jobs=JobStore(base=tmp, ttl_s=3600), gate=ExecutionGate(2, 10.0),
                files=built.files, cors_origins=())


def test_static_provider_implements_protocol_and_renders_explicit_template(tmp_path: Path) -> None:
    deps = _deps(tmp_path)
    provider = StaticProvider(deps)
    assert isinstance(provider, Provider)
    assert "chart" in provider.channels
    request = RenderRequest(
        brief="用折线展示三个月营收",
        jobid=new_job_name(),
        options={
            "template": "line",
            "create_job": True,
            "data": {"x": ["1月", "2月", "3月"], "y": [100, 120, 90]},
        },
    )
    result = asyncio.run(provider.render(RenderContext(request=request, channel="chart")))
    assert result.ok, result
    assert result.channel == "chart"
    assert result.media == "html"
    assert result.metadata.get("artifact") is not None
    job = tmp_path / request.jobid
    assert (job / "payload.html").is_file()
    assert (job / "card.html").is_file()


def test_edit_role_prompt_asset_changes_composed_prompt(tmp_path: Path,
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    role_dir = tmp_path / "roles" / "autofit"
    role_dir.mkdir(parents=True)
    (role_dir / "sp.md").write_text("TEMP ROLE IDENTITY", encoding="utf-8")
    monkeypatch.setenv("VIZ_PROMPTS_DIR", str(tmp_path))
    assert load_role_prompt("autofit") == "TEMP ROLE IDENTITY"


def test_edit_template_question_asset_changes_effective_prompt(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    qdir = tmp_path / "jev" / "template_choice"
    qdir.mkdir(parents=True)
    (qdir / "questions.json").write_text(json.dumps({
        "template": {"type": "choice", "instructions": "TEMP QUESTION INSTRUCTION",
                     "criteria": {}},
        "confidence": {"type": "noul", "instructions": "TEMP CONFIDENCE"},
        "meta_criterion": "TEMP META",
        "custom_desc": "TEMP CUSTOM",
    }, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("VIZ_PROMPTS_DIR", str(tmp_path))

    from viz_static.render import template_router as tr

    class _Router:
        endpoint = "http://example.invalid/decisions"
        model = "test-model"
        timeout = 1.0

        def resolve_key(self) -> str:
            return "test-key"

    captured: dict = {}

    def fake_post(endpoint, model, key, state, questions, timeout):
        captured.update(questions)
        return {"answers": {"template": {"choice": "line", "confidence": 0.9}}}

    monkeypatch.setattr(tr.vizconfig, "jev_router", lambda: _Router())
    monkeypatch.setattr(tr, "_post", fake_post)
    chosen, note = tr.choose_flat_sync("state", ["line"], {"line": "折线"})
    assert chosen == "line", (chosen, note)
    assert captured["template"]["instructions"] == "TEMP QUESTION INSTRUCTION"
    assert captured["confidence"]["instructions"] == "TEMP CONFIDENCE"
    assert captured["template"]["criteria"]["custom"] == "TEMP CUSTOM"


def test_autocode_reads_system_prompt_from_asset(tmp_path: Path,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    role_dir = tmp_path / "roles" / "autocode"
    role_dir.mkdir(parents=True)
    (role_dir / "sp.md").write_text("TEMP AUTOCODE ROLE", encoding="utf-8")
    (role_dir / "user.md").write_text("{state}{problems_block}", encoding="utf-8")
    (role_dir / "problems.md").write_text("", encoding="utf-8")
    monkeypatch.setenv("VIZ_PROMPTS_DIR", str(tmp_path))

    from viz_static.render import autocode as ac

    monkeypatch.setattr(ac.vizconfig, "registry", lambda: {
        "llm": {"base_url": "http://example.invalid", "api_key_env": "TEST_KEY"},
        "roles": {"writer": {"model": "test-model", "max_tokens": 100}},
        "chain": {"temperature": 0.1},
    })
    monkeypatch.setenv("TEST_KEY", "test-key")
    seen: dict = {}

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps({"choices": [{"message": {"content":
                "```python\nopen('out.html','w').write('x')\n```"}}]}).encode()

    def fake_urlopen(req, timeout):
        seen.update(json.loads(req.data.decode("utf-8")))
        return _Resp()

    monkeypatch.setattr(ac.urllib.request, "urlopen", fake_urlopen)
    src, note = ac.AutoCoder().codegen_sync("state")
    assert src is not None, note
    assert seen["messages"][0]["content"] == "TEMP AUTOCODE ROLE"
