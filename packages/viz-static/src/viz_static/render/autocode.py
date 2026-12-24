"""autocode —— 逃逸口的**代码自动生成**。

不经过模型面的调用方无法带 `code` 重试。路由判 custom 后，
用 registry 的 writer 角色按 3 轮上下文生成自包含
plotly 脚本，交给既有 `run_code` 执行（PFAST + 审计）。

契约对齐 `run_code`（chart/impl.py docstring）：
  · 脚本自写 `out.html`（`include_plotlyjs='cdn'`，显式尺寸）；
  · 脚本自 `print` manifest JSON；
  · 只用 numpy / plotly，不访问网络（cdn 由宿主页面加载）。

数据出处与 autofit 不同：逃逸场景多为**交互演示**（拖动筛选、联动面板）——
上下文里有数值就用上下文的；没有就构造能演示交互的示意数据（在 prompt 里写明，
避免模型拿 autofit 的"绝不编造"口径拒绝生成）。

失败不阻断：返回 `(None, note)`，调用方退回 `escape_needs_code` 协议（模型面）或失败行（async 面）。
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from typing import Any

from viz_core import vizconfig
from viz_static.prompts import (load_role_prompt, load_role_user,
                                 load_role_problems, persona_from_env)

_CODE_FENCE = re.compile(r"```(?:python|py)?\s*(.*?)\s*```", re.DOTALL)
_MAX_CTX_CHARS = 6000

def _extract_code(text: str) -> str | None:
    """从回复里抠 Python 代码：```python 围栏优先，否则整段当裸代码（剥空行首尾）。"""
    m = _CODE_FENCE.search(text)
    src = (m.group(1) if m else text).strip()
    if not src or "out.html" not in src:
        return None
    try:
        compile(src, "plot.py", "exec")            # 语法先验：不合法就不浪费一次子进程
    except SyntaxError:
        return None
    return src


def _fmt_problems(problems: list[str] | None) -> str:
    if not problems:
        return ""
    template = load_role_problems("autocode")
    return template.format(problems="\n- ".join(p[:200] for p in problems[:5]))


class AutoCoder:
    """writer 角色的薄客户端（与 autofit 同配置源，max_tokens 取大值给代码）。"""

    def __init__(self, persona: str = "") -> None:
        self.persona = str(persona or persona_from_env())
        reg = vizconfig.registry()
        llm = reg.get("llm") or {}
        writer = (reg.get("roles") or {}).get("writer") or {}
        self.base_url = str(llm.get("base_url") or "").rstrip("/")
        self.model = str(writer.get("model") or "")
        self.api_key = os.environ.get(str(llm.get("api_key_env") or "DEEPSEEK_API_KEY"), "")
        self.temperature = float((reg.get("chain") or {}).get("temperature", 0.2))
        self.max_tokens = int(writer.get("max_tokens") or 32000)

    def codegen_sync(self, ctx_state: str,
                     problems: list[str] | None = None) -> tuple[str | None, dict[str, Any]]:
        if not (self.base_url and self.model and self.api_key):
            return None, {"error": "no_autocode_endpoint"}
        user = load_role_user("autocode").format(
            state=ctx_state[:_MAX_CTX_CHARS], problems_block=_fmt_problems(problems))
        system = load_role_prompt("autocode", persona=self.persona)
        body = json.dumps({
            "model": self.model,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "stream": False,
        }, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.base_url + "/chat/completions", data=body, method="POST",
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + self.api_key})
        t0 = time.time()
        note: dict[str, Any] = {"mode": "autocode"}
        try:
            with urllib.request.urlopen(req, timeout=240.0) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
        except Exception as exc:  # noqa: BLE001 —— 失败不阻断
            return None, {**note, "error": "%s: %s" % (type(exc).__name__, str(exc)[:120])}
        note["elapsed_ms"] = int((time.time() - t0) * 1000)
        try:
            text = str(((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
        except Exception:  # noqa: BLE001
            return None, {**note, "error": "bad_response_shape"}
        src = _extract_code(text)
        if src is None:
            return None, {**note, "error": "no_valid_code_in_reply"}
        note["code_chars"] = len(src)
        return src, note


def _coder(persona: str = "") -> AutoCoder:
    return AutoCoder(persona=persona)


async def autocode(ctx_state: str,
                   problems: list[str] | None = None, *,
                   persona: str = "") -> tuple[str | None, dict[str, Any]]:
    """异步薄壳：阻塞 HTTP 丢线程池（与 autofit 同一条纪律）。"""
    import asyncio
    return await asyncio.to_thread(_coder(persona).codegen_sync, ctx_state, problems)


__all__ = ["autocode", "AutoCoder"]
