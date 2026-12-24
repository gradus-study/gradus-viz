"""viz_core.render provider contract regression."""
from __future__ import annotations

import inspect
from dataclasses import FrozenInstanceError, fields, is_dataclass

import pytest

from viz_core.context import ContextSnapshot
from viz_core.render import (
    ARTIFACT_KINDS,
    Artifact,
    Presentation,
    Provider,
    RenderContext,
    RenderRequest,
    RenderResult,
)


class FakeProvider:
    name = "fake"
    channels = {"chart"}

    def override(self, request, snapshot=None, *,
                 classified_channel: str = ""):
        return classified_channel or None

    async def render(self, ctx):
        return RenderResult(ok=True, channel=ctx.channel)


def test_render_request_and_artifact_shapes():
    req = RenderRequest(brief="画一个图", facts="1+1=2", context_ref="job-1",
                        data_ref="data.csv", title="标题", jobid="job-1",
                        options={"theme": "dark"})
    assert req.options["theme"] == "dark"
    with pytest.raises(FrozenInstanceError):
        req.brief = "x"  # type: ignore[misc]
    artifact = Artifact(kind="html", presentation=Presentation.INLINE_HTML.value,
                        media_type="text/html", filename="card.html", bytes=42,
                        scene_ref="scene.py", runtime_version="0.1")
    assert artifact.kind in ARTIFACT_KINDS
    assert artifact.presentation == "inline_html"


def test_render_result_has_contract_and_legacy_fields():
    result = RenderResult(ok=True, artifact_id="a1", kind="html",
                          presentation="inline_html", title="t",
                          metadata={"x": 1}, channel="chart", name="chart",
                          media="html", bytes=10, routing={"via": "test"})
    names = {f.name for f in fields(RenderResult)}
    assert {"ok", "artifact_id", "kind", "presentation", "title", "metadata",
            "problems", "next", "error", "message"} <= names
    assert {"channel", "name", "media", "bytes", "pfast", "routing"} <= names
    assert result.ok and result.channel == "chart"


def test_provider_protocol_shape():
    provider = FakeProvider()
    assert isinstance(provider, Provider)
    ctx = RenderContext(request=RenderRequest("x"), snapshot=ContextSnapshot("r"), channel="chart")
    assert is_dataclass(ctx) and ctx.request.brief == "x"


def test_provider_override_gets_classified_channel():
    assert FakeProvider().override(RenderRequest(brief="x"), None,
                                   classified_channel="diagram") == "diagram"


def test_provider_override_defaults_to_none():
    assert FakeProvider().override(RenderRequest(brief="x")) is None


def test_provider_protocol_declares_keyword_only_classified_channel():
    # ``runtime_checkable`` only checks member presence, not signatures.
    param = inspect.signature(Provider.override).parameters["classified_channel"]
    assert param.kind is inspect.Parameter.KEYWORD_ONLY
    assert param.default == ""
