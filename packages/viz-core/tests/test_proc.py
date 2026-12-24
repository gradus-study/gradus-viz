"""子进程：超时杀**整个进程组**（孙进程也死）+ 可选地址空间限额。"""

from __future__ import annotations

import os
import sys
import textwrap
import time
from pathlib import Path

from viz_core.proc import TIMEOUT_EXIT_CODE, run_process


def _env() -> dict[str, str]:
    return {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/tmp")}


def _state(pid: int) -> str | None:
    """`/proc/<pid>/stat` 的进程状态；进程不存在返回 None。"""
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as fh:
            return fh.read().rsplit(")", 1)[1].split()[0]
    except OSError:
        return None


def _running(pid: int) -> bool:
    """还活着吗？`Z`（僵尸：已被 SIGKILL，只是没人回收）算死。"""
    return _state(pid) not in (None, "Z")


def test_timeout_kills_grandchildren_too(tmp_path: Path):
    pid_file = tmp_path / "grandchild.pid"
    # 子进程对 SIGTERM 免疫（证明"只 terminate 直接子进程"是不够的），并 fork 一个同样免疫的孙进程。
    code = textwrap.dedent(
        f"""
        import signal, subprocess, sys, time
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        child = subprocess.Popen([sys.executable, "-c",
            "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(300)"])
        open(r"{pid_file}", "w").write(str(child.pid))
        time.sleep(300)
        """
    )
    result = run_process([sys.executable, "-c", code], cwd=tmp_path, timeout_s=2, env=_env())
    assert result.timed_out is True
    assert result.exit_code == TIMEOUT_EXIT_CODE == 124

    deadline = time.time() + 5
    while time.time() < deadline and not pid_file.exists():
        time.sleep(0.05)
    assert pid_file.exists(), "孙进程没来得及写 pid（测试自身失败，不是产品失败）"
    grandchild = int(pid_file.read_text())

    deadline = time.time() + 5
    while time.time() < deadline and _running(grandchild):
        time.sleep(0.05)
    assert not _running(grandchild), f"孙进程 {grandchild} 还活着：killpg 没生效"


def test_mem_limit_fails_structurally_instead_of_killing_the_container(tmp_path: Path):
    code = "x = bytearray(400 * 1024 * 1024)"  # 400MB > 限额
    result = run_process(
        [sys.executable, "-c", code], cwd=tmp_path, timeout_s=30, env=_env(), mem_limit_mb=128
    )
    assert result.timed_out is False
    assert result.exit_code != 0  # MemoryError（exit 1）或 rlimit 下的崩溃（负信号）都算结构化失败
    assert "bytearray" in result.stderr or result.exit_code < 0


def test_no_mem_limit_by_default(tmp_path: Path):
    result = run_process(
        [sys.executable, "-c", "print(1 + 1)"], cwd=tmp_path, timeout_s=30, env=_env()
    )
    assert result.exit_code == 0 and result.stdout.strip() == "2" and not result.timed_out
    assert result.stderr == ""
