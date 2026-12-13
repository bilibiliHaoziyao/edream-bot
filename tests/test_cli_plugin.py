"""CLI：edream plugin 的脚手架 / 列表 / 安装 / 启停（不执行插件代码）。"""

from __future__ import annotations

import json
from pathlib import Path

from edream.cli.main import main
from edream.plugins import PluginManager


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


def _plugin_source(marker: Path, version: str) -> bytes:
    return (
        'PLUGIN_META = {"name": "greeter", "version": "%s", "permissions": ["commands"]}\n'
        "import pathlib\n"
        "pathlib.Path(%r).write_text('x', encoding='utf-8')\n"
        "def setup(ctx):\n    return None\n" % (version, str(marker))
    ).encode("utf-8")


def test_url_install_downloads_once_and_never_executes_code(tmp_path, capsys, monkeypatch):
    marker = tmp_path / "executed.txt"
    manifest_url = "https://example.com/greeter.json"
    package_url = "https://example.com/greeter-1.2.3.py"
    routes: dict[str, tuple[str, bytes]] = {
        manifest_url: (
            "greeter.json",
            json.dumps({"name": "greeter", "version": "1.2.3", "url": package_url}).encode(),
        ),
        package_url: ("greeter-1.2.3.py", _plugin_source(marker, "1.2.3")),
    }
    calls: list[str] = []

    async def fake_download(self, url: str) -> tuple[str, bytes]:
        calls.append(url)
        return routes[url]

    monkeypatch.setattr(PluginManager, "_download", fake_download)

    assert run(tmp_path, "install", manifest_url, "--yes") == 0
    # 预览与安装共用同一份包：只下载清单 + 包各一次
    assert calls == [manifest_url, package_url]
    assert (tmp_path / "plugins" / "greeter.py").is_file()
    assert not marker.exists()  # CLI 不执行插件代码


def test_update_and_rollback_do_not_execute_code(tmp_path, capsys, monkeypatch):
    marker = tmp_path / "executed.txt"
    manifest_url = "https://example.com/greeter.json"
    routes: dict[str, tuple[str, bytes]] = {
        manifest_url: (
            "greeter.json",
            json.dumps(
                {"name": "greeter", "version": "1.2.3", "url": "https://example.com/greeter-1.2.3.py"}
            ).encode(),
        ),
        "https://example.com/greeter-1.2.3.py": ("greeter-1.2.3.py", _plugin_source(marker, "1.2.3")),
        "https://example.com/greeter-1.3.0.py": ("greeter-1.3.0.py", _plugin_source(marker, "1.3.0")),
    }

    async def fake_download(self, url: str) -> tuple[str, bytes]:
        return routes[url]

    monkeypatch.setattr(PluginManager, "_download", fake_download)
    assert run(tmp_path, "install", manifest_url, "--yes") == 0
    capsys.readouterr()

    routes[manifest_url] = (
        "greeter.json",
        json.dumps(
            {"name": "greeter", "version": "1.3.0", "url": "https://example.com/greeter-1.3.0.py"}
        ).encode(),
    )
    assert run(tmp_path, "update", "greeter") == 0
    assert "1.2.3 → 1.3.0" in capsys.readouterr().out
    assert run(tmp_path, "rollback", "greeter") == 0
    assert "1.2.3" in capsys.readouterr().out
    assert not marker.exists()  # update / rollback 同样不执行插件代码

