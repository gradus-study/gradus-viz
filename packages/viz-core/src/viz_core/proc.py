"""跑子进程（唯一实现）：超时杀**整个进程组** + 可选地址空间限额。

通用子进程执行器，供静态渲染与图表/计算任务共用。**不是扩展点**
（不建 Protocol/不包类/不加重试策略）。

不变量：
- `start_new_session=True` + `os.killpg(..., SIGKILL)`：子进程 fork 出来的**孙进程也一起死**。
- `errors="replace"`：子进程输出可能有非法 UTF-8，解码不能炸。
- 超时返回 `exit_code=124`（与 `timeout(1)` 一致）+ `timed_out=True`。
- `mem_limit_mb` 默认 **None = 不限额**：见 `_mem_limit_preexec` 的说明。
"""

from __future__ import annotations

import os
import resource
import signal
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Sequence

TIMEOUT_EXIT_CODE = 124
KILL_GRACE_S = 15


@dataclass(frozen=True)
class RunResult:
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool


def _mem_limit_preexec(mem_limit_mb: int) -> Callable[[], None]:
    """在 `preexec_fn`（fork 后、exec 前）里设 `RLIMIT_AS`，只影响子进程。

    ⚠ 限的是**地址空间（VA）**不是 RSS：lavapipe（软件 Vulkan）会预留大块 VA，
    正常渲染的 `VmPeak` 约 2990 MiB（RSS 峰值才约 565 MB），设成 2560 MB 就会让它直接崩溃。
    """

    limit_bytes = int(mem_limit_mb) * 1024 * 1024

    def _apply() -> None:
        resource.setrlimit(resource.RLIMIT_AS, (limit_bytes, limit_bytes))

    return _apply


def run_process(
    argv: Sequence[str],
    *,
    cwd: Path,
    timeout_s: int,
    env: Mapping[str, str],
    mem_limit_mb: int | None = None,
) -> RunResult:
    """跑一个子进程并等它结束；超时杀进程组。**只抛 OSError / SubprocessError**（调用方兜住）。"""
    proc = subprocess.Popen(
        list(argv),
        cwd=str(cwd),
        env=dict(env),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        start_new_session=True,
        preexec_fn=_mem_limit_preexec(mem_limit_mb) if mem_limit_mb else None,
    )
    try:
        out, err = proc.communicate(timeout=timeout_s)
        return RunResult(proc.returncode, out or "", err or "", False)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            proc.kill()
        try:
            out, err = proc.communicate(timeout=KILL_GRACE_S)
        except subprocess.TimeoutExpired:
            out, err = "", ""
        return RunResult(TIMEOUT_EXIT_CODE, out or "", err or "", True)
