"""Provider-facing render contracts shared by viz-router and concrete providers.

The router owns channel selection; providers own rendering. These dataclasses and
the Provider protocol keep that boundary concrete-provider-free.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Collection, Mapping, Protocol, runtime_checkable

from .catalog import Problem
from .context import ContextSnapshot

ARTIFACT_KINDS = (
    "client_render", "interactive_app", "image", "svg", "html", "video",
)


class Presentation(str, Enum):
    """Closed presentation modes understood by the platform adapter."""

    INLINE_HTML = "inline_html"
    INLINE_VIDEO = "inline_video"
    MCP_APP = "mcp_app"
    FULLSCREEN = "fullscreen"


@dataclass(frozen=True)
class RenderRequest:
    """Public render request. Provider-specific knobs live inside ``options``."""

    brief: str
    facts: str = ""
    context_ref: str = ""
    data_ref: str = ""
    title: str = ""
    jobid: str = ""
    options: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Artifact:
    """One produced artifact plus the media/runtime facts needed to present it."""

    kind: str
    presentation: str
    media_type: str = ""
    filename: str = ""
    bytes: int | None = None
    scene_ref: str = ""
    runtime_version: str = ""
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass
class RenderResult:
    """Provider result with current OWUI-adapter compatibility fields.

    The first ten fields are the contract. The trailing compatibility fields keep
    older callers working; new code does not write them.
    """

    ok: bool
    artifact_id: str = ""
    jobid: str = ""
    kind: str = ""
    presentation: str = ""
    title: str = ""
    metadata: Mapping[str, Any] = field(default_factory=dict)
    problems: tuple[str, ...] = ()
    next: str = ""
    error: str = ""
    message: str = ""
    # Compatibility fields read by the MCP response shape.
    channel: str = ""
    name: str = ""
    media: str = ""
    bytes: int | None = None
    pfast: Mapping[str, Any] | None = None
    routing: Mapping[str, Any] = field(default_factory=dict)
    # Structured findings; ``problems`` is kept for the MCP compatibility window.
    findings: tuple[Problem, ...] = ()


@dataclass(frozen=True)
class RenderContext:
    """Everything a provider may need: the public request + opaque context."""

    request: RenderRequest
    snapshot: ContextSnapshot | None = None
    channel: str = ""
    classification: Mapping[str, Any] = field(default_factory=dict)


@runtime_checkable
class Provider(Protocol):
    """Concrete providers advertise channels and render one request."""

    name: str
    channels: Collection[str]

    def override(self, request: RenderRequest,
                 snapshot: ContextSnapshot | None = None,
                 *, classified_channel: str = "") -> str | None:
        """Optional channel override hook; return a channel or None.

        ``classified_channel`` is the channel the classifier picked; the router
        always passes it.  A non-empty return value reroutes the request to that
        channel.
        """
        ...

    async def render(self, ctx: RenderContext) -> RenderResult:
        ...
