"""作业目录：TTL 语义（mtime 判定、ttl<=0 不清理、OSError 容忍）。"""

from __future__ import annotations

import os
import time
from pathlib import Path

from viz_core.jobs import DEFAULT_TTL_S, JobStore


def _age(path: Path, seconds: float) -> None:
    stamp = time.time() - seconds
    os.utime(path, (stamp, stamp))


def test_create_prunes_by_mtime_and_reports_stats(tmp_path: Path):
    store = JobStore(base=tmp_path / "jobs", ttl_s=50)
    old = store.create()
    fresh = store.create()
    assert old.parent == fresh.parent == store.base
    assert old.name != fresh.name
    assert len(old.name.split("-")) == 2  # <UTC 时间戳>-<hex>

    _age(old, 100)
    _age(fresh, 10)
    assert store.prune(now=time.time()) == 1
    assert not old.exists() and fresh.exists()
    assert store.stats() == {
        "base": str(store.base),
        "existing_jobs": 1,
        "ttl_s": 50,
    }


def test_ttl_zero_never_prunes(tmp_path: Path):
    store = JobStore(base=tmp_path / "jobs", ttl_s=0)
    job = store.create()
    _age(job, 10_000)
    assert store.prune() == 0 and job.exists()
    assert store.stats()["ttl_s"] == 0


def test_missing_or_non_directory_base_is_tolerated(tmp_path: Path):
    missing = JobStore(base=tmp_path / "nope", ttl_s=50)
    assert missing.prune() == 0
    assert missing.stats()["existing_jobs"] == -1  # iterdir 抛 OSError → -1

    as_file = tmp_path / "jobs-is-a-file"
    as_file.write_text("x", encoding="utf-8")
    assert JobStore(base=as_file, ttl_s=50).prune() == 0


def test_files_in_base_are_not_removed(tmp_path: Path):
    store = JobStore(base=tmp_path / "jobs", ttl_s=1)
    store.ensure()
    stray = store.base / "stray.txt"
    stray.write_text("x", encoding="utf-8")
    _age(stray, 1_000)
    assert store.prune() == 0 and stray.exists()  # 只删目录


def test_writable_probe_and_from_env(tmp_path: Path):
    store = JobStore(base=tmp_path / "jobs", ttl_s=DEFAULT_TTL_S)
    assert store.writable() is True
    assert not (store.base / ".writable").exists()  # 探针文件不残留

    from_env = JobStore.from_env({"VIZ_WORKDIR": str(tmp_path / "w"), "VIZ_JOB_TTL_S": "7"})
    assert from_env.base == tmp_path / "w" and from_env.ttl_s == 7
