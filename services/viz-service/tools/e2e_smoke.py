#!/usr/bin/env python
"""Real end-to-end smoke of viz-service behind a stand-in for the main application's proxy.

What it does (all on loopback, nothing is deployed or pushed):

1. starts ``viz_service.main:api`` under uvicorn (fake service token, temporary artifact and public
   roots, viz-static public files exported with ``python -m viz_static.publish``);
2. starts a proxy stand-in: ``GET /host/<id>`` (page with a sandboxed iframe, no allow-same-origin),
   ``GET /viz/artifacts/<id>/files/<path>`` and ``GET /viz-public/<path>`` forwarded to the service
   with the token, status and headers passed back unchanged;
3. submits a batch (diagram, chart), a second batch (mindmap attempt) and a diagram that is
   cancelled while pending; polls every 5 s and records the wall time of every item;
4. opens every ready artifact through the proxy in one Playwright Chromium and records requests,
   CSP violations, console errors and a render criterion, with screenshots;
5. writes ``results.json``, screenshots and a filtered service log into ``--out``.

Model keys are read from the environment only (load them beforehand, e.g. ``set -a; . ./.env; set +a``);
no environment value is ever printed or written.  Not collected by default pytest (see
``tests/test_e2e_smoke.py``, which needs ``VIZ_E2E=1``).
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import MappingProxyType
from typing import Any
from urllib.parse import urlparse

LOOPBACK = "127.0.0.1"
FAKE_TOKEN = "e2e-" + uuid.uuid4().hex
KEY_VARS = ("OPENROUTER_API_KEY", "DEEPSEEK_API_KEY", "GEMINI_API_KEY")
POLL_S = 5.0
HOP = frozenset(("connection", "keep-alive", "transfer-encoding", "content-length",
                 "content-encoding", "server", "date"))


@dataclass(frozen=True)
class SmokeSettings:
    """Everything the script takes from its arguments and the environment."""
    out: Path
    total_timeout_s: float
    pending_timeout_s: float
    cancel_after_s: float
    skip_cancel: bool
    max_retries: int
    secrets: tuple[str, ...] = field(default=(), repr=False)
    base_env: Any = field(default=None, repr=False)

    @classmethod
    def from_args(cls, argv: list[str]) -> "SmokeSettings":
        p = argparse.ArgumentParser(
            description="Real end-to-end smoke: viz-service + DeepTutor proxy stand-in + sandboxed "
                        "iframe + Chromium. Needs a model key in the environment "
                        "(%s); values are never printed." % ", ".join(KEY_VARS))
        p.add_argument("--out", required=True, help="output directory (results.json, screenshots, log)")
        p.add_argument("--total-timeout", type=float, default=40 * 60,
                       help="whole-script timeout in seconds (default 2400)")
        p.add_argument("--pending-timeout", type=float, default=None,
                       help="VIZ_PENDING_TIMEOUT_S for the service (default: the service default, 600)")
        p.add_argument("--cancel-after", type=float, default=1.0,
                       help="seconds the cancelled diagram stays pending before cancel (default 1)")
        p.add_argument("--max-retries", type=int, default=0,
                       help="opt-in: resubmit the SAME input of a diagram that has no ready "
                            "attempt yet, up to N times (default 0); failed attempts stay in the verdicts")
        p.add_argument("--skip-cancel", action="store_true", help="skip the cancel scenario")
        a = p.parse_args(argv)
        if not any(os.environ.get(k) for k in KEY_VARS):
            sys.stderr.write("error: no model key in the environment; set one of %s "
                             "(e.g. `set -a; . ./.env; set +a`)\n" % ", ".join(KEY_VARS))
            raise SystemExit(2)
        secrets = tuple(v for k, v in os.environ.items()
                        if len(v) >= 6 and re.search(r"KEY|TOKEN|SECRET|PASSWORD", k))
        pending = a.pending_timeout if a.pending_timeout else float(
            os.environ.get("VIZ_PENDING_TIMEOUT_S") or 600.0)
        return cls(Path(a.out).resolve(), a.total_timeout, pending, a.cancel_after,
                   a.skip_cancel, a.max_retries, secrets + (FAKE_TOKEN,), dict(os.environ))


class LogFilter:
    """Masks token- and key-like values before anything is written to disk."""
    PATTERNS = (re.compile(r"sk-[A-Za-z0-9_\-]{8,}"), re.compile(r"Bearer\s+\S+"),
                re.compile(r"AIza[0-9A-Za-z_\-]{20,}"),
                re.compile(r"(?i)(api[_-]?key|token|secret|authorization)([\"']?\s*[:=]\s*[\"']?)[^\s\"',}]+"))

    def __init__(self, secrets: tuple[str, ...]) -> None:
        self._secrets = secrets

    def clean(self, text: str) -> str:
        for s in self._secrets:
            text = text.replace(s, "<redacted>")
        text = self.PATTERNS[0].sub("<redacted>", text)
        text = self.PATTERNS[1].sub("Bearer <redacted>", text)
        text = self.PATTERNS[2].sub("<redacted>", text)
        return self.PATTERNS[3].sub(lambda m: m.group(1) + m.group(2) + "<redacted>", text)

    def clean_obj(self, value: Any) -> Any:
        """Filter every string (keys and values) of a JSON-like structure; never run ``clean`` on
        serialized JSON (its patterns can eat quotes and commas).  Other leaves pass through."""
        if isinstance(value, str):
            return self.clean(value)
        if isinstance(value, dict):
            return {self.clean(str(k)): self.clean_obj(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.clean_obj(v) for v in value]
        if value is None or isinstance(value, (bool, int, float)):
            return value
        return self.clean(str(value))


def free_port() -> int:
    with socket.socket() as s:
        s.bind((LOOPBACK, 0))
        return s.getsockname()[1]


def http_json(method: str, url: str, body: Any = None, timeout: float = 30.0
              ) -> tuple[int, Any]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": "Bearer " + FAKE_TOKEN, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"raw": raw[:300].decode("utf-8", "replace")}


# --------------------------------------------------------------------------- process tree

def _proc_table() -> dict[int, tuple[int, str, str]]:
    """pid -> (ppid, start time ticks, state) from /proc (no pgrep)."""
    table: dict[int, tuple[int, str, str]] = {}
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            raw = Path("/proc/%s/stat" % d).read_text()
        except OSError:
            continue
        rest = raw[raw.rindex(")") + 2:].split()
        table[int(d)] = (int(rest[1]), rest[19], rest[0])
    return table


def descendants(root: int) -> dict[int, tuple[str, str]]:
    """pid -> (start ticks, name) of every descendant of ``root``."""
    table = _proc_table()
    found: dict[int, tuple[str, str]] = {}
    frontier = [root]
    while frontier:
        parent = frontier.pop()
        for pid, (ppid, start, _state) in table.items():
            if ppid == parent and pid not in found:
                try:
                    name = Path("/proc/%d/comm" % pid).read_text().strip()
                except OSError:
                    name = "?"
                found[pid] = (start, name)
                frontier.append(pid)
    return found


def alive(pid: int, start: str) -> bool:
    """Same process (pid + start time) still running; a zombie counts as gone."""
    entry = _proc_table().get(pid)
    return entry is not None and entry[1] == start and entry[2] != "Z"


def _kill(pid: int, sig: int) -> None:
    try:
        os.kill(pid, sig)
    except OSError:
        pass


def reap_tree(snapshot: dict[int, tuple[str, str]], grace_s: float) -> None:
    """SIGTERM every process of the snapshot, SIGKILL the survivors after ``grace_s``."""
    for pid in snapshot:
        _kill(pid, signal.SIGTERM)
    end = time.time() + grace_s
    while time.time() < end and any(alive(p, v[0]) for p, v in snapshot.items()):
        time.sleep(0.2)
    for pid, (start, _name) in snapshot.items():
        if alive(pid, start):
            _kill(pid, signal.SIGKILL)


def reap_recorded(seen: dict[int, tuple[str, str]], grace_s: float) -> None:
    """Kill every recorded process still alive (same pid + start time) and its process group,
    except our own group; covers render groups that outlived a dead uvicorn."""
    live = {p: v for p, v in seen.items() if alive(p, v[0])}
    groups = set()
    for pid in live:
        try:
            groups.add(os.getpgid(pid))
        except OSError:
            pass
    groups.discard(os.getpgrp())
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for pgid in groups:
            try:
                os.killpg(pgid, sig)
            except OSError:
                pass
        if sig == signal.SIGTERM:
            reap_tree(live, grace_s)


class Aborted(BaseException):
    """Total timeout or a termination signal; cleanup runs in ``finally`` blocks."""

    def __init__(self, signum: int) -> None:
        super().__init__(signal.Signals(signum).name)
        self.signum = signum


# --------------------------------------------------------------------------- proxy stand-in

HOST_PAGE = ("<!doctype html><meta charset=utf-8><title>host %(id)s</title>"
             "<body style='margin:0;background:#222222'>"
             "<iframe id=viz sandbox=\"allow-scripts\" "
             "src=\"/viz/artifacts/%(id)s/files/index.html\" "
             "style='width:1280px;height:760px;border:0'></iframe></body>")


class ProxyServer:
    """Main-application proxy stand-in on its own loopback port."""

    def __init__(self, token: str) -> None:
        self.service_base = ""  # set once the service object exists
        self.port = free_port()
        self.origin = "http://%s:%d" % (LOOPBACK, self.port)
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:
                pass

            def do_GET(self) -> None:  # noqa: N802
                path = self.path
                if path.startswith("/host/"):
                    page = (HOST_PAGE % {"id": path[len("/host/"):].split("?")[0]}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(page)))
                    self.end_headers()
                    self.wfile.write(page)
                    return
                if path.startswith("/viz/"):
                    target = outer.service_base + path[len("/viz"):]
                elif path.startswith("/viz-public/"):
                    target = outer.service_base + path
                else:
                    self.send_error(404)
                    return
                outer.forward(self, target)

        self._server = ThreadingHTTPServer((LOOPBACK, self.port), Handler)
        self._token = token
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def forward(self, h: BaseHTTPRequestHandler, target: str) -> None:
        req = urllib.request.Request(target, headers={"Authorization": "Bearer " + self._token})
        try:
            resp = urllib.request.urlopen(req, timeout=60)
            status, headers, body = resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as e:
            status, headers, body = e.code, e.headers, e.read()
        h.send_response(status)
        for k, v in headers.items():
            if k.lower() not in HOP:
                h.send_header(k, v)
        h.send_header("Content-Length", str(len(body)))
        h.end_headers()
        h.wfile.write(body)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        if self._thread.is_alive():  # shutdown() would block forever if serve_forever never ran
            self._server.shutdown()
        self._server.server_close()


# --------------------------------------------------------------------------- service

class ServiceProcess:
    """viz-service under uvicorn; log lines are filtered before they reach the disk."""

    def __init__(self, cfg: SmokeSettings, work: Path, proxy_origin: str) -> None:
        self.port = free_port()
        self.base = "http://%s:%d" % (LOOPBACK, self.port)
        self.artifact_root = work / "artifacts"
        self.public_root = work / "public"
        self._cfg = cfg
        self.log_path = cfg.out / "viz-service.log"
        env = dict(cfg.base_env)
        env.update({"VIZ_SERVICE_TOKEN": FAKE_TOKEN, "VIZ_ARTIFACT_ROOT": str(self.artifact_root),
                    "VIZ_PUBLIC_ROOT": str(self.public_root), "VIZ_FRAME_ANCESTORS": proxy_origin,
                    "VIZ_WORKDIR": str(work / "jobs"),
                    "VIZ_PENDING_TIMEOUT_S": str(cfg.pending_timeout_s)})
        self._env = env
        self.proc: subprocess.Popen[bytes] | None = None
        self._filter = LogFilter(cfg.secrets)

    def export_public(self) -> str:
        target = self.public_root / "vizstatic"
        target.mkdir(parents=True, exist_ok=True)
        done = subprocess.run([sys.executable, "-m", "viz_static.publish", str(target)],
                              env=self._env, capture_output=True, text=True, timeout=300)
        text = self._filter.clean(done.stdout + done.stderr)
        (self._cfg.out / "publish.log").write_text(text)
        if done.returncode != 0:
            raise RuntimeError("viz_static.publish failed rc=%d: %s" % (done.returncode, text[-300:]))
        return text.strip()[-200:]

    def start(self) -> None:
        self.artifact_root.mkdir(parents=True, exist_ok=True)
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "viz_service.main:api", "--host", LOOPBACK,
             "--port", str(self.port), "--log-level", "info"], env=self._env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
        threading.Thread(target=self._pump, daemon=True).start()
        deadline = time.time() + 90
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError("viz-service exited early rc=%s (see viz-service.log)" % self.proc.returncode)
            try:
                status, _ = http_json("GET", self.base + "/health", timeout=3)
                if status == 200:
                    return
            except OSError:
                time.sleep(0.5)
        raise RuntimeError("viz-service did not become healthy in 90 s")

    def _pump(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        with open(self.log_path, "w", encoding="utf-8") as fh:
            for raw in iter(self.proc.stdout.readline, b""):
                fh.write(self._filter.clean(raw.decode("utf-8", "replace")))
                fh.flush()

    def _signal_group(self, sig: int) -> None:
        try:
            os.killpg(self.proc.pid, sig)  # own session: pgid == pid
        except OSError:
            pass

    def stop(self) -> None:
        """SIGTERM the whole tree (group + /proc snapshot), SIGKILL what is left after 10 s."""
        if self.proc is None:
            return
        snapshot = descendants(self.proc.pid) if self.proc.poll() is None else {}
        self._signal_group(signal.SIGTERM)
        for pid in snapshot:
            _kill(pid, signal.SIGTERM)
        end = time.time() + 10
        while time.time() < end and (self.proc.poll() is None or any(
                alive(p, v[0]) for p, v in snapshot.items())):
            time.sleep(0.2)
        self._signal_group(signal.SIGKILL)
        for pid, (start, _name) in snapshot.items():
            if alive(pid, start):
                _kill(pid, signal.SIGKILL)
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass


# --------------------------------------------------------------------------- scenarios

CANCEL_ITEM = MappingProxyType({
    "what": "并联电路图：6 V 电源，R1=3 Ω 与 R2=6 Ω 并联，标出各支路电流方向",
    "facts": "电源电压 6 V；R1=3 Ω，R2=6 Ω，并联；R1 支路 2 A，R2 支路 1 A，干路 3 A。",
})
DIAGRAM_ITEM = MappingProxyType({"what": "串联电路图：12 V 电源，R1=4 Ω 与 R2=8 Ω 串联，标出电流方向",
                "facts": "电源电压 12 V；R1=4 Ω，R2=8 Ω，串联；总电阻 12 Ω；电流 I=1 A，从电源正极经 R1、R2 回到负极。"})
CHART_ITEM = MappingProxyType({"what": "y=x² 在 [-3,3] 上的曲线",
              "facts": "函数 y=x²；横轴 x 取值 -3 到 3，纵轴 y；顶点 (0,0)，x=±3 时 y=9；图像关于 y 轴对称。"})
MINDMAP_ITEM = MappingProxyType({"what": "以“光合作用”为中心的思维导图，列出光反应与暗反应两个分支",
                "facts": ("光合作用分为光反应与暗反应。光反应：场所类囊体薄膜，需要光，产物 ATP、NADPH 和 O2。"
                          "暗反应（卡尔文循环）：场所叶绿体基质，固定 CO2，利用 ATP 与 NADPH 生成糖类。")})


@dataclass
class ItemRun:
    label: str
    key: str
    artifact_id: str
    category: str
    accepted_at: float
    accepted_status: str = ""
    final_status: str = ""
    error: Any = None
    wall_s: float | None = None
    state: dict[str, Any] = field(default_factory=dict)
    browser: dict[str, Any] = field(default_factory=dict)


def make_batch(items: list[tuple[str, str, dict[str, Any]]]) -> tuple[dict[str, Any], list[ItemRun]]:
    runs, body_items = [], []
    for label, category, payload in items:
        aid = uuid.uuid4().hex
        body_items.append({"key": label, "artifact_id": aid, "category": category, **payload})
        runs.append(ItemRun(label, label, aid, category, 0.0))
    return {"idempotency_key": uuid.uuid4().hex, "session_id": "e2e", "turn_id": "t1",
            "items": body_items}, runs


class Smoke:
    def __init__(self, cfg: SmokeSettings) -> None:
        self.cfg = cfg
        self.deadline = time.time() + cfg.total_timeout_s
        self.results: dict[str, Any] = {"items": [], "notes": [], "aborted": None}
        self.svc: ServiceProcess | None = None
        self.proxy: ProxyServer | None = None
        self.runs: list[ItemRun] = []
        self.work: Path | None = None
        self.seen: dict[int, tuple[str, str]] = {}  # every descendant of the service ever seen
        self._filter = LogFilter(cfg.secrets)

    def track(self) -> None:
        """Record the service's descendants (pid -> start time, name); used by the final sweep."""
        if self.svc is not None and self.svc.proc is not None and self.svc.proc.poll() is None:
            self.seen.update(descendants(self.svc.proc.pid))

    # -- results ---------------------------------------------------------------
    def flush(self) -> None:
        """Write results.json (filtered, atomically); called after every step so a crash keeps timings."""
        self.results["items"] = [_item_json(r) for r in self.runs]
        self.results["elapsed_budget_s"] = self.cfg.total_timeout_s
        self.results["kinds"] = Verdicts.kind_table(self.results["items"])
        self.results["verdicts"] = Verdicts.compute(self.results)
        self.results["all_ok"] = all(v["ok"] is True for v in self.results["verdicts"]) \
            and not self.results["aborted"]
        text = json.dumps(self._filter.clean_obj(self.results), ensure_ascii=False, indent=2)
        tmp = self.cfg.out / "results.json.tmp"
        tmp.write_text(text)
        tmp.replace(self.cfg.out / "results.json")

    # -- batches ---------------------------------------------------------------
    def submit(self, items: list[tuple[str, str, dict[str, Any]]]) -> list[ItemRun]:
        body, runs = make_batch(items)
        t0 = time.time()
        status, resp = http_json("POST", self.svc.base + "/render/batch", body)
        for run in runs:
            run.accepted_at = t0
        self.runs += runs
        if status not in (200, 202):
            for run in runs:
                run.accepted_status = "http_%d" % status
                run.final_status = "failed"
                run.error = resp
            return runs
        for run, view in zip(runs, resp["items"]):
            run.accepted_status = view["status"]
            run.error = view.get("error")
        return runs

    @staticmethod
    def _last_failed(runs: list[ItemRun]) -> list[ItemRun]:
        """The diagram kind when it has no ready run yet (one representative failed run)."""
        kinds = {r.label.split("_")[0] for r in runs if r.final_status == "ready"}
        out: dict[str, ItemRun] = {}
        for r in runs:
            kind = r.label.split("_")[0]
            if kind == "diagram" and kind not in kinds:
                out[kind] = r
        return list(out.values())

    def poll(self, runs: list[ItemRun]) -> None:
        limit = time.time() + self.cfg.pending_timeout_s + 60
        waiting = [r for r in runs if r.accepted_status == "pending"]
        for r in runs:
            if r not in waiting and not r.final_status:
                r.final_status = r.accepted_status
                r.wall_s = 0.0
        while waiting and time.time() < min(limit, self.deadline):
            self.track()
            for r in list(waiting):
                st, view = http_json("GET", "%s/artifacts/%s" % (self.svc.base, r.artifact_id))
                if st == 200 and view["status"] in ("ready", "failed"):
                    r.final_status, r.error, r.state = view["status"], view.get("error"), view
                    r.wall_s = round(time.time() - r.accepted_at, 1)
                    waiting.remove(r)
                    self.flush()
            if waiting:
                time.sleep(POLL_S)
        for r in waiting:
            r.final_status, r.error = "poll_timeout", {"code": "poll_timeout", "message": "no terminal state"}
            r.wall_s = round(time.time() - r.accepted_at, 1)
        self.flush()

    def record_state(self) -> None:
        for r in self.runs:
            if r.final_status == "ready" and not r.state:
                _, r.state = http_json("GET", "%s/artifacts/%s" % (self.svc.base, r.artifact_id))

    # -- cancel ----------------------------------------------------------------
    def cancel_scenario(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        r = self.submit([("cancel_diagram", "diagram", CANCEL_ITEM)])[0]
        self.runs.remove(r)  # not a verdict item
        out["accepted"] = r.accepted_status
        time.sleep(self.cfg.cancel_after_s)
        self.track()
        _, view = http_json("GET", "%s/artifacts/%s" % (self.svc.base, r.artifact_id))
        out["status_before_cancel"] = view.get("status") if isinstance(view, dict) else None
        code, resp = http_json("POST", "%s/artifacts/%s/cancel" % (self.svc.base, r.artifact_id))
        out["cancel_http"], out["cancel_response"] = code, resp
        _, final = http_json("GET", "%s/artifacts/%s" % (self.svc.base, r.artifact_id))
        out["final_state"] = final
        out["PASS_status_failed_cancelled"] = bool(
            code == 200 and isinstance(resp, dict) and resp.get("status") == "failed"
            and (resp.get("error") or {}).get("code") == "cancelled"
            and isinstance(final, dict) and final.get("status") == "failed"
            and (final.get("error") or {}).get("code") == "cancelled")
        return out

    # -- main flow -------------------------------------------------------------
    def run(self) -> int:
        cfg = self.cfg
        cfg.out.mkdir(parents=True, exist_ok=True)
        (cfg.out / "screenshots").mkdir(exist_ok=True)
        self.work = Path(tempfile.mkdtemp(prefix="viz-e2e-", dir=str(cfg.out)))
        try:
            self._steps()
            self._print_summary()
            return 0 if self.results["all_ok"] else 1
        except Aborted as exc:
            self.results["aborted"] = "%s (signal %d)" % (exc, exc.signum)
            raise
        finally:
            self._cleanup()

    def _steps(self) -> None:
        cfg = self.cfg
        self.proxy = ProxyServer(FAKE_TOKEN)
        self.svc = ServiceProcess(cfg, self.work, self.proxy.origin)
        self.proxy.service_base = self.svc.base
        self.proxy.start()
        self.results["public_export_tail"] = self.svc.export_public()
        self.svc.start()
        self.results["service"] = {"base": self.svc.base, "proxy": self.proxy.origin,
                                   "pending_timeout_s": cfg.pending_timeout_s}
        _, caps = http_json("GET", self.svc.base + "/capabilities")
        self.results["capabilities"] = {
            "catalog_version": caps.get("catalog_version"),
            "categories": [[c["category"], c["channel"], c.get("template", "")] for c in caps["categories"]]}
        self.poll(self.submit([("diagram", "diagram", DIAGRAM_ITEM), ("chart", "chart", CHART_ITEM)]))
        self.poll(self.submit([("mindmap", "diagram", MINDMAP_ITEM)]))
        self._retries()
        self.record_state()
        self.flush()
        self.browse()
        if not cfg.skip_cancel:
            self.results["cancel"] = self.cancel_scenario()
        self.flush()

    def _print_summary(self) -> None:
        for kind, row in self.results["kinds"].items():
            line = "%-8s attempts=%d failures=%d %s" % (kind, row["attempts"], row["failures"],
                                                       "; ".join(row["failure_reasons"])[:300])
            print(self._filter.clean(line.replace("\n", " ")))
        for v in self.results["verdicts"]:
            if v["ok"] is not True:
                print("FAIL %s [%s]" % (v["check"], v["item"]))

    def _retries(self) -> None:
        for attempt in range(1, self.cfg.max_retries + 1):
            retry = [(r.label.split("_")[0] + "_retry%d" % attempt, r.category, DIAGRAM_ITEM)
                     for r in self._last_failed(self.runs)]
            if not retry:
                break
            self.results["notes"].append("retry %d after failure: %s" % (
                attempt, ", ".join(x[0] for x in retry)))
            self.poll(self.submit(retry))

    def _cleanup(self) -> None:
        """Runs on every exit path: partial results, then the whole process tree, then the temp dir."""
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGALRM):
            signal.signal(sig, signal.SIG_IGN)
        steps = (self.flush, self.track,
                 lambda: self.svc and self.svc.stop(),
                 lambda: self.proxy and self.proxy.stop(),
                 lambda: reap_recorded(self.seen, 5.0),
                 lambda: reap_tree(descendants(os.getpid()), 5.0),
                 lambda: shutil.rmtree(self.work, ignore_errors=True))
        for step in steps:
            try:
                step()
            except Exception as exc:  # noqa: BLE001 - every cleanup step must run
                sys.stderr.write("cleanup step failed: %s\n" % type(exc).__name__)

    def browse(self) -> None:
        ready = [r for r in self.runs if r.final_status == "ready"]
        if not ready:
            return
        from playwright.sync_api import sync_playwright  # noqa: PLC0415
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--no-sandbox"])
            try:
                inspector = ArtifactInspector(browser, self.proxy.origin, self.cfg.out / "screenshots")
                for r in ready:
                    self.track()
                    r.browser = inspector.inspect(r)
                    self.flush()
                self.results["csp_control"] = inspector.csp_control(ready[0])
            finally:
                browser.close()


