"""Dependency container and provider-aware render dispatcher.

This module is the only place the shell reads environment variables and the only
place concrete providers/routers are assembled.  Package imports are lazy so the
shell can start when an optional package is missing.
"""

from __future__ import annotations

import dataclasses
import os
from dataclasses import asdict, dataclass, field, is_dataclass, replace
from typing import Any, Mapping

from .artifact_store import ArtifactStore
from .providers import ProviderBundle, build_providers
from .settings import ServiceSettings


@dataclass(frozen=True)
class Deps:
    runtime: Any | None = None
    files: Any | None = None
    jobs: Any | None = None
    gate: Any | None = None
    context: Any | None = None
    providers: ProviderBundle = ProviderBundle()
    cors_origins: tuple[str, ...] = ()
    core_errors: tuple[str, ...] = ()
    core: Any | None = None
    settings: ServiceSettings = field(default_factory=ServiceSettings)
    artifacts: ArtifactStore | None = None

    @property
    def dispatcher(self) -> "RenderDispatcher":
        return RenderDispatcher(self.runtime, self.context, self.jobs)


class JobContextSource:
    """Resolve a job-relative context_ref into a frozen viz_core snapshot.

    Adapters create the job directory and pass its jobid; the service only reads
    ``<VIZ_WORKDIR>/<jobid>/request.json``. Absolute/traversal refs are rejected
    unless they resolve under the configured job root.
    """

    def __init__(self, jobs: Any | None) -> None:
        self._jobs = jobs

    def load(self, ref: str) -> Any | None:
        text = str(ref or "").strip()
        if not text:
            return None
        try:
            from pathlib import Path
            from viz_core.context import context_from_request
            base = Path(str(getattr(self._jobs, "base", "") or ""))
            candidate = Path(text)
            if not candidate.is_absolute() and str(base):
                candidate = base / candidate
            if str(base):
                root = base.resolve()
                if root not in candidate.resolve().parents and candidate.resolve() != root:
                    return None
            return context_from_request(candidate)
        except Exception:  # noqa: BLE001 - context resolution is best-effort
            return None


