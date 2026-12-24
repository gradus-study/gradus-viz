"""Service settings: the single place the service's environment variables are read.

``ServiceSettings.from_env`` is the only reader.  Invalid values raise
``ValueError`` naming the variable; the token value is never put in a message.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

AUTH_REQUIRED = "required"
AUTH_OFF = "off"
# Same default as viz_core.jobs.DEFAULT_WORKDIR.
_DEFAULT_WORKDIR = "/var/lib/viz/jobs"
_ARTIFACT_DIRNAME = "viz_artifacts"
# Content-Security-Policy of artifact files, without ``frame-src`` and ``frame-ancestors`` (added
# from ``VIZ_FRAME_SOURCES`` / ``VIZ_FRAME_ANCESTORS``).  'unsafe-inline': generated pages carry inline
# scripts/styles and cannot use nonces.  'unsafe-eval': chart libraries may build
# code with ``new Function``; the page runs in a ``sandbox="allow-scripts"`` iframe
# with an opaque origin, which bounds the risk.
# Everything is same-origin (+ data:/blob:); no external origin, no form posts.
DEFAULT_ARTIFACT_CSP = ("default-src 'self' 'unsafe-inline' 'unsafe-eval' data: blob:; "
                        "connect-src 'self'; form-action 'none'; base-uri 'none'; "
                        "object-src 'none'")
# Hosts the embedded-viewer templates iframe: viz-static kit/embedded.py:123 (iCn3D).
DEFAULT_FRAME_SOURCES = "https://www.ncbi.nlm.nih.gov"
_FRAME_SOURCE_RE = re.compile(r"'self'|'none'|https://[A-Za-z0-9.-]+(:[0-9]{1,5})?")
_ANCESTOR_RE = re.compile(r"'self'|'none'|[A-Za-z0-9*:/._\[\]-]+")


def _positive_int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = str(env.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ValueError("%s must be a positive integer" % name) from None
    if value <= 0:
        raise ValueError("%s must be a positive integer" % name)
    return value


def _positive_float(env: Mapping[str, str], name: str, default: float) -> float:
    raw = str(env.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ValueError("%s must be a positive number" % name) from None
    if not value > 0 or value == float("inf"):
        raise ValueError("%s must be a positive number" % name)
    return value


def _auth_mode(env: Mapping[str, str]) -> str:
    raw = str(env.get("VIZ_SERVICE_AUTH") or "").strip().lower() or AUTH_REQUIRED
    if raw not in (AUTH_REQUIRED, AUTH_OFF):
        raise ValueError("VIZ_SERVICE_AUTH must be 'required' or 'off'")
    return raw


def _artifact_root(env: Mapping[str, str]) -> str:
    explicit = str(env.get("VIZ_ARTIFACT_ROOT") or "").strip()
    if explicit:
        return explicit
    workdir = str(env.get("VIZ_WORKDIR") or "").strip() or _DEFAULT_WORKDIR
    # Sibling of the job base: JobStore.prune only walks base.iterdir()
    # (viz_core/jobs.py), so a sibling is outside the 6 h TTL sweep.
    return str(Path(workdir).parent / _ARTIFACT_DIRNAME)


def _artifact_csp(env: Mapping[str, str]) -> str:
    raw = str(env.get("VIZ_ARTIFACT_CSP") or "").strip() or DEFAULT_ARTIFACT_CSP
    if "frame-ancestors" in raw.lower():
        raise ValueError("VIZ_ARTIFACT_CSP must not contain frame-ancestors "
                         "(set VIZ_FRAME_ANCESTORS instead)")
    if "frame-src" in raw.lower():
        raise ValueError("VIZ_ARTIFACT_CSP must not contain frame-src "
                         "(set VIZ_FRAME_SOURCES instead)")
    if any(c in raw for c in "\r\n\x00"):
        raise ValueError("VIZ_ARTIFACT_CSP must be a single line")
    return raw


def _frame_ancestors(env: Mapping[str, str]) -> str:
    tokens = str(env.get("VIZ_FRAME_ANCESTORS") or "").split()
    if not all(_ANCESTOR_RE.fullmatch(t) for t in tokens):
        raise ValueError("VIZ_FRAME_ANCESTORS must be space-separated sources")
    if "'none'" in tokens and len(tokens) > 1:
        raise ValueError("VIZ_FRAME_ANCESTORS: 'none' cannot be combined with sources")
    return " ".join(tokens)


def _frame_sources(env: Mapping[str, str]) -> str:
    if "VIZ_FRAME_SOURCES" not in env:
        return DEFAULT_FRAME_SOURCES
    tokens = str(env.get("VIZ_FRAME_SOURCES") or "").split()
    if not all(_FRAME_SOURCE_RE.fullmatch(t) for t in tokens):
        raise ValueError("VIZ_FRAME_SOURCES must be space-separated https://host[:port], "
                         "'self' or 'none'")
    if "'none'" in tokens and len(tokens) > 1:
        raise ValueError("VIZ_FRAME_SOURCES: 'none' cannot be combined with sources")
    return " ".join(tokens)


def _public_root(env: Mapping[str, str]) -> str:
    """The operator-configured root, resolved once (it may be a symlink, e.g. a mount);
    symlinks inside the tree are still refused by the file route."""
    raw = str(env.get("VIZ_PUBLIC_ROOT") or "").strip()
    return str(Path(raw).resolve()) if raw else ""


def _check_artifact_root(root: str, env: Mapping[str, str]) -> None:
    """The artifact root must not be the job base or inside it (TTL-pruned)."""
    base = Path(str(env.get("VIZ_WORKDIR") or "").strip() or _DEFAULT_WORKDIR).resolve()
    resolved = Path(root).resolve()
    if resolved == base or base in resolved.parents:
        raise ValueError("VIZ_ARTIFACT_ROOT must not be, or lie inside, the job directory "
                         "(VIZ_WORKDIR), which is pruned by TTL")


@dataclass(frozen=True)
class ServiceSettings:
    auth_mode: str = AUTH_REQUIRED
    auth_token: str = field(default="", repr=False)
    artifact_root: str = ""
    # Render slots shared by every batch item.
    batch_static_concurrency: int = 4
    batch_max_items: int = 3
    # Items allowed to wait for a render slot beyond ``batch_static_concurrency``.
    batch_queue_depth: int = 6
    # Placeholder; the final value is set by the user from measurements.
    pending_timeout_s: float = 600.0
    # Upper bound for the total size of one materialized artifact.
    artifact_max_bytes: int = 64 * 1024 * 1024
    # CSP of artifact files; frame-ancestors comes from ``frame_ancestors``.
    artifact_csp: str = DEFAULT_ARTIFACT_CSP
    # Space-separated embedding origins; empty means 'none'.
    frame_ancestors: str = ""
    # Space-separated origins artifact pages may iframe (``frame-src``); empty means
    # 'none'.  Default: the iCn3D host.
    frame_sources: str = DEFAULT_FRAME_SOURCES
    # Directory served by ``GET /viz-public/...`` (versioned public files, e.g.
    # ``<root>/vizstatic/<version>/``); empty means the route answers 404.
    public_root: str = ""

    @property
    def csp_header(self) -> str:
        return "%s; frame-src %s; frame-ancestors %s" % (
            self.artifact_csp, self.frame_sources or "'none'",
            self.frame_ancestors or "'none'")

    @property
    def auth_required(self) -> bool:
        return self.auth_mode == AUTH_REQUIRED

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "ServiceSettings":
        settings = cls(
            auth_mode=_auth_mode(env),
            auth_token=str(env.get("VIZ_SERVICE_TOKEN") or "").strip(),
            artifact_root=_artifact_root(env),
            batch_static_concurrency=_positive_int(env, "VIZ_BATCH_STATIC_CONCURRENCY", 4),
            batch_max_items=_positive_int(env, "VIZ_BATCH_MAX_ITEMS", 3),
            batch_queue_depth=_positive_int(env, "VIZ_BATCH_QUEUE_DEPTH", 6),
            pending_timeout_s=_positive_float(env, "VIZ_PENDING_TIMEOUT_S", 600.0),
            artifact_max_bytes=_positive_int(env, "VIZ_ARTIFACT_MAX_BYTES",
                                             64 * 1024 * 1024),
            artifact_csp=_artifact_csp(env),
            frame_ancestors=_frame_ancestors(env),
            frame_sources=_frame_sources(env),
            public_root=_public_root(env),
        )
        _check_artifact_root(settings.artifact_root, env)
        return settings


__all__ = ["DEFAULT_ARTIFACT_CSP", "DEFAULT_FRAME_SOURCES", "AUTH_OFF", "AUTH_REQUIRED", "ServiceSettings"]
