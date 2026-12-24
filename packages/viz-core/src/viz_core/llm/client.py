"""``ModelClient``: the single entry for model requests.

Every completion is streamed: gateways cut idle non-streaming connections after
about two minutes.  The wall clock covers the whole stage including the resend; the
idle limit applies between events; only failures before the first event
(connection failure or drop, HTTP 429/5xx, no bytes, idle before the first
event) are resent once to the same endpoint.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Mapping, Sequence

from ..vizconfig import EndpointConfig, ModelConfigError, ModelRegistry, ModelSource, RoleConfig
from .adapters import ADAPTERS, Adapter, SdkMissing, StreamState
from .decisions import DecisionOutcome, DecisionTransport
from .types import CallLog, CallTag, DecisionReply, Message, ModelReply, Redactor

WALL_EPSILON_S = 0.01
CANCEL_POLL_S = 0.1
END = object()                       # end-of-stream sentinel for next_event
RESENDABLE_STATUS_MIN = 500


class _Timeout(Exception):
    """Internal: a bounded await ran out. ``wall`` tells which limit hit."""

    def __init__(self, wall: bool) -> None:
        super().__init__("wall" if wall else "idle")
        self.wall = wall


@dataclass
class _Attempt:
    """Outcome of one send."""

    error: str = ""                  # "" on success, else a MODEL_ERRORS code
    detail: str = ""
    resend: bool = False             # failure before the first event: may be resent
    state: StreamState = field(default_factory=StreamState)
    started_at: float = 0.0
    first_event_at: float = 0.0
    ended_at: float = 0.0


class _CallRun:
    """One ``complete`` call: up to two sends under one wall clock."""

    def __init__(self, owner: "ModelClient", role: RoleConfig, ep: EndpointConfig,
                 tag: CallTag, messages: Sequence[Message], max_tokens: int) -> None:
        self.owner = owner
        self.role = role
        self.ep = ep
        self.tag = tag
        self.messages = tuple(messages)
        self.max_tokens = max_tokens
        self.call_id = uuid.uuid4().hex
        self.key = ""
        self.deadline = 0.0

    def reply(self, ok: bool, **kw: Any) -> ModelReply:
        return ModelReply(ok=ok, text=kw.pop("text", ""), call_id=self.call_id,
                          role=self.role.name, endpoint=self.ep.name,
                          model=self.role.model, **kw)

    async def execute(self) -> ModelReply:
        started = time.time()
        try:
            adapter = dict(ADAPTERS)[self.role.api]()
        except SdkMissing as exc:
            return self.reply(False, error="llm_config_missing", detail=str(exc),
                              started_at=started, ended_at=time.time(), attempts=0)
        self.key = self.owner.config.api_key(self.ep.name)
        if not self.key:
            return self.reply(False, error="llm_config_missing",
                              detail=f"key variable {self.ep.api_key_env} is not set",
                              started_at=started, ended_at=time.time(), attempts=0)
        self.deadline = time.monotonic() + self.role.wall_s
        attempt = await self.send(adapter)
        sends = 1
        if attempt.resend:
            self.owner.check_cancel()
            if self.remaining() <= 0:
                # No resend happens: the only send gets one row, with the final status.
                attempt.resend = False
                attempt.error = "llm_wall_timeout"
                attempt.detail = "wall clock spent before the resend; " + attempt.detail
                self.log(attempt, sends, "llm_wall_timeout")
                return self.finish(attempt, started, sends)
            self.log(attempt, sends, "retry")
            attempt = await self.send(adapter)
            sends = 2
            if attempt.resend:
                attempt.error = attempt.error or "llm_no_first_token"
        self.log(attempt, sends, attempt.error or "ok")
        return self.finish(attempt, started, sends)

    def finish(self, attempt: _Attempt, started: float, number: int) -> ModelReply:
        st = attempt.state
        ok = not attempt.error
        return self.reply(
            ok,
            text=st.text if ok else "",
            error=attempt.error,
            detail=Redactor.scrub(attempt.detail, (self.key,)),
            finish_reason=st.finish_reason,
            prompt_tokens=st.prompt_tokens, completion_tokens=st.completion_tokens,
            reasoning_tokens=st.reasoning_tokens, cached_tokens=st.cached_tokens,
            started_at=started, first_event_at=attempt.first_event_at,
            ended_at=attempt.ended_at or time.time(), attempts=number,
            partial_text=st.text if attempt.error == "llm_stream_broken" else "",
        )

    def log(self, attempt: _Attempt, number: int, status: str) -> None:
        st = attempt.state
        self.owner.write_log({
            "call_id": self.call_id, "stage": self.tag.stage, "role": self.role.name,
            "endpoint": self.ep.name, "model": self.role.model,
            "sp_version": self.tag.sp_version, "attempt_of": self.tag.attempt_of,
            "attempt": number,
            "started_at": attempt.started_at, "first_event_at": attempt.first_event_at,
            "ended_at": attempt.ended_at,
            "prompt_tokens": st.prompt_tokens, "completion_tokens": st.completion_tokens,
            "reasoning_tokens": st.reasoning_tokens, "cached_tokens": st.cached_tokens,
            "finish_reason": st.finish_reason, "status": status,
        })

    def remaining(self) -> float:
        return self.deadline - time.monotonic()

    async def bounded(self, awaitable: Awaitable[Any]) -> Any:
        """Await with ``min(idle_s, wall remaining)``; raise ``_Timeout`` on expiry.

        While waiting, ``cancel()`` is polled every ``CANCEL_POLL_S`` so that a
        cancel during a silent stream ends the call promptly (CancelledError).
        """
        remaining = self.remaining()
        if remaining <= 0:
            if hasattr(awaitable, "close"):
                awaitable.close()  # type: ignore[union-attr]
            raise _Timeout(wall=True)
        wall_bound = remaining <= self.role.idle_s
        end = time.monotonic() + min(self.role.idle_s, remaining)
        task = asyncio.ensure_future(awaitable)
        try:
            while True:
                left = end - time.monotonic()
                if left <= 0:
                    raise _Timeout(wall=wall_bound)
                done, _ = await asyncio.wait({task}, timeout=min(left, CANCEL_POLL_S))
                if done:
                    return task.result()
                if self.owner.cancelled():
                    raise asyncio.CancelledError()
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    @staticmethod
    async def next_event(iterator: Any) -> Any:
        """``__anext__`` with end-of-stream mapped to ``END`` (tasks must not
        leak StopAsyncIteration)."""
        try:
            return await iterator.__anext__()
        except StopAsyncIteration:
            return END

    def wall_spent(self) -> bool:
        return self.remaining() <= WALL_EPSILON_S

    async def send(self, adapter: Adapter) -> _Attempt:
        self.owner.check_cancel()
        att = _Attempt(started_at=time.time())
        try:
            client = adapter.make_client(self.ep, self.role, self.key)
        except Exception as exc:  # noqa: BLE001 - e.g. a base_url the SDK rejects
            att.error = "llm_config_missing"
            att.detail = f"SDK client construction failed\n{type(exc).__name__}: {exc}"
            att.ended_at = time.time()
            return att
        stream: Any = None
        try:
            try:
                # Pre-first-event window = idle_s, and it includes the connect
                # (vizconfig guarantees idle_s >= the endpoint's connect_s).
                stream = await self.bounded(
                    adapter.open(client, self.role, self.messages, self.max_tokens))
            except _Timeout as exc:
                return self.timed_out(att, exc.wall, first=False)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - classified below
                return self.failed(att, adapter, exc, first=False)
            await self.read(adapter, stream, att)
            return att
        finally:
            att.ended_at = time.time()
            await self.close(stream, client)

    async def read(self, adapter: Adapter, stream: Any, att: _Attempt) -> None:
        iterator = stream.__aiter__()
        while True:
            if self.owner.cancelled():
                raise asyncio.CancelledError()
            first = att.first_event_at > 0
            try:
                event = await self.bounded(self.next_event(iterator))
            except _Timeout as exc:
                self.timed_out(att, exc.wall, first=first)
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - classified below
                self.failed(att, adapter, exc, first=first)
                return
            if event is END:
                break
            if not first:
                att.first_event_at = time.time()
            adapter.feed(event, att.state)
            if att.state.bad:
                att.error, att.detail = "llm_bad_response", att.state.bad
                return
        self.ended(att)

    @staticmethod
    def ended(att: _Attempt) -> None:
        st = att.state
        if att.first_event_at <= 0:
            att.resend, att.detail = True, "stream ended before the first event"
        elif not st.finished:
            att.error, att.detail = "llm_stream_broken", "stream ended without a terminal event"
        elif st.finish_reason == "length":
            att.error, att.detail = "llm_length", "finish_reason=length"
        elif not st.text.strip():
            att.error, att.detail = "llm_empty", "stream finished with empty text"

    def timed_out(self, att: _Attempt, wall: bool, first: bool) -> _Attempt:
        if wall or self.wall_spent():
            att.error, att.detail = "llm_wall_timeout", f"wall_s={self.role.wall_s:g} exceeded"
        elif first:
            att.error, att.detail = "llm_idle_timeout", f"idle_s={self.role.idle_s:g} exceeded"
        else:
            att.resend, att.detail = True, "idle before the first event"
        return att

    def failed(self, att: _Attempt, adapter: Adapter, exc: BaseException, first: bool) -> _Attempt:
        kind = adapter.classify(exc)
        text = f"{type(exc).__name__}: {exc}"
        if kind.kind == "timeout":
            return self.timed_out(att, False, first)
        if self.wall_spent():
            att.error, att.detail = "llm_wall_timeout", text
        elif not first and kind.kind == "status":
            resend = kind.status == 429 or kind.status >= RESENDABLE_STATUS_MIN
            att.resend = resend
            att.error = "" if resend else "llm_http_error"
            att.detail = f"HTTP {kind.status}\n{text}"   # own line: survives scrubbing
        elif not first and kind.kind == "connection":
            att.resend, att.detail = True, text
        elif first and kind.kind in ("connection", "api", "status"):
            att.error, att.detail = "llm_stream_broken", text
        else:
            att.error, att.detail = "llm_bad_response", text
        return att

    @staticmethod
    async def close(stream: Any, client: Any) -> None:
        for target in (stream, client):
            closer = getattr(target, "close", None) if target is not None else None
            if closer is None:
                continue
            try:
                result = closer()
                if asyncio.iscoroutine(result):
                    await result
            except Exception:  # noqa: BLE001 - closing is best effort
                pass


class ModelClient:
    """Unified model client. Stateless between calls; safe to share.

    ``config`` supplies roles, endpoints and keys: normally the component's
    ``ComponentModelConfig``.  When omitted, the deprecated central root
    registry (``vizconfig.ModelRegistry``, ``VIZ_REGISTRY_PATH``) is used.
    """

    def __init__(self, *, log: CallLog | None = None,
                 cancel: Callable[[], bool] | None = None,
                 config: ModelSource | None = None) -> None:
        self._log = log
        self._cancel = cancel
        self.config: ModelSource = ModelRegistry if config is None else config

    # ── helpers used by _CallRun ────────────────────────────────────────────
    def cancelled(self) -> bool:
        if self._cancel is None:
            return False
        try:
            return bool(self._cancel())
        except Exception:  # noqa: BLE001 - a broken probe must not fail the call
            return False

    def check_cancel(self) -> None:
        if self.cancelled():
            raise asyncio.CancelledError()

    def write_log(self, row: Mapping[str, Any]) -> None:
        if self._log is None:
            return
        try:
            self._log.write(row)
        except Exception:  # noqa: BLE001 - telemetry never fails a call
            pass

    # ── public API ──────────────────────────────────────────────────────────
    def check(self, roles: Sequence[str]) -> None:
        """Startup validation of every role (and its endpoint); raises ModelConfigError.

        Key presence is not required here: a missing key surfaces per call as
        ``llm_config_missing`` (or ``no_key`` for decisions).
        """
        for name in roles:
            self.config.role(name)

    async def complete(self, role: str, messages: Sequence[Message], *,
                       tag: CallTag, max_tokens: int | None = None) -> ModelReply:
        cfg = self.config.role(role)
        if cfg.api == "decisions":
            raise ModelConfigError(f"role {role!r}: decisions roles go through decide()")
        tokens = cfg.max_tokens if max_tokens is None else max_tokens
        if isinstance(tokens, bool) or not isinstance(tokens, int) or tokens <= 0:
            raise ModelConfigError(f"role {role!r}: max_tokens must be an integer > 0")
        ep = self.config.endpoint(cfg.endpoint)
        return await _CallRun(self, cfg, ep, tag, messages, tokens).execute()

    def complete_sync(self, role: str, messages: Sequence[Message], *,
                      tag: CallTag, max_tokens: int | None = None) -> ModelReply:
        """Blocking wrapper around ``complete``.

        Without a running loop it uses ``asyncio.run``.  Called from inside a
        running loop it runs the call on a worker thread with its own loop and
        blocks the caller's loop until the reply arrives; async callers should
        ``await complete(...)`` instead.
        """
        def run() -> ModelReply:
            return asyncio.run(self.complete(role, messages, tag=tag, max_tokens=max_tokens))

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return run()
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(run).result()

    async def decide(self, role: str, body: Mapping[str, Any], *, tag: CallTag,
                     headers: Mapping[str, str] | None = None) -> DecisionReply:
        """POST one Jev decision; ``DecisionTransport`` retries it."""
        cfg = self.config.role(role)
        if cfg.api != "decisions":
            raise ModelConfigError(f"role {role!r}: decide() needs api 'decisions'")
        ep = self.config.endpoint(cfg.endpoint)
        self.check_cancel()
        key = self.config.api_key(ep.name)
        if not key:
            return DecisionReply(ok=False, error="no_key",
                                 detail=f"key variable {ep.api_key_env} is not set")
        wire = dict(body)
        wire["model"] = cfg.model
        sent = {"Content-Type": "application/json", "User-Agent": ep.user_agent}
        sent.update(dict(headers or {}))
        sent["Authorization"] = "Bearer " + key
        url = ep.base_url.rstrip("/") + "/decisions"
        t0 = time.monotonic()
        out = await asyncio.to_thread(DecisionTransport().post, url, wire, sent, cfg.wall_s)
        elapsed = int((time.monotonic() - t0) * 1000)
        reply = DecisionMapper.reply(out, elapsed, key)
        DecisionMapper.log(self, out, reply, (cfg, ep, tag))
        return reply


class DecisionMapper:
    """Maps a ``DecisionOutcome`` to the public reply and call-log rows."""

    @staticmethod
    def reply(out: DecisionOutcome, elapsed_ms: int, key: str) -> DecisionReply:
        detail = Redactor.scrub(out.detail, (key,))
        if out.kind == "ok":
            answers = (out.data or {}).get("answers")
            if isinstance(answers, Mapping):
                return DecisionReply(ok=True, answers=dict(answers), elapsed_ms=elapsed_ms)
            return DecisionReply(ok=False, error="bad_shape", detail="answers is not an object",
                                 elapsed_ms=elapsed_ms)
        if out.kind == "bad_shape":
            error = "bad_shape"
        elif out.kind in ("http", "exhausted") and out.status:
            error = f"http_{out.status}"
        else:
            error = "no_response"
            detail = Redactor.scrub(f"{out.exc_type}: {out.detail}", (key,))
        return DecisionReply(ok=False, error=error, detail=detail, elapsed_ms=elapsed_ms)

    @staticmethod
    def log(owner: ModelClient, out: DecisionOutcome, reply: DecisionReply,
            ctx: tuple[RoleConfig, EndpointConfig, CallTag]) -> None:
        cfg, ep, tag = ctx
        call_id = uuid.uuid4().hex
        last = len(out.attempts)
        for number, att in enumerate(out.attempts, start=1):
            status = att.status if number < last else (reply.error or "ok")
            owner.write_log({
                "call_id": call_id, "stage": tag.stage, "role": cfg.name,
                "endpoint": ep.name, "model": cfg.model, "sp_version": tag.sp_version,
                "attempt_of": tag.attempt_of, "attempt": number,
                "started_at": att.started_at, "first_event_at": 0.0,
                "ended_at": att.ended_at, "prompt_tokens": 0, "completion_tokens": 0,
                "reasoning_tokens": 0, "cached_tokens": 0, "finish_reason": "",
                "status": status,
            })


__all__ = ["ModelClient", "DecisionMapper"]
