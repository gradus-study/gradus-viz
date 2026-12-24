"""``POST /render/batch``: accept at once, render in the background.

The handler registers the batch in the artifact
store, answers immediately and starts one background task per valid item.

Request fields.  ``idempotency_key``, ``session_id``, ``turn_id`` and ``items``
are used; ``owner`` is accepted but neither stored nor logged; ``series_id`` and
the per-item ``audience`` are accepted and ignored.  Unknown fields are ignored.

Idempotency.  ``request_hash`` is the SHA-256 of the canonical JSON (sorted keys,
compact separators, UTF-8) of the list of items, each reduced to ``key``,
``artifact_id``, ``category``, ``what``, ``facts``, ``steps`` (always a list) and
``alt_text`` (as sent, null when absent).  Excluded: ``idempotency_key`` (it is the
lookup key), ``owner``, ``session_id``, ``turn_id`` (not
part of the content), ``series_id`` and ``audience`` (ignored fields).  A replay
(same key and hash, or the same artifact id set with the same hash) never renders
again and returns the stored state of every item.

The hash is order-sensitive (the same items in another order are another request)
and does not Unicode-normalise (NFC and NFD spellings of a text hash differently).

Concurrency.  All items share one pool of ``batch_static_concurrency`` slots; its
limit is the slots plus ``batch_queue_depth``.  An item that finds the pool full fails at
once with ``queue_full``.  Admitted items wait on the pool's ``asyncio.Semaphore``.  One deadline per item,
``t0 + pending_timeout_s`` with ``t0`` taken before the batch is registered (the
store judges pending rows from ``created_at``, a moment later), covers the wait
and the render; at the deadline the slot is released and the row turns
``failed/timeout``.  A provider thread cannot be stopped, so after a timeout it keeps
running until it returns and the effective concurrency can briefly exceed
``batch_static_concurrency``.

Files.  A render is materialized into ``<artifact_root>/staging/<id>-<uuid>`` and
published by ``ArtifactStore.publish_ready`` (rename to ``files/<id>`` and set ready
in one transaction, only while the row is pending).  One worker-thread function
does finalize, publish and staging cleanup; the event loop only ever calls
``mark_failed``, so ``files/<id>`` exists exactly when the row is ready.  The merged
catalog is built once, on first use, and cached on the service.

Response.  202 for a newly registered batch, 200 for a replay.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import shutil
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping, Sequence

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError, field_validator

from viz_core.catalog import BatchOptionsProvider, CategorySpec, merge_catalog

from .artifact_store import ArtifactExists, BatchConflict
from .deps import Deps, make_render_request
from .projection import ArtifactMaterializer, FinalizeRequest, scrub

_LOG = logging.getLogger("viz_service")
_ALT_TEXT_CHARS = 80
_ID_PATTERN = r"^[0-9a-f]{32}$"


class BatchRejected(Exception):
    """Whole-request rejection: HTTP ``status`` with ``{"error": {code, message}}``."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class BatchItemIn(BaseModel):
    key: str = Field(min_length=1)
    artifact_id: str = Field(pattern=_ID_PATTERN)
    category: str
    what: str
    facts: str
    audience: str | None = None  # accepted and ignored
    steps: str | list[str] | None = None  # teaching steps verbatim
    alt_text: str | None = None

    @field_validator("what")
    @classmethod
    def _what_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("what must not be blank")
        return value


class BatchRequestIn(BaseModel):
    idempotency_key: str = Field(min_length=1, max_length=200)
    session_id: str = ""
    turn_id: str = ""
    owner: str = ""  # accepted, never stored or logged
    series_id: str | None = None  # accepted and ignored
    items: list[BatchItemIn]


def normalize_steps(steps: str | list[str] | None) -> list[str]:
    """Steps as a list of non-empty stripped strings (a string is one step per line)."""
    if steps is None:
        return []
    parts = steps.splitlines() if isinstance(steps, str) else steps
    return [p.strip() for p in parts if p and p.strip()]