def _item_json(r: ItemRun) -> dict[str, Any]:
    return {"label": r.label, "category": r.category, "artifact_id": r.artifact_id,
            "accepted_status": r.accepted_status, "final_status": r.final_status,
            "error": r.error, "wall_s": r.wall_s, "state": r.state, "browser": r.browser}


# --------------------------------------------------------------------------- verdicts

KINDS = ("diagram", "chart", "mindmap")
BROWSER_CHECKS = (
    ("iframe_loaded", lambda b: b.get("iframe_loaded") is True),
    ("sandbox_opaque_origin", lambda b: b.get("window_origin") == "null"),
    ("no_external_requests", lambda b: bool(b.get("requests")) and not b.get("external_requests")),
    ("file_proxy_no_errors", lambda b: not b.get("bad_responses")),
    ("no_csp_violations", lambda b: not b.get("csp_violations") and not b.get("csp_console_errors")),
    ("no_console_errors", lambda b: not b.get("console_errors")),
    ("render_criteria", lambda b: b.get("render_ok") is True),
)


class Verdicts:
    """PASS/FAIL per check; an item list entry is ``{check, item, ok, detail}``."""

    @staticmethod
    def _row(check: str, item: str, ok: Any, detail: Any = "") -> dict[str, Any]:
        return {"check": check, "item": item, "ok": ok, "detail": detail}

    @staticmethod
    def _reason(item: dict[str, Any]) -> str:
        err = item.get("error") or {}
        return ("%s: %s" % (err.get("code"), str(err.get("message"))[:200])) if err else item["final_status"]

    @classmethod
    def kind_table(cls, items: list[dict[str, Any]]) -> dict[str, Any]:
        """Per kind: attempts, failures and the failure reasons (a later retry never hides them)."""
        table: dict[str, Any] = {}
        for kind in KINDS:
            mine = [i for i in items if i["label"].split("_")[0] == kind]
            failed = [i for i in mine if i["final_status"] != "ready"]
            table[kind] = {"attempts": len(mine), "failures": len(failed),
                           "failure_reasons": [cls._reason(i) for i in failed]}
        return table

    @classmethod
    def _kind_rows(cls, kind: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        table = cls.kind_table(items)[kind]
        rows = [cls._row("no_failed_attempts", kind, table["failures"] == 0 and table["attempts"] > 0,
                         table)]
        return rows + cls._ready_rows(kind, items)

    @classmethod
    def _ready_rows(cls, kind: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        ready = [i for i in items if i["final_status"] == "ready"]
        if not ready:
            last = items[-1] if items else {}
            return [cls._row("rendered", kind, False, last.get("error") or "not submitted")]
        item = ready[-1]
        rows = [cls._row("rendered", kind, True, item["label"])]
        st = item.get("state") or {}
        rows.append(cls._row("published", item["label"], bool(
            st.get("entry_url") == "index.html" and st.get("media_type")
            and (st.get("gate") or {}).get("ok") is True), {
                k: st.get(k) for k in ("entry_url", "media_type", "gate")}))
        browser = item.get("browser") or {}
        for name, test in BROWSER_CHECKS:
            rows.append(cls._row(name, item["label"], bool(browser) and bool(test(browser)), {
                "iframe_loaded": browser.get("iframe_loaded"), "window_origin": browser.get("window_origin"),
                "external": browser.get("external_requests"), "csp": browser.get("csp_violations"),
                "console": browser.get("console_errors"), "bad": browser.get("bad_responses")}
                if not (bool(browser) and bool(test(browser))) else ""))
        if kind == "diagram":
            vis = browser.get("diagram_visibility") or {}
            rows.append(cls._row("diagram_visible_on_dark_host", item["label"], vis.get("ok") is True, vis))
        return rows

    @classmethod
    def compute(cls, results: dict[str, Any]) -> list[dict[str, Any]]:
        items = results.get("items") or []
        rows = [cls._row("accepted", i["label"], i["accepted_status"] == "pending", i["accepted_status"])
                for i in items]
        for kind in KINDS:
            rows += cls._kind_rows(kind, [i for i in items if i["label"].split("_")[0] == kind])
        ctl = results.get("csp_control")
        if ctl is not None or any(i["final_status"] == "ready" for i in items):
            rows.append(cls._row("csp_listener_positive_control", "control",
                                 bool(ctl and ctl.get("caught")), ctl))
        cancel = results.get("cancel")
        if cancel is not None:
            rows.append(cls._row("cancel_failed_cancelled", "cancel_diagram",
                                 cancel.get("PASS_status_failed_cancelled") is True,
                                 cancel.get("cancel_response")))
        return rows


# --------------------------------------------------------------------------- browser checks

INIT_SCRIPT = """
(() => {
  window.__csp = [];
  document.addEventListener('securitypolicyviolation', e => {
    window.__csp.push({directive: e.violatedDirective, blocked: e.blockedURI, doc: location.href.slice(0, 120)});
  }, true);
})();
"""

CRITERIA_JS = """
() => {
  const out = {svgs: 0, svg_nonempty: 0, main_svg: 0, canvases: 0, markmap_nodes: 0, title: document.title,
               body_text_len: (document.body ? document.body.innerText.length : 0)};
  for (const s of document.querySelectorAll('svg')) {
    out.svgs++;
    if (s.querySelectorAll('path,rect,circle,line,text,polygon,ellipse,g').length > 2) out.svg_nonempty++;
  }
  out.svg_shapes = document.querySelectorAll(
    'svg path, svg rect, svg circle, svg ellipse, svg line, svg polyline, svg polygon').length;
  out.main_svg = document.querySelectorAll('.main-svg').length;
  out.canvases = document.querySelectorAll('canvas').length;
  out.markmap_nodes = document.querySelectorAll('svg g.markmap-node, svg .markmap-node').length;
  const imgs = [...document.querySelectorAll('img')];
  out.imgs = imgs.length;
  out.imgs_loaded = imgs.filter(i => i.complete && i.naturalWidth > 0).length;
  out.img_srcs = imgs.map(i => i.currentSrc);
  out.plotly = typeof window.Plotly !== 'undefined';
  return out;
}
"""

CONTROL_JS = """
() => {
  const s = document.createElement('script');
  s.src = 'http://csp-control.invalid/blocked.js';
  document.head.appendChild(s);
}
"""

HOST_BG = (0x22, 0x22, 0x22)  # the stand-in host page's dark background (see HOST_PAGE)
MIN_CONTRAST = 3.0  # WCAG 2.x minimum for non-text graphical objects
# At least 0.1% of the iframe pixels (about 970 of 1280x760) must reach the contrast: a drawing with a
# few labelled strokes qualifies, an invisible one (anti-aliasing noise only) does not.
MIN_VISIBLE_FRACTION = 0.001
SHAPE_TAGS = frozenset(("path", "rect", "circle", "ellipse", "line", "polyline", "polygon"))


def _number(text: str) -> float:
    match = re.match(r"\s*([0-9.]+)", text or "")
    return float(match.group(1)) if match else 0.0


def svg_report(data: bytes) -> dict[str, Any]:
    """Drawable-content check of an SVG: non-empty size (viewBox, else width/height) and >= 1 shape."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        return {"ok": False, "error": "parse: %s" % exc}
    box = root.get("viewBox", "").replace(",", " ").split()
    width, height = (_number(box[2]), _number(box[3])) if len(box) == 4 else (
        _number(root.get("width", "")), _number(root.get("height", "")))
    tags = [e.tag.rsplit("}", 1)[-1] for e in root.iter()]
    shapes = sum(1 for t in tags if t in SHAPE_TAGS)
    return {"ok": width > 0 and height > 0 and shapes >= 1, "width": width, "height": height,
            "shapes": shapes, "texts": tags.count("text"), "bytes": len(data)}


def _linear(channel: int) -> float:
    c = channel / 255.0
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def _luminance(rgb: tuple[int, ...]) -> float:
    return 0.2126 * _linear(rgb[0]) + 0.7152 * _linear(rgb[1]) + 0.0722 * _linear(rgb[2])


def contrast_fraction(png: bytes, background: tuple[int, int, int], min_ratio: float) -> float:
    """Fraction of pixels whose WCAG contrast ratio against ``background`` is >= ``min_ratio``."""
    from PIL import Image  # noqa: PLC0415
    img = Image.open(io.BytesIO(png)).convert("RGB")
    total = img.width * img.height
    lb = _luminance(background)
    hit = 0
    for count, colour in img.getcolors(total) or []:
        lc = _luminance(colour)
        if (max(lb, lc) + 0.05) / (min(lb, lc) + 0.05) >= min_ratio:
            hit += count
    return hit / total


def request_allowed(url: str, origin: str) -> bool:
    """Only the proxy origin (same scheme, host and port), data:/about:, and blob: of an opaque or proxy origin."""
    if url.startswith(("data:", "about:")):
        return True
    if url.startswith("blob:"):
        return url.startswith("blob:null/") or url.startswith("blob:%s/" % origin)
    got, want = urlparse(url), urlparse(origin)
    return (got.scheme, got.hostname, got.port) == (want.scheme, want.hostname, want.port) \
        and not got.username


def _traffic_summary(requests: list[str], console_errors: list[str], bad_responses: list[str],
                     origin: str) -> dict[str, Any]:
    return {"requests": requests, "external_requests": [u for u in requests if not request_allowed(u, origin)],
            "console_errors": console_errors,
            "csp_console_errors": [m for m in console_errors if "Content Security Policy" in m],
            "bad_responses": bad_responses}


class ArtifactInspector:
    """Opens ``/host/<id>`` in a fresh context and collects every check for one artifact."""

    def __init__(self, browser: Any, origin: str, shots: Path) -> None:
        self._browser = browser
        self._origin = origin
        self._shots = shots

    def _context(self) -> Any:
        ctx = self._browser.new_context(viewport={"width": 1300, "height": 780})
        ctx.add_init_script(INIT_SCRIPT)
        return ctx

    @staticmethod
    def _csp_events(page: Any) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        for f in page.frames:
            try:
                events += f.evaluate("() => window.__csp || []")
            except Exception as exc:  # noqa: BLE001
                events.append({"directive": "evaluate_failed", "blocked": str(exc)[:100]})
        return events

    def inspect(self, run: ItemRun) -> dict[str, Any]:
        ctx = self._context()
        page = ctx.new_page()
        requests: list[str] = []
        console_errors: list[str] = []
        bad: list[str] = []
        page.on("request", lambda rq: requests.append(rq.url))
        page.on("console", lambda m: console_errors.append(m.text[:300]) if m.type == "error" else None)
        page.on("pageerror", lambda e: console_errors.append("pageerror: " + str(e)[:300]))
        page.on("response", lambda rs: bad.append("%d %s" % (rs.status, rs.url)) if rs.status >= 400 else None)
        result: dict[str, Any] = {}
        try:
            self._load_and_check(page, run, result)
        finally:
            result.update(_traffic_summary(requests, console_errors, bad, self._origin))
            ctx.close()
        return result

    def _load_and_check(self, page: Any, run: ItemRun, result: dict[str, Any]) -> None:
        page.goto("%s/host/%s" % (self._origin, run.artifact_id), wait_until="load", timeout=60000)
        page.wait_for_timeout(4000)
        frame = next((f for f in page.frames if f != page.main_frame), None)
        result["iframe_loaded"] = frame is not None and (frame.url or "").endswith("/files/index.html")
        if frame is None:
            result["error"] = "no iframe"
            return
        result["window_origin"] = frame.evaluate("() => window.origin")  # "null" = opaque (sandboxed)
        result["criteria_raw"] = frame.evaluate(CRITERIA_JS)
        kind = run.label.split("_")[0]
        page.screenshot(path=str(self._shots / (run.label + ".png")))
        if kind == "diagram":
            result["svg"] = self._svg_check(result["criteria_raw"])
            frac = contrast_fraction(page.locator("#viz").screenshot(), HOST_BG, MIN_CONTRAST)
            result["diagram_visibility"] = {
                "contrast_fraction": round(frac, 5), "min_ratio": MIN_CONTRAST,
                "threshold": MIN_VISIBLE_FRACTION, "host_background": "#222222", "ok": frac > MIN_VISIBLE_FRACTION}
        result["csp_violations"] = self._csp_events(page)
        result["render_ok"] = self._render_ok(kind, result)

    def _svg_check(self, criteria: dict[str, Any]) -> dict[str, Any]:
        """Fetch the <img> SVG through the proxy and inspect it (an <img> hides blank SVGs)."""
        for src in criteria.get("img_srcs") or []:
            if src.startswith(self._origin + "/"):
                try:
                    with urllib.request.urlopen(src, timeout=30) as r:
                        return svg_report(r.read())
                except OSError as exc:
                    return {"ok": False, "error": "fetch: %s" % type(exc).__name__}
        return {"ok": None, "error": "no img from the proxy origin"}

    @staticmethod
    def _render_ok(kind: str, result: dict[str, Any]) -> bool:
        c = result.get("criteria_raw") or {}
        if kind == "chart":
            return bool(c.get("main_svg"))
        if kind == "diagram":
            svg = result.get("svg") or {}
            return svg["ok"] is True if svg.get("ok") is not None else bool(c.get("svg_shapes"))
        return kind == "mindmap" and bool(c.get("markmap_nodes"))

    def csp_control(self, run: ItemRun) -> dict[str, Any]:
        """Positive control: a deliberately blocked script in a sandboxed artifact frame (served with the
        real CSP headers) must be reported by the listener; separate context, not counted as traffic."""
        ctx = self._context()
        try:
            page = ctx.new_page()
            page.goto("%s/host/%s" % (self._origin, run.artifact_id), wait_until="load", timeout=60000)
            page.wait_for_timeout(3000)
            frame = next((f for f in page.frames if f != page.main_frame), None)
            if frame is None:
                return {"caught": False, "error": "no iframe"}
            try:
                frame.evaluate(CONTROL_JS)
            except Exception as exc:  # noqa: BLE001 - a failed injection is a failed control
                return {"caught": False, "artifact": run.label, "error": str(exc)[:200]}
            page.wait_for_timeout(1000)
            events = [e for e in self._csp_events(page) if "blocked.js" in str(e.get("blocked"))]
            return {"caught": bool(events), "artifact": run.label, "events": events}
        finally:
            ctx.close()


def main(argv: list[str] | None = None) -> int:
    cfg = SmokeSettings.from_args(sys.argv[1:] if argv is None else argv)
    smoke = Smoke(cfg)

    def _raise(signum: int, _frame: Any) -> None:
        raise Aborted(signum)

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGALRM):
        signal.signal(sig, _raise)
    signal.alarm(max(1, int(cfg.total_timeout_s)))  # SIGALRM = total timeout
    try:
        return smoke.run()
    except Aborted as exc:
        sys.stderr.write("aborted: %s (partial results written)\n" % exc)
        return 124 if exc.signum == signal.SIGALRM else 128 + exc.signum
    finally:
        signal.alarm(0)


if __name__ == "__main__":
    raise SystemExit(main())
