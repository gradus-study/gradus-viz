"""文本小工具 —— 全目录唯一实现（不得再各写一份 `...(截断)...`）。"""

from __future__ import annotations

import json
from typing import Any


def tail(text: str | None, limit: int) -> str:
    """截尾：超长就保留最后 `limit` 个字符，前面加 `...(截断)...`。"""
    if text is None:
        return ""
    if len(text) <= limit:
        return text
    return "...(截断)..." + text[-limit:]


def json_text(payload: Any) -> str:
    """MCP 工具的回包：JSON 字符串，**不转义非 ASCII**（模型看到的仍是中文）。"""
    return json.dumps(payload, ensure_ascii=False)
