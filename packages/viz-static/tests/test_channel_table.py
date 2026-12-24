"""The static channel table is the single source of channel names.

The literals below are the contract that the derived constants must keep
(value, type and order).
"""
from __future__ import annotations

from viz_static.chart import impl
from viz_static.chart.impl import (
    CHANNEL_DEFAULT,
    KIND_CHANNEL,
    P_LINE_CHANNELS,
    STATIC_CHANNELS,
    default_for,
)
from viz_static.provider import CHANNEL_KINDS, StaticProvider, load_capabilities

OLD_CHANNEL_KINDS = {"chart": ("chart",), "diagram": ("diagram",), "engine": ("embed",)}
OLD_P_LINE_CHANNELS = ("chart", "diagram", "engine")
OLD_KIND_CHANNEL = {"chart": "chart", "diagram": "diagram", "embed": "engine"}
OLD_CHANNEL_DEFAULT = {"chart": "line", "diagram": "graphviz_flow", "engine": "mindmap"}


def test_provider_serves_the_static_channels():
    assert StaticProvider.channels == ("chart", "diagram", "engine")


def test_derived_constants_keep_the_old_values_types_and_order():
    assert CHANNEL_KINDS == OLD_CHANNEL_KINDS
    assert P_LINE_CHANNELS == OLD_P_LINE_CHANNELS
    assert KIND_CHANNEL == OLD_KIND_CHANNEL
    assert CHANNEL_DEFAULT == OLD_CHANNEL_DEFAULT
    assert list(CHANNEL_KINDS) == ["chart", "diagram", "engine"]
    assert list(KIND_CHANNEL) == ["chart", "diagram", "embed"]
    assert list(CHANNEL_DEFAULT) == ["chart", "diagram", "engine"]
    assert type(CHANNEL_KINDS) is dict and type(KIND_CHANNEL) is dict
    assert type(CHANNEL_DEFAULT) is dict and type(P_LINE_CHANNELS) is tuple


def test_table_rows_match_the_derived_constants():
    assert tuple(channel for channel, _, _ in STATIC_CHANNELS) == OLD_P_LINE_CHANNELS
    for channel, kinds, default in STATIC_CHANNELS:
        assert CHANNEL_KINDS[channel] == kinds
        assert CHANNEL_DEFAULT[channel] == default
        assert tuple(KIND_CHANNEL[kind] for kind in kinds) == (channel,)
    assert impl.STATIC_CHANNELS == STATIC_CHANNELS


def test_unknown_channel_fallbacks_are_unchanged():
    assert default_for("unknown") == "line"
    assert CHANNEL_KINDS.get("unknown", ("chart",)) == ("chart",)


def test_every_static_capability_uses_a_served_channel():
    served = set(StaticProvider.channels)
    static_rows = [spec for spec in load_capabilities() if spec.capability == "static"]
    assert static_rows, "capabilities.json must declare static rows"
    for spec in static_rows:
        assert spec.channel in served, (spec.category, spec.template, spec.channel)
