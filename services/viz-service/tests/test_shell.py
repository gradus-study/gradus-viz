"""Protocol-shell tests: no provider package required."""
from __future__ import annotations

import asyncio
import json
import sys
import types
from dataclasses import dataclass, field
from typing import Any

import pytest
from fastapi.testclient import TestClient

from viz_service.deps import Deps, RenderDispatcher, build_deps
from viz_service.mcp_server import build_mcp
from viz_service.providers import ProviderBundle, ProviderStatus
from viz_service.service import (
    SERVICE_TOOL_NAMES,
    build_viz_escape_code_tool,
    build_viz_file_size_tool,
    build_viz_render_tool,
    build_viz_status_tool,
)
from viz_service.settings import ServiceSettings
from viz_service.wiring import build_app


@dataclass
class RenderRequest:
    brief: str
    facts: str = ""
    context_ref: str = ""
    data_ref: str = ""
    title: str = ""
    jobid: str = ""
    options: dict[str, Any] = field(default_factory=dict)


@pytest.fixture
def fake_core(monkeypatch):
    pkg = types.ModuleType("viz_core")
    pkg.__path__ = []
    render = types.ModuleType("viz_core.render")
    render.RenderRequest = RenderRequest
    pkg.render = render
    monkeypatch.setitem(sys.modules, "viz_core", pkg)
    monkeypatch.setitem(sys.modules, "viz_core.render", render)
    return render


class FakeRuntime:
    """Stand-in for ``viz_router.Router``: ``await render(request, snapshot=None)``."""

    def __init__(self) -> None:
        self.calls: list[Any] = []

    async def render(self, request, snapshot=None):
        self.calls.append(request)
        return {"ok": True, "artifact_id": "art-1", "kind": "image",
                "presentation": "inline_html", "channel": "chart",
                "brief": request.brief, "options": dict(request.options)}


class FakeFiles:
    def read(self, file_id):
        class Value:
            def describe(self):
                return {"bytes_len": 123, "source": "db", "content_kind": "text",
                        "filename": "a.txt", "owui_status": "uploaded"}
        return Value()


def _deps(**kwargs) -> Deps:
    bundle = ProviderBundle(status=(
        ProviderStatus("static", False, error="package not found"),
    ))
    kwargs.setdefault("settings", ServiceSettings(auth_mode="off"))
    return Deps(providers=bundle, **kwargs)


def _tool_json(tool, *args) -> dict[str, Any]:
    return json.loads(asyncio.run(tool(*args)))


def test_status_and_file_size_tools(fake_core):
    deps = _deps(files=FakeFiles())
    status = _tool_json(build_viz_status_tool(deps))
    assert status["ok"] is True
    assert status["service"] == "viz-service"
    assert status["mcp"]["tools"] == list(SERVICE_TOOL_NAMES)
    assert status["providers"][0]["available"] is False
    assert status["providers"][0]["error"] == "package not found"
    assert "API_KEY" not in json.dumps(status)

    size = _tool_json(build_viz_file_size_tool(deps), "file-1")
    assert size == {
        "ok": True, "file_id": "file-1", "bytes": 123, "source": "db",
        "content_kind": "text", "filename": "a.txt", "owui_status": "uploaded",
    }


def test_render_tool_delegates_to_injected_runtime(fake_core):
    runtime = FakeRuntime()
    deps = _deps(runtime=runtime)
    out = _tool_json(build_viz_render_tool(deps), "画一个 TCP 握手",
                     "ctx://snapshot-1", "file-1", "三次握手", "TCP", "job-1")
    assert out["ok"] is True and out["artifact_id"] == "art-1"
    assert runtime.calls[0].brief == "画一个 TCP 握手"
    assert runtime.calls[0].context_ref == "ctx://snapshot-1"
    assert runtime.calls[0].data_ref == "file-1"
    assert runtime.calls[0].options == {}


def test_escape_tool_puts_code_in_internal_options(fake_core):
    runtime = FakeRuntime()
    deps = _deps(runtime=runtime)
    out = _tool_json(build_viz_escape_code_tool(deps), "画图", "import plotly")
    assert out["ok"] is True
    assert runtime.calls[0].options["escape"] is True
    assert runtime.calls[0].options["code"] == "import plotly"


