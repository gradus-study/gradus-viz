"""Lazy provider discovery and registration (no rendering policy here).

The registered provider is ``viz_static.provider.StaticProvider``.  A provider
accepts the shared ``viz_core.deps.Deps`` bundle and exposes ``name``,
``channels``, ``override(request, snapshot, *, classified_channel)`` and
``async render(ctx)`` as defined by ``viz_core.render.Provider``.  Explicit
registration remains available through ``build_deps(providers=...)`` for tests
or alternate hosts.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from typing import Any, NamedTuple


@dataclass(frozen=True)
class ProviderStatus:
    slot: str
    available: bool
    source: str = ""
    error: str = ""
    name: str = ""
    channels: tuple[str, ...] = ()


@dataclass(frozen=True)
class ProviderBundle:
    providers: tuple[Any, ...] = ()
    status: tuple[ProviderStatus, ...] = ()


class ProviderRow(NamedTuple):
    """One registry row: where to import a provider from."""

    name: str
    modules: tuple[str, ...]
    attrs: tuple[str, ...]


# Registry of providers the shell tries to discover.  Adding a provider is adding
# one row; nothing else in the service lists providers, categories or channels.
PROVIDER_REGISTRY: tuple[ProviderRow, ...] = (
    ProviderRow("static", ("viz_static.provider",), ("StaticProvider",)),
)


def _construct(candidate: Any, dependencies: Any = None) -> Any:
    if not callable(candidate):
        return candidate
    for args in ((dependencies,) if dependencies is not None else (), ()):
        try:
            return candidate(*args)
        except TypeError:
            continue
        except Exception:  # noqa: BLE001 - provider init must not take the shell down
            return None
    return None


def _discover_one(row: ProviderRow, dependencies: Any = None) -> tuple[ProviderStatus, Any | None]:
    slot, modules, attrs = row
    last_error = ""
    for module_name in modules:
        try:
            module = importlib.import_module(module_name)
        except Exception as exc:  # noqa: BLE001 - the package may be missing
            last_error = "%s: %s" % (type(exc).__name__, str(exc)[:160])
            continue
        for attr in attrs:
            candidate = getattr(module, attr, None)
            if candidate is None:
                continue
            provider = _construct(candidate, dependencies)
            if provider is None:
                last_error = "%s.%s 无法无参构造" % (module_name, attr)
                continue
            name = str(getattr(provider, "name", "") or attr)
            channels = tuple(str(c) for c in (getattr(provider, "channels", ()) or ()))
            return ProviderStatus(slot, True, "%s.%s" % (module_name, attr),
                                  "", name, channels), provider
    return ProviderStatus(slot, False, "", last_error or "provider not found"), None


def build_providers(core_deps: Any = None) -> ProviderBundle:
    """Discover providers, injecting the shared viz_core deps when available."""
    found = tuple(_discover_one(row, core_deps) for row in PROVIDER_REGISTRY)
    return ProviderBundle(
        providers=tuple(provider for _status, provider in found if provider is not None),
        status=tuple(status for status, _provider in found),
    )


def register_providers(*providers: Any) -> ProviderBundle:
    """Explicit injection path for tests/composition roots."""
    status = []
    for provider in providers:
        status.append(ProviderStatus(
            slot=str(getattr(provider, "name", "") or "provider"),
            available=True,
            source="explicit",
            name=str(getattr(provider, "name", "") or type(provider).__name__),
            channels=tuple(str(c) for c in (getattr(provider, "channels", ()) or ())),
        ))
    return ProviderBundle(tuple(providers), tuple(status))


__all__ = ["PROVIDER_REGISTRY", "ProviderRow", "ProviderStatus", "ProviderBundle", "build_providers", "register_providers"]