def request_hash(request: BatchRequestIn) -> str:
    """SHA-256 over the content fields (see module docstring)."""
    content = [{"key": i.key, "artifact_id": i.artifact_id, "category": i.category,
                "what": i.what, "facts": i.facts, "steps": normalize_steps(i.steps),
                "alt_text": i.alt_text} for i in request.items]
    text = json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def alt_text_for(item: BatchItemIn) -> str:
    return item.alt_text if item.alt_text else item.what[:_ALT_TEXT_CHARS]


def render_options(item: BatchItemIn, spec: CategorySpec,
                   providers: Sequence[object]) -> dict[str, Any]:
    """Internal ``options`` of the item's ``RenderRequest``.

    ``force_channel`` and ``template`` are the shell's own keys.  The first
    provider serving ``spec.channel`` may add provider-specific keys through the
    optional ``BatchOptionsProvider`` protocol; it cannot replace the shell's.
    """
    options: dict[str, Any] = {"force_channel": spec.channel}
    if spec.template:
        options["template"] = spec.template
    provider = next((p for p in providers
                     if spec.channel in getattr(p, "channels", ())), None)
    if isinstance(provider, BatchOptionsProvider):
        extra = provider.batch_options(spec, what=item.what, facts=item.facts,
                                       steps=normalize_steps(item.steps))
        for key, value in extra.items():
            options.setdefault(key, value)
    return options


def pick_spec(specs: Sequence[CategorySpec], used_template: str) -> CategorySpec:
    """The declaration matching the template the result used, else the default one.

    With no template-less spec in the category and no template match, this falls back to
    the first declared spec.
    """
    for spec in specs:
        if spec.template and spec.template == used_template:
            return spec
    for spec in specs:
        if not spec.template:
            return spec
    return specs[0]


def used_template(result: Any) -> str:
    """Template name of a result: ``RenderResult.name`` (static provider: the chosen template)."""
    return str(getattr(result, "name", "") or "")


def parse_request(body: Any, max_items: int) -> BatchRequestIn:
    """Whole-request validation in a fixed order; raises ``BatchRejected``."""
    items = body.get("items") if isinstance(body, dict) else None
    if not isinstance(items, list) or not items:
        raise BatchRejected(400, "invalid_request", "items must be a non-empty list")
    if len(items) > max_items:
        raise BatchRejected(400, "too_many_items",
                            "at most %d items per batch" % max_items)
    try:
        request = BatchRequestIn.model_validate(body)
    except ValidationError as exc:
        where = sorted({".".join(str(p) for p in e["loc"]) for e in exc.errors()})
        raise BatchRejected(400, "invalid_request",
                            "invalid fields: " + ", ".join(where)[:300]) from None
    if len({i.artifact_id for i in request.items}) != len(request.items):
        raise BatchRejected(400, "invalid_request", "duplicate artifact_id in items")
    if len({i.key for i in request.items}) != len(request.items):
        raise BatchRejected(400, "invalid_request", "duplicate key in items")
    return request


def item_view(key: str, artifact_id: str, status: str,
              error: dict[str, str] | None) -> dict[str, Any]:
    return {"key": key, "artifact_id": artifact_id, "status": status, "error": error}


def remaining_s(deadline: float, now: float) -> float:
    """Seconds left until ``deadline`` (never negative)."""
    return max(0.0, deadline - now)


@dataclass(frozen=True)
class _Job:
    index: int
    item: BatchItemIn
    specs: tuple[CategorySpec, ...]
    deadline: float  # loop.time() value


# Name of the pool in ``GET /health``.
STATIC_POOL = "static"


class _Pool:
    """In-flight accounting and the semaphore of the render pool."""

    def __init__(self, slots: int, queue_depth: int) -> None:
        self.slots = slots
        self.limit = slots + queue_depth
        self.inflight = 0
        self.running = 0
        self.sem: asyncio.Semaphore | None = None

    def semaphore(self) -> asyncio.Semaphore:
        if self.sem is None:
            self.sem = asyncio.Semaphore(self.slots)
        return self.sem

    def status(self) -> dict[str, int]:
        return {"slots": self.slots, "inflight": self.inflight, "running": self.running,
                "queued": self.inflight - self.running, "limit": self.limit}


