"""``render_options`` asks the provider of the spec's channel for extra options."""
from __future__ import annotations

from typing import Any

from viz_core.catalog import CategorySpec
from viz_static.provider import StaticProvider

from viz_service.batch import BatchItemIn, render_options


def item(key: str, *, what: str = "正弦波叠加成方波",
         facts: str = "每加一项都更接近方波",
         steps: str | list[str] | None = None,
         category: str = "chart") -> BatchItemIn:
    return BatchItemIn(key=key, artifact_id="0" * 32, category=category,
                       what=what, facts=facts, steps=steps)


def spec(**kw: Any) -> CategorySpec:
    base = dict(
        category="chart", title="图表", applies=("数据",), not_applies=(),
        facts_needed=("数字",), example="柱状图", channel="chart",
        capability="static", media_type="text/html", renderer="html",
        status="available")
    base.update(kw)
    return CategorySpec(**base)


class _Fake:
    """A provider whose ``batch_options`` answers with a fixed mapping."""

    channels = ("chart",)

    def __init__(self, extra: dict[str, Any]) -> None:
        self.extra = extra
        self.calls = 0
        self.seen: tuple[Any, ...] = ()

    def batch_options(self, spec: CategorySpec, *, what: str, facts: Any,
                      steps: Any) -> dict[str, Any]:
        self.calls += 1
        self.seen = (spec, what, facts, steps)
        return self.extra


def test_static_item_options_are_the_shell_keys():
    # StaticProvider only stores its deps; option building never touches them.
    providers = [StaticProvider(object())]
    got = render_options(item("b", category="chart", facts="2025 年销量翻倍"),
                         spec(template="bar"), providers)
    assert got == {"force_channel": "chart", "template": "bar"}


def test_provider_cannot_override_the_shell_keys():
    fake = _Fake({"force_channel": "bogus", "template": "bogus", "outline": []})
    got = render_options(item("c", steps=["一步"]), spec(template="real"), [fake])
    assert got == {"force_channel": "chart", "template": "real", "outline": []}
    assert fake.calls == 1


def test_the_first_provider_serving_the_channel_is_asked():
    other, asked = _Fake({"a": 1}), _Fake({"b": 2})
    other.channels = ("diagram",)
    render_options(item("d", steps=["一步"]), spec(), [other, asked])
    assert other.calls == 0 and asked.calls == 1
    assert asked.seen[1:] == ("正弦波叠加成方波", "每加一项都更接近方波",
                              ["一步"])
