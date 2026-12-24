"""Jev 闭集决策：拼 state、发题、校验答案、按阈值取舍。

协议：**不是 chat 模型**——

    POST https://openrouter.ai/api/alpha/decisions
    {"model":"typesafe/jev-1.14","state":"…","questions":{…}} → {"answers":{…}}

两个题面（闭集）：
  ① `channel`   = `type:"choice"`，criteria 的**键**就是候选（`{none,chart,diagram,engine}`）
  ② `confidence`= `type:"noul"`（0–1）

端点的行为：
  1. `noul` **不能带 criteria** → 端点回 **HTTP 400**（硬拒）。
  2. `state` 至少能收 16000 字符。默认取 8000：4000 会把「两轮判断」退化成「一轮半」。
  3. 失败返回 `None`；429/500/502/503/504 与「HTTP 200 但 body 含 rate limit」
     → `sleep(6*(n+1))`；其它异常 → `sleep(3*(n+1))`；最多 4 次。

依赖注入：`transport(state, questions, timeout) -> Optional[dict]`，默认走
`viz_core.llm.decisions.DecisionTransport`；测试用桩替换，不碰网络。
"""
from __future__ import annotations

import copy
import html
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

# The HTTP transport and its backoff live in viz_core.llm.decisions;
# MAX_ATTEMPTS / RETRY_HTTP_CODES stay importable from here for existing callers.
from .llm.decisions import MAX_ATTEMPTS, RETRY_HTTP_CODES, DecisionTransport  # noqa: F401 - re-export

# ── 默认值与闭集边界 ────────────────────────────────────────────────────────
# 具体 decision 的候选/文案由调用方提供（路由资产在 viz-router/prompts/jev/）。
DEFAULT_ENDPOINT = "https://openrouter.ai/api/alpha/decisions"
DEFAULT_MODEL = "typesafe/jev-1.14"
DEFAULT_API_KEY_ENV = "OPENROUTER_API_KEY"
DEFAULT_TIMEOUT = 45.0
DEFAULT_CONTEXT_CHARS = 8000          # 4000 would often cut prev_assistant away entirely, and then a
                                      # repeated drawing request is no longer recognised as repeated.
DEFAULT_MIN_CONFIDENCE = 0.3
# Low on purpose: with long criteria the calibrated `noul` drops as far as 0.32 on correct answers,
#   so 0.5 would reject them. A wrong drawing is cheap to skip; only very low confidence is refused.
TOP_PROB_RESCUE = 0.75                # noul 低于阈值但 top-prob 一边倒时的救援线

ASSET_IMAGE_HEADER = "TypeSafe-Danger-Zone-Images"

# 教学触发块：**行首**匹配（不用裸子串 —— 用户正文里提到 `[TM]` 会误伤）。
# 允许前导空格，缩进的提示词骨架也应当命中；这仍不会引入子串误伤。
TEACHING_BLOCK_RE = re.compile(r"^[ \t]*\[TM\]\s*\{", re.MULTILINE)

# 卡片印记（② 的净化依据）：命中即认为「上一轮出了图」，摘要成「上轮已画：<通道>|<要点>」
CARD_HTML_SIGNATURES: Tuple[str, ...] = (
    "viz-card",
    "viz-stage",
    "data-viz-",
    'class="viz-',
    "plotly-graph-div",
)
CARD_META_RE = re.compile(
    r'<meta\s+name=["\']viz-card["\']\s+content=["\']([^"\']*)["\']', re.IGNORECASE
)
CARD_SUMMARY_PREFIX = "上轮已画："
CARD_SUMMARY_UNKNOWN = "卡片（通道未知）"

# OWUI 把 Tool 返回的 HTMLResponse 变成 embed 后，tool 结果回显会长这样（② 要剥掉）
TOOL_ECHO_RE = re.compile(
    r'^\s*\{\s*"status"\s*:\s*"(?:success|error)"\s*,\s*"code"\s*:\s*"ui_component".*$',
    re.MULTILINE,
)
_SCRIPT_RE = re.compile(r"<script\b[^>]*>.*?</script\s*>", re.IGNORECASE | re.DOTALL)
_STYLE_RE = re.compile(r"<style\b[^>]*>.*?</style\s*>", re.IGNORECASE | re.DOTALL)
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
# 标签剥离：**要求属性形如 `k=v` 或没有属性** —— 这样正文里的 `a<b and c>` 不会被吃掉。
_TAG_RE = re.compile(
    # 分支①：带属性的标签（**每个属性都必须有值** —— 于是正文里的 `a<b and c>` 不会被当成标签吃掉）
    r"</?[a-zA-Z][a-zA-Z0-9-]*"
    r"(?:\s+[a-zA-Z_:][-a-zA-Z0-9_:]*(?:\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+)))+"
    r"\s*/?>"
    # 分支②：无属性的标签（`<div>` / `<br/>` / `</div>` / `<p>`）
    r"|</?[a-zA-Z][a-zA-Z0-9-]*\s*/?>"
)

