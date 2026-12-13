"""入口双模式：默认延迟导入 GUI（无 PySide6 可测）、headless args 构造、selftest。"""

import sys
import types

from launcher import main as launcher_main


def test_selftest(capsys):
    assert launcher_main.main(["--selftest"]) == 0
    out = capsys.readouterr().out
    assert "配置路径" in out
    assert "运行模式" in out


def test_selftest_rebinds_stdout_when_none(monkeypatch, capfd):
    """模拟 PyInstaller console=False：sys.stdout 为 None 时 selftest 仍须有真实输出。

    这是 CI 冒烟（`exe --selftest`）的防空转回归——若 fd 重绑被去掉，
    print 是 no-op，fd 层捕获不到任何输出，本测试即变红。
    """
    real_stdout, real_stderr = sys.stdout, sys.stderr
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    try:
        assert launcher_main.main(["--selftest"]) == 0
        if sys.stdout is not None:
            sys.stdout.flush()
    finally:
        monkeypatch.setattr(sys, "stdout", real_stdout)
        monkeypatch.setattr(sys, "stderr", real_stderr)
    out, _ = capfd.readouterr()
    assert "配置路径" in out
    assert "运行模式" in out


def test_selftest_returns_nonzero_when_data_dir_unwritable(monkeypatch, tmp_path, capsys):
    """自检发现阻断项必须返回非 0，否则 CI 冒烟永远不会失败。"""
    from launcher.core import paths

    monkeypatch.setattr(paths, "app_dir", lambda: tmp_path)
    monkeypatch.setattr(paths, "is_writable", lambda directory: False)

    assert launcher_main.main(["--selftest"]) == 1
    assert "阻断" in capsys.readouterr().out


def test_selftest_returns_nonzero_for_half_installed_core(monkeypatch, tmp_path, capsys):
    from launcher.core import paths

    core = tmp_path / "core"
    core.mkdir()
    exe = core / paths.core_exe_name()
    exe.write_bytes(b"")  # 只有可执行文件，没有 core.json
    monkeypatch.setattr(paths, "app_dir", lambda: tmp_path)
    monkeypatch.setattr(paths, "core_exe", lambda: exe)
    monkeypatch.setattr(paths, "core_manifest_path", lambda: core / "core.json")

    assert launcher_main.main(["--selftest"]) == 1
    assert "核心包不完整" in capsys.readouterr().out


def test_gui_mode_lazy_import(monkeypatch):
    """默认模式延迟导入 gui.run_gui；注入假模块即可验证，无需 PySide6。"""
    calls = []
    fake_pkg = types.ModuleType("launcher.gui")
    fake_win = types.ModuleType("launcher.gui.main_window")

    def fake_run_gui() -> int:
        calls.append("gui")
        return 0

    fake_win.run_gui = fake_run_gui
    monkeypatch.setitem(sys.modules, "launcher.gui", fake_pkg)
    monkeypatch.setitem(sys.modules, "launcher.gui.main_window", fake_win)

    assert launcher_main.main([]) == 0
    assert calls == ["gui"]


def test_headless_serve_uses_cli_build_parser(monkeypatch):
    """--headless-serve 复用 cli/main 的 build_parser 构造 args 并跑 run_start。"""
    seen = {}

    fake_cli_main = types.ModuleType("edream.cli.main")

    def fake_build_parser():
        class _Parser:
            def parse_args(self, argv):
                seen["argv"] = argv
                return types.SimpleNamespace(command="start", config="/tmp/c.toml")

        return _Parser()

    fake_cli_main.build_parser = fake_build_parser

    fake_start = types.ModuleType("edream.cli.start")

    async def fake_run_start(args):
        seen["config"] = args.config
        return 0

    fake_start.run_start = fake_run_start

    monkeypatch.setitem(sys.modules, "edream.cli.main", fake_cli_main)
    monkeypatch.setitem(sys.modules, "edream.cli.start", fake_start)

    assert launcher_main.main(["--headless-serve", "--config", "/tmp/c.toml"]) == 0
    assert seen["argv"] == ["start", "--config", "/tmp/c.toml"]
    assert seen["config"] == "/tmp/c.toml"
