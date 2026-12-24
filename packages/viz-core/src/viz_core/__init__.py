"""Shared contracts, jobs, execution, files, and ports for viz_render packages."""

from .catalog import (
    CAPABILITIES,
    RENDERERS,
    STANDARD_CATEGORIES,
    BatchOptionsProvider,
    CapabilityProvider,
    CategorySpec,
    Problem,
    merge_catalog,
)
from .render import (
    Artifact,
    Presentation,
    Provider,
    RenderRequest,
    RenderResult,
)

__all__ = [
    "CAPABILITIES",
    "RENDERERS",
    "STANDARD_CATEGORIES",
    "BatchOptionsProvider",
    "CapabilityProvider",
    "CategorySpec",
    "Problem",
    "merge_catalog",
    "Artifact",
    "Presentation",
    "Provider",
    "RenderRequest",
    "RenderResult",
]
