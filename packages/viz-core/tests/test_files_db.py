"""db 后端：5 种行形状 + **URI 里必须出现 `mode=ro` 且不出现 `immutable`**。"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from viz_core.files import (
    FileNotFoundInSource,
    FileResolver,
    FileSourceConfigError,
    build_file_resolver,
)
from viz_core.files.db_source import DbFileSource, readonly_uri

ROWS = [
    ("envelope", "a.md", json.dumps({"status": True, "content": "hello 世界"}, ensure_ascii=False), "/up/a.md"),
    ("empty-envelope", "b.png", "{}", None),
    ("status-error", "c.pdf", json.dumps({"status": False, "error": "extract failed"}), None),
    ("plain-text", "d.txt", "不是 JSON 的原文", None),
    ("null-data", "e.bin", None, None),
]


def _make_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE file (id TEXT PRIMARY KEY, filename TEXT, data, path TEXT)")
    conn.executemany("INSERT INTO file VALUES (?, ?, ?, ?)", ROWS)
    conn.commit()
    conn.close()


def test_envelope_with_content_returns_extracted_text(tmp_path: Path):
    db = tmp_path / "webui.db"
    _make_db(db)
    payload = DbFileSource(path=db).read("envelope")
    assert payload.content == "hello 世界".encode()
    assert payload.content_kind == "extracted_text"
    assert payload.source == "db" and payload.filename == "a.md"
    assert payload.owui_status is True and payload.owui_path == "/up/a.md"
    assert payload.describe()["bytes_len"] == len("hello 世界".encode())


def test_empty_envelope_reports_metadata_only(tmp_path: Path):
    db = tmp_path / "webui.db"
    _make_db(db)
    with pytest.raises(FileNotFoundInSource) as err:
        DbFileSource(path=db).read("empty-envelope")
    assert "只有处理元数据" in str(err.value)


def test_status_error_row_reports_metadata_only(tmp_path: Path):
    db = tmp_path / "webui.db"
    _make_db(db)
    with pytest.raises(FileNotFoundInSource) as err:
        DbFileSource(path=db).read("status-error")
    assert "extract failed" in str(err.value)


def test_plain_text_is_returned_verbatim(tmp_path: Path):
    db = tmp_path / "webui.db"
    _make_db(db)
    payload = DbFileSource(path=db).read("plain-text")
    assert payload.content_kind == "text" and payload.content.decode() == "不是 JSON 的原文"


def test_null_and_unknown_ids(tmp_path: Path):
    db = tmp_path / "webui.db"
    _make_db(db)
    source = DbFileSource(path=db)
    with pytest.raises(FileNotFoundInSource):
        source.read("null-data")
    with pytest.raises(FileNotFoundInSource):
        source.read("不存在")


def test_missing_db_is_a_config_error(tmp_path: Path):
    with pytest.raises(FileSourceConfigError) as err:
        DbFileSource(path=tmp_path / "nope.db").read("envelope")
    assert "只读库不存在" in str(err.value)


def test_blob_rows_are_supported(tmp_path: Path):
    db = tmp_path / "webui.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE file (id TEXT PRIMARY KEY, filename TEXT, data, path TEXT)")
    conn.execute("INSERT INTO file VALUES (?, ?, ?, ?)", ("blob", "f.bin", b"\x00\x01", None))
    conn.commit()
    conn.close()
    payload = DbFileSource(path=db).read("blob")
    assert payload.content == b"\x00\x01" and payload.content_kind == "raw_bytes"


def test_readonly_uri_never_uses_immutable(tmp_path: Path):
    """`immutable=1` 会跳过 `-wal` 读到旧快照。这条断言防"顺手优雅化"。"""
    uri = readonly_uri("/data/open-webui/webui.db")
    assert uri == "file:/data/open-webui/webui.db?mode=ro"
    assert "mode=ro" in uri and "immutable" not in uri


def test_read_connects_with_mode_ro(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db = tmp_path / "webui.db"
    _make_db(db)
    seen: list[str] = []
    real_connect = sqlite3.connect

    def spy(location, **kwargs):  # noqa: ANN001, ANN202
        seen.append(str(location))
        return real_connect(location, **kwargs)

    monkeypatch.setattr("viz_core.files.db_source.sqlite3.connect", spy)
    assert DbFileSource(path=db).read("envelope").content
    assert seen and "mode=ro" in seen[0] and "immutable" not in seen[0]


def test_resolver_dispatch_and_invalid_mode(tmp_path: Path):
    db = tmp_path / "webui.db"
    _make_db(db)

    class Fake:
        name = "api"
        capability = "假后端"

        def __init__(self) -> None:
            self.reads: list[str] = []

        def describe(self) -> dict[str, object]:
            return {"base": "http://fake"}

        def read(self, file_id: str):
            self.reads.append(file_id)
            raise FileNotFoundInSource(f"假后端: {file_id}")

    fake = Fake()
    resolver = FileResolver(sources={"db": DbFileSource(path=db), "api": fake}, raw_mode=lambda: "db")
    assert resolver.mode == "db"
    assert resolver.read("envelope").content_kind == "extracted_text"

    resolver_api = FileResolver(
        sources={"db": DbFileSource(path=db), "api": fake}, raw_mode=lambda: "api"
    )
    with pytest.raises(FileNotFoundInSource):
        resolver_api.read("x")
    assert fake.reads == ["x"]

    weird = FileResolver(sources={"db": DbFileSource(path=db), "api": fake}, raw_mode=lambda: "  DB ")
    assert weird.mode == "db"
    invalid = FileResolver(sources={"db": DbFileSource(path=db), "api": fake}, raw_mode=lambda: "nope")
    assert invalid.mode == "db"
    assert "非法" in str(invalid.describe()["env_value"])
    assert set(invalid.describe()["capability"]) == {"db", "api"}


def test_resolver_rejects_bad_file_id(tmp_path: Path):
    db = tmp_path / "webui.db"
    _make_db(db)
    resolver = FileResolver(sources={"db": DbFileSource(path=db)}, raw_mode=lambda: "db")
    for bad in ("", None):
        with pytest.raises(FileNotFoundInSource) as err:
            resolver.read(bad)  # type: ignore[arg-type]
        assert "非法 file_id" in str(err.value)


def test_build_file_resolver_from_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OWUI_DB_PATH", str(tmp_path / "webui.db"))
    monkeypatch.setenv("OWUI_API_BASE", "http://open-webui:8080/")
    monkeypatch.setenv("VIZ_FILE_SOURCE", "api")
    monkeypatch.delenv("OWUI_API_TOKEN", raising=False)
    resolver = build_file_resolver()
    assert resolver.mode == "api"
    desc = resolver.describe()
    assert desc["mode"] == "api" and desc["api"]["base"] == "http://open-webui:8080"
    assert desc["api"]["token_configured"] is False  # 只报布尔，不回显
    assert desc["db"]["exists"] is False
