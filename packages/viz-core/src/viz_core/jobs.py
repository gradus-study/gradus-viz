"""作业目录（唯一实现）：`<VIZ_WORKDIR>/<UTC时间戳>-<随机hex>/` + TTL 清理 + 统计。

每个请求一个目录，所有服务端产物都落在该目录下，避免跨请求串目录。

调用方也可以按**同一套命名**先建目录，再把名字交给渲染请求；服务复用那个目录写产物。

目录内容清单：
    request.json   本轮语义（路由的上下文来源）
    payload.html / payload.svg   静态图产物
    manifest.json  产物元数据

语义：`ttl_s <= 0` = 不清理；按**目录 mtime** 判定；`OSError` 一律容忍
（清理失败不影响本次请求）；启动期 `ensure()` 硬失败（目录不可写时启动失败）。
"""

from __future__ import annotations

import os
import re
import secrets
import shutil
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

DEFAULT_WORKDIR = "/var/lib/viz/jobs"
DEFAULT_TTL_S = 21600  # 6h

# 作业目录名（唯一格式）：`20261014T052424Z-cf5763a5`。自己建目录的调用方按同一正则生成。
JOB_NAME_RE = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{8}$")


def new_job_name(now: datetime | None = None) -> str:
    """生成一个作业目录名（格式见 `JOB_NAME_RE`）。"""
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{secrets.token_hex(4)}"


@dataclass(frozen=True)
class JobStore:
    base: Path
    ttl_s: int = DEFAULT_TTL_S

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "JobStore":
        e = env if env is not None else os.environ
        return cls(
            base=Path(e.get("VIZ_WORKDIR") or DEFAULT_WORKDIR),
            ttl_s=int(e.get("VIZ_JOB_TTL_S") or DEFAULT_TTL_S),
        )

    def ensure(self) -> Path:
        """确保作业根存在（启动期调用；不可写就让它抛 OSError = 启动失败）。"""
        self.base.mkdir(parents=True, exist_ok=True)
        return self.base

    def create(self) -> Path:
        """新建 `<UTC时间戳>-<随机hex>` 作业目录（已存在会 `FileExistsError`）。"""
        base = self.ensure()
        job = base / new_job_name()
        job.mkdir(parents=True, exist_ok=False)
        return job

    def resolve(self, name: str, *, create: bool = False) -> Path:
        """把**外部传来的**作业名解析成目录路径。

        安全边界（两条都做）：
          ① 名字必须**严格匹配** `JOB_NAME_RE`（不信路径分隔符、`.`、绝对路径）；
          ② 解析结果必须落在 `base` 之下（`abspath` 前缀比较，双保险）。
        名字不合法一律 `ValueError`（调用方转成可解释错误，不是 500）。

        `create=True`：目录不存在就建（`/chart/run` 直连调试用）。
        """
        if not isinstance(name, str) or not JOB_NAME_RE.match(name.strip()):
            raise ValueError(
                f"非法的作业名 {name!r}：应形如 '20261014T052424Z-cf5763a5'（VIZ_WORKDIR 下的目录名）")
        base = self.ensure()
        target = (base / name.strip()).resolve()
        root = base.resolve()
        if target != root and root not in target.parents:
            raise ValueError(f"作业名越出 VIZ_WORKDIR：{name!r}")
        if create:
            target.mkdir(parents=True, exist_ok=True)
        elif not target.is_dir():
            raise ValueError(f"作业目录不存在：{name!r}（本服务不会替你新建）")
        return target

    def prune(self, ttl_s: int | None = None, now: float | None = None) -> int:
        """删掉 mtime 早于 ttl 的作业目录；返回删除个数。`ttl<=0` 时不动。"""
        ttl = self.ttl_s if ttl_s is None else ttl_s
        if ttl <= 0:
            return 0
        if not self.base.is_dir():
            return 0
        cutoff = (now if now is not None else time.time()) - ttl
        removed = 0
        for child in self.base.iterdir():
            try:
                if child.is_dir() and child.stat().st_mtime < cutoff:
                    shutil.rmtree(child, ignore_errors=True)
                    removed += 1
            except OSError:
                continue
        return removed

    def stats(self) -> dict[str, Any]:
        try:
            jobs = sum(1 for c in self.base.iterdir() if c.is_dir())
        except OSError:
            jobs = -1
        return {"base": str(self.base), "existing_jobs": jobs, "ttl_s": self.ttl_s}

    def writable(self) -> bool:
        """诊断探针：真的写一个文件再删（有副作用）。"""
        try:
            self.base.mkdir(parents=True, exist_ok=True)
            probe = self.base / ".writable"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return True
        except OSError:
            return False
