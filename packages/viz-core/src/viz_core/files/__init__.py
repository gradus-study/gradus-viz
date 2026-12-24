"""`data_ref` 解析 —— `FileSource`(Protocol) + `FileResolver`（**唯一** mode 分派点）。

本模块只管"有哪些后端 / 当前选哪个 / 怎么组装 payload"：**sqlite3 只在 db_source.py 出现，
urlopen 只在 api_source.py 出现**，这样每个后端都能单独测。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Callable, Mapping, Protocol, runtime_checkable

MODES = ("db", "api")


class FileSourceError(Exception):
    """取文件失败的基类。"""


class FileSourceConfigError(FileSourceError):
    """后端本身没配好（缺令牌 / 库不存在 / 模式非法）。"""


class FileNotFoundInSource(FileSourceError):
    """后端可用，但这个 file_id 取不到内容（不存在 / 空 / 未抽取）。"""


@dataclass(frozen=True)
class FilePayload:
    """一次读取的结果：内容（字节）+ 来源说明。"""

    file_id: str
    source: str
    content: bytes
    filename: str | None = None
    content_kind: str = "text"  # extracted_text | raw_bytes | text
    owui_status: object | None = None
    owui_error: object | None = None
    owui_path: str | None = None
    db_path: str | None = None

    def describe(self) -> dict[str, object]:
        """元数据视图（**不含内容**）—— `viz_file_size` 与诊断用它。"""
        return {
            "file_id": self.file_id,
            "source": self.source,
            "bytes_len": len(self.content),
            "filename": self.filename,
            "content_kind": self.content_kind,
            "owui_status": self.owui_status,
            "owui_error": self.owui_error,
            "owui_path": self.owui_path,
            "db_path": self.db_path,
        }


@runtime_checkable
class FileSource(Protocol):
    """一个后端。失败一律抛 `FileSourceError` 的子类（调用方据此回结构化错误）。"""

    name: str
    capability: str

    def describe(self) -> dict[str, object]:
        """给 `GET /` 的诊断片段（**只报 true/false 与路径，绝不回显令牌值**）。"""
        ...

    def read(self, file_id: str) -> FilePayload: ...


@dataclass
class FileResolver:
    """按 `raw_mode()` 选后端 —— **唯一**的 mode 分派点。"""

    sources: Mapping[str, FileSource]
    raw_mode: Callable[[], str]
    fallback: str = "db"

    @property
    def mode_raw(self) -> str:
        return (self.raw_mode() or "").strip().lower()

    @property
    def mode(self) -> str:
        """当前生效的模式；非法值/未注册的值退回 `fallback` 并在 `describe()` 里标注。"""
        raw = self.mode_raw
        return raw if raw in self.sources else self.fallback

    def source(self, name: str | None = None) -> FileSource:
        return self.sources[name or self.mode]

    def read(self, file_id: str) -> FilePayload:
        """取文件（含来源说明）。`file_id` 非法或取不到 → `FileSourceError` 子类。"""
        if not file_id or not isinstance(file_id, str):
            raise FileNotFoundInSource(f"非法 file_id: {file_id!r}")
        return self.source().read(file_id)

    def describe(self) -> dict[str, object]:
        """给 `GET /` 的文件源诊断片段（无任何密钥值）。"""
        raw = self.mode_raw
        out: dict[str, object] = {
            "mode": self.mode,
            "env_value": raw if raw in self.sources else f"{raw!r}(非法，已退回 {self.fallback})",
        }
        for name, src in self.sources.items():
            out[name] = src.describe()
        out["capability"] = {name: src.capability for name, src in self.sources.items()}
        return out


def build_file_resolver(env: Mapping[str, str] | None = None) -> FileResolver:
    """按环境变量组装两个后端（`VIZ_FILE_SOURCE` 只在这里读一次）。"""
    from viz_core.files.api_source import ApiFileSource
    from viz_core.files.db_source import DbFileSource

    e = os.environ if env is None else env
    return FileResolver(
        sources={"db": DbFileSource.from_env(e), "api": ApiFileSource.from_env(e)},
        raw_mode=lambda: e.get("VIZ_FILE_SOURCE") or "db",
    )
