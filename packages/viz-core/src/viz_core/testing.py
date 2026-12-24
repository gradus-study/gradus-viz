"""Test helpers shared by viz packages.

``FakeModelServer`` is an in-process HTTP server bound to 127.0.0.1 that plays
scripted replies: SSE streams for ``chat``/``responses``/``messages`` and plain
JSON for Jev decisions.  It never touches the network beyond loopback and
needs no keys.  Each incoming request consumes the next scripted ``FakeReply``.
"""
from __future__ import annotations

import collections
import json
import socket
import struct
import threading
import urllib.parse
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Mapping, Sequence

UNSCRIPTED_STATUS = 418


@dataclass(frozen=True)
class FakeReply:
    """One scripted HTTP reply.

    ``frames`` are raw SSE frames written in order (see ``sse``); ``body`` is a
    non-streaming body used when ``frames`` is empty.  Timing knobs:
    ``delay_s`` before the status line, ``gap_s`` between frames, and after
    ``stall_after`` frames a pause of ``stall_s``.  Connection knobs:
    ``hangup`` closes the socket without any response; ``reset_after`` frames
    aborts the connection with a TCP reset (after one ``gap_s``, so
    the client has read the earlier frames); ``end_after`` frames closes it
    cleanly (EOF) without sending the rest.
    """

    status: int = 200
    frames: tuple[str, ...] = ()
    body: bytes = b""
    content_type: str = "text/event-stream"
    delay_s: float = 0.0
    gap_s: float = 0.0
    stall_after: int = -1
    stall_s: float = 0.0
    hangup: bool = False
    reset_after: int = -1
    end_after: int = -1

    @staticmethod
    def sse(payloads: Sequence[Mapping[str, Any]], *, named: bool = False,
            done: bool = False) -> tuple[str, ...]:
        """SSE frames for ``payloads``; ``named`` adds ``event: <type>`` lines
        (responses / anthropic), ``done`` appends ``data: [DONE]`` (chat)."""
        frames = []
        for payload in payloads:
            data = "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"
            frames.append(f"event: {payload.get('type', '')}\n" + data if named else data)
        if done:
            frames.append("data: [DONE]\n\n")
        return tuple(frames)

    @classmethod
    def json(cls, status: int, doc: Any) -> "FakeReply":
        return cls(status=status, body=json.dumps(doc).encode("utf-8"),
                   content_type="application/json")


@dataclass(frozen=True)
class RecordedRequest:
    method: str
    path: str
    headers: Mapping[str, str]
    body: Any


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
        return

    def do_POST(self) -> None:  # noqa: N802 - stdlib naming
        fake: FakeModelServer = self.server.fake  # type: ignore[attr-defined]
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            body: Any = json.loads(raw.decode("utf-8")) if raw else None
        except ValueError:
            body = raw.decode("utf-8", "replace")
        reply = fake.record(RecordedRequest("POST", self.path, dict(self.headers.items()), body))
        fake.wait(reply.delay_s)
        if reply.hangup:
            self.close_connection = True
            self.connection.shutdown(socket.SHUT_RDWR)
            return
        self.send_response(reply.status)
        self.send_header("Content-Type", reply.content_type)
        if not reply.frames:
            self.send_header("Content-Length", str(len(reply.body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if not reply.frames:
            self.wfile.write(reply.body)
            return
        self.stream(fake, reply)

    def stream(self, fake: "FakeModelServer", reply: FakeReply) -> None:
        for index, frame in enumerate(reply.frames):
            if index == reply.reset_after:
                fake.wait(reply.gap_s)   # let the client read what was sent; a reset drops unread data
                self.reset()
                return
            if index == reply.end_after:
                return
            if index == reply.stall_after:
                fake.wait(reply.stall_s)
            elif index and reply.gap_s:
                fake.wait(reply.gap_s)
            try:
                self.wfile.write(frame.encode("utf-8"))
                self.wfile.flush()
            except OSError:
                return

    def reset(self) -> None:
        self.wfile.flush()
        self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        self.close_connection = True
        self.connection.close()


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False


class FakeModelServer:
    """Scripted loopback server. Use as a context manager."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queue: collections.deque[FakeReply] = collections.deque()
        self.requests: list[RecordedRequest] = []
        self._stop = threading.Event()
        self._server = _Server(("127.0.0.1", 0), _Handler)
        self._server.fake = self  # type: ignore[attr-defined]
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        kwargs={"poll_interval": 0.05}, daemon=True)

    @property
    def url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def registry_from_example(self, example: str | Path, target_dir: str | Path) -> Path:
        """Write ``<target_dir>/model.registry.json`` from a component's example
        file with every endpoint's ``base_url`` host replaced by this server
        (scheme and netloc swapped; path kept).  Returns the written path.

        Lets a component test its committed example end to end:
        ``ComponentModelConfig.load(<default dir>, <env var>)`` with the env
        variable pointing at ``target_dir``.
        """
        doc = json.loads(Path(example).read_text(encoding="utf-8"))
        own = urllib.parse.urlsplit(self.url)
        for endpoint in (doc.get("endpoints") or {}).values():
            parts = urllib.parse.urlsplit(str(endpoint.get("base_url") or ""))
            endpoint["base_url"] = urllib.parse.urlunsplit(
                (own.scheme, own.netloc, parts.path, parts.query, parts.fragment))
        out = Path(target_dir) / "model.registry.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        return out

    def push(self, *replies: FakeReply) -> None:
        with self._lock:
            self._queue.extend(replies)

    def record(self, request: RecordedRequest) -> FakeReply:
        with self._lock:
            self.requests.append(request)
            if self._queue:
                return self._queue.popleft()
        return FakeReply.json(UNSCRIPTED_STATUS, {"error": {"message": "no scripted reply"}})

    def wait(self, seconds: float) -> None:
        if seconds > 0:
            self._stop.wait(seconds)

    def start(self) -> "FakeModelServer":
        self._thread.start()
        return self

    def close(self) -> None:
        self._stop.set()
        self._server.shutdown()
        self._server.server_close()

    def __enter__(self) -> "FakeModelServer":
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.close()


__all__ = ["FakeModelServer", "FakeReply", "RecordedRequest"]
