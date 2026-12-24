"""autofit —— 模板参数的**自产**。

调用方直接请求渲染时，`data` 没有主模型来源 —— 路由选完模板、`data`/`compute`/`data_ref`
全空时，用 registry 的 **writer 角色**从 3 轮上下文（request.json）+ 模板 JSON Schema
自产参数 JSON。

纪律：
  · 失败**不阻断**：任何异常回 `(None, note)`，调用方走原有 `missing_required` 报告
    （写进 routing.json，供排障）；
  · 数值必须有出处：参数里只能出现上下文/事实里的数字，schema 之外的键会被
    `fit_params` 净化掉；prompt 明确：上下文没有的数值宁可缺，由 missing_required 暴露，不许编造；
  · 密钥不落盘：key 只从 env 取（`DEEPSEEK_API_KEY`，registry `llm.api_key_env`）。
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from viz_core import vizconfig
from viz_static.prompts import load_role_prompt, load_role_user, persona_from_env
from viz_static.render.schema_table import SchemaFieldTable

_JSON_RE = re.compile(r"\{.*\}", re.DOTALL)          # 容忍围栏/前后缀，抓第一个完整大括号块
_MAX_CTX_CHARS = 6000


def _extract_json(text: str) -> dict[str, Any] | None:
    """从模型回复里抠 JSON object（容忍 ```json 围栏、前后说明文字）。"""
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fenced:
        try:
            out = json.loads(fenced.group(1))
            return out if isinstance(out, dict) else None
        except json.JSONDecodeError:
            pass
    m = _JSON_RE.search(text)
    if not m:
        return None
    try:
        out = json.loads(m.group(0))
        return out if isinstance(out, dict) else None
    except json.JSONDecodeError:
        return None


class AutoFitter:
    """OpenAI 兼容 `/chat/completions` 的薄客户端（**永不抛**）。"""

    def __init__(self, base_url: str, model: str, api_key: str, *,
                 timeout_s: float = 120.0, temperature: float = 0.2,
                 max_tokens: int = 8000, persona: str = "") -> None:
        self.persona = str(persona or persona_from_env())
        self.base_url = (base_url or "").rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout_s = timeout_s
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.effort = ""        # 由 _fitter_from_registry 按 registry roles.writer.effort（none|low|high|max）

    def _messages(self, template: str, schema: dict[str, Any], ctx_state: str,
                  facts: str) -> list[dict[str, str]]:
        """system + user 两条消息。嵌套模型字段表（`$defs`）随 user 消息发出。"""
        required = list((schema or {}).get("required") or [])
        props = json.dumps((schema or {}).get("properties") or {}, ensure_ascii=False)
        system = load_role_prompt("autofit", persona=self.persona)
        user = load_role_user("autofit").format(
            state=ctx_state[:_MAX_CTX_CHARS], template=template, properties=props,
            required=required or "无", nested=SchemaFieldTable(schema).render() or "（无）",
            facts=facts[:1000] if facts else "")
        return [{"role": "system", "content": system}, {"role": "user", "content": user}]

    def fit_sync(self, template: str, schema: dict[str, Any],
                 ctx_state: str, facts: str = "") -> tuple[dict[str, Any] | None, dict[str, Any]]:
        """产参数。回 `(params | None, note)`；`note` 只含元数据，不含 prompt 全文。"""
        if not (self.base_url and self.model and self.api_key):
            return None, {"error": "no_autofit_endpoint"}
        return self._complete(self._messages(template, schema, ctx_state, facts),
                              {"mode": "autofit", "template": template})

    def repair_sync(self, template: str, schema: dict[str, Any], ctx_state: str,
                    facts: str, previous: dict[str, Any], problems: list[str],
                    ) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        """校验失败后的**一次**修复回合：把字段级清单发回，要完整修正后的 JSON。"""
        if not (self.base_url and self.model and self.api_key):
            return None, {"error": "no_autofit_endpoint"}
        ask = ("上一次给出的参数没有通过模板校验，逐项问题：\n- " + "\n- ".join(problems)
               + "\n请只修正这些问题，输出完整的修正后 JSON object。键名与枚举值严格照字段表，"
               "不要编造上下文里没有的数值。只输出 JSON。")
        messages = self._messages(template, schema, ctx_state, facts) + [
            {"role": "assistant", "content": json.dumps(previous, ensure_ascii=False)[:_MAX_CTX_CHARS]},
            {"role": "user", "content": ask}]
        return self._complete(messages, {"mode": "autofit_repair", "template": template,
                                         "problems": len(problems)})

    def _complete(self, messages: list[dict[str, str]], note: dict[str, Any],
                  ) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        """一次 chat/completions 调用并抠出 JSON object；失败不抛。"""
        payload: dict[str, Any] = {"model": self.model, "messages": messages,
                                   "max_tokens": self.max_tokens, "stream": False}
        # chat/completions 的
        # `reasoning_effort` 取 registry 角色的 effort；effort 为 none 时不发 temperature。
        if self.effort:
            payload["reasoning_effort"] = self.effort
        if self.effort != "none":
            payload["temperature"] = self.temperature
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.base_url + "/chat/completions", data=body, method="POST",
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + self.api_key})
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
        except Exception as exc:  # noqa: BLE001 —— 失败不阻断
            return None, {**note, "error": "%s: %s" % (type(exc).__name__, str(exc)[:120])}
        note["elapsed_ms"] = int((time.time() - t0) * 1000)
        try:
            text = str(((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
        except Exception:  # noqa: BLE001
            return None, {**note, "error": "bad_response_shape"}
        params = _extract_json(text)
        if params is None:
            return None, {**note, "error": "no_json_in_reply"}
        note["params_keys"] = list(params.keys())[:10]
        return params, note


def _fitter_from_registry() -> AutoFitter:
    reg = vizconfig.registry()
    llm = reg.get("llm") or {}
    roles = reg.get("roles") or {}
    writer = roles.get("writer") or {}
    key_env = str(llm.get("api_key_env") or "DEEPSEEK_API_KEY")
    fitter = AutoFitter(
        base_url=str(llm.get("base_url") or ""),
        model=str(writer.get("model") or llm.get("model") or ""),
        api_key=os.environ.get(key_env, ""),
        timeout_s=float(llm.get("model_timeout_s") or 120.0),
        temperature=float((reg.get("chain") or {}).get("temperature", 0.2)),
        max_tokens=int(writer.get("max_tokens") or 8000),
    )
    fitter.effort = str(writer.get("effort") or "")
    return fitter


async def autofit(template: str, schema: dict[str, Any],
                  ctx_state: str, facts: str = "", *,
                  persona: str = "") -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """异步薄壳：阻塞 HTTP 丢线程池（与 template_router 同一条纪律）。"""
    import asyncio
    fitter = _fitter_from_registry()
    fitter.persona = str(persona or fitter.persona)
    return await asyncio.to_thread(fitter.fit_sync, template, schema, ctx_state, facts)


@dataclass(frozen=True)
class RepairRequest:
    """修复回合的入参：模板、schema、上下文、上一次的参数与字段级问题清单。"""

    template: str
    schema: dict[str, Any]
    ctx_state: str
    facts: str
    previous: dict[str, Any]
    problems: tuple[str, ...]


async def autofit_repair(req: RepairRequest, *, persona: str = ""
                         ) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """异步薄壳：一次修复回合（阻塞 HTTP 丢线程池）。"""
    import asyncio
    fitter = _fitter_from_registry()
    fitter.persona = str(persona or fitter.persona)
    return await asyncio.to_thread(fitter.repair_sync, req.template, req.schema, req.ctx_state,
                                   req.facts, req.previous, list(req.problems))


__all__ = ["autofit", "autofit_repair", "AutoFitter", "RepairRequest"]
