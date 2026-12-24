"""Channel selection + provider dispatch. Concrete providers are injected."""
from __future__ import annotations

import inspect
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Iterable, Mapping, Protocol, Sequence

from viz_core.context import ContextSnapshot, messages_for_jev
from viz_core.render import Provider, RenderContext, RenderRequest, RenderResult

from .classify.impl import run_classify
from .classify.prompts import channel_labels


# Wording that plainly asks for something that moves.  Words such as 演示 or 动态
# also describe static pictures and are left out.
_ANIMATION_REQUEST = re.compile(r"动画|动图|逐帧|动起来|\banimat|\bgif\b", re.IGNORECASE)


def _none_message(brief: str) -> str:
    """Why no picture was made, in words the caller can pass on."""
    if _ANIMATION_REQUEST.search(brief):
        return ("目前不做动画，也没有选出合适的静态图、图表或交互实验。"
                "可以改为说明要画哪种图，例如时序图、流程图或折线图")
    return "jev 判定本轮不需要配图"


class Classifier(Protocol):
    async def __call__(self, messages: list[dict[str, str]], what: str) -> Mapping[str, Any]:
        ...


@dataclass(frozen=True)
class RouteSelection:
    channel: str
    provider: Provider | None
    classification: Mapping[str, Any] = field(default_factory=dict)
    override: Mapping[str, Any] = field(default_factory=dict)


def _channels_of(provider: Provider) -> frozenset[str]:
    try:
        return frozenset(str(x) for x in (getattr(provider, "channels", ()) or ()))
    except TypeError:
        return frozenset()


def unserved_route_channels(
        providers: Sequence[Provider],
        routes: Iterable[Mapping[str, Any] | str] | None = None) -> frozenset[str]:
    """Route-manifest channels that no injected provider serves, minus ``none``.

    ``routes`` accepts route manifests or bare channel names; ``None`` reads the
    package manifest through the same loader the classifier uses.  Pure query:
    it never raises, logs or mutates, and ``Router`` never calls it.
    """
    if routes is None:
        names = set(channel_labels())
    else:
        names = set()
        for route in routes:
            channel = route.get("channel") if isinstance(route, Mapping) else route
            name = str(channel or "")
            if name:
                names.add(name)
    served: set[str] = set()
    for provider in providers:
        served.update(_channels_of(provider))
    return frozenset(names - served - {"none"})


def _provider_order(providers: Sequence[Provider]) -> list[Provider]:
    return list(providers)


class Router:
    """Owns channel selection and dispatch; imports no concrete provider."""

    def __init__(self, providers: Sequence[Provider],
                 classifier: Classifier | Callable[..., Awaitable[Mapping[str, Any]]] | None = None,
                 *, env: Mapping[str, str] | None = None) -> None:
        self.providers = tuple(_provider_order(providers))
        self._classifier = classifier
        self._env = env

    def provider_for(self, channel: str) -> Provider | None:
        for provider in self.providers:
            if str(channel or "") in _channels_of(provider):
                return provider
        return None

    def _available_channels(self) -> str:
        """Every channel the injected providers serve, sorted, comma separated."""
        channels: set[str] = set()
        for provider in self.providers:
            channels.update(_channels_of(provider))
        return ", ".join(sorted(channels))

    async def _classify(self, request: RenderRequest, snapshot: ContextSnapshot | None) -> Mapping[str, Any]:
        if self._classifier is not None:
            result = self._classifier(
                messages_for_jev(dict(snapshot.data) if snapshot else {}, request.brief),
                request.brief,
            )
            if inspect.isawaitable(result):
                result = await result
            return dict(result or {})
        messages = messages_for_jev(dict(snapshot.data) if snapshot else {}, request.brief)
        return dict(await run_classify(messages, request.brief))

    async def _override(self, request: RenderRequest,
                        snapshot: ContextSnapshot | None,
                        channel: str) -> tuple[str, Mapping[str, Any]]:
        # Providers may need to see the classifier result (an explicitly named
        # static chart overrides it), so pass it explicitly as a keyword
        # argument instead of hiding it in the request options.
        for provider in self.providers:
            hook = getattr(provider, "override", None)
            if not callable(hook):
                continue
            try:
                forced = hook(request, snapshot, classified_channel=channel)
                if inspect.isawaitable(forced):
                    forced = await forced
            except Exception:  # noqa: BLE001 - override must never break routing
                continue
            if forced:
                return str(forced), {"from": channel, "to": str(forced),
                                     "provider": str(getattr(provider, "name", ""))}
        return channel, {}

    async def select(self, request: RenderRequest,
                     snapshot: ContextSnapshot | None = None) -> RouteSelection:
        """Classify a request, apply provider override hooks, select a provider."""
        # Internal debug/bench override: a regression run must be able to
        # pin the renderer without depending on the jev classifier.  This stays in
        # the internal options bag and never leaks into the public tool schema.
        forced = str(dict(request.options or {}).get("force_channel") or "").strip()
        if forced:
            # A forced channel no provider serves is an error, never a hint:
            # falling back to the classifier would silently reroute a deleted
            # or misspelt channel name.
            return RouteSelection(
                forced, self.provider_for(forced),
                classification={"forced": True, "channel": forced})
        classification = await self._classify(request, snapshot)
        channel = str(classification.get("channel") or "none")
        channel, override = await self._override(request, snapshot, channel)
        provider = self.provider_for(channel)
        return RouteSelection(channel=channel, provider=provider,
                              classification=classification, override=override)

    async def render(self, request: RenderRequest,
                     snapshot: ContextSnapshot | None = None) -> RenderResult:
        """Route and render one request. All failures become structured results."""
        if not str(request.brief or "").strip():
            return RenderResult(ok=False, error="invalid_request",
                                message="brief 不能为空", channel="none")
        selection = await self.select(request, snapshot)
        if selection.channel in ("", "none"):
            return RenderResult(
                ok=False, channel="none", error="none_channel",
                message=_none_message(request.brief), routing={"classify": selection.classification})
        if selection.provider is None:
            if selection.classification.get("forced"):
                message = ("force_channel %s 没有对应的 Provider；可用通道：%s"
                           % (selection.channel, self._available_channels()))
            else:
                message = "没有为通道 %s 注入 Provider" % selection.channel
            return RenderResult(
                ok=False, channel=selection.channel, error="no_provider",
                message=message,
                routing={"classify": selection.classification,
                         "override": selection.override})
        ctx = RenderContext(
            request=request, snapshot=snapshot, channel=selection.channel,
            classification=selection.classification)
        try:
            result = await selection.provider.render(ctx)
        except Exception as exc:  # noqa: BLE001 - provider failure is data
            return RenderResult(
                ok=False, channel=selection.channel, error="provider_exception",
                message="%s: %s" % (type(exc).__name__, str(exc)[:200]),
                routing={"classify": selection.classification,
                         "override": selection.override})
        if not isinstance(result, RenderResult):
            return RenderResult(
                ok=False, channel=selection.channel, error="provider_bad_result",
                message="Provider.render() 必须返回 viz_core.render.RenderResult",
                routing={"classify": selection.classification,
                         "override": selection.override})
        if not result.jobid:
            result.jobid = str(getattr(request, "jobid", "") or "")
        if not result.channel:
            result.channel = selection.channel
        if not result.name:
            result.name = str(getattr(selection.provider, "name", ""))
        if not result.routing:
            result.routing = {"classify": selection.classification,
                              "override": selection.override}
        return result


ProviderRouter = Router

__all__ = ["Classifier", "RouteSelection", "Router", "ProviderRouter"]
