"""并发闸门（唯一实现，HTTP 面与 MCP 面**共用同一个实例**）+ 取消安全。

并发闸门用于限制同时运行的子进程与浏览器审计作业，避免重负载并发耗尽容器资源。

本类的两条保证：
1. `lease()` 是**唯一**取名额的方式（HTTP 路由与 MCP 工具都走 `run_blocking`）。
2. `run_blocking()` 只在**工作真正结束**后才还名额：调用方被取消时把"还名额"交给后台任务
   （`asyncio.shield` + done-callback），绝不提前 release。
"""

from __future__ import annotations

import asyncio
import functools
import os
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Awaitable, Callable, Mapping, TypeVar

T = TypeVar("T")


class Busy(Exception):
    """排队超时：闸门被占满且等待超过 `queue_timeout_s`。调用方据此回 `ok=false, error="busy"`。"""


class ExecutionGate:
    """一次只放行 `max_parallel` 个作业；其余排队（超时抛 `Busy`）。"""

    def __init__(self, max_parallel: int, queue_timeout_s: float) -> None:
        self.max_parallel = max(1, int(max_parallel))
        self.queue_timeout_s = float(queue_timeout_s)
        self._sema = asyncio.Semaphore(self.max_parallel)
        self._in_use = 0
        self._background: set[asyncio.Task[Any]] = set()

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "ExecutionGate":
        e = os.environ if env is None else env
        # Clamped once here, so every reader sees the same limit.
        return cls(
            max_parallel=int(e.get("VIZ_MAX_CONCURRENCY") or 1),
            queue_timeout_s=float(e.get("VIZ_QUEUE_TIMEOUT_S") or 300),
        )

    @property
    def in_use(self) -> int:
        """当前占着名额的作业数（诊断用；取消后仍计为占用，直到工作真正结束）。"""
        return self._in_use

    async def _acquire(self) -> None:
        try:
            await asyncio.wait_for(self._sema.acquire(), timeout=self.queue_timeout_s)
        except (asyncio.TimeoutError, TimeoutError) as exc:
            raise Busy(
                f"服务忙：等待 {self.queue_timeout_s:.0f}s 仍没轮到（max_parallel_checks="
                f"{self.max_parallel}）；稍后重试或调小 timeout_s"
            ) from exc
        self._in_use += 1

    def _release(self) -> None:
        self._in_use -= 1
        self._sema.release()

    def _release_when_done(self, task: asyncio.Future[Any]) -> None:
        """取消路径专用：等 `fn` 真正跑完再还名额（并消费掉异常，避免 never-retrieved 警告）。"""
        if not task.cancelled():
            task.exception()
        self._background.discard(task)
        self._release()

    @asynccontextmanager
    async def lease(self) -> AsyncIterator[None]:
        """占一个名额（`async with`）；排队超时抛 `Busy`。"""
        await self._acquire()
        try:
            yield
        finally:
            self._release()

    async def run_blocking(self, fn: Callable[..., T], /, *args: object) -> T:
        """取名额 → 在线程里跑 `fn` → 还名额。调用方被取消时**不提前**还名额。"""
        await self._acquire()
        work = asyncio.ensure_future(asyncio.to_thread(functools.partial(fn, *args)))
        self._background.add(work)
        try:
            result = await asyncio.shield(work)
        except asyncio.CancelledError:
            # 线程不可取消：名额交给后台，等 fn 真结束再还（这是"取消安全"的全部内容）。
            work.add_done_callback(self._release_when_done)
            raise
        except BaseException:
            self._background.discard(work)
            self._release()
            raise
        self._background.discard(work)
        self._release()
        return result

    async def cancel_background(self) -> None:
        """测试/关停辅助：等所有"已取消但还在跑"的后台作业结束（名额已由回调归还）。"""
        pending: Awaitable[Any] = asyncio.gather(*list(self._background), return_exceptions=True)
        if self._background:
            await pending
