"""Protocol adapters: request shape and stream-event mapping.

Each adapter builds one SDK client, opens one streamed request and folds stream
events into a ``StreamState``.  No adapter sends tools; any tool-call event marks
the state bad (→ ``llm_bad_response``).  SDKs are imported lazily so that
``viz_core`` stays importable without them; ``anthropic`` is optional.
"""
from __future__ import annotations

import importlib
from dataclasses import dataclass, field
from typing import Any, Sequence

from ..vizconfig import EndpointConfig, RoleConfig
from .types import Message

JSON_ONLY_SUFFIX = "只输出 JSON。"
LENGTH_REASONS = ("length", "max_output_tokens", "max_tokens")
TOOL_FINISH_REASONS = ("tool_calls", "function_call", "tool_use")


class SdkMissing(Exception):
    """The SDK package for an endpoint kind is not installed."""


@dataclass
class StreamState:
    """Mutable per-attempt accumulator."""

    parts: list[str] = field(default_factory=list)
    finish_reason: str = ""          # normalised: stop | length
    finished: bool = False           # the protocol's terminal event was seen
    bad: str = ""                    # non-empty → llm_bad_response, with this detail
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    cached_tokens: int = 0

    @property
    def text(self) -> str:
        return "".join(self.parts)

    def finish(self, reason: Any) -> None:
        raw = str(reason or "")
        if raw in TOOL_FINISH_REASONS:
            self.bad = f"tool-call finish reason {raw!r}"
            return
        self.finish_reason = "length" if raw in LENGTH_REASONS else "stop"
        self.finished = True


class Pick:
    """Read nested fields from SDK models or plain mappings alike."""

    @staticmethod
    def get(obj: Any, *path: str) -> Any:
        """Pydantic SDK models expose provider extras (``reasoning_content``)
        as attributes, so ``getattr`` covers both typed and extra fields."""
        cur = obj
        for key in path:
            if cur is None:
                return None
            cur = cur.get(key) if isinstance(cur, dict) else getattr(cur, key, None)
        return cur

    @classmethod
    def count(cls, obj: Any, *path: str) -> int:
        value = cls.get(obj, *path)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return 0
        return int(value)


@dataclass(frozen=True)
class ErrorKind:
    """Classification of an exception raised by an SDK call or stream read."""

    kind: str          # "status" | "timeout" | "connection" | "api" | "other"
    status: int = 0


class Adapter:
    """Base adapter. Subclasses set ``SDK`` and implement ``open``/``feed``."""

    SDK = ""
    CLIENT_CLASS = ""

    def __init__(self) -> None:
        try:
            self.sdk = importlib.import_module(self.SDK)
        except ImportError as exc:
            raise SdkMissing(f"python package {self.SDK!r} is not installed") from exc

    def make_client(self, ep: EndpointConfig, role: RoleConfig, key: str) -> Any:
        cls = getattr(self.sdk, self.CLIENT_CLASS)
        return cls(
            api_key=key,
            base_url=ep.base_url,
            max_retries=0,
            timeout=self.sdk.Timeout(role.idle_s, connect=ep.connect_s),
            default_headers={"User-Agent": ep.user_agent},
        )

    def classify(self, exc: BaseException) -> ErrorKind:
        sdk = self.sdk
        if isinstance(exc, sdk.APIStatusError):
            return ErrorKind("status", int(getattr(exc, "status_code", 0) or 0))
        if isinstance(exc, sdk.APITimeoutError):
            return ErrorKind("timeout")
        if isinstance(exc, sdk.APIConnectionError):
            return ErrorKind("connection")
        if isinstance(exc, sdk.APIError):
            return ErrorKind("api")
        if isinstance(exc, (ConnectionError, OSError)):
            return ErrorKind("connection")
        return ErrorKind("other")

    async def open(self, client: Any, role: RoleConfig, messages: Sequence[Message],
                   max_tokens: int) -> Any:
        raise NotImplementedError

    def feed(self, event: Any, state: StreamState) -> None:
        raise NotImplementedError

    @staticmethod
    def json_messages(role: RoleConfig, messages: Sequence[Message]) -> list[Message]:
        """Append the JSON-only line to the last user message when json_mode is on
        and no user message mentions json."""
        out = list(messages)
        if not role.json_mode:
            return out
        if any(m.role == "user" and "json" in m.content.lower() for m in out):
            return out
        for idx in range(len(out) - 1, -1, -1):
            if out[idx].role == "user":
                out[idx] = Message("user", out[idx].content.rstrip() + "\n\n" + JSON_ONLY_SUFFIX)
                return out
        out.append(Message("user", JSON_ONLY_SUFFIX))
        return out

    @staticmethod
    def sampling(role: RoleConfig) -> dict[str, Any]:
        """``temperature`` only when set and effort is not ``none``."""
        if role.temperature is None or role.effort == "none":
            return {}
        return {"temperature": role.temperature}