ELLIPSIS = "…（已截断）"

L_PREV_USER = "【上一轮·用户】"
L_PREV_ASSISTANT = "【上一轮·助手】"
L_CUR_USER = "【本轮·用户】"


# ── 纯函数（无 IO，直接可测）───────────────────────────────────────────────
def text_of(message: Any) -> str:
    """把 OWUI 的 message.content 取成纯文本（兼容多模态 parts 列表）。"""
    if message is None:
        return ""
    if isinstance(message, str):
        return message
    if isinstance(message, dict):
        content = message.get("content", "")
    else:
        content = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, (list, tuple)):
        parts = []
        for item in content:
            if isinstance(item, dict):
                parts.append(str(item.get("text") or ""))
            else:
                parts.append(str(item))
        return "\n".join(p for p in parts if p)
    return str(content or "")


def card_signature(text: str) -> Optional[str]:
    """若文本里有卡片 HTML，返回 `<通道>|<要点>`（拿不到通道时给 `卡片（通道未知）`）。"""
    blob = text or ""
    hit = any(sig in blob for sig in CARD_HTML_SIGNATURES)
    if not hit:
        return None
    m = CARD_META_RE.search(blob)
    if m:
        meta = html.unescape(m.group(1)).strip()
        return meta or CARD_SUMMARY_UNKNOWN
    return CARD_SUMMARY_UNKNOWN


