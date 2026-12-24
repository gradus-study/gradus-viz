"""The static override hook takes the classifier channel as an explicit argument."""
from __future__ import annotations

from pathlib import Path

import pytest

from viz_core.deps import Deps, build_deps
from viz_core.execution import ExecutionGate
from viz_core.jobs import JobStore
from viz_core.render import RenderRequest
from viz_static.provider import StaticProvider, load_capabilities


def _provider(tmp: Path) -> StaticProvider:
    env = {"VIZ_WORKDIR": str(tmp), "VIZ_FILE_SOURCE": "db",
           "VIZ_OWUI_DB_PATH": str(tmp / "nonexistent.db")}
    built = build_deps(env)
    deps = Deps(jobs=JobStore(base=tmp, ttl_s=3600), gate=ExecutionGate(2, 10.0),
                files=built.files, cors_origins=())
    return StaticProvider(deps)


BRIEFS = (
    "画一个登录时序图，展示消息往返",
    "画柱状图对比三个月销量",
    "画思维导图整理知识点",
    "画折线图看营收趋势",
    "用动画演示傅里叶变换",
    "画一个登录时序图，用动画演示",
    "帮我把这段文字整理一下",
)


@pytest.mark.parametrize("brief", BRIEFS)
def test_webvideo_and_empty_classified_channel_agree(tmp_path: Path,
                                                     brief: str) -> None:
    provider = _provider(tmp_path)
    request = RenderRequest(brief=brief)
    assert (provider.override(request, classified_channel="webvideo")
            == provider.override(request, classified_channel=""))


def test_empty_classified_channel_yields_diagram_for_a_sequence_brief(
        tmp_path: Path) -> None:
    provider = _provider(tmp_path)
    request = RenderRequest(brief="画一个登录时序图，展示消息往返")
    assert provider.override(request, classified_channel="") == "diagram"


def test_classified_channel_argument_wins_over_the_legacy_option(
        tmp_path: Path) -> None:
    provider = _provider(tmp_path)
    request = RenderRequest(brief="画一个登录时序图，展示消息往返",
                            options={"classified_channel": "chart"})
    assert provider.override(request, classified_channel="webvideo") == "diagram"


def test_empty_argument_still_reads_the_legacy_option(tmp_path: Path) -> None:
    # 兼容：调用方可以把分类结果放在 options 里。
    provider = _provider(tmp_path)
    request = RenderRequest(brief="画一个登录时序图，展示消息往返",
                            options={"classified_channel": "chart"})
    assert provider.override(request, classified_channel="") is None


def test_p_line_classifier_channel_is_not_overridden(tmp_path: Path) -> None:
    provider = _provider(tmp_path)
    request = RenderRequest(brief="画一个登录时序图，展示消息往返")
    assert provider.override(request, classified_channel="chart") is None


def test_webvideo_classifier_channel_yields_diagram_for_a_sequence_brief(
        tmp_path: Path) -> None:
    provider = _provider(tmp_path)
    request = RenderRequest(brief="画一个登录时序图，展示消息往返")
    assert provider.override(request, classified_channel="webvideo") == "diagram"


def test_a_named_chart_wins_even_when_animation_is_requested(tmp_path: Path) -> None:
    provider = _provider(tmp_path)
    request = RenderRequest(brief="画一个登录时序图，用动画演示每一步")
    assert provider.override(request, classified_channel="none") == "diagram"
    only_animation = RenderRequest(brief="用动画演示快速排序的过程")
    assert provider.override(only_animation, classified_channel="none") is None


def test_not_applies_names_no_missing_channel() -> None:
    texts = [text for spec in load_capabilities() for text in spec.not_applies]
    assert texts
    assert not [text for text in texts if "动画" in text or "通道" in text]
