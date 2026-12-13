"""CLI：标准输出编码兜底（Windows cp1252 控制台下打印中文不崩）。"""

from __future__ import annotations

import io
import sys

from edream.cli.main import ensure_unicode_stdio


def test_ensure_unicode_stdio_allows_chinese_on_legacy_console(monkeypatch):
    raw = io.BytesIO()
    legacy = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
    monkeypatch.setattr(sys, "stdout", legacy)
    monkeypatch.setattr(sys, "stderr", legacy)

    ensure_unicode_stdio()
    print("插件目录: /tmp/plugins", file=legacy)
    legacy.flush()

    assert "插件目录" in raw.getvalue().decode("utf-8")


def test_ensure_unicode_stdio_tolerates_streams_without_reconfigure(monkeypatch):
    class Plain:
        pass

    monkeypatch.setattr(sys, "stdout", Plain())
    monkeypatch.setattr(sys, "stderr", Plain())

    ensure_unicode_stdio()  # 不抛异常即通过