def _jsonable(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    to_json = getattr(value, "to_json", None)
    if callable(to_json):
        try:
            got = to_json()
            if isinstance(got, Mapping):
                return dict(got)
        except Exception:  # noqa: BLE001
            pass
    if is_dataclass(value):
        try:
            return asdict(value)
        except Exception:  # noqa: BLE001
            pass
    return {"ok": False, "error": "bad_runtime_result",
            "message": "runtime returned %s" % type(value).__name__}


class RenderDispatcher:
    """Delegates one render request to the injected router.

    Runtime protocol: ``viz_router.router.Router.render`` — always awaited, always
    called as ``render(request, snapshot)`` where ``snapshot`` is a
    ``viz_core.context.ContextSnapshot`` or ``None``; returns a
    ``viz_core.render.RenderResult``.
    """

    def __init__(self, runtime: Any | None, context: Any | None = None,
                 jobs: Any | None = None) -> None:
        self._runtime = runtime
        self._context = context
        self._jobs = jobs

    @property
    def available(self) -> bool:
        return self._runtime is not None

    def _ensure_job(self, request: Any) -> Any:
        """Create a service-owned job when the adapter did not supply one."""
        if str(getattr(request, "jobid", "") or "").strip():
            return request
        create = getattr(self._jobs, "create", None)
        if not callable(create):
            return request
        try:
            job = create()
            jobid = str(getattr(job, "name", "") or job)
            return replace(request, jobid=jobid)
        except Exception:  # noqa: BLE001 - provider returns the actionable error
            return request

    async def _invoke(self, request: Any) -> Any:
        """Run the runtime once; return its raw result or an error dict."""
        if self._runtime is None:
            return {"ok": False, "error": "runtime_unavailable",
                    "message": "viz_router runtime not installed/injected"}
        request = self._ensure_job(request)
        try:
            result = await self._runtime.render(request, self._snapshot(request))
        except Exception as exc:  # noqa: BLE001 - tool surface always returns JSON
            return {"ok": False, "error": "render_failed",
                    "message": "%s: %s" % (type(exc).__name__, str(exc)[:300])}
        return result

    def _snapshot(self, request: Any) -> Any | None:
        """Load the ``context_ref`` snapshot; unreadable refs degrade to ``None``."""
        if self._context is None or not str(getattr(request, "context_ref", "") or ""):
            return None
        try:
            return self._context.load(str(request.context_ref))
        except Exception:  # noqa: BLE001 - context resolution is best-effort
            return None

    async def dispatch(self, request: Any) -> dict[str, Any]:
        return _jsonable(await self._invoke(request))

    async def dispatch_result(self, request: Any) -> Any:
        """Like ``dispatch`` but returns a ``viz_core.render.RenderResult`` (batch path).

        The runtime's own ``RenderResult`` is returned untouched; a mapping result
        (or an error dict from ``_invoke``) is rebuilt from the fields it has.
        """
        raw = await self._invoke(request)
        from viz_core.render import RenderResult  # noqa: PLC0415 - lazy by design
        if isinstance(raw, RenderResult):
            return raw
        return result_from_mapping(_jsonable(raw))


def result_from_mapping(data: Mapping[str, Any]) -> Any:
    """Rebuild a ``RenderResult`` from a dict; unknown keys are dropped."""
    from viz_core.catalog import Problem  # noqa: PLC0415
    from viz_core.render import RenderResult  # noqa: PLC0415
    known = {f.name for f in dataclasses.fields(RenderResult)}
    kwargs = {k: v for k, v in data.items() if k in known}
    findings = []
    for item in kwargs.get("findings") or ():
        try:
            findings.append(item if isinstance(item, Problem)
                            else Problem(str(item["code"]), str(item["message"])))
        except (KeyError, TypeError, ValueError):
            continue
    kwargs["findings"] = tuple(findings)
    kwargs["problems"] = tuple(str(p) for p in kwargs.get("problems") or ())
    kwargs["ok"] = bool(kwargs.get("ok"))
    if not isinstance(kwargs.get("metadata") or {}, Mapping):
        kwargs["metadata"] = {}
    return RenderResult(**kwargs)


def make_render_request(*, brief: str, context_ref: str = "", data_ref: str = "",
                        facts: str = "", title: str = "", jobid: str = "",
                        options: Mapping[str, Any] | None = None) -> tuple[Any | None, str]:
    """Build the contract object from ``viz_core.render``; never raise."""
    try:
        from viz_core.render import RenderRequest  # noqa: PLC0415 - lazy by design
    except Exception as exc:  # noqa: BLE001
        return None, "viz_core.render unavailable: %s: %s" % (
            type(exc).__name__, str(exc)[:160])
    try:
        return RenderRequest(
            brief=brief,
            facts=facts,
            context_ref=context_ref,
            data_ref=data_ref,
            title=title,
            jobid=jobid or "",
            options=dict(options or {}),
        ), ""
    except Exception as exc:  # noqa: BLE001
        return None, "RenderRequest construction failed: %s: %s" % (
            type(exc).__name__, str(exc)[:160])


def _split_env_list(name: str, env: Mapping[str, str]) -> tuple[str, ...]:
    return tuple(part.strip() for part in str(env.get(name) or "").split(",") if part.strip())


def _load_attr(modules: tuple[str, ...], attrs: tuple[str, ...]) -> tuple[Any | None, str]:
    last = ""
    for module_name in modules:
        try:
            module = __import__(module_name, fromlist=["*"])
        except Exception as exc:  # noqa: BLE001
            last = "%s: %s" % (type(exc).__name__, str(exc)[:160])
            continue
        for attr in attrs:
            got = getattr(module, attr, None)
            if got is not None:
                return got, ""
    return None, last or "not found"


def _build_runtime(providers: ProviderBundle) -> tuple[Any | None, str]:
    """Build ``viz_router.Router(providers=...)``; failures stay diagnostics."""
    factory, error = _load_attr(("viz_router",), ("Router",))
    if factory is None:
        return None, error
    try:
        return factory(providers=providers.providers), ""
    except Exception as exc:  # noqa: BLE001 - startup diagnostics carry the error
        return None, "%s: %s" % (type(exc).__name__, str(exc)[:160])


def _load_files(env: Mapping[str, str]) -> tuple[Any | None, str]:
    """Build ``viz_core.files.build_file_resolver(env)``."""
    build, error = _load_attr(("viz_core.files",), ("build_file_resolver",))
    if build is None:
        return None, error
    try:
        return build(env), ""
    except Exception as exc:  # noqa: BLE001 - startup diagnostics carry the error
        return None, "%s: %s" % (type(exc).__name__, str(exc)[:160])


def _load_jobs(env: Mapping[str, str]) -> tuple[Any | None, str]:
    """Build ``viz_core.jobs.JobStore.from_env(env)``."""
    job_cls, error = _load_attr(("viz_core.jobs",), ("JobStore",))
    if job_cls is None:
        return None, error
    from_env = getattr(job_cls, "from_env", None)
    if not callable(from_env):
        return None, "JobStore.from_env not found"
    try:
        return from_env(env), ""
    except Exception as exc:  # noqa: BLE001 - startup diagnostics carry the error
        return None, "%s: %s" % (type(exc).__name__, str(exc)[:160])


def _load_core(env: Mapping[str, str]) -> tuple[Any | None, str]:
    build, error = _load_attr(("viz_core.deps",), ("build_deps",))
    if build is None:
        return None, error
    try:
        return build(env), ""
    except Exception as exc:  # noqa: BLE001
        return None, "%s: %s" % (type(exc).__name__, str(exc)[:160])


def _build_artifacts(settings: ServiceSettings) -> tuple[ArtifactStore | None, str]:
    if not settings.artifact_root:
        return None, ""
    try:
        return ArtifactStore(settings.artifact_root,
                             pending_timeout_s=settings.pending_timeout_s), ""
    except Exception as exc:  # noqa: BLE001
        return None, "%s: %s" % (type(exc).__name__, str(exc)[:160])


def build_deps(env: Mapping[str, str] | None = None, *,
               runtime: Any | None = None,
               providers: ProviderBundle | None = None,
               files: Any | None = None,
               jobs: Any | None = None) -> Deps:
    """Assemble the shell dependencies; unavailable providers stay diagnostics-only."""
    e = os.environ if env is None else env
    settings = ServiceSettings.from_env(e)
    errors: list[str] = []
    core, core_error = _load_core(e)
    if core_error:
        errors.append("core: " + core_error)
    bundle = providers if providers is not None else build_providers(core)
    if runtime is None:
        runtime, error = _build_runtime(bundle)
        if error:
            errors.append("runtime: " + error)
    if files is None:
        files = getattr(core, "files", None) if core is not None else None
        if files is None:
            files, error = _load_files(e)
            if error:
                errors.append("files: " + error)
    if jobs is None:
        jobs = getattr(core, "jobs", None) if core is not None else None
        if jobs is None:
            jobs, error = _load_jobs(e)
            if error:
                errors.append("jobs: " + error)
    artifacts, error = _build_artifacts(settings)
    if error:
        errors.append("artifacts: " + error)
    return Deps(
        runtime=runtime,
        files=files,
        jobs=jobs,
        gate=getattr(core, "gate", None) if core is not None else None,
        context=JobContextSource(jobs),
        providers=bundle,
        cors_origins=tuple(getattr(core, "cors_origins", ()) or ())
        or _split_env_list("VIZ_EXTRA_ALLOWED_ORIGINS", e),
        core_errors=tuple(errors),
        core=core,
        settings=settings,
        artifacts=artifacts,
    )


__all__ = ["Deps", "JobContextSource", "RenderDispatcher", "build_deps", "make_render_request"]
