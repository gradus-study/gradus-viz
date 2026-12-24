"""模板路由的**第二问**——“通道已定，选哪个模板”。

模板选择是 P 线专属的一问，单独一个模块；沿用 jev 的 wire format 与同一份配置
（`vizconfig.jev_router()` 给的 endpoint / model / timeout / key），不另起一套。

调用形状（与 `viz_core.jev.VizRouter` 一致）：
    POST {endpoint}
    {"model": ..., "state": <对话/意图摘要>, "questions": {"template": {"type":"choice",
      "instructions": ..., "criteria": {<模板名>: <一行判据>}}, "confidence": {"type":"noul"}}}
    → {"answers": {"template": {"choice": <name>, "confidence": ...}, ...}}

失败一律降级为 `(None, info)`：模板选择**不能**成为处理线单点 —— 调用方会回落到通道默认模板
（`chart/impl.py:default_for`）。
"""

from __future__ import annotations

import asyncio
import json
import time
import urllib.error
import urllib.request
from typing import Any, Sequence

from viz_core import vizconfig
from viz_static.prompts import load_jev_instructions, load_question_asset

_RETRY_HTTP = {429, 500, 502, 503, 504}
_MAX_ATTEMPTS = 2


def _criteria(names: Sequence[str], descs: dict[str, str]) -> dict[str, str]:
    return {n: (descs.get(n) or n) for n in names}


# ── flat 主路：一次 choice 在“全部模板 + custom 逃逸”里选 ─────────────────────
#
# 一次在全部模板里选，正确率（93–96%）高于“词表预筛 + 二问”（85%），还天然带 custom 逃逸出口，
# 也不用维护预筛词表；词表只作回退，只删不增。
#
# 题面文字住在 `prompts/jev/template_choice/`（questions.json + instructions.md）；
# 本模块只做状态组装、传输与解析。


def _question_assets() -> tuple[dict[str, Any], str, str]:
    data = load_question_asset("template_choice")
    custom = str(data.get("custom_desc") or "")
    meta = str(data.get("meta_criterion") or "")
    return data, custom, meta


def _meta_criterion() -> str:
    return _question_assets()[2]


def _criteria_payload(names: Sequence[str], descs: dict[str, str]) -> dict[str, Any]:
    data, custom, _meta = _question_assets()
    questions: dict[str, Any] = {}
    for key in ("template", "confidence"):
        raw = data.get(key)
        if isinstance(raw, dict):
            questions[key] = dict(raw)
    template = questions.get("template")
    if isinstance(template, dict):
        template["criteria"] = _criteria(names, descs)
        template["criteria"]["custom"] = custom
        if template.get("instructions_asset"):
            template["instructions"] = load_jev_instructions("template_choice")
            template.pop("instructions_asset", None)
    return questions


# Compatibility exports for callers that used to import these constants.
CUSTOM_DESC = _question_assets()[1]
META_CRITERION = _question_assets()[2]


def choose_flat_sync(
    state: str,
    names: Sequence[str],
    descs: dict[str, str],
    *,
    timeout: float | None = None,
) -> tuple[str | None, dict[str, Any]]:
    """同步版 flat 选择。返回 `(模板名 | "custom" | None, info)`；失败一律 `(None, info)`。"""
    router = vizconfig.jev_router()
    key = router.resolve_key()
    info: dict[str, Any] = {"candidates": list(names) + ["custom"], "mode": "flat"}
    if not names:
        return None, {**info, "error": "no_candidates"}
    if not key:
        return None, {**info, "error": "no_key"}
    if not router.endpoint:
        return None, {**info, "error": "no_endpoint"}

    questions = _criteria_payload(names, descs)
    t0 = time.time()
    payload = _post(router.endpoint, router.model, key, state, questions,
                    float(timeout or router.timeout))
    info["elapsed_ms"] = int((time.time() - t0) * 1000)
    if payload is None:
        return None, {**info, "error": "no_response"}
    if "__error__" in payload:
        return None, {**info, "error": str(payload["__error__"])}
    choice = ((payload.get("answers") or {}).get("template") or {})
    label = choice.get("choice") if isinstance(choice, dict) else None
    label = str(label) if label else ""
    if label == "custom":
        return "custom", {**info, "via": "jev_flat", "confidence": choice.get("confidence")}
    if label not in names:
        return None, {**info, "error": "bad_label", "label": label}
    return label, {**info, "via": "jev_flat", "confidence": choice.get("confidence")}


