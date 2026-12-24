"""可视化入口契约（contracts/）的离线一致性测试。

只读 contracts/ 下的 JSON：不 import 服务实现，不访问网络。
已发布语言以 AGENTS.md §6.1 为准：
请求不带聊天原文、学生信息、人设、产物归属、步骤、替代文字、数据引用，
也不暴露提供方内部的模板、通道、门禁。
"""
from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path
from typing import Any, Iterator

from jsonschema import Draft202012Validator

CONTRACTS = Path(__file__).resolve().parents[1] / "contracts"
SCHEMA_PATHS = sorted(CONTRACTS.glob("*.v1.json"))

# 已发布语言里不得出现的字段名（AGENTS.md §6.1）。
FORBIDDEN_FIELDS = frozenset({
    # 聊天原文
    "messages", "prev_user", "prev_assistant", "user_text", "context_ref",
    "chat_history",
    # 学生信息、人设与产物归属
    "audience", "owner", "user_id", "session_id", "turn_id", "series_id",
    "persona", "student_id", "learner_id", "profile",
    # 请求里不得出现的字段
    "steps", "alt_text", "data_ref", "glossary",
    # 提供方与入口内部词
    "channel", "channels", "template", "provider", "providers", "renderer",
    "capability", "media_type", "gate", "routing", "route", "force_channel",
    "problems", "findings", "source", "jobid", "job_id",
})

REQUIRED_ERROR_CODES = frozenset({
    "invalid_category", "empty_facts", "queue_full", "timeout",
    "gate_failed", "render_failed", "cancelled",
})
CATEGORIES = {"diagram", "chart", "clip", "geogebra", "structure3d"}


def load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def schema_by_name() -> dict[str, dict[str, Any]]:
    return {p.stem: load(p) for p in SCHEMA_PATHS}


def role_validator(schema: dict[str, Any], role: str) -> Draft202012Validator:
    def_name = schema["x-roles"][role]
    return Draft202012Validator({"$ref": f"#/$defs/{def_name}",
                                 "$defs": schema["$defs"]})


def property_names(node: Any) -> Iterator[str]:
    """schema 里所有 properties 的字段名（含 if/then 等子 schema）。"""
    if isinstance(node, dict):
        props = node.get("properties")
        if isinstance(props, dict):
            yield from props
        for value in node.values():
            yield from property_names(value)
    elif isinstance(node, list):
        for value in node:
            yield from property_names(value)


def example_paths(stem: str) -> list[Path]:
    return sorted((CONTRACTS / "examples" / stem).glob("*.json"))