def strip_rich(text: str) -> str:
    """② 的净化：剥掉卡片 HTML / embeds / 工具回显，只留正文；出过图则加一行摘要。

    不剥的话，② 的体积会被 HTML 撑爆，Jev 还会误判「已经画过了」（哪怕上轮其实画失败了）。
    ⇒ 顺序：先记卡片印记（失败与否由后文决定），再逐层剥标签，最后把摘要放回最前面。
    """
    blob = text or ""
    sig = card_signature(blob)
    out = _SCRIPT_RE.sub(" ", blob)
    out = _STYLE_RE.sub(" ", out)
    out = _COMMENT_RE.sub(" ", out)
    out = _TAG_RE.sub(" ", out)
    out = html.unescape(out)
    out = TOOL_ECHO_RE.sub("", out)
    out = re.sub(r"[ \t]+\n", "\n", out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    if sig:
        head = CARD_SUMMARY_PREFIX + sig
        return head + ("\n" + out if out else "")
    return out


def cut_head(text: str, limit: int) -> Tuple[str, bool]:
    """保留头部、截掉尾部。返回 `(文本, 是否真的截断)`。"""
    text = text or ""
    if limit >= len(text):
        return text, False
    if limit <= 0:
        return "", True
    if limit <= len(ELLIPSIS):
        return ELLIPSIS[:limit], True
    return text[: limit - len(ELLIPSIS)] + ELLIPSIS, True


def clamp01(value: Any, default: float = 0.0) -> float:
    try:
        x = float(value)
    except (TypeError, ValueError):
        return default
    if x != x:                      # NaN
        return default
    return 0.0 if x < 0.0 else (1.0 if x > 1.0 else x)


@dataclass
class Turns:
    """三段上下文（固定两轮，`cur_user` 是触发判断的直接依据）。"""

    prev_user: str = ""
    prev_assistant: str = ""
    cur_user: str = ""

    def as_list(self) -> List[Dict[str, str]]:
        return [
            {"role": "user", "content": self.prev_user},
            {"role": "assistant", "content": self.prev_assistant},
            {"role": "user", "content": self.cur_user},
        ]


@dataclass
class RouteDecision:
    """`/route` 的结果（JSON 可序列化；**只出闭集标签，不出事实**）。"""

    channel: str = "none"
    confidence: float = 0.0
    choice_confidence: float = 0.0
    probabilities: Dict[str, float] = field(default_factory=dict)
    label_reason: str = ""
    backoff: str = ""                 # "" | "teaching"
    truncated: bool = False
    state_chars: int = 0
    answered: bool = False            # jev 给出可用答案？
    below_threshold: bool = False
    rescued_by_top_prob: bool = False # noul 保守但标签分布一边倒（top≥0.75）→ 相信标签
    error: str = ""                   # 闭集：""|no_key|no_endpoint|http_<code>|bad_shape|bad_label|backoff_teaching|<Exception>
    elapsed_ms: int = 0

    @property
    def inject(self) -> bool:
        """是否该往本轮注入（拿着答案、通道非 none、没退避、置信度达标）。"""
        return bool(self.answered and not self.backoff and self.channel != "none")

    def as_dict(self) -> Dict[str, Any]:
        return {
            "channel": self.channel,
            "confidence": round(self.confidence, 4),
            "choice_confidence": round(self.choice_confidence, 4),
            "probabilities": {k: round(clamp01(v), 4) for k, v in self.probabilities.items()},
            "label_reason": self.label_reason,
            "backoff": self.backoff,
            "truncated": self.truncated,
            "state_chars": self.state_chars,
            "answered": self.answered,
            "below_threshold": self.below_threshold,
            "rescued_by_top_prob": self.rescued_by_top_prob,
            "error": self.error,
            "elapsed_ms": self.elapsed_ms,
            "inject": self.inject,
        }


# ── 客户端 ─────────────────────────────────────────────────────────────────
class VizRouter:
    """jev 闭集决策客户端。**唯一**读 key 的地方（env / 阀门由调用方注入）。

    依赖注入：`transport(state, questions, timeout) -> Optional[dict]`，默认走 DecisionTransport；
    单测/离线自测用桩替换，不碰网络。
    """

    def __init__(
        self,
        endpoint: str = "",
        model: str = "",
        api_key: str = "",
        api_key_env: str = "",
        timeout: float = 0.0,
        context_chars: int = DEFAULT_CONTEXT_CHARS,
        min_confidence: float = DEFAULT_MIN_CONFIDENCE,
        scan_user_messages: bool = False,
        transport: Optional[Callable[[str, Dict[str, Any], float], Optional[Dict[str, Any]]]] = None,
        log: Optional[Callable[[str], None]] = None,
        question_template: Optional[Mapping[str, Any]] = None,
        valid_labels: Optional[Sequence[str]] = None,
        answer_key: str = "channel",
        asset_transport: Optional[
            Callable[[Dict[str, Any], Dict[str, str], float], Optional[Dict[str, Any]]]
        ] = None,
    ) -> None:
        self.endpoint = (endpoint or DEFAULT_ENDPOINT).strip()
        self.model = (model or DEFAULT_MODEL).strip()
        self.api_key = (api_key or "").strip()
        self.api_key_env = (api_key_env or DEFAULT_API_KEY_ENV).strip()
        self.timeout = float(timeout or DEFAULT_TIMEOUT)
        try:
            self.context_chars = int(context_chars or DEFAULT_CONTEXT_CHARS)
        except (TypeError, ValueError):
            self.context_chars = DEFAULT_CONTEXT_CHARS
        if self.context_chars <= 0:
            self.context_chars = DEFAULT_CONTEXT_CHARS
        self.min_confidence = clamp01(min_confidence, DEFAULT_MIN_CONFIDENCE)
        self.scan_user_messages = bool(scan_user_messages)
        self.transport = transport
        # Image-asset transport receives (wire_body, sanitized_headers, timeout)
        # so callers can test exact request shape without network or key access.
        self.asset_transport = asset_transport
        self.log = log or (lambda _msg: None)
        self.question_template = dict(question_template or {})
        self.valid_labels = tuple(valid_labels or ())
        self.answer_key = str(answer_key or "channel")
        self.calls = 0                       # 计数：命中退避时必须是 0

    # ① key / 配置解析（优先级：显式入参 ＞ env ＞ 内置默认）
    def resolve_key(self) -> str:
        return self.api_key or os.environ.get(self.api_key_env, "") or ""

    def key_configured(self) -> bool:
        """只报存在性，**绝不外露值**。"""
        return bool(self.resolve_key())

    # ② 教学退避
    def teaching_backoff(self, messages: Optional[Sequence[Any]]) -> bool:
        """`role=="system"` 的消息里，**行首**命中 `[TM]{` → 教学轮（判定顺序第一条）。

        默认只扫 system：触发块由提示词注入，总在 system 消息里独占一行。
        `scan_user_messages=True` 时把**首条 user** 也扫一遍。
        """
        roles = ("system", "user") if self.scan_user_messages else ("system",)
        seen_user = False
        for msg in messages or []:
            role = (msg.get("role") if isinstance(msg, dict) else None) or ""
            if role not in roles:
                continue
            if role == "user":
                if seen_user:
                    continue
                seen_user = True
            if TEACHING_BLOCK_RE.search(text_of(msg)):
                return True
        return False

    # ③ 三段上下文 → state（② → ① 裁剪，cur_user 永不裁）
    def turns_from_messages(self, messages: Optional[Sequence[Any]]) -> Turns:
        """从 OWUI 的 `body["messages"]` 取「上一轮问 / 上一轮答 / 本轮问」。"""
        users: List[str] = []
        last_assistant = ""
        for msg in messages or []:
            role = (msg.get("role") if isinstance(msg, dict) else None) or ""
            content = text_of(msg)
            if role == "user":
                users.append(content)
            elif role in ("assistant", "model") and content.strip():
                last_assistant = content
        cur = users[-1] if users else ""
        prev_u = users[-2] if len(users) >= 2 else ""
        return Turns(prev_user=prev_u, prev_assistant=last_assistant, cur_user=cur)

    def build_state(self, turns: Turns, budget: int = 0) -> Tuple[str, bool, int]:
        """按预算拼 `state`。**裁剪顺序 ② → ①**：先砍 `prev_assistant`，`cur_user` 永不砍。"""
        limit = int(budget or self.context_chars)
        prev_user = (turns.prev_user or "").strip()
        prev_assistant = strip_rich(turns.prev_assistant)
        cur_user = (turns.cur_user or "").strip()

        blocks: List[List[Any]] = []          # [标签, 正文, key]
        if prev_user:
            blocks.append([L_PREV_USER, prev_user, "prev_user"])
        if prev_assistant:
            blocks.append([L_PREV_ASSISTANT, prev_assistant, "prev_assistant"])
        blocks.append([L_CUR_USER, cur_user, "cur_user"])

        # 固定开销 = 所有标签 + 换行 + cur_user（永不裁，直接计满）
        fixed = sum(len(blk[0]) + 1 for blk in blocks) + (len(blocks) - 1) + len(cur_user)
        # cur_user 自己就超预算 → 仍然原样送出（只标 truncated，不裁它）
        truncated = (limit - fixed) < 0
        avail = 0 if truncated else (limit - fixed)

        for key in ("prev_user", "prev_assistant"):     # ① 优先拿额度（= 先砍 ②）
            for blk in blocks:
                if blk[2] != key:
                    continue
                cut, was = cut_head(blk[1], min(len(blk[1]), avail))
                truncated = truncated or was
                avail -= len(cut)
                blk[1] = cut

        blocks = [blk for blk in blocks if (blk[1] or "").strip()]
        state = "\n".join("%s\n%s" % (blk[0], blk[1]) for blk in blocks)
        return state, truncated, len(state)

    # ④ 题面：由调用方注入的 prompt/data 资产定义，core 不拥有 decision wording。
    def questions(self, template: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
        source = self.question_template if template is None else template
        return copy.deepcopy(dict(source or {}))

    # ⑤ 调用（失败一律 None）
    def _post(self, state: str, questions: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        key = self.resolve_key()
        if not key:
            self.log("[jev] 无 key（env %s 未配置）→ 跳过" % self.api_key_env)
            return {"__error__": "no_key"}
        if not self.endpoint:
            self.log("[jev] 无 endpoint → 跳过")
            return {"__error__": "no_endpoint"}
        self.calls += 1
        if self.transport is not None:
            return self.transport(state, questions, self.timeout)

        body = {"model": self.model, "state": state, "questions": questions}
        out = DecisionTransport().post(
            self.endpoint,
            body,
            {"Content-Type": "application/json", "Authorization": "Bearer " + key},
            self.timeout,
        )
        if out.kind == "ok":
            return dict(out.data or {})
        if out.kind == "bad_shape":
            self.log("[jev] 返回异常结构：%s" % out.detail)
        elif out.kind == "http":
            self.log("[jev] HTTP %s" % out.status)
            return {"__error__": "http_%s" % out.status}
        elif out.kind == "exception":
            self.log("[jev] 调用失败：%s" % out.detail)
        return None

    def ask_with_assets(
        self,
        state: Any,
        questions: Mapping[str, Any],
        assets: Mapping[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """POST one image-asset decision request. Never raises; never logs the key.

        Wire: ``{"model", "state", "questions", "assets"}`` plus the
        ``TypeSafe-Danger-Zone-Images: true`` header.  ``asset_transport`` is a
        test hook receiving ``(wire_body, sanitized_headers, timeout)``; the
        headers passed to it intentionally omit ``Authorization`` so callers
        cannot observe or accidentally persist the API key.
        """
        try:
            key = self.resolve_key()
            if not key:
                self.log("[jev] no key (env %s unset) -> asset request skipped" % self.api_key_env)
                return None
            if not self.endpoint:
                self.log("[jev] no endpoint -> asset request skipped")
                return None
            if not isinstance(questions, Mapping) or not isinstance(assets, Mapping):
                return None

            body: Dict[str, Any] = {
                "model": self.model,
                "state": state,
                "questions": copy.deepcopy(dict(questions)),
                "assets": copy.deepcopy(dict(assets)),
            }
            sanitized_headers = {
                "Content-Type": "application/json",
                ASSET_IMAGE_HEADER: "true",
            }
            self.calls += 1
            if self.asset_transport is not None:
                try:
                    out = self.asset_transport(body, dict(sanitized_headers), self.timeout)
                except Exception:  # noqa: BLE001 - injected transport must never break caller
                    return None
                return out if isinstance(out, dict) and "answers" in out else None

            headers = dict(sanitized_headers)
            headers["Authorization"] = "Bearer " + key
            out = DecisionTransport().post(self.endpoint, body, headers, self.timeout)
            if out.kind == "ok":
                return dict(out.data or {})
            if out.kind == "bad_shape":
                self.log("[jev] asset response bad shape: %s" % out.detail)
            elif out.kind == "http":
                self.log("[jev] asset HTTP %s" % out.status)
            elif out.kind == "exception":
                self.log("[jev] asset request failed: %s" % out.exc_type)
            return None
        except Exception:  # noqa: BLE001 - public API never raises
            return None

    # ⑥ 决策
    def decide(
        self,
        turns: Optional[Turns] = None,
        messages: Optional[Sequence[Any]] = None,
        budget: int = 0,
        questions: Optional[Mapping[str, Any]] = None,
        valid_labels: Optional[Sequence[str]] = None,
        answer_key: Optional[str] = None,
    ) -> RouteDecision:
        """判定顺序：**教学退避最先** → 拼 state（②→① 裁剪）→ 调 jev → 闭集阈值。"""
        t0 = time.time()
        if turns is None:
            turns = self.turns_from_messages(messages)
        if messages is not None and self.teaching_backoff(messages):
            return RouteDecision(
                channel="none",
                backoff="teaching",
                error="backoff_teaching",
                elapsed_ms=int((time.time() - t0) * 1000),
            )

        state, truncated, chars = self.build_state(turns, budget)
        decision = RouteDecision(truncated=truncated, state_chars=chars)
        qs = self.questions(questions)
        key = str(answer_key or self.answer_key)
        labels = tuple(valid_labels or self.valid_labels
                       or ((qs.get(key) or {}).get("criteria") or {}).keys())
        if not qs or not labels:
            decision.error = "missing_questions"
            return decision
        payload = self._post(state, qs)
        decision.elapsed_ms = int((time.time() - t0) * 1000)
        if payload is None:
            return decision
        if "__error__" in payload:
            decision.error = str(payload["__error__"])
            return decision

        answers = payload.get("answers") or {}
        choice = answers.get(key) or {}
        label = choice.get("choice") if isinstance(choice, dict) else None
        decision.answered = True
        decision.confidence = clamp01(
            (answers.get("confidence") or {}).get("noul")
            if isinstance(answers.get("confidence"), dict)
            else None
        )
        if isinstance(choice, dict):
            decision.choice_confidence = clamp01(choice.get("confidence"))
            probs = choice.get("probabilities") or {}
            if isinstance(probs, dict):
                decision.probabilities = {str(k): clamp01(v) for k, v in probs.items()}
                top = sorted(
                    ((k, v) for k, v in decision.probabilities.items() if clamp01(v) > 0),
                    key=lambda kv: kv[1],
                    reverse=True,
                )[:2]
                decision.label_reason = " / ".join("%s %.2f" % (k, v) for k, v in top)
        if not label or str(label) not in labels:
            decision.channel = "none"
            decision.error = "bad_label"
            return decision
        decision.channel = str(label)
        if decision.confidence < self.min_confidence:
            # noul 是"整体校准把握"，会保守到与标签分布背离（top 0.99 / noul 0.47）。
            # 一边倒的分布（top≥TOP_PROB_RESCUE）说明标签本身没什么悬念，相信标签；
            # 分布分裂且 noul 低才是真的拿不准 → 静默。
            top_prob = max((clamp01(v) for v in decision.probabilities.values()), default=0.0)
            if top_prob >= TOP_PROB_RESCUE:
                decision.rescued_by_top_prob = True
            else:
                decision.below_threshold = True
                decision.channel = "none"
        return decision