def test_missing_contract_and_runtime_fail_soft(monkeypatch):
    # No fake viz_core / no runtime -> structured errors, never a traceback.
    for name in ("viz_core.render", "viz_core"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    deps = _deps(runtime=None)
    out = _tool_json(build_viz_render_tool(deps), "brief")
    assert out["ok"] is False
    assert out["error"] in {"contract_unavailable", "runtime_unavailable"}

    dispatcher = RenderDispatcher(None)
    got = asyncio.run(dispatcher.dispatch(object()))
    assert got["ok"] is False and got["error"] == "runtime_unavailable"


def test_http_surface(fake_core):
    runtime = FakeRuntime()
    deps = _deps(runtime=runtime)
    app = build_app(deps)
    client = TestClient(app)
    health = client.get("/health")
    assert health.status_code == 200 and health.json()["ok"] is True
    root = client.get("/")
    assert root.status_code == 200 and root.json()["mcp"]["tools"] == list(SERVICE_TOOL_NAMES)
    rendered = client.post("/render", json={"brief": "hello", "title": "T"})
    assert rendered.status_code == 200 and rendered.json()["ok"] is True


def test_classify_route_is_removed(fake_core):
    """There is no public ``POST /classify`` route."""
    client = TestClient(build_app(_deps(runtime=FakeRuntime())))
    response = client.post("/classify", json={"messages": [{"role": "user", "content": "hi"}],
                                              "what": "TCP"})
    assert response.status_code == 404


def test_mcp_registers_exactly_four_public_tools(fake_core):
    facade = build_mcp(_deps(runtime=FakeRuntime()))
    assert facade.tool_names == sorted(SERVICE_TOOL_NAMES)
    assert facade.registered_names == sorted(SERVICE_TOOL_NAMES)
    assert set(facade.tool_names) == {
        "viz_render", "viz_escape_code", "viz_status", "viz_file_size"}


def test_build_deps_is_diagnostic_only_for_unavailable_packages():
    deps = build_deps(env={})
    status = _tool_json(build_viz_status_tool(deps))
    assert status["ok"] is True
    # Packages may be missing or only partially importable.
    assert deps.runtime is not None or status["core_errors"] or status["providers"]


def test_render_tool_creates_service_owned_job_when_absent(fake_core):
    class FakeJob:
        name = "20261019T120000Z-deadbeef"

    class FakeJobs:
        def __init__(self):
            self.created = 0
        def create(self):
            self.created += 1
            return FakeJob()

    runtime = FakeRuntime()
    jobs = FakeJobs()
    deps = _deps(runtime=runtime, jobs=jobs)
    out = _tool_json(build_viz_render_tool(deps), "画一个 TCP 握手")
    assert out["ok"] is True
    assert jobs.created == 1
    assert runtime.calls[0].jobid == FakeJob.name


def test_mcp_viz_render_reaches_the_classified_provider():
    from viz_router.router import Router

    async def classify(messages, what):
        return {"channel": "diagram"}

    provider = EchoProvider()
    out = _tool_json(
        build_viz_render_tool(Deps(runtime=Router([provider], classifier=classify))),
        "画一个 TCP 握手", "", "", "", "TCP", "job-1")

    assert out["ok"] is True
    (ctx,) = provider.contexts
    assert ctx.channel == "diagram" and ctx.request.options == {}
    assert ctx.request.jobid == "job-1" and ctx.request.title == "TCP"


def test_http_render_also_creates_service_owned_job(fake_core):
    class FakeJob:
        name = "20261019T120001Z-feedface"

    class FakeJobs:
        def __init__(self):
            self.created = 0
        def create(self):
            self.created += 1
            return FakeJob()

    runtime = FakeRuntime()
    jobs = FakeJobs()
    deps = _deps(runtime=runtime, jobs=jobs)
    response = TestClient(build_app(deps)).post("/render", json={"brief": "hello"})
    assert response.status_code == 200 and response.json()["ok"] is True
    assert jobs.created == 1
    assert runtime.calls[0].jobid == FakeJob.name


class EchoProvider:
    """Minimal ``viz_core.render.Provider``: records the context, echoes the brief."""

    name = "echo"
    channels = ("diagram",)

    def __init__(self) -> None:
        self.contexts: list[Any] = []

    async def render(self, ctx):
        from viz_core.render import RenderResult
        self.contexts.append(ctx)
        return RenderResult(ok=True, channel=ctx.channel, name=self.name,
                            metadata={"brief": ctx.request.brief})


class SnapshotSource:
    def __init__(self, snapshot: Any) -> None:
        self._snapshot = snapshot

    def load(self, ref: str) -> Any:
        return self._snapshot


def test_build_deps_wires_the_real_router_factory():
    """``build_deps`` builds ``viz_router.Router`` and renders through it."""
    from viz_core.render import RenderRequest as CoreRequest
    from viz_router import Router

    provider = EchoProvider()
    deps = build_deps(env={}, providers=ProviderBundle(providers=(provider,)))
    assert isinstance(deps.runtime, Router)
    snapshot = object()
    dispatcher = RenderDispatcher(deps.runtime, SnapshotSource(snapshot), deps.jobs)
    request = CoreRequest(brief="画一个 TCP 握手", context_ref="ctx://snapshot-1",
                          jobid="20261019T120000Z-deadbeef",
                          options={"force_channel": "diagram"})
    out = asyncio.run(dispatcher.dispatch(request))
    assert out["ok"] is True and out["channel"] == "diagram"
    assert out["metadata"] == {"brief": "画一个 TCP 握手"}
    assert provider.contexts[0].snapshot is snapshot
    assert provider.contexts[0].request.jobid == "20261019T120000Z-deadbeef"


def test_runtime_without_render_surfaces_render_failed():
    """A non-Router runtime is a render failure; there is no ``bad_runtime`` branch."""
    out = asyncio.run(RenderDispatcher(object()).dispatch(object()))
    assert out["ok"] is False and out["error"] == "render_failed"
    assert out["message"].startswith("AttributeError: ")
