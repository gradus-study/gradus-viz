"""params_errors —— 把 pydantic ValidationError 整理成短的字段级清单。

清单只含：字段路径 + 期望（类型 / 枚举 / 缺失 / 多余）+ 实际值的**类型**。
不含输入值原文、不含 pydantic 文档 URL；每项不超过 80 字符。联合类型（如
`Element | ParallelBlock`）每个分支都会各报一遍，这里只保留错误最少的那个分支。
"""
from __future__ import annotations

import re
from types import MappingProxyType
from typing import Any, Iterable, Mapping

ITEM_MAX_CHARS = 80
MESSAGE_MAX_ITEMS = 5

_GOT = MappingProxyType({"int": "整数", "float": "数值", "str": "字符串", "bool": "布尔",
        "list": "数组", "dict": "对象", "NoneType": "null"})
_EXPECT = MappingProxyType({"string_type": "字符串", "int_type": "整数", "int_parsing": "整数",
           "float_type": "数值", "float_parsing": "数值", "bool_type": "布尔",
           "bool_parsing": "布尔", "list_type": "数组", "dict_type": "对象",
           "model_type": "对象", "model_attributes_type": "对象"})
_URL_RE = re.compile(r"https?://\S+")


class ParamsErrorSummary:
    """一次校验失败的字段级清单。"""

    def __init__(self, errors: Iterable[Mapping[str, Any]]) -> None:
        self.errors = self._collapse_branches([dict(e) for e in errors])

    def items(self, limit: int = MESSAGE_MAX_ITEMS) -> list[str]:
        """最多 `limit` 项，每项 ≤ 80 字符。"""
        out = [self._item(e) for e in self.errors]
        return [text[:ITEM_MAX_CHARS] for text in out[:limit]]

    def message(self, template: str) -> str:
        """给调用方的失败消息：一句中文 + 最多 5 项清单。"""
        shown = self.items(MESSAGE_MAX_ITEMS)
        more = len(self.errors) - len(shown)
        tail = "（另有 %d 项）" % more if more > 0 else ""
        return "参数不合模板 %s 的 schema：%s%s" % (template, "；".join(shown), tail)

    @staticmethod
    def _is_branch_tag(seg: Any) -> bool:
        return isinstance(seg, str) and seg[:1].isupper()

    def _collapse_branches(self, errors: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """联合类型：同一元素下按分支标签（大驼峰的 loc 段）分组，只留错误最少的分支。"""
        groups: dict[tuple[Any, ...], dict[str, list[dict[str, Any]]]] = {}
        order: list[Any] = []
        for err in errors:
            loc = tuple(err.get("loc") or ())
            idx = next((i for i, s in enumerate(loc[:-1])
                        if isinstance(s, int) and self._is_branch_tag(loc[i + 1])), None)
            if idx is None:
                order.append(err)
                continue
            key = loc[:idx + 1]
            if key not in groups:
                groups[key] = {}
                order.append(key)
            groups[key].setdefault(str(loc[idx + 1]), []).append(err)
        return [e for item in order for e in
                ([item] if isinstance(item, dict) else self._best_branch(item, groups[item]))]

    @staticmethod
    def _best_branch(key: tuple[Any, ...], branches: dict[str, list[dict[str, Any]]]
                     ) -> list[dict[str, Any]]:
        # 错误最少者胜；并列时取走得更深的分支（错误的 loc 更长，说明它的结构已经匹配到更里层）
        best = min(branches.values(), key=lambda errs: (len(errs), -max(len(e["loc"]) for e in errs)))
        return [{**e, "loc": key + tuple(e["loc"][len(key) + 1:])} for e in best]

    @staticmethod
    def path(loc: Iterable[Any]) -> str:
        out = ""
        for seg in loc:
            out += "[%d]" % seg if isinstance(seg, int) else (("." if out else "") + str(seg))
        return out or "(根)"

    def _item(self, err: Mapping[str, Any]) -> str:
        path = self.path(err.get("loc") or ())
        kind = str(err.get("type") or "")
        got = _GOT.get(type(err.get("input")).__name__, type(err.get("input")).__name__)
        if kind == "missing":
            return "%s: 缺少必填字段" % path
        if kind == "extra_forbidden":
            return "%s: 不允许的字段（字段表里没有）" % path
        if kind in ("literal_error", "enum"):
            expected = str((err.get("ctx") or {}).get("expected") or "").replace("'", "")
            return "%s: 取值须为 %s，实际是%s" % (path, expected, got)
        if kind in _EXPECT:
            return "%s: 应为%s，实际是%s" % (path, _EXPECT[kind], got)
        return "%s: %s" % (path, _URL_RE.sub("", str(err.get("msg") or kind)).strip())
