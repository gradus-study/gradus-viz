"""api 后端：走 Open WebUI（下称 OWUI）文件 API 取**原始字节**。

需要 `OWUI_API_TOKEN`（且 OWUI 侧 `auth.enable_api_keys=true`）；OWUI 的 uploads 目录完好时才有意义。
纪律：令牌只用于 `Authorization` 头；**任何错误信息里都不出现令牌**（只报 true/false）——
`tests/test_files_api.py` 用 401/403/404/200 四条路径断言这一点。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping
from urllib.parse import quote
from urllib.request import Request, urlopen

from viz_core.files import (
    FileNotFoundInSource,
    FilePayload,
    FileSourceConfigError,
    FileSourceError,
)

DEFAULT_OWUI_API_BASE = "http://open-webui:8080"
DEFAULT_TIMEOUT_S = 30.0

CAPABILITY = "取原始字节；需 OWUI_API_TOKEN 且 OWUI auth.enable_api_keys=true"


@dataclass(frozen=True)
class ApiFileSource:
    base: str = DEFAULT_OWUI_API_BASE
    token: str = ""
    timeout_s: float = DEFAULT_TIMEOUT_S
    name: str = "api"
    capability: str = CAPABILITY

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "ApiFileSource":
        e = os.environ if env is None else env
        try:
            timeout = float(e.get("VIZ_HTTP_TIMEOUT_S") or DEFAULT_TIMEOUT_S)
        except ValueError:
            timeout = DEFAULT_TIMEOUT_S
        return cls(
            base=(e.get("OWUI_API_BASE") or DEFAULT_OWUI_API_BASE).rstrip("/"),
            token=e.get("OWUI_API_TOKEN") or "",
            timeout_s=timeout,
        )

    def describe(self) -> dict[str, object]:
        """只回答"有没有配令牌"—— 绝不回显值。"""
        return {"base": self.base, "token_configured": bool(self.token)}

    def read(self, file_id: str) -> FilePayload:
        if not self.token:
            raise FileSourceConfigError(
                "api 模式需要 OWUI_API_TOKEN（且 OWUI 侧 auth.enable_api_keys=true）；"
                "本地副本请用默认的 db 模式"
            )
        url = f"{self.base}/api/v1/files/{quote(file_id, safe='')}/content"
        req = Request(url, headers={"Authorization": f"Bearer {self.token}", "Accept": "*/*"})
        try:
            with urlopen(req, timeout=self.timeout_s) as resp:  # noqa: S310 - 目标是内网服务名
                blob = resp.read()
        except Exception as exc:  # HTTPError / URLError 都归到这里；错误文本里没有令牌
            status = getattr(exc, "code", None)
            if status == 404:
                raise FileNotFoundInSource(
                    f"file_id={file_id} 在文件 API 上 404（{url}）：磁盘副本可能已不存在"
                ) from exc
            if status in (401, 403):
                raise FileSourceConfigError(
                    f"OWUI 拒绝了当前令牌（HTTP {status}）：检查 OWUI_API_TOKEN 与 auth.enable_api_keys"
                ) from exc
            raise FileSourceError(
                f"调用文件 API 失败（HTTP {status or '无响应'}）：{exc}"
            ) from exc
        return FilePayload(
            file_id=file_id,
            source="api",
            content=blob,
            content_kind="raw_bytes",
        )
