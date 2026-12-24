"""`compute` —— viz_render 的**内置科学计算入口**。

3D 曲面这类模板要数值网格，模型没有计算工具时只能在 thinking 里手算，既慢又容易错。本模块把“算”
变成 `viz_render` 的一个**可选入参**：模型写一段自包含 Python（numpy / scipy / pandas
已在镜像里），stdout 吐一个 JSON object 作为 `data`，模板照常渲染。
调用方**不需要注入任何提示** —— 入参说明就在工具契约里。

契约（给模型的）：
  · 源码自包含（imports 自己写），无网络、不碰作业目录之外的路径；
  · 最后一行输出 `print(json.dumps(data))`（JSON object）——它就是 `data`；
  · 想给中间量可另行 print，但**最后一行必须是 JSON object**（本模块只认最后一个能
    parse 成 object 的输出行）。

安全边界（与 `chart/impl.run_code` 逃逸口相同）：
  · 子进程跑（`viz_core.proc.run_process`：超时杀**整个进程组**）；
  · cwd = 作业目录（`compute.py` 与中间产物都留在这里，可排障）；
  · 回执**不含源码、不含大段 stdout**（代码不进上下文）；stderr 只在失败时回尾部；
  · 超时默认 60s，上限 120s（超时杀进程组，回可照做提示）。

优先级（`run_viz_render` 里的落点）：显式 `data` > `compute` 结果 > `data_ref` 文件。
"""

from __future__ import annotations

import functools
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from viz_core.proc import run_process

DEFAULT_TIMEOUT_S = 60
MAX_TIMEOUT_S = 120
MAX_SOURCE_CHARS = 20_000

_MSG_NO_JSON = (
    "compute.py 的 stdout 里没有 JSON object。请把最终数据装进一个 dict，"
    "最后一行 `import json; print(json.dumps(data))`。"
)


def _last_json_object(stdout: str) -> dict[str, Any] | None:
    """stdout 里**最后一个**能 parse 成 JSON object 的行（模型常有调试 print）。"""
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except Exception:  # noqa: BLE001 —— 逐行试探，坏行直接跳过
            continue
        if isinstance(obj, dict):
            return obj
    return None


async def run_compute(deps: Any, *, job: Path, source: str,
                      timeout_s: int = DEFAULT_TIMEOUT_S) -> dict[str, Any]:
    """跑 `compute.py`，返回 `{ok, data?, keys?, seconds}` 或 `{ok: False, error, message}`。

    **永不抛**：任何失败都回结构化 JSON（调用方直接透传给模型，message 可照做）。
    """
    t0 = time.time()
    src = (source or "").strip()
    if not src:
        return {"ok": False, "error": "compute_empty",
                "message": "compute 是空字符串：要么删掉这个入参，要么给自包含 Python 源码。"}
    if len(src) > MAX_SOURCE_CHARS:
        return {"ok": False, "error": "compute_too_large",
                "message": ("compute 源码 %d 字符，超过上限 %d。把公式化简，或把大块常数"
                            "数据放进 `data`，compute 只算缺的部分。"
                            % (len(src), MAX_SOURCE_CHARS))}
    limit = max(5, min(int(timeout_s or DEFAULT_TIMEOUT_S), MAX_TIMEOUT_S))

    script = job / "compute.py"
    script.write_text(src, encoding="utf-8")
    env = dict(os.environ)
    env["VIZ_JOB_DIR"] = str(job)
    env["PYTHONUNBUFFERED"] = "1"

    res = await deps.gate.run_blocking(functools.partial(
        run_process, [sys.executable, "compute.py"], cwd=job,
        timeout_s=limit, env=env, mem_limit_mb=None))

    if res.timed_out:
        return {"ok": False, "error": "compute_timeout",
                "message": ("compute 超过 %ds 被终止。减小计算量：降采样点数、缩小迭代"
                            "次数或网格规模后重试。" % limit),
                "stderr_tail": res.stderr[-800:]}
    if res.exit_code != 0:
        return {"ok": False, "error": "compute_error",
                "message": ("compute.py 非零退出。常见原因：语法错 / 模块或函数名写错 / "
                            "KeyError。按 stderr 修一段新的再试。"),
                "stderr_tail": res.stderr[-800:]}
    obj = _last_json_object(res.stdout)
    if obj is None:
        return {"ok": False, "error": "compute_no_json",
                "message": _MSG_NO_JSON, "stdout_tail": res.stdout[-400:]}
    return {"ok": True, "data": obj,
            "keys": sorted(str(k) for k in obj)[:20],
            "seconds": round(time.time() - t0, 1)}


__all__ = ["run_compute", "DEFAULT_TIMEOUT_S", "MAX_TIMEOUT_S", "MAX_SOURCE_CHARS"]