class SchemaShapeTest(unittest.TestCase):
    def test_schemas_exist_and_are_valid(self) -> None:
        self.assertEqual(
            [p.stem for p in SCHEMA_PATHS],
            ["viz.artifact_delete.v1", "viz.capabilities.v1", "viz.error.v1",
             "viz.receipt.v1", "viz.render_batch.v1"])
        for path in SCHEMA_PATHS:
            with self.subTest(schema=path.stem):
                schema = load(path)
                Draft202012Validator.check_schema(schema)
                self.assertEqual(schema["$id"], f"urn:gradus:contract:{path.stem}")
                self.assertEqual(
                    schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
                self.assertTrue(schema["x-roles"])

    def test_no_forbidden_fields(self) -> None:
        for path in SCHEMA_PATHS:
            with self.subTest(schema=path.stem):
                leaked = set(property_names(load(path))) & FORBIDDEN_FIELDS
                self.assertEqual(leaked, set())

    def test_closed_sets_agree_across_schemas(self) -> None:
        schemas = schema_by_name()
        request = schemas["viz.render_batch.v1"]["$defs"]["RenderItem"]
        receipt = schemas["viz.receipt.v1"]["$defs"]["Receipt"]
        entry = schemas["viz.capabilities.v1"]["$defs"]["CategoryEntry"]
        self.assertEqual(set(request["properties"]["category"]["enum"]), CATEGORIES)
        self.assertEqual(set(receipt["properties"]["category"]["enum"]), CATEGORIES)
        self.assertEqual(set(entry["properties"]["category"]["enum"]), CATEGORIES)
        self.assertEqual(
            set(receipt["properties"]["status"]["enum"]),
            {"pending", "ready", "failed"})
        codes = set(schemas["viz.receipt.v1"]["$defs"]["ReceiptError"]
                    ["properties"]["code"]["enum"])
        self.assertTrue(REQUIRED_ERROR_CODES <= codes)
        presentation = schemas["viz.receipt.v1"]["$defs"]["Presentation"]
        self.assertEqual(set(presentation["properties"]["mode"]["enum"]),
                         {"inline_html", "inline_video", "fullscreen"})


class ExamplesTest(unittest.TestCase):
    def test_every_example_validates(self) -> None:
        for path in SCHEMA_PATHS:
            schema = load(path)
            paths = example_paths(path.stem)
            with self.subTest(schema=path.stem):
                self.assertTrue(2 <= len(paths) <= 3,
                                f"{path.stem}: {len(paths)} examples, want 2-3")
            for example in paths:
                role = example.name.split(".")[0]
                with self.subTest(schema=path.stem, example=example.name):
                    self.assertIn(role, schema["x-roles"])
                    role_validator(schema, role).validate(load(example))

    def test_every_role_has_an_example(self) -> None:
        for path in SCHEMA_PATHS:
            schema = load(path)
            roles = {p.name.split(".")[0] for p in example_paths(path.stem)}
            with self.subTest(schema=path.stem):
                self.assertEqual(roles, set(schema["x-roles"]))


class RequestBoundaryTest(unittest.TestCase):
    """规格反例：请求侧的禁止字段与上限。"""

    def setUp(self) -> None:
        self.schema = load(CONTRACTS / "viz.render_batch.v1.json")
        self.validator = role_validator(self.schema, "request")
        self.base = load(CONTRACTS / "examples" / "viz.render_batch.v1"
                         / "request.circuit.json")

    def assertInvalid(self, body: dict[str, Any]) -> None:
        self.assertFalse(self.validator.is_valid(body), body)

    def test_base_is_valid(self) -> None:
        self.validator.validate(self.base)

    def test_required_fields(self) -> None:
        for field in ("artifact_id", "category", "description", "facts"):
            body = copy.deepcopy(self.base)
            del body["items"][0][field]
            with self.subTest(field=field):
                self.assertInvalid(body)
        body = copy.deepcopy(self.base)
        del body["idempotency_key"]
        self.assertInvalid(body)

    def test_empty_facts_rejected(self) -> None:
        body = copy.deepcopy(self.base)
        body["items"][0]["facts"] = []
        self.assertInvalid(body)

    def test_blank_text_rejected(self) -> None:
        for text in ("", "   "):
            body = copy.deepcopy(self.base)
            body["items"][0]["facts"] = [{"text": text}]
            with self.subTest(text=text):
                self.assertInvalid(body)
        body = copy.deepcopy(self.base)
        body["items"][0]["description"] = "  "
        self.assertInvalid(body)

    def test_fact_is_text_or_table_not_both(self) -> None:
        body = copy.deepcopy(self.base)
        body["items"][0]["facts"] = [{"text": "电源 12 V",
                                      "table": {"columns": ["a"], "rows": [[1]]}}]
        self.assertInvalid(body)
        body["items"][0]["facts"] = [{}]
        self.assertInvalid(body)

    def test_unknown_category_rejected(self) -> None:
        for category in ("anatomy3d", "video", "示意图", ""):
            body = copy.deepcopy(self.base)
            body["items"][0]["category"] = category
            with self.subTest(category=category):
                self.assertInvalid(body)

    def test_forbidden_item_fields_rejected(self) -> None:
        for field in ("steps", "alt_text", "data_ref", "audience", "persona",
                      "session_id", "turn_id", "context_ref", "template",
                      "channel", "key", "owner", "user_id"):
            body = copy.deepcopy(self.base)
            body["items"][0][field] = "x"
            with self.subTest(field=field):
                self.assertInvalid(body)

    def test_forbidden_batch_fields_rejected(self) -> None:
        for field in ("session_id", "turn_id", "owner", "series_id", "messages"):
            body = copy.deepcopy(self.base)
            body[field] = "x"
            with self.subTest(field=field):
                self.assertInvalid(body)

    def test_limits(self) -> None:
        cases = []
        body = copy.deepcopy(self.base)
        body["items"] = [body["items"][0]] * 9
        cases.append(("nine_items", body))
        body = copy.deepcopy(self.base)
        body["items"] = []
        cases.append(("no_items", body))
        body = copy.deepcopy(self.base)
        body["idempotency_key"] = "k" * 201
        cases.append(("long_key", body))
        body = copy.deepcopy(self.base)
        body["items"][0]["artifact_id"] = "9F1C2A4B6D8E0F1234567890ABCDEF12"
        cases.append(("uppercase_handle", body))
        body = copy.deepcopy(self.base)
        body["items"][0]["description"] = "图" * 1501
        cases.append(("long_description", body))
        body = copy.deepcopy(self.base)
        body["items"][0]["facts"] = [{"text": "事实"}] * 21
        cases.append(("too_many_facts", body))
        body = copy.deepcopy(self.base)
        body["items"][0]["facts"] = [{"text": "事" * 1001}]
        cases.append(("long_fact", body))
        body = copy.deepcopy(self.base)
        body["items"][0]["facts"] = [{"table": {
            "columns": [f"c{i}" for i in range(9)],
            "rows": [[0] * 9]}}]
        cases.append(("nine_columns", body))
        body = copy.deepcopy(self.base)
        body["items"][0]["facts"] = [{"table": {
            "columns": ["a"], "rows": [[i] for i in range(51)]}}]
        cases.append(("fifty_one_rows", body))
        for name, case in cases:
            with self.subTest(case=name):
                self.assertInvalid(case)

    def test_table_fact_valid(self) -> None:
        body = load(CONTRACTS / "examples" / "viz.render_batch.v1"
                    / "request.table.json")
        self.validator.validate(body)


class ReceiptBoundaryTest(unittest.TestCase):
    """规格反例：回执的状态约束与闭集。"""

    def setUp(self) -> None:
        self.schema = load(CONTRACTS / "viz.receipt.v1.json")
        self.validator = role_validator(self.schema, "receipt")
        self.ready = load(CONTRACTS / "examples" / "viz.receipt.v1"
                          / "receipt.ready_video.json")
        self.failed = load(CONTRACTS / "examples" / "viz.receipt.v1"
                           / "receipt.failed.json")

    def assertInvalid(self, body: dict[str, Any]) -> None:
        self.assertFalse(self.validator.is_valid(body), body)

    def test_pending_carries_nothing(self) -> None:
        pending = copy.deepcopy(self.ready)
        pending["status"] = "pending"
        self.assertInvalid(pending)  # presentation/entry_url 仍非 null
        pending["presentation"] = None
        pending["entry_url"] = None
        self.validator.validate(pending)
        pending["error"] = {"code": "timeout", "message": "超时"}
        self.assertInvalid(pending)

    def test_ready_requires_presentation_and_entry(self) -> None:
        for field in ("presentation", "entry_url"):
            body = copy.deepcopy(self.ready)
            body[field] = None
            with self.subTest(field=field):
                self.assertInvalid(body)
        body = copy.deepcopy(self.ready)
        body["error"] = {"code": "timeout", "message": "超时"}
        self.assertInvalid(body)

    def test_failed_requires_error_only(self) -> None:
        body = copy.deepcopy(self.failed)
        body["error"] = None
        self.assertInvalid(body)
        body = copy.deepcopy(self.failed)
        body["presentation"] = self.ready["presentation"]
        self.assertInvalid(body)

    def test_error_codes_closed(self) -> None:
        for code in ("batch_failed", "escape_needs_code", "audit_failed", ""):
            body = copy.deepcopy(self.failed)
            body["error"]["code"] = code
            with self.subTest(code=code):
                self.assertInvalid(body)

    def test_presentation_modes_closed(self) -> None:
        for mode in ("video", "mcp_app", "embed", ""):
            body = copy.deepcopy(self.ready)
            body["presentation"]["mode"] = mode
            with self.subTest(mode=mode):
                self.assertInvalid(body)

    def test_internal_fields_rejected(self) -> None:
        for field in ("gate", "capability", "media_type", "renderer", "source",
                      "alt_text", "facts_used", "key", "created_at"):
            body = copy.deepcopy(self.ready)
            body[field] = "x"
            with self.subTest(field=field):
                self.assertInvalid(body)

    def test_required_fields(self) -> None:
        for field in ("artifact_id", "category", "status", "presentation",
                      "entry_url", "error"):
            body = copy.deepcopy(self.ready)
            del body[field]
            with self.subTest(field=field):
                self.assertInvalid(body)


class CapabilitiesBoundaryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.schema = load(CONTRACTS / "viz.capabilities.v1.json")
        self.validator = role_validator(self.schema, "response")
        self.base = load(CONTRACTS / "examples" / "viz.capabilities.v1"
                         / "response.current.json")

    def test_internal_fields_rejected(self) -> None:
        for field in ("channel", "capability", "media_type", "renderer",
                      "status", "template"):
            body = copy.deepcopy(self.base)
            body["categories"][0][field] = "x"
            with self.subTest(field=field):
                self.assertFalse(self.validator.is_valid(body))

    def test_empty_catalog_rejected(self) -> None:
        body = copy.deepcopy(self.base)
        body["categories"] = []
        self.assertFalse(self.validator.is_valid(body))

    def test_version_shape(self) -> None:
        body = copy.deepcopy(self.base)
        body["catalog_version"] = "not-a-hash"
        self.assertFalse(self.validator.is_valid(body))


class ErrorAndDeleteBoundaryTest(unittest.TestCase):
    def test_envelope_codes_closed(self) -> None:
        schema = load(CONTRACTS / "viz.error.v1.json")
        validator = role_validator(schema, "envelope")
        body = {"error": {"code": "gate_failed", "message": "单份失败走回执"}}
        self.assertFalse(validator.is_valid(body))
        body = {"error": {"code": "not_found"}}
        self.assertFalse(validator.is_valid(body))
        validator.validate({"error": {"code": "not_found", "message": "产物句柄不存在。"}})

    def test_handle_shape(self) -> None:
        schema = load(CONTRACTS / "viz.artifact_delete.v1.json")
        validator = role_validator(schema, "handle")
        for handle in ("", "xyz", "9F1C2A4B6D8E0F1234567890ABCDEF12",
                       "9f1c2a4b6d8e0f1234567890abcdef1"):
            with self.subTest(handle=handle):
                self.assertFalse(validator.is_valid(handle))
        validator.validate("9f1c2a4b6d8e0f1234567890abcdef12")


if __name__ == "__main__":
    unittest.main()
