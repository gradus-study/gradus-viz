"""Category declarations and structured problems shared across viz packages.

Providers may optionally declare the categories they can render through the
``CapabilityProvider`` protocol; ``merge_catalog`` collects them for the planner.
A provider may also add its own keys to one batch item's render options through
the optional ``BatchOptionsProvider`` protocol.  The ``Provider`` protocol
itself is unchanged.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, fields
from typing import Any, Iterable, Mapping, Sequence, runtime_checkable, Protocol

# Single source of known values. Add a capability or renderer only here.
CAPABILITIES = ("static", "clip", "engine", "source_image")
RENDERERS = ("html", "svg", "image", "geogebra")
STATUSES = ("available", "planned")
# The category ids of the published entry contracts (``contracts/``). Category ids are
# not limited to this tuple: any provider may declare a new category.
STANDARD_CATEGORIES = ("diagram", "chart", "clip", "geogebra", "structure3d")

_TUPLE_FIELDS = ("applies", "not_applies", "facts_needed")
_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]*$")


def _check_id(label: str, value: str) -> None:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise ValueError(f"invalid {label}: {value!r}")


def _check_str(label: str, value: object) -> None:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a str, got {type(value).__name__}")


def _check_str_tuple(label: str, value: object) -> None:
    if not isinstance(value, tuple) or not all(isinstance(v, str) for v in value):
        raise ValueError(f"{label} must be a tuple of str")


def _check_nonempty(label: str, value: object) -> None:
    if not value:
        raise ValueError(f"{label} must not be empty")


def _check_member(label: str, value: str, allowed: tuple[str, ...]) -> None:
    if value not in allowed:
        raise ValueError(f"invalid {label} {value!r}; expected one of {allowed}")


@dataclass(frozen=True)
class Problem:
    """One structured finding: a stable code plus a human-readable message."""

    code: str
    message: str

    def __post_init__(self) -> None:
        _check_id("code", self.code)
        _check_str("message", self.message)


@dataclass(frozen=True)
class CategorySpec:
    """One planner-visible category declaration."""

    category: str
    title: str
    applies: tuple[str, ...]
    not_applies: tuple[str, ...]
    facts_needed: tuple[str, ...]
    example: str
    channel: str
    capability: str
    media_type: str
    renderer: str
    status: str
    template: str = ""

    def __post_init__(self) -> None:
        _check_id("category", self.category)
        for f in fields(self):
            if f.name in _TUPLE_FIELDS:
                _check_str_tuple(f.name, getattr(self, f.name))
            else:
                _check_str(f.name, getattr(self, f.name))
        for label in ("applies", "facts_needed", "example", "channel"):
            _check_nonempty(label, getattr(self, label))
        _check_member("capability", self.capability, CAPABILITIES)
        _check_member("renderer", self.renderer, RENDERERS)
        _check_member("status", self.status, STATUSES)

    def to_dict(self) -> dict[str, Any]:
        """JSON-safe dict (tuples become lists)."""
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "CategorySpec":
        """Rebuild from ``to_dict`` output; validation runs in the constructor."""
        data = dict(d)
        for name in _TUPLE_FIELDS:
            if isinstance(data.get(name), list):
                data[name] = tuple(data[name])
        return cls(**data)


@runtime_checkable
class CapabilityProvider(Protocol):
    """Optional provider extension: declare the categories it can render."""

    def capabilities(self) -> Sequence[CategorySpec]:
        ...


@runtime_checkable
class BatchOptionsProvider(Protocol):
    """Optional provider extension: provider-specific options for one batch item.

    The service shell calls ``batch_options`` once, while it builds the
    ``RenderRequest.options`` of a batch item, on the first provider whose
    ``channels`` contain the spec's channel.  The returned keys are merged into
    the shell's own options: a key the shell already set (``force_channel``,
    ``template``) keeps the shell's value, a provider cannot override it.
    ``steps`` are the steps the shell already normalised; a provider with
    nothing to add returns an empty mapping.  ``facts`` is one text blob;
    ``steps`` are already-normalised step texts.
    """

    def batch_options(self, spec: CategorySpec, *, what: str,
                      facts: str,
                      steps: Sequence[str]) -> Mapping[str, Any]:
        ...


def _provider_name(provider: object) -> str:
    name = getattr(provider, "name", None)
    return name if isinstance(name, str) and name else type(provider).__name__


def merge_catalog(providers: Iterable[object]) -> tuple[CategorySpec, ...]:
    """Collect declarations, deduplicated by (category, template).

    Order follows provider order, then declaration order. A key declared by two
    providers raises ``ValueError`` naming both.
    """
    owners: dict[tuple[str, str], str] = {}
    merged: list[CategorySpec] = []
    for provider in providers:
        if not isinstance(provider, CapabilityProvider):
            continue
        name = _provider_name(provider)
        for spec in provider.capabilities():
            key = (spec.category, spec.template)
            if key in owners:
                raise ValueError(
                    f"category {key!r} declared by both "
                    f"{owners[key]!r} and {name!r}")
            owners[key] = name
            merged.append(spec)
    return tuple(merged)
