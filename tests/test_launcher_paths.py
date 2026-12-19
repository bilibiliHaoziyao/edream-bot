"""Spec §5: paths bundle 判定、serve_argv 两模式与可写性回退。"""

import sys
from pathlib import Path

import pytest

from launcher.core import paths


@pytest.fixture(autouse=True)
def _reset_app_dir_cache():
    """app_dir 会缓存可写性探测结果；每个用例都从干净状态开始。"""
    paths._APP_DIR_CACHE = None
    paths._APP_DIR_FORCED = None
    yield
    paths._APP_DIR_CACHE = None
    paths._APP_DIR_FORCED = None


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


def test_core_files_ready_is_the_single_definition(tmp_path):
    """CoreManager.is_ready 与 paths.core_ready 共用同一个判断，避免口径相反。"""
    core = tmp_path / "core"
    core.mkdir()
    assert paths.core_files_ready(core) is False
    (core / paths.core_exe_name()).write_bytes(b"")
    assert paths.core_files_ready(core) is False
    (core / "core.json").write_text("{}", encoding="utf-8")
    assert paths.core_files_ready(core) is True


def test_app_dir_prefers_exe_dir_when_writable(monkeypatch, tmp_path):
    """便携性：exe 目录可写时配置与核心都留在 exe 旁边。"""
    monkeypatch.setattr(paths, "exe_dir", lambda: tmp_path / "portable")
    monkeypatch.setattr(paths, "fallback_dir", lambda: tmp_path / "appdata" / "EDream")
    monkeypatch.setattr(paths, "is_writable", lambda directory: True)
    assert paths.app_dir() == tmp_path / "portable"
    assert paths.using_fallback() is False


def test_app_dir_falls_back_when_exe_dir_unwritable(monkeypatch, tmp_path):
    """装进 Program Files：exe 目录不可写时整体回退到用户数据目录。"""
    exe_dir = tmp_path / "program-files"
    fallback = tmp_path / "appdata" / "EDream"
    monkeypatch.setattr(paths, "exe_dir", lambda: exe_dir)
    monkeypatch.setattr(paths, "fallback_dir", lambda: fallback)
    monkeypatch.setattr(paths, "is_writable", lambda directory: directory == fallback)

    assert paths.app_dir() == fallback
    assert paths.using_fallback() is True
    assert paths.config_path() == fallback / "edream.toml"
    assert paths.runtime_dir() == fallback / "runtime"


def test_is_writable_probes_directory(tmp_path):
    assert paths.is_writable(tmp_path / "new" / "nested") is True
    assert (tmp_path / "new" / "nested").is_dir()


def test_is_writable_does_not_create_files(tmp_path):
    """可写性探测不能创建文件。

    1.0.0.7 的看门狗栈证明：装在 Program Files 的机器上，`NamedTemporaryFile`
    在受保护目录里新建文件会挂住 80 秒以上不返回，启动器就此永久卡死。
    """
    import inspect

    source = inspect.getsource(paths.is_writable) + inspect.getsource(
        paths._windows_dir_writable
    )
    # 调用形式（带括号）才算：文档字符串里会提到旧实现的名字
    assert "NamedTemporaryFile(" not in source and "mkstemp(" not in source
    before = set(p.name for p in tmp_path.iterdir())
    assert paths.is_writable(tmp_path) is True
    assert set(p.name for p in tmp_path.iterdir()) == before, "探测过程不应留下任何文件"


def test_force_fallback_dir_overrides_cached_probe(monkeypatch, tmp_path):
    """探测超时后强制回退：即使缓存里认定 exe 目录可写，也必须用回退目录。"""
    monkeypatch.setattr(paths, "exe_dir", lambda: tmp_path / "portable")
    monkeypatch.setattr(paths, "fallback_dir", lambda: tmp_path / "appdata" / "EDream")
    monkeypatch.setattr(paths, "is_writable", lambda directory: True)
    assert paths.app_dir() == tmp_path / "portable"

    forced = paths.force_fallback_dir()
    assert forced == tmp_path / "appdata" / "EDream"
    assert paths.app_dir() == forced  # 强制优先于缓存
    assert paths.using_fallback() is True
    assert paths.forced_fallback() == forced


def test_fallback_dir_uses_localappdata(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert paths.fallback_dir() == tmp_path / "EDream"
