"""Dependency container: the only place that assembles the shared parts and reads their settings.

`build_app(deps)` (wiring.py) and `register(deps)` (mcp_server.py) take the same `Deps`, so the
HTTP and MCP surfaces share one gate, one job store and one file resolver.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Mapping

from viz_core.execution import ExecutionGate
from viz_core.files import FileResolver, build_file_resolver
from viz_core.jobs import JobStore


@dataclass(frozen=True)
class Deps:
    jobs: JobStore
    gate: ExecutionGate
    files: FileResolver
    cors_origins: tuple[str, ...] = field(default_factory=tuple)


def split_env_list(name: str, env: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """逗号分隔的 env 列表（CORS 白名单）。"""
    e = os.environ if env is None else env
    raw = e.get(name) or ""
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def build_deps(env: Mapping[str, str] | None = None) -> Deps:
    """按环境变量组装依赖（进程启动时调一次；测试里直接构造 `Deps(...)`）。"""
    e = os.environ if env is None else env
    return Deps(
        jobs=JobStore.from_env(e),
        gate=ExecutionGate.from_env(e),
        files=build_file_resolver(e),
        cors_origins=split_env_list("VIZ_EXTRA_ALLOWED_ORIGINS", e),
    )