class ChatAdapter(Adapter):
    """OpenAI-compatible ``chat.completions`` stream."""

    SDK = "openai"
    CLIENT_CLASS = "AsyncOpenAI"

    async def open(self, client: Any, role: RoleConfig, messages: Sequence[Message],
                   max_tokens: int) -> Any:
        kwargs: dict[str, Any] = {
            "model": role.model,
            "messages": [{"role": m.role, "content": m.content}
                         for m in self.json_messages(role, messages)],
            "max_tokens": max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        kwargs.update(self.sampling(role))
        if role.effort:
            kwargs["reasoning_effort"] = role.effort
        if role.json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        return await client.chat.completions.create(**kwargs)

    def feed(self, event: Any, state: StreamState) -> None:
        usage = Pick.get(event, "usage")
        if usage is not None:
            state.prompt_tokens = Pick.count(usage, "prompt_tokens")
            state.completion_tokens = Pick.count(usage, "completion_tokens")
            state.reasoning_tokens = Pick.count(usage, "completion_tokens_details", "reasoning_tokens")
            state.cached_tokens = Pick.count(usage, "prompt_tokens_details", "cached_tokens")
        choices = Pick.get(event, "choices") or ()
        if not choices:
            return
        choice = choices[0]
        delta = Pick.get(choice, "delta")
        if Pick.get(delta, "tool_calls") or Pick.get(delta, "function_call"):
            state.bad = "tool-call delta in chat stream"
            return
        content = Pick.get(delta, "content")
        if isinstance(content, str) and content:
            state.parts.append(content)
        reason = Pick.get(choice, "finish_reason")
        if reason:
            state.finish(reason)


class ResponsesAdapter(Adapter):
    """OpenAI ``responses`` stream."""

    SDK = "openai"
    CLIENT_CLASS = "AsyncOpenAI"

    async def open(self, client: Any, role: RoleConfig, messages: Sequence[Message],
                   max_tokens: int) -> Any:
        kwargs: dict[str, Any] = {
            "model": role.model,
            "input": [{"role": m.role, "content": m.content}
                      for m in self.json_messages(role, messages)],
            "max_output_tokens": max_tokens,
            "stream": True,
        }
        kwargs.update(self.sampling(role))
        if role.effort:
            kwargs["reasoning"] = {"effort": role.effort}
        if role.json_mode:
            kwargs["text"] = {"format": {"type": "json_object"}}
        return await client.responses.create(**kwargs)

    def feed(self, event: Any, state: StreamState) -> None:
        etype = str(Pick.get(event, "type") or "")
        if etype == "response.output_text.delta":
            delta = Pick.get(event, "delta")
            if isinstance(delta, str) and delta:
                state.parts.append(delta)
        elif "function_call" in etype or "tool_call" in etype:
            state.bad = f"tool-call event {etype!r}"
        elif etype in ("response.output_item.added", "response.output_item.done"):
            item_type = str(Pick.get(event, "item", "type") or "")
            if item_type.endswith("_call"):
                state.bad = f"tool-call output item {item_type!r}"
        elif etype in ("response.completed", "response.incomplete"):
            self._finish(event, etype, state)
        elif etype in ("response.failed", "error"):
            message = Pick.get(event, "response", "error", "message") or Pick.get(event, "message")
            state.bad = f"{etype}: {message or ''}"

    @staticmethod
    def _finish(event: Any, etype: str, state: StreamState) -> None:
        usage = Pick.get(event, "response", "usage")
        if usage is not None:
            state.prompt_tokens = Pick.count(usage, "input_tokens")
            state.completion_tokens = Pick.count(usage, "output_tokens")
            state.reasoning_tokens = Pick.count(usage, "output_tokens_details", "reasoning_tokens")
            state.cached_tokens = Pick.count(usage, "input_tokens_details", "cached_tokens")
        reason = "stop"
        if etype == "response.incomplete":
            reason = str(Pick.get(event, "response", "incomplete_details", "reason") or "stop")
        state.finish(reason)


class MessagesAdapter(Adapter):
    """Anthropic ``messages`` stream (raw events via ``create(stream=True)``)."""

    SDK = "anthropic"
    CLIENT_CLASS = "AsyncAnthropic"

    async def open(self, client: Any, role: RoleConfig, messages: Sequence[Message],
                   max_tokens: int) -> Any:
        system = "\n\n".join(m.content for m in messages if m.role == "system")
        kwargs: dict[str, Any] = {
            "model": role.model,
            "messages": [{"role": m.role, "content": m.content}
                         for m in messages if m.role != "system"],
            "max_tokens": max_tokens,
            "stream": True,
        }
        if system:
            kwargs["system"] = system
        # No temperature: anthropic 2.x ``messages.create`` has no such
        # parameter; vizconfig rejects ``temperature`` on messages roles.
        return await client.messages.create(**kwargs)

    def feed(self, event: Any, state: StreamState) -> None:
        etype = str(Pick.get(event, "type") or "")
        if etype == "message_start":
            usage = Pick.get(event, "message", "usage")
            state.prompt_tokens = Pick.count(usage, "input_tokens")
            state.cached_tokens = Pick.count(usage, "cache_read_input_tokens")
            state.completion_tokens = Pick.count(usage, "output_tokens")
        elif etype == "content_block_start":
            block_type = str(Pick.get(event, "content_block", "type") or "")
            if "tool" in block_type:
                state.bad = f"tool-call content block {block_type!r}"
        elif etype == "content_block_delta":
            dtype = str(Pick.get(event, "delta", "type") or "")
            if dtype == "text_delta":
                text = Pick.get(event, "delta", "text")
                if isinstance(text, str) and text:
                    state.parts.append(text)
            elif dtype == "input_json_delta":
                state.bad = "tool-call input delta"
        elif etype == "message_delta":
            out = Pick.count(event, "usage", "output_tokens")
            if out:
                state.completion_tokens = out
            reason = Pick.get(event, "delta", "stop_reason")
            if reason:
                state.finish(reason)
        elif etype == "message_stop" and not state.finished and not state.bad:
            state.finish("stop")
        elif etype == "error":
            state.bad = f"error event: {Pick.get(event, 'error', 'message') or ''}"


ADAPTERS = (("chat", ChatAdapter), ("responses", ResponsesAdapter), ("messages", MessagesAdapter))
