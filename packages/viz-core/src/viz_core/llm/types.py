"""Value types of the unified model client."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal, Mapping, Protocol, Sequence

MODEL_ERRORS = (
    "llm_config_missing",
    "llm_no_first_token",
    "llm_http_error",
    "llm_stream_broken",
    "llm_idle_timeout",
    "llm_wall_timeout",
    "llm_length",
    "llm_bad_response",
    "llm_empty",
)

DETAIL_MAX_CHARS = 200


@dataclass(frozen=True)
class Message:
    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True)
class CallTag:
    stage: str                      # written to the call log; failure-code prefix for callers
    sp_version: str = ""            # PromptAsset.version
    attempt_of: str = ""            # repair round: call_id of the first round


@dataclass(frozen=True)
class ModelReply:
    ok: bool
    text: str                       # body text only; reasoning never enters it
    error: str = ""                 # "" or one of MODEL_ERRORS
    detail: str = ""                # <= 200 chars, secrets and request body removed
    finish_reason: str = ""         # stop | length | ""
    call_id: str = ""
    role: str = ""
    endpoint: str = ""
    model: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    cached_tokens: int = 0
    started_at: float = 0.0
    first_event_at: float = 0.0
    ended_at: float = 0.0
    attempts: int = 1               # 0 (failed before any send), 1 or 2
    partial_text: str = ""          # only set for llm_stream_broken


@dataclass(frozen=True)
class DecisionReply:
    ok: bool
    answers: Mapping[str, Any] = field(default_factory=dict)
    error: str = ""                 # "" or a RouteDecision.error code
    detail: str = ""
    elapsed_ms: int = 0


class CallLog(Protocol):
    """Telemetry sink, one row per send. Implementations should not raise;
    the client swallows any exception anyway."""

    def write(self, row: Mapping[str, Any]) -> None: ...


class Redactor:
    """Makes exception text safe for ``detail``: drops every line that mentions
    an auth header or key field, masks known secret values, caps the length."""

    SECRET_LINE = re.compile(r"authorization|api[\s_-]*key|x-api-key|bearer", re.IGNORECASE)

    @classmethod
    def scrub(cls, text: Any, secrets: Sequence[str] = ()) -> str:
        raw = str(text or "")
        for secret in secrets:
            if secret:
                raw = raw.replace(secret, "***")
        kept = [line.strip() for line in raw.splitlines()
                if line.strip() and not cls.SECRET_LINE.search(line)]
        joined = " | ".join(kept)
        return joined[:DETAIL_MAX_CHARS]
