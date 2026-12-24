"""Cross-package contract: the router passes the classifier channel explicitly.

The router cannot import concrete providers, so this shell-level test drives the
real static provider through a real ``Router``.  It also catches signature drift
that the router's "override must never break routing" exception guard would
otherwise hide: an outdated ``override`` raises ``TypeError`` on the keyword
argument and the positive case fails.
"""
from __future__ import annotations

import asyncio

import pytest

from viz_core.deps import Deps, build_deps
from viz_core.render import RenderRequest
from viz_router.router import Router
from viz_static.provider import StaticProvider


@pytest.fixture(scope="module")
def deps(tmp_path_factory: pytest.TempPathFactory) -> Deps:
    tmp = tmp_path_factory.mktemp("b8-override")
    return build_deps({"VIZ_WORKDIR": str(tmp / "jobs"),
                       "VIZ_FILE_SOURCE": "db",
                       "VIZ_OWUI_DB_PATH": str(tmp / "nonexistent.db")})


def _router(deps: Deps, channel: str) -> Router:
    def classifier(messages, what):
        return {"channel": channel}

    return Router([StaticProvider(deps)], classifier=classifier)


BRIEF = "画一个登录时序图，展示消息往返"


def test_a_named_chart_type_overrides_the_text_only_decision(deps: Deps) -> None:
    selection = asyncio.run(_router(deps, "none").select(RenderRequest(brief=BRIEF)))
    assert selection.channel == "diagram"
    assert selection.override["from"] == "none"


def test_a_named_chart_type_wins_over_the_wish_for_animation(deps: Deps) -> None:
    brief = "画一个登录时序图，用动画演示每一步"
    selection = asyncio.run(_router(deps, "none").select(RenderRequest(brief=brief)))
    assert selection.channel == "diagram"


def test_animation_without_a_chart_type_explains_itself(deps: Deps) -> None:
    result = asyncio.run(_router(deps, "none").render(
        RenderRequest(brief="用动画演示快速排序的过程")))
    assert (result.ok, result.error) == (False, "none_channel")
    assert "目前不做动画" in result.message


def test_override_leaves_served_channels_alone(deps: Deps) -> None:
    selection = asyncio.run(_router(deps, "chart").select(RenderRequest(brief=BRIEF)))
    assert selection.channel == "chart"
    assert selection.override == {}
