"""CLI：edream plugin 的脚手架 / 列表 / 安装 / 启停（不执行插件代码）。"""

from __future__ import annotations

from pathlib import Path

from edream.cli.main import main


def run(tmp_path: Path, *args: str) -> int:
    return main(["plugin", "--config", str(tmp_path / "edream.toml"), *args])


def test_new_creates_scaffold(tmp_path, capsys):
    assert run(tmp_path, "new", "demo") == 0
    target = tmp_path / "plugins" / "demo"
    assert (target / "plugin.toml").is_file()
    assert "def setup(ctx" in (target / "__init__.py").read_text(encoding="utf-8")
    assert "demo" in capsys.readouterr().out


def test_new_rejects_bad_name(tmp_path, capsys):
    assert run(tmp_path, "new", "Bad Name") == 2
    assert "失败" in capsys.readouterr().err


def test_list_shows_scaffold(tmp_path, capsys):
    run(tmp_path, "new", "demo")
    capsys.readouterr()
    assert run(tmp_path, "list") == 0
    out = capsys.readouterr().out
    assert "demo" in out and "启用" in out


def test_install_local_file_requires_yes(tmp_path, capsys, monkeypatch):
    source = tmp_path / "greeter.py"
    source.write_text(
        'PLUGIN_META = {"name": "greeter", "permissions": ["commands"]}\n'
        "def setup(ctx):\n    return None\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("builtins.input", lambda _prompt: (_ for _ in ()).throw(EOFError()))
    assert run(tmp_path, "install", str(source)) == 1
    assert "非交互环境" in capsys.readouterr().err

    assert run(tmp_path, "install", str(source), "--yes") == 0
    assert (tmp_path / "plugins" / "greeter.py").is_file()


def test_disable_then_enable_persists(tmp_path, capsys):
    run(tmp_path, "new", "demo")
    assert run(tmp_path, "disable", "demo") == 0
    capsys.readouterr()
    run(tmp_path, "list")
    assert "禁用" in capsys.readouterr().out
    assert run(tmp_path, "enable", "demo") == 0


def test_remove_deletes_plugin(tmp_path):
    run(tmp_path, "new", "demo")
    assert run(tmp_path, "remove", "demo") == 0
    assert not (tmp_path / "plugins" / "demo").exists()


def test_remove_unknown_plugin_fails(tmp_path, capsys):
    assert run(tmp_path, "remove", "ghost") == 2
    assert "未安装" in capsys.readouterr().err
