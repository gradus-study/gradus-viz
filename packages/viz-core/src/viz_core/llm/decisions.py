"""Jev decision transport (OpenRouter ``POST /api/alpha/decisions``).

HTTP 429/5xx and "HTTP 200 whose body says rate limit" back off ``6*(n+1)`` s, any
other exception ``3*(n+1)`` s, at most ``MAX_ATTEMPTS`` tries.  The decision endpoint
returns one JSON document; it does not stream.  ``ModelClient.decide`` and the
``VizRouter`` entry points both call ``DecisionTransport.post``.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Mapping

RETRY_HTTP_CODES = (429, 500, 502, 503, 504)
MAX_ATTEMPTS = 4
RATE_LIMIT_STATUS = 429


@dataclass(frozen=True)
class DecisionAttempt:
    """One HTTP send. ``status`` is "ok", "retry" or the final failure kind."""

    started_at: float
    ended_at: float
    status: str


@dataclass(frozen=True)
class DecisionOutcome:
    """Result of ``DecisionTransport.post``.

    ``kind``: ``ok`` (``data`` holds the document with ``answers``),
    ``bad_shape`` (200 without ``answers``), ``http`` (non-retryable HTTP
    status), ``exhausted`` (retryable status or rate-limit body on every try),
    ``exception`` (transport/parse error on the last try).
    ``detail`` is raw diagnostic text for the caller to scrub; ``exc_type`` the
    exception class name for ``exception``.
    """

    kind: str
    data: Mapping[str, Any] | None = None
    status: int = 0
    detail: str = ""
    exc_type: str = ""
    attempts: tuple[DecisionAttempt, ...] = ()


class DecisionTransport:
    """Blocking urllib transport with the Jev backoff. Never raises."""

    # Tests may inject a sleeper here; otherwise ``time.sleep`` is looked up at
    # call time, so patching ``time.sleep`` keeps working as with the old jev.py.
    sleep: Callable[[float], None] | None = None

    def pause(self, seconds: float) -> None:
        (self.sleep or time.sleep)(seconds)

    def post(self, url: str, body: Mapping[str, Any], headers: Mapping[str, str],
             timeout: float) -> DecisionOutcome:
        try:
            req = self._request(url, body, headers)
        except Exception as exc:  # noqa: BLE001 - bad URL or unserialisable body: not retryable
            return DecisionOutcome(kind="exception", detail=str(exc), exc_type=type(exc).__name__)
        attempts: list[DecisionAttempt] = []
        last_status = 0
        for attempt in range(MAX_ATTEMPTS):
            started = time.time()
            step = self._send(req, timeout)
            kind, data, status, detail, exc_type = step
            retry = False
            if kind == "rate_limited" or (kind == "http" and status in RETRY_HTTP_CODES):
                last_status = status or RATE_LIMIT_STATUS
                retry = True
                self.pause(6 * (attempt + 1))
            elif kind == "exception" and attempt < MAX_ATTEMPTS - 1:
                retry = True
                self.pause(3 * (attempt + 1))
            if retry:
                attempts.append(DecisionAttempt(started, time.time(), "retry"))
                continue
            attempts.append(DecisionAttempt(started, time.time(), kind))
            return DecisionOutcome(kind=kind, data=data, status=status, detail=detail,
                                   exc_type=exc_type, attempts=tuple(attempts))
        return DecisionOutcome(kind="exhausted", status=last_status,
                               detail="retries exhausted", attempts=tuple(attempts))

    @staticmethod
    def _request(url: str, body: Mapping[str, Any],
                 headers: Mapping[str, str]) -> urllib.request.Request:
        """Serialise the body and build the request (raises on a bad URL/body)."""
        payload = json.dumps(dict(body), ensure_ascii=False).encode("utf-8")
        return urllib.request.Request(url, data=payload, headers=dict(headers), method="POST")

    @staticmethod
    def _send(req: urllib.request.Request, timeout: float) -> tuple[str, Any, int, str, str]:
        """One try → ``(kind, data, status, detail, exc_type)``."""
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return "http", None, int(getattr(exc, "code", 0) or 0), "", type(exc).__name__
        except Exception as exc:  # noqa: BLE001 - every transport/parse error is a retryable exception
            return "exception", None, 0, str(exc), type(exc).__name__
        if isinstance(data, dict) and "answers" in data:
            return "ok", data, 200, "", ""
        blob = str(data)[:200]
        if "rate limit" in blob.lower():
            return "rate_limited", None, RATE_LIMIT_STATUS, blob, ""
        return "bad_shape", None, 200, blob, ""
