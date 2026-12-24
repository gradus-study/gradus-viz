"""Provider-neutral router: classification, override hook, dispatch, no concrete imports."""
from __future__ import annotations

import asyncio
import inspect

import pytest

from viz_core.context import ContextSnapshot
from viz_core.render import RenderContext, RenderRequest, RenderResult

import viz_router.router as router_mod
from viz_router.router import Router


class FakeProvider:
    name = "fake-static"
    channels = {"chart", "diagram"}

    def __init__(self, override_to: str | None = None) -> None:
        self.override_to = override_to
        self.seen: RenderContext | None = None

    def override(self, request: RenderRequest,
                 snapshot: ContextSnapshot | None = None,
                 *, classified_channel: str = ""):
        return self.override_to

    async def render(self, ctx: RenderContext) -> RenderResult:
        self.seen = ctx
        return RenderResult(ok=True, channel=ctx.channel, name=self.name,
                            presentation="inline_html", kind="html")


def test_router_dispatches_to_injected_provider():
    provider = FakeProvider()
    async def classifier(messages, what):
        return {"channel": "chart"}
    router = Router([provider], classifier=classifier)
    result = asyncio.run(router.render(
        RenderRequest(brief="画柱状图", jobid="j1"),
        ContextSnapshot("ctx", {"user_text": "画柱状图"})))
    assert result.ok and result.channel == "chart"
    assert provider.seen is not None and provider.seen.channel == "chart"
    assert result.routing["classify"] == {"channel": "chart"}


def test_provider_override_preserves_explicit_static_intent():
    provider = FakeProvider(override_to="diagram")
    async def classifier(messages, what):
        return {"channel": "webvideo"}
    router = Router([provider], classifier=classifier)
    selection = asyncio.run(router.select(RenderRequest(brief="画一个登录时序图")))
    assert selection.channel == "diagram"
    assert selection.provider is provider
    assert selection.override["from"] == "webvideo"
    assert selection.override["to"] == "diagram"


def test_none_and_missing_provider_are_structured_failures():
    async def none_classifier(messages, what):
        return {"channel": "none"}
    none = asyncio.run(Router([], classifier=none_classifier).render(RenderRequest("x")))
    assert not none.ok and none.error == "none_channel"

    async def chart_classifier(messages, what):
        return {"channel": "chart"}
    missing = asyncio.run(Router([], classifier=chart_classifier).render(RenderRequest("x")))
    assert not missing.ok and missing.error == "no_provider"


def test_provider_exception_becomes_structured_result():
    class Boom(FakeProvider):
        async def render(self, ctx):
            raise RuntimeError("boom")
    async def classifier(messages, what):
        return {"channel": "chart"}
    result = asyncio.run(Router([Boom()], classifier=classifier).render(RenderRequest("x")))
    assert not result.ok and result.error == "provider_exception"
    assert "RuntimeError" in result.message


def test_router_has_no_concrete_provider_imports():
    source = inspect.getsource(router_mod)
    assert "viz_service" not in source
    assert "viz_static" not in source


def test_override_receives_classifier_channel_without_mutating_request():
    seen: dict[str, object] = {}
    class Probe(FakeProvider):
        def override(self, request, snapshot=None, *, classified_channel=""):
            seen["classified"] = classified_channel
            seen["original_options"] = request.options
            return "diagram"

    async def classifier(messages, what):
        return {"channel": "webvideo"}

    request = RenderRequest(brief="画登录时序图", options={"keep": "yes"})
    selection = asyncio.run(Router([Probe()], classifier=classifier).select(request))
    assert seen["classified"] == "webvideo"
    assert seen["original_options"] == {"keep": "yes"}
    assert request.options == {"keep": "yes"}
    assert selection.channel == "diagram"


class WebvideoProvider(FakeProvider):
    name = "fake-webvideo"
    channels = {"webvideo"}


def test_forced_unknown_channel_fails_without_calling_the_classifier():
    calls: list[str] = []

    async def classifier(messages, what):
        calls.append(what)
        return {"channel": "chart"}

    router = Router([WebvideoProvider()], classifier=classifier)
    result = asyncio.run(router.render(
        RenderRequest(brief="画个动画", options={"force_channel": "manim"})))
    assert not result.ok
    assert result.error == "no_provider"
    assert "manim" in result.message and "webvideo" in result.message
    assert calls == []


def test_forced_known_channel_selects_the_matching_provider():
    provider = WebvideoProvider()

    async def classifier(messages, what):
        raise AssertionError("classifier must not run for a forced channel")

    selection = asyncio.run(Router([provider], classifier=classifier).select(
        RenderRequest(brief="画个动画", options={"force_channel": "webvideo"})))
    assert selection.channel == "webvideo"
    assert selection.provider is provider
    assert selection.classification == {"forced": True, "channel": "webvideo"}


def test_blank_force_channel_still_uses_the_classifier():
    calls: list[str] = []

    async def classifier(messages, what):
        calls.append(what)
        return {"channel": "webvideo"}

    router = Router([WebvideoProvider()], classifier=classifier)
    selection = asyncio.run(router.select(
        RenderRequest(brief="画个动画", options={"force_channel": "  "})))
    assert calls == ["画个动画"]
    assert selection.channel == "webvideo"
    assert selection.classification == {"channel": "webvideo"}


def test_classifier_unknown_channel_keeps_the_original_message():
    async def classifier(messages, what):
        return {"channel": "manim"}

    result = asyncio.run(Router([WebvideoProvider()], classifier=classifier).render(
        RenderRequest(brief="画个动画")))
    assert not result.ok and result.error == "no_provider"
    assert result.message == "没有为通道 manim 注入 Provider"


def _render_none(brief: str) -> RenderResult:
    async def classifier(messages, what):
        return {"channel": "none"}

    return asyncio.run(Router([FakeProvider()], classifier=classifier).render(
        RenderRequest(brief=brief)))


@pytest.mark.parametrize("brief", ["用动画演示快速排序的过程", "make an animation of quicksort"])
def test_animation_only_request_says_there_is_no_animation(brief: str):
    result = _render_none(brief)
    assert not result.ok
    assert (result.channel, result.error) == ("none", "none_channel")
    assert "目前不做动画" in result.message
    assert "不需要配图" not in result.message


def test_other_none_requests_keep_the_plain_reason():
    result = _render_none("解释一下动态规划的定义")
    assert result.error == "none_channel"
    assert result.message == "jev 判定本轮不需要配图"
