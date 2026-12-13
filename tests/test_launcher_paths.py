"""Spec §5: paths bundle 判定与 serve_argv 两模式。"""

import sys
from pathlib import Path

from launcher.core import paths


def test_source_mode(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    assert paths.is_bundled() is False
    assert paths.core_ready() is True  # 源码模式不需要下载核心

    app = paths.app_dir()
    assert (app / "launcher" / "core" / "paths.py").is_file()
    assert paths.config_path() == app / "edream.toml"
    assert paths.runtime_dir() == app / "runtime"
    assert paths.core_dir() == app / "runtime" / "core"
    assert paths.core_manifest_path() == app / "runtime" / "core" / "core.json"
    assert paths.settings_path() == app / "runtime" / "settings.json"

    cfg = Path("/tmp/xxx/edream.toml")
    assert paths.serve_argv(cfg) == [
        sys.executable,
        "-m",
        "launcher.main",
        "--headless-serve",
        "--config",
        str(cfg),
    ]


def test_frozen_bundle_mode(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    assert paths.is_bundled() is True
    assert paths.app_dir() == Path(sys.executable).resolve().parent

    cfg = Path("C:/edream/edream.toml")
    # 空壳启动器：服务由下载到 runtime/core 的核心包提供
    assert paths.serve_argv(cfg) == [
        str(paths.core_exe()),
        "start",
        "--config",
        str(cfg),
    ]
    assert paths.core_exe().parent == paths.core_dir()


def test_meipass_bundle_mode(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", "/tmp/_MEIxxxx", raising=False)
    assert paths.is_bundled() is True
    assert paths.serve_argv(Path("c.toml"))[:2] == [str(paths.core_exe()), "start"]


def test_core_ready_requires_exe_and_manifest(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(paths, "app_dir", lambda: tmp_path)
    assert paths.core_ready() is False

    core = tmp_path / "runtime" / "core"
    core.mkdir(parents=True)
    exe_name = "edream.exe" if sys.platform == "win32" else "edream"
    (core / exe_name).write_bytes(b"")
    assert paths.core_ready() is False  # 还缺 core.json
    (core / "core.json").write_text("{}", encoding="utf-8")
    assert paths.core_ready() is True