async def choose_flat(
    state: str,
    names: Sequence[str],
    descs: dict[str, str],
    *,
    timeout: float | None = None,
) -> tuple[str | None, dict[str, Any]]:
    """异步薄壳（与 `choose` 同一条纪律：网络等待丢线程池，不占执行名额）。"""
    return await asyncio.to_thread(choose_flat_sync, state, list(names), descs, timeout=timeout)


def _post(endpoint: str, model: str, key: str, state: str, questions: dict[str, Any],
          timeout: float) -> dict[str, Any] | None:
    """同步 POST（调用方丢线程池）。**永不抛**：返回 None 或 `{"__error__": ...}`。"""
    body = json.dumps({"model": model, "state": state, "questions": questions},
                      ensure_ascii=False).encode("utf-8")
    for attempt in range(_MAX_ATTEMPTS):
        req = urllib.request.Request(
            endpoint, data=body, method="POST",
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + key})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if isinstance(data, dict) and "answers" in data:
                return data
            return None
        except urllib.error.HTTPError as exc:
            if exc.code in _RETRY_HTTP and attempt < _MAX_ATTEMPTS - 1:
                time.sleep(3 * (attempt + 1))
                continue
            return {"__error__": "http_%s" % exc.code}
        except Exception as exc:  # noqa: BLE001
            if attempt < _MAX_ATTEMPTS - 1:
                time.sleep(2 * (attempt + 1))
                continue
            return {"__error__": "%s" % type(exc).__name__}
    return None


def choose_sync(
    what: str,
    facts: str,
    names: Sequence[str],
    descs: dict[str, str],
    *,
    router: Any = None,
    timeout: float | None = None,
) -> tuple[str | None, dict[str, Any]]:
    """同步版模板选择。返回 `(模板名 | None, info)`；`info` 只放可公开的元数据。"""
    router = router or vizconfig.jev_router()
    key = router.resolve_key()
    info: dict[str, Any] = {"candidates": list(names)}
    if not names:
        return None, {**info, "error": "no_candidates"}
    if len(names) == 1:
        return names[0], {**info, "via": "single"}
    if not key:
        return None, {**info, "error": "no_key"}
    if not router.endpoint:
        return None, {**info, "error": "no_endpoint"}

    state = ("【意图】%s\n【必须落在图上的事实】%s\n【候选模板】%s"
             % ((what or "").strip(), (facts or "").strip(), ", ".join(names)))
    questions = _criteria_payload(names, descs)
    template = questions.get("template")
    if isinstance(template, dict):
        raw = load_question_asset("template_choice")
        if raw.get("narrow_instructions_asset"):
            template["instructions"] = load_jev_instructions(
                "template_choice", asset=str(raw["narrow_instructions_asset"]))
    t0 = time.time()
    payload = _post(router.endpoint, router.model, key, state, questions,
                    float(timeout or router.timeout))
    info["elapsed_ms"] = int((time.time() - t0) * 1000)
    if payload is None:
        return None, {**info, "error": "no_response"}
    if "__error__" in payload:
        return None, {**info, "error": str(payload["__error__"])}
    choice = ((payload.get("answers") or {}).get("template") or {})
    label = choice.get("choice") if isinstance(choice, dict) else None
    if not label or str(label) not in names:
        return None, {**info, "error": "bad_label", "label": str(label)}
    return str(label), {**info, "via": "jev", "confidence": choice.get("confidence")}


async def choose(
    what: str,
    facts: str,
    names: Sequence[str],
    descs: dict[str, str],
    *,
    timeout: float | None = None,
) -> tuple[str | None, dict[str, Any]]:
    """异步薄壳：把阻塞的 HTTP 丢进线程（**不占** viz-service 的执行名额 —— 这是网络等待，
    不是 CPU 作业）。"""
    return await asyncio.to_thread(choose_sync, what, facts, list(names), descs, timeout=timeout)


__all__ = ["choose", "choose_sync", "choose_flat", "choose_flat_sync",
           "CUSTOM_DESC", "META_CRITERION", "_criteria_payload", "_meta_criterion"]