class CatalogUnavailable(Exception):
    """The merged catalog cannot be built; the message is already scrubbed."""


class CatalogCache:
    """The merged provider catalog, built once on first use.

    Shared by ``POST /render/batch`` and ``GET /capabilities`` so both see one
    source.  A failed merge is not cached.
    """

    def __init__(self, deps: Deps) -> None:
        self._deps = deps
        self._merged: tuple[CategorySpec, ...] | None = None
        self._by_category: Mapping[str, tuple[CategorySpec, ...]] | None = None

    def merged(self) -> tuple[CategorySpec, ...]:
        """Tuple of frozen specs; callers cannot change the cached catalog."""
        if self._merged is None:
            if not self._deps.providers.providers:
                raise CatalogUnavailable("no provider is registered")
            try:
                self._merged = tuple(merge_catalog(self._deps.providers.providers))
            except Exception as exc:  # a provider may raise anything
                _LOG.warning("catalog merge failed: %s", type(exc).__name__)
                raise CatalogUnavailable(scrub(str(exc))[:200]) from None
        return self._merged

    def available_by_category(self) -> Mapping[str, tuple[CategorySpec, ...]]:
        """Read-only mapping of category to a tuple of available specs."""
        if self._by_category is None:
            grouped: dict[str, list[CategorySpec]] = {}
            for spec in self.merged():
                if spec.status == "available":
                    grouped.setdefault(spec.category, []).append(spec)
            self._by_category = MappingProxyType(
                {key: tuple(value) for key, value in grouped.items()})
        return self._by_category


