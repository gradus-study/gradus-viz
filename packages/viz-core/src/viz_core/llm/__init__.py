"""Unified model client.

The only place in ``src/`` that talks to model endpoints: OpenAI-compatible
``chat``/``responses`` via the ``openai`` SDK, Anthropic ``messages`` via the
optional ``anthropic`` SDK (both imported lazily), and Jev decisions via
``ModelClient.decide``.
"""
from __future__ import annotations

from ..vizconfig import ComponentModelConfig, ModelConfigError
from .client import ModelClient
from .types import (
    MODEL_ERRORS,
    CallLog,
    CallTag,
    DecisionReply,
    Message,
    ModelReply,
)

__all__ = [
    "MODEL_ERRORS",
    "CallLog",
    "CallTag",
    "ComponentModelConfig",
    "DecisionReply",
    "Message",
    "ModelClient",
    "ModelConfigError",
    "ModelReply",
]
