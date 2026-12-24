"""`AuditSettings` 的解析测试（不启动 chromium，也不改真实环境变量）。"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from viz_static.settings import AuditSettings


def test_empty_mapping_uses_defaults() -> None:
    settings = AuditSettings.from_env({})
    assert settings.max_html_bytes == 4 * 1024 * 1024
    assert settings.queue_timeout_s == 300.0
    assert settings.browser_timeout_ms == 10000


def test_each_variable_is_parsed() -> None:
    settings = AuditSettings.from_env(
        {
            "VIZ_AUDIT_MAX_HTML_BYTES": "1234",
            "VIZ_AUDIT_QUEUE_TIMEOUT_S": "12.5",
            "VIZ_AUDIT_BROWSER_TIMEOUT_MS": "2500",
        }
    )
    assert settings.max_html_bytes == 1234
    assert settings.queue_timeout_s == 12.5
    assert settings.browser_timeout_ms == 2500


def test_blank_values_fall_back_to_defaults() -> None:
    settings = AuditSettings.from_env(
        {
            "VIZ_AUDIT_MAX_HTML_BYTES": "",
            "VIZ_AUDIT_QUEUE_TIMEOUT_S": "",
            "VIZ_AUDIT_BROWSER_TIMEOUT_MS": "",
        }
    )
    assert settings.max_html_bytes == 4 * 1024 * 1024
    assert settings.queue_timeout_s == 300.0
    assert settings.browser_timeout_ms == 10000


def test_invalid_value_raises_value_error() -> None:
    with pytest.raises(ValueError):
        AuditSettings.from_env({"VIZ_AUDIT_MAX_HTML_BYTES": "abc"})


def test_invalid_queue_timeout_raises_value_error() -> None:
    with pytest.raises(ValueError):
        AuditSettings.from_env({"VIZ_AUDIT_QUEUE_TIMEOUT_S": "abc"})


def test_non_integer_browser_timeout_raises_value_error() -> None:
    with pytest.raises(ValueError):
        AuditSettings.from_env({"VIZ_AUDIT_BROWSER_TIMEOUT_MS": "1.5"})


def test_impl_reads_the_environment_at_import_time() -> None:
    env = os.environ.copy()
    env.update(
        {
            "VIZ_AUDIT_MAX_HTML_BYTES": "1234",
            "VIZ_AUDIT_QUEUE_TIMEOUT_S": "7.5",
            "VIZ_AUDIT_BROWSER_TIMEOUT_MS": "2500",
        }
    )
    code = (
        "import viz_static.audit_html.impl as m\n"
        "print(m.MAX_HTML_BYTES, m.QUEUE_TIMEOUT_S, m.BROWSER_TIMEOUT_MS)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    raw_max, raw_queue, raw_browser = result.stdout.split()
    assert int(raw_max) == 1234
    assert float(raw_queue) == 7.5
    assert int(raw_browser) == 2500
