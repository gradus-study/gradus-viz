"""Settings for the public files and the HTML audit: the only env readers here."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

DEFAULT_PUBLIC_BASE = "/viz-public/vizstatic/{version}/"
DEFAULT_MAX_HTML_BYTES = 4 * 1024 * 1024
DEFAULT_QUEUE_TIMEOUT_S = 300.0
DEFAULT_BROWSER_TIMEOUT_MS = 10000


@dataclass(frozen=True)
class Settings:
    """Public-file settings. Built from the environment by `from_env`."""

    public_base_template: str = DEFAULT_PUBLIC_BASE

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        source = os.environ if env is None else env
        raw = str(source.get("VIZ_STATIC_PUBLIC_BASE") or "").strip()
        return cls(public_base_template=raw or DEFAULT_PUBLIC_BASE)

    def public_base(self, version: str) -> str:
        """Public-file base URL for `version`, always ending with a slash."""
        base = self.public_base_template.replace("{version}", version)
        return base if base.endswith("/") else base + "/"


@dataclass(frozen=True)
class AuditSettings:
    """`/audit/html` knobs. Built from the environment by `from_env`."""

    max_html_bytes: int = DEFAULT_MAX_HTML_BYTES
    queue_timeout_s: float = DEFAULT_QUEUE_TIMEOUT_S
    browser_timeout_ms: int = DEFAULT_BROWSER_TIMEOUT_MS

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "AuditSettings":
        source = os.environ if env is None else env
        return cls(
            max_html_bytes=int(
                source.get("VIZ_AUDIT_MAX_HTML_BYTES") or DEFAULT_MAX_HTML_BYTES
            ),
            queue_timeout_s=float(
                source.get("VIZ_AUDIT_QUEUE_TIMEOUT_S") or DEFAULT_QUEUE_TIMEOUT_S
            ),
            browser_timeout_ms=int(
                source.get("VIZ_AUDIT_BROWSER_TIMEOUT_MS") or DEFAULT_BROWSER_TIMEOUT_MS
            ),
        )