class BatchService:
    """Owns the in-flight accounting, the semaphore and the background tasks."""

    def __init__(self, deps: Deps, catalog: CatalogCache | None = None) -> None:
        self._deps = deps
        self._tasks: set[asyncio.Task[None]] = set()
        self._task_by_id: dict[str, asyncio.Task[None]] = {}
        s = deps.settings
        self._pool = _Pool(s.batch_static_concurrency, s.batch_queue_depth)
        self._catalog_cache = catalog or CatalogCache(deps)

    @property
    def inflight(self) -> int:
        return self._pool.inflight

    def pool_status(self) -> dict[str, dict[str, int]]:
        """Pool name to slots, inflight, running, queued, limit."""
        return {STATIC_POOL: self._pool.status()}

    def _catalog(self) -> Mapping[str, tuple[CategorySpec, ...]]:
        try:
            return self._catalog_cache.available_by_category()
        except CatalogUnavailable as exc:
            raise BatchRejected(503, "catalog_unavailable", str(exc)) from None

    # -- accept ---------------------------------------------------------------
    async def accept(self, body: Any) -> tuple[int, dict[str, Any]]:
        if self._deps.artifacts is None:
            raise BatchRejected(503, "store_unavailable", "artifact store is not configured")
        request = parse_request(body, self._deps.settings.batch_max_items)
        catalog = self._catalog()  # everything that can fail comes before registration
        t0 = asyncio.get_running_loop().time()
        ids = [i.artifact_id for i in request.items]
        if not await self._register(request, ids):
            return 200, {"items": await self._states(request)}
        started: set[str] = set()
        try:
            views, jobs = await asyncio.to_thread(self._screen, request, catalog, t0)
            for job in jobs:
                views[job.index] = await self._admit(job, views[job.index])
                if views[job.index]["status"] == "pending":
                    started.add(job.item.artifact_id)
        except Exception as exc:  # noqa: BLE001 - nothing may stay pending without a task
            _LOG.error("batch acceptance failed: %s", type(exc).__name__)
            await asyncio.to_thread(self._fail_unstarted, request, started)
            return 202, {"items": await self._states(request)}
        return 202, {"items": views}

    def _fail_unstarted(self, request: BatchRequestIn, started: set[str]) -> None:
        for item in request.items:
            if item.artifact_id not in started:
                self._deps.artifacts.mark_failed(
                    item.artifact_id, "render_failed", "internal error while accepting")

    async def _register(self, request: BatchRequestIn, ids: list[str]) -> bool:
        store = self._deps.artifacts
        digest = request_hash(request)
        try:
            reg = await asyncio.to_thread(
                store.register_batch, request.idempotency_key, digest, ids)
        except BatchConflict:
            raise BatchRejected(409, "batch_conflict",
                                "idempotency_key was used with different content") from None
        except ArtifactExists:
            prior = await asyncio.to_thread(store.batch_for_artifacts, ids)
            if prior is not None and prior[1] == digest:
                return False
            raise BatchRejected(409, "artifact_conflict",
                                "an artifact_id already belongs to another batch") from None
        return reg.created

    async def _states(self, request: BatchRequestIn) -> list[dict[str, Any]]:
        store = self._deps.artifacts
        out = []
        for item in request.items:
            state = await asyncio.to_thread(store.get, item.artifact_id)
            if state is None:
                out.append(item_view(item.key, item.artifact_id, "failed", {
                    "code": "cancelled", "message": "artifact no longer exists"}))
                continue
            error = ({"code": state.error_code, "message": state.error_message}
                     if state.status == "failed" else None)
            out.append(item_view(item.key, item.artifact_id, state.status, error))
        return out

    def _reject(self, item: BatchItemIn, code: str, message: str) -> dict[str, Any]:
        self._deps.artifacts.mark_failed(item.artifact_id, code, message)
        return item_view(item.key, item.artifact_id, "failed",
                         {"code": code, "message": message})

    def _screen(self, request: BatchRequestIn, catalog: Mapping[str, tuple[CategorySpec, ...]],
                t0: float) -> tuple[list[dict[str, Any]], list[_Job]]:
        """Per-item validation (worker thread: it writes failed rows to the store)."""
        deadline = t0 + self._deps.settings.pending_timeout_s
        views: list[dict[str, Any]] = []
        jobs: list[_Job] = []
        for index, item in enumerate(request.items):
            specs = catalog.get(item.category)
            if not specs:
                views.append(self._reject(item, "invalid_category",
                                          "unknown or unavailable category"))
            elif not item.facts.strip():
                views.append(self._reject(item, "empty_facts", "facts must not be empty"))
            else:
                views.append(item_view(item.key, item.artifact_id, "pending", None))
                jobs.append(_Job(index, item, tuple(specs), deadline))
        return views, jobs

    async def _admit(self, job: _Job, pending_view: dict[str, Any]) -> dict[str, Any]:
        pool = self._pool
        if pool.inflight >= pool.limit:
            return await asyncio.to_thread(
                self._reject, job.item, "queue_full", "render queue is full")
        pool.inflight += 1
        task = asyncio.get_running_loop().create_task(self._run(job))
        self._tasks.add(task)
        self._task_by_id[job.item.artifact_id] = task
        task.add_done_callback(self._finished)
        return pending_view

    def _finished(self, task: "asyncio.Task[None]") -> None:
        """Release the in-flight slot, also for a task cancelled before its first step."""
        self._tasks.discard(task)
        for key in [k for k, v in self._task_by_id.items() if v is task]:
            del self._task_by_id[key]
        self._pool.inflight -= 1

    def cancel_inflight(self, artifact_id: str) -> bool:
        """Cancel the background task of an artifact (event loop only).

        A worker thread already inside the provider cannot be stopped; its late
        ``publish_ready`` is refused because the row is no longer pending.
        """
        task = self._task_by_id.get(artifact_id)
        if task is None or task.done():
            return False
        task.cancel()
        return True

    # -- background render -------------------------------------------------------
    async def _run(self, job: _Job) -> None:
        """Wait and render until the shared deadline.  Only ``mark_failed`` here:
        ``files/<id>`` is created by the worker thread's ``publish_ready`` alone."""
        store = self._deps.artifacts
        artifact_id = job.item.artifact_id
        left = remaining_s(job.deadline, asyncio.get_running_loop().time())
        try:
            await asyncio.wait_for(self._queued_render(job), left)
        except asyncio.TimeoutError:
            await asyncio.to_thread(store.mark_failed, artifact_id, "timeout",
                                    "render exceeded the pending timeout")
        except asyncio.CancelledError:
            raise  # shutdown: the row stays pending, recover_on_start marks it restarted
        except Exception as exc:  # noqa: BLE001 - one item must never take the service down
            _LOG.warning("batch item failed: %s", type(exc).__name__)
            await asyncio.to_thread(store.mark_failed, artifact_id, "render_failed",
                                    scrub("%s: %s" % (type(exc).__name__, exc))[:500])

    async def _queued_render(self, job: _Job) -> None:
        pool = self._pool
        async with pool.semaphore():
            pool.running += 1
            try:
                await self._render(job)
            finally:
                pool.running -= 1

    async def _render(self, job: _Job) -> None:
        deps, item = self._deps, job.item
        spec = pick_spec(list(job.specs), "")
        request, error = make_render_request(
            brief=item.what, facts=item.facts,
            options=render_options(item, spec, deps.providers.providers))
        if request is None:
            raise RuntimeError(error)
        result = await deps.dispatcher.dispatch_result(request)
        spec = pick_spec(list(job.specs), used_template(result))
        await asyncio.to_thread(self._finalize_and_publish, job, spec, result)

    def _finalize_and_publish(self, job: _Job, spec: CategorySpec, result: Any) -> None:
        """Worker thread: build in staging, publish or fail the row, always clean staging."""
        deps, item = self._deps, job.item
        store = deps.artifacts
        staging = store.new_staging(item.artifact_id)
        published = False
        try:
            job_dir = Path(".")
            if result.ok:
                if deps.jobs is None or not result.jobid:
                    raise RuntimeError("render result has no job directory")
                job_dir = Path(deps.jobs.resolve(result.jobid))
            record = ArtifactMaterializer(deps.settings.artifact_max_bytes).finalize(
                result, spec, FinalizeRequest(item.artifact_id, alt_text_for(item),
                                              job_dir, staging))
            published = self._settle(item.artifact_id, staging, record)
        except Exception as exc:  # noqa: BLE001 - same failure path as the event loop
            store.mark_failed(item.artifact_id, "render_failed",
                              scrub("%s: %s" % (type(exc).__name__, exc))[:500])
        finally:
            if not published:
                shutil.rmtree(staging, ignore_errors=True)

    def _settle(self, artifact_id: str, staging: Path, record: dict[str, Any]) -> bool:
        """True when the staging directory was published (and so must be kept)."""
        store = self._deps.artifacts
        if record.get("status") == "ready":
            return store.publish_ready(artifact_id, staging, record)
        error = record.get("error") or {}
        store.mark_failed(artifact_id, str(error.get("code") or "render_failed"),
                          str(error.get("message") or "render failed"))
        return False

    # -- lifecycle -------------------------------------------------------------------
    async def shutdown(self) -> None:
        """Cancel in-flight items; their rows stay ``pending``."""
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._pool.sem = None


def register_batch_route(api: FastAPI, batch: BatchService) -> BatchService:
    """Add ``POST /render/batch`` to the application; returns the service."""

    @api.post("/render/batch")
    async def render_batch(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except ValueError:  # undecodable JSON body
            return JSONResponse(status_code=400, content={"error": {
                "code": "invalid_request", "message": "body must be valid JSON"}})
        try:
            status, payload = await batch.accept(body)
        except BatchRejected as exc:
            return JSONResponse(status_code=exc.status, content={
                "error": {"code": exc.code, "message": exc.message}})
        return JSONResponse(status_code=status, content=payload)

    return batch


__all__ = ["BatchRejected", "BatchRequestIn", "BatchService", "CatalogCache", "CatalogUnavailable",
           "register_batch_route", "remaining_s", "request_hash"]
