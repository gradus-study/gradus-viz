"""sanitize —— 按 JSON Schema 净化模型给的语义值。

净化做的事（都能**无损猜回意图**）：
  · 多余键丢弃（折线图没有 `unit` 字段）；
  · 枚举外取值丢弃，让 schema 默认值生效（`kind="request"`）；
  · “单必填字符串字段的对象列表”允许用裸字符串简写（`notes=["…"]`）；
  · `anyOf` / `oneOf` 按分支逐个尝试，取第一个**严格通过**的分支；
  · 模式要求字符串、值是数字时转成字符串——**只做这一种类型转换**。

**必填**字段一律不猜（留给调用方回一句“还缺哪些键”）。分支选择**不删字段来凑通过**：
一个分支只有在“类型对、没有多余键、必填键齐全、枚举内”时才算通过；没有分支通过就原样返回，
让校验报出真实错误（再由修复回合处理）。数字转字符串先试“不转换”，再试“转换”，
所以 `anyOf: [string, integer]` 里的整数仍选 integer 分支。
"""
from __future__ import annotations

from typing import Any, Mapping

_NUMBER = (int, float)


def deref(schema: Any, root: Mapping[str, Any], depth: int = 0) -> Any:
    """把 `{"$ref": "#/$defs/X"}` 解析成真正的子 schema（pydantic 的嵌套模型都是这么引的）。

    ⚠ 少了这一步净化器会**静默失效**：`sequence.messages.items` 是
    `{"$ref": "#/$defs/SeqMessage"}`，看到 `$ref` 就当“没有约束”原样放行，
    `kind="request"` 一路穿到校验期变 400。
    """
    while isinstance(schema, Mapping) and "$ref" in schema and depth < 8:
        name = str(schema["$ref"]).rsplit("/", 1)[-1]
        defs = root.get("$defs") or root.get("definitions") or {}
        nxt = defs.get(name) if isinstance(defs, Mapping) else None
        if not isinstance(nxt, Mapping):
            break
        schema = nxt
        depth += 1
    return schema


class SchemaSanitizer:
    """递归净化。`misfits` 不为 None 时是“分支试探”模式：把不合处记下来，调用方据此判分支是否通过。"""

    def __init__(self, root: Mapping[str, Any], adjusted: list[str], *,
                 misfits: list[str] | None = None, coerce: bool = True) -> None:
        self.root = root
        self.adjusted = adjusted
        self.misfits = misfits
        self.coerce = coerce

    def run(self, value: Any, schema: Any, path: str) -> Any:
        schema = deref(schema, self.root)
        if not isinstance(schema, Mapping):
            return value
        if isinstance(schema.get("anyOf") or schema.get("oneOf"), list):
            return self._union(value, schema, path)
        stype = schema.get("type")
        if stype == "object" or (stype is None and isinstance(schema.get("properties"), Mapping)):
            return self._object(value, schema, path)
        if stype == "array" or (stype is None and "items" in schema):
            return self._array(value, schema, path)
        return self._leaf(value, schema, path)

    def _misfit(self, why: str) -> None:
        if self.misfits is not None:
            self.misfits.append(why)

    def _object(self, value: Any, schema: Mapping[str, Any], path: str) -> Any:
        if not isinstance(value, Mapping):
            self.adjusted.append(f"{path}: 期望对象，收到 {type(value).__name__} → 丢弃")
            self._misfit(f"{path}: 非对象")
            return None
        props = schema.get("properties") or {}
        out: dict[str, Any] = {}
        for key, raw in value.items():
            if key not in props:
                self.adjusted.append(f"{path}.{key}: 模板不认识这个键 → 丢弃")
                self._misfit(f"{path}.{key}: 多余键")
                continue
            cleaned = self.run(raw, props[key], f"{path}.{key}")
            if cleaned is not None:
                out[key] = cleaned
        for req in schema.get("required") or []:
            if req not in out:
                self._misfit(f"{path}.{req}: 缺必填")
        return out

    def _array(self, value: Any, schema: Mapping[str, Any], path: str) -> Any:
        if not isinstance(value, list):
            self.adjusted.append(f"{path}: 期望数组，收到 {type(value).__name__} → 丢弃")
            self._misfit(f"{path}: 非数组")
            return None
        # ⚠ items 先 deref 再判：不解引用就看不出“它是个对象”⇒ 字符串简写的自动包装会失效
        items = deref(schema.get("items") or {}, self.root)
        out_list: list[Any] = []
        for i, raw in enumerate(value):
            raw = self._shorthand(raw, items, f"{path}[{i}]")
            cleaned = self.run(raw, items, f"{path}[{i}]")
            if cleaned is not None:
                out_list.append(cleaned)
        return out_list

    def _shorthand(self, raw: Any, items: Any, path: str) -> Any:
        """“单必填字符串字段的对象”允许用裸字符串简写。"""
        if not (isinstance(raw, str) and isinstance(items, Mapping) and items.get("type") == "object"):
            return raw
        required = list(items.get("required") or [])
        props = items.get("properties") or {}
        if len(required) == 1 and props.get(required[0], {}).get("type") == "string":
            self.adjusted.append(f"{path}: 字符串 → {{{required[0]!r}: …}}")
            return {required[0]: raw}
        return raw

    def _leaf(self, value: Any, schema: Mapping[str, Any], path: str) -> Any:
        enum = schema.get("enum")
        if isinstance(enum, list) and enum and value not in enum:
            self.adjusted.append(f"{path}: {value!r} 不在 {enum} 里 → 丢弃（用模板默认值）")
            self._misfit(f"{path}: 枚举外")
            return None
        stype = schema.get("type")
        if stype == "string" and isinstance(value, _NUMBER) and not isinstance(value, bool):
            if self.coerce:
                self.adjusted.append(f"{path}: 数字 {type(value).__name__} → 字符串")
                return str(value)
            self._misfit(f"{path}: 数字不是字符串")
        elif not self._type_ok(stype, value):
            self._misfit(f"{path}: 类型不符")
        return value

    @staticmethod
    def _type_ok(stype: Any, value: Any) -> bool:
        if stype == "string":
            return isinstance(value, str)
        if stype == "integer":
            return isinstance(value, int) and not isinstance(value, bool)
        if stype == "number":
            return isinstance(value, _NUMBER) and not isinstance(value, bool)
        if stype == "boolean":
            return isinstance(value, bool)
        if stype == "null":
            return value is None
        return True

    def _union(self, value: Any, schema: Mapping[str, Any], path: str) -> Any:
        """逐个分支试：先“不转换数字”，再“允许转换”；取第一个严格通过的，没有则原样返回。"""
        branches = schema.get("anyOf") or schema.get("oneOf") or []
        for coerce in (False, True):
            for branch in branches:
                misfits: list[str] = []
                trial_adjusted: list[str] = []
                trial = SchemaSanitizer(self.root, trial_adjusted, misfits=misfits, coerce=coerce)
                out = trial.run(value, branch, path)
                if not misfits:
                    self.adjusted.extend(trial_adjusted)
                    return out
        self._misfit(f"{path}: 没有任何分支匹配")
        return value
