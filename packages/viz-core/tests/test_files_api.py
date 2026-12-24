"""api 后端：404/401/403/200 的映射 —— 且**任何错误串里都不能出现令牌**。"""

from __future__ import annotations

import urllib.error

import pytest

from viz_core.files import FileNotFoundInSource, FileSourceConfigError, FileSourceError
from viz_core.files.api_source import ApiFileSource

TOKEN = "sf-探针-绝密令牌-1234"


class _Response:
    def __init__(self, blob: bytes) -> None:
        self._blob = blob

    def read(self) -> bytes:
        return self._blob

    def __enter__(self) -> "_Response":
        return self

    def __exit__(self, *_exc: object) -> bool:
        return False


def _raise(code: int):
    def _urlopen(req, timeout):  # noqa: ANN001, ANN202
        raise urllib.error.HTTPError(req.full_url, code, "boom", {}, None)

    return _urlopen


def _source() -> ApiFileSource:
    return ApiFileSource(base="http://open-webui:8080", token=TOKEN, timeout_s=1.0)


def test_200_returns_raw_bytes(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("viz_core.files.api_source.urlopen", lambda req, timeout: _Response(b"\x00RAW"))
    payload = _source().read("file-1")
    assert payload.content == b"\x00RAW" and payload.content_kind == "raw_bytes"
    assert payload.source == "api" and payload.filename is None


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (404, FileNotFoundInSource),
        (401, FileSourceConfigError),
        (403, FileSourceConfigError),
        (500, FileSourceError),
    ],
)
def test_http_error_mapping_never_leaks_the_token(
    monkeypatch: pytest.MonkeyPatch, code: int, expected: type[Exception]
):
    monkeypatch.setattr("viz_core.files.api_source.urlopen", _raise(code))
    with pytest.raises(expected) as err:
        _source().read("file-1")
    assert TOKEN not in str(err.value)
    assert str(code) in str(err.value)


def test_missing_token_is_a_config_error(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OWUI_API_BASE", "http://open-webui:8080")
    monkeypatch.delenv("OWUI_API_TOKEN", raising=False)
    source = ApiFileSource.from_env()
    assert source.describe() == {"base": "http://open-webui:8080", "token_configured": False}
    with pytest.raises(FileSourceConfigError) as err:
        source.read("file-1")
    assert "OWUI_API_TOKEN" in str(err.value) and "auth.enable_api_keys" in str(err.value)


def test_from_env_reads_token_and_timeout(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OWUI_API_TOKEN", TOKEN)
    monkeypatch.setenv("OWUI_API_BASE", "http://open-webui:8080/")
    monkeypatch.setenv("VIZ_HTTP_TIMEOUT_S", "7.5")
    source = ApiFileSource.from_env()
    assert source.base == "http://open-webui:8080"
    assert source.timeout_s == 7.5
    assert source.describe()["token_configured"] is True
    monkeypatch.setenv("VIZ_HTTP_TIMEOUT_S", "不是数字")
    assert ApiFileSource.from_env().timeout_s == 30.0
