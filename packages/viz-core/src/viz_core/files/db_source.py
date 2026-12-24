"""db 后端（默认）：只读挂载的 `webui.db` → `file.data` → 抽取文本。

**打开方式不许改**：`file:<路径>?mode=ro` **加** `PRAGMA query_only=ON` 双保险，**不用** `immutable=1`。
OWUI 的库是 WAL 模式，`immutable=1` 会跳过 `-wal`，读到旧快照。
挂载必须挂**目录**（要能看到 `-wal`/`-shm`）。

`file.data` 的形状：
- 全是 TEXT/JSON，没有 BLOB；`data` 是 OWUI 的**处理信封** `{status, content, error}`；
- `content` 是 OWUI **抽取出来的文本**，不是原始字节；
- 图片等没有抽取文本的文件是 `{}` ⇒ db 后端**取不到内容**，会明确报错。

能力边界：只能拿到"OWUI 抽取的文本"；要原始字节得用 api 后端。
"""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping
from urllib.parse import quote

from viz_core.files import (
    FileNotFoundInSource,
    FilePayload,
    FileSourceConfigError,
)

DEFAULT_OWUI_DB_PATH = "/owui-db/webui.db"

# `file.data` 里那个"处理信封"的键集。
# 只有键全落在这个集合内的 JSON 才被当成信封；普通 JSON 上传不会被误判。
ENVELOPE_KEYS = frozenset(
    {"status", "content", "error", "name", "content_type", "size", "file", "data", "path"}
)

CAPABILITY = "只读 webui.db 的 file.data；拿到的是 OWUI 抽取的文本（未抽取的行取不到）"


def readonly_uri(path: Path | str) -> str:
    """`file:<路径>?mode=ro` —— 唯一的只读打开方式（**不加** `immutable=1`，见模块 docstring）。

    `tests/test_files_db.py` 断言这个 URI 里出现 `mode=ro` 且不出现 `immutable`。
    """
    return f"file:{quote(str(path), safe='/')}?mode=ro"


def decode_data(file_id: str, filename: str | None, data: object) -> tuple[bytes, dict[str, object]]:
    """把 `file.data` 的取值解成字节 + "这份内容是什么"的说明。"""
    value = data
    if isinstance(value, memoryview):
        value = value.tobytes()
    if isinstance(value, (bytes, bytearray)):
        return bytes(value), {
            "filename": filename,
            "content_kind": "raw_bytes",
            "owui_status": None,
            "owui_error": None,
        }
    if not isinstance(value, str):
        raise FileNotFoundInSource(
            f"file_id={file_id}（{filename}）的 file.data 类型不支持（{type(value).__name__}）"
        )

    text = value.strip()
    if text.startswith("{") or text.startswith("["):
        try:
            envelope = json.loads(text)
        except json.JSONDecodeError:
            envelope = None
        # 信封判定：字典且**键都在信封的键集内**（`{}` 也算 —— 那是"未抽取"的行）。
        # 这样普通 JSON 上传（键不在集合里）不会被误判成信封。
        if isinstance(envelope, dict) and set(envelope) <= ENVELOPE_KEYS:
            status = envelope.get("status")
            error = envelope.get("error")
            content = envelope.get("content")
            if isinstance(content, str) and content.strip():
                return content.encode("utf-8"), {
                    "filename": filename,
                    "content_kind": "extracted_text",
                    "owui_status": status,
                    "owui_error": error,
                }
            if isinstance(content, (bytes, bytearray)):
                return bytes(content), {
                    "filename": filename,
                    "content_kind": "raw_bytes",
                    "owui_status": status,
                    "owui_error": error,
                }
            raise FileNotFoundInSource(
                f"file_id={file_id}（{filename}）在 webui.db 里只有处理元数据"
                f"（status={status!r}，error={error!r}），没有文件内容。"
                "原始字节只存在 uploads 目录（file.path 指向的磁盘副本），"
                "该目录缺失时 db 后端取不到 —— 这道题要用 api 后端（F1）或沙箱内已有的 path。"
            )
    return text.encode("utf-8"), {
        "filename": filename,
        "content_kind": "text",
        "owui_status": None,
        "owui_error": None,
    }


@dataclass(frozen=True)
class DbFileSource:
    path: Path = Path(DEFAULT_OWUI_DB_PATH)
    name: str = "db"
    capability: str = CAPABILITY

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "DbFileSource":
        e = os.environ if env is None else env
        return cls(path=Path(e.get("OWUI_DB_PATH") or DEFAULT_OWUI_DB_PATH))

    def describe(self) -> dict[str, object]:
        return {"path": str(self.path), "exists": self.path.is_file()}

    def read(self, file_id: str) -> FilePayload:
        path = self.path
        if not path.is_file():
            raise FileSourceConfigError(
                f"只读库不存在: {path}（把 webui.db 只读挂到该路径，或改 OWUI_DB_PATH / 改用 api 模式）"
            )
        try:
            conn = sqlite3.connect(readonly_uri(path), uri=True, timeout=10)
        except sqlite3.Error as exc:
            raise FileSourceConfigError(f"打开只读库失败: {exc}") from exc
        try:
            # 双保险：即使 URI 被改成可写，也不允许本连接写库。
            conn.execute("PRAGMA query_only=ON")
        except sqlite3.Error:
            pass
        try:
            row = conn.execute(
                "SELECT filename, data, path FROM file WHERE id = ?", (file_id,)
            ).fetchone()
        except sqlite3.Error as exc:
            raise FileSourceConfigError(
                f"查询 file 表失败（表结构可能随 OWUI 升级变化）: {exc}"
            ) from exc
        finally:
            conn.close()
        if row is None:
            raise FileNotFoundInSource(f"file_id={file_id} 在 {path} 的 file 表里不存在")
        filename, data, disk_path = row
        if data is None:
            raise FileNotFoundInSource(f"file_id={file_id}（{filename}）的 file.data 为 NULL")
        blob, info = decode_data(file_id, filename, data)
        return FilePayload(
            file_id=file_id,
            source="db",
            content=blob,
            owui_path=disk_path,
            db_path=str(path),
            **info,  # type: ignore[arg-type]
        )
