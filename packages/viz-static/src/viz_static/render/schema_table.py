"""schema_table —— 把模板 JSON Schema 的 `$defs` 展开成给模型看的字段表。

只发顶层 `properties` 不够：嵌套模型（如 circuit 的 `Element`）在 `$defs` 里，
模型看不到字段名、枚举值与类型，会按常识发明 `type` / `element` / `voltage` 键、
把 `value` 写成数字，最后被 `extra="forbid"` 的校验拒绝。字段表逐模型写出：字段名、类型、
"""
from __future__ import annotations

from types import MappingProxyType
from typing import Any, Mapping

_SCALARS = MappingProxyType({"string": "字符串", "integer": "整数", "number": "数值",
            "boolean": "布尔", "null": "null", "object": "对象"})


class SchemaFieldTable:
    """`$defs` → 每个嵌套模型一行的字段表（纯函数式，无状态）。"""

    def __init__(self, schema: Mapping[str, Any] | None) -> None:
        self.defs = dict((schema or {}).get("$defs") or {})

    def render(self) -> str:
        """每个嵌套模型一行；没有嵌套模型时回空串。"""
        return "\n".join(self._model_line(name, spec) for name, spec in self.defs.items()
                         if isinstance(spec, Mapping) and spec.get("properties"))

    def _model_line(self, name: str, spec: Mapping[str, Any]) -> str:
        required = set(spec.get("required") or [])
        forbid = "，不允许多余键" if spec.get("additionalProperties") is False else ""
        fields = "；".join(
            "%s: %s%s" % (key, self.type_text(prop), "（必填）" if key in required else "")
            for key, prop in (spec.get("properties") or {}).items())
        return "%s%s：%s" % (name, forbid, fields)

    def type_text(self, prop: Any) -> str:
        """一个字段的类型说明：枚举列全部取值，引用写模型名，联合写“A 或 B”。"""
        if not isinstance(prop, Mapping):
            return "任意"
        if "$ref" in prop:
            return str(prop["$ref"]).rsplit("/", 1)[-1]
        if isinstance(prop.get("enum"), list):
            return "枚举(%s)" % "|".join(str(v) for v in prop["enum"])
        for key in ("anyOf", "oneOf"):
            if isinstance(prop.get(key), list):
                return " 或 ".join(self.type_text(p) for p in prop[key])
        if prop.get("type") == "array":
            return "数组[%s]" % self.type_text(prop.get("items"))
        return _SCALARS.get(str(prop.get("type")), str(prop.get("type") or "任意"))
