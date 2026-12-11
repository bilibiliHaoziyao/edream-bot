"""Spec §5: paths bundle 判定与 serve_argv 两模式。"""

import sys
from pathlib import Path

from launcher.core import paths


def test_source_mode(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    assert paths.is_bundled() is False

    app = paths.app_dir()
    assert (app / "launcher" / "core" / "paths.py").is_file()
    assert paths.config_path() == app / "edream.toml"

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
    assert paths.serve_argv(cfg) == [
        sys.executable,
        "--headless-serve",
        "--config",
        str(cfg),
    ]


def test_meipass_bundle_mode(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", "/tmp/_MEIxxxx", raising=False)
    assert paths.is_bundled() is True
    assert paths.serve_argv(Path("c.toml"))[:2] == [sys.executable, "--headless-serve"]
