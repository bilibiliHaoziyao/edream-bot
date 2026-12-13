"""插件清单解析与校验：目录包 / 单文件 / zip 字节。"""

from __future__ import annotations

import io
import os
import zipfile
from pathlib import Path

import pytest

from edream.plugins.manifest import (
    PluginError,
    load_manifest,
    parse_manifest,
    read_manifest_from_bytes,
)


def write_dir_plugin(root: Path, name: str = "weather", **overrides) -> Path:
    target = root / name
    target.mkdir(parents=True, exist_ok=True)
    lines = [
        f'name = "{overrides.get("name", name)}"',
        f'version = "{overrides.get("version", "1.0.0")}"',
        f'description = "{overrides.get("description", "天气查询")}"',
        f'author = "{overrides.get("author", "tester")}"',
    ]
    if "api_version" in overrides:
        lines.append(f'api_version = {overrides["api_version"]}')
    if "permissions" in overrides:
        perms = ", ".join(f'"{item}"' for item in overrides["permissions"])
        lines.append(f"permissions = [{perms}]")
    (target / "plugin.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (target / "__init__.py").write_text("def setup(ctx):\n    return None\n", encoding="utf-8")
    return target


def test_load_dir_manifest(tmp_path):
    target = write_dir_plugin(tmp_path, permissions=["commands", "tools"])
    manifest = load_manifest(target)
    assert manifest.name == "weather"
    assert manifest.version == "1.0.0"
    assert manifest.permissions == ("commands", "tools")
    assert manifest.entry == "__init__"
    assert manifest.is_single_file is False


def test_reject_bad_name(tmp_path):
    target = write_dir_plugin(tmp_path, name="Weather")
    with pytest.raises(PluginError, match="不合法"):
        load_manifest(target)


def test_reject_unsupported_api_version(tmp_path):
    target = write_dir_plugin(tmp_path, api_version=2)
    with pytest.raises(PluginError, match="api_version"):
        load_manifest(target)


def test_reject_unknown_permission(tmp_path):
    target = write_dir_plugin(tmp_path, permissions=["commands", "root"])
    with pytest.raises(PluginError, match="未知权限"):
        load_manifest(target)


def test_missing_plugin_toml(tmp_path):
    target = tmp_path / "broken"
    target.mkdir()
    (target / "__init__.py").write_text("", encoding="utf-8")
    with pytest.raises(PluginError, match="plugin.toml"):
        load_manifest(target)


def test_single_file_uses_plugin_meta(tmp_path):
    path = tmp_path / "greeter.py"
    path.write_text(
        '"""打招呼插件。"""\n'
        "PLUGIN_META = {\n"
        '    "name": "greeter",\n'
        '    "version": "2.1.0",\n'
        '    "permissions": ["commands"],\n'
        "}\n"
        "def setup(ctx):\n    return None\n",
        encoding="utf-8",
    )
    manifest = load_manifest(path)
    assert manifest.name == "greeter"
    assert manifest.version == "2.1.0"
    assert manifest.permissions == ("commands",)
    assert manifest.is_single_file is True


def test_single_file_falls_back_to_filename_and_docstring(tmp_path):
    path = tmp_path / "tiny.py"
    path.write_text('"""一句话说明。"""\ndef setup(ctx):\n    return None\n', encoding="utf-8")
    manifest = load_manifest(path)
    assert manifest.name == "tiny"
    assert manifest.description == "一句话说明。"


def test_parse_manifest_rejects_bad_entry():
    with pytest.raises(PluginError, match="entry"):
        parse_manifest({"name": "ok", "entry": "bad entry"}, source=Path("x"))


@pytest.mark.parametrize(
    "bad_version",
    ["/home/user", "..", "../evil", "1.0.0/../../x", "a\\b", "x" * 65, "1.0.0 beta"],
)
def test_parse_manifest_rejects_path_like_version(bad_version):
    """版本号会被拼进备份目录路径，任何像路径的值都必须拒绝。"""
    with pytest.raises(PluginError, match="版本号"):
        parse_manifest({"name": "evil", "version": bad_version}, source=Path("x"))


def test_parse_manifest_accepts_normal_versions():
    for good in ("1.0.0", "0.1.0", "1.0.0-beta.1", "1.0.0+build.5", "v2"):
        manifest = parse_manifest({"name": "ok", "version": good}, source=Path("x"))
        assert manifest.version == good


def test_dir_plugin_with_traversal_version_is_rejected(tmp_path):
    target = write_dir_plugin(tmp_path, "evil", version="/tmp/victim")
    with pytest.raises(PluginError, match="版本号"):
        load_manifest(target)


def test_single_file_with_traversal_version_is_rejected(tmp_path):
    path = tmp_path / "evil.py"
    path.write_text(
        'PLUGIN_META = {"name": "evil", "version": "../../..", "permissions": ["commands"]}\n'
        "def setup(ctx):\n    return None\n",
        encoding="utf-8",
    )
    with pytest.raises(PluginError, match="版本号"):
        load_manifest(path)


def _zip_bytes(entries: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return buffer.getvalue()


def test_read_manifest_from_zip_bytes():
    data = _zip_bytes(
        {
            "weather/plugin.toml": 'name = "weather"\npermissions = ["network"]\n',
            "weather/__init__.py": "def setup(ctx):\n    return None\n",
        }
    )
    manifest = read_manifest_from_bytes("weather.zip", data)
    assert manifest.name == "weather"
    assert manifest.permissions == ("network",)


def test_zip_without_manifest_rejected():
    data = _zip_bytes({"weather/__init__.py": "def setup(ctx):\n    return None\n"})
    with pytest.raises(PluginError, match="plugin.toml"):
        read_manifest_from_bytes("weather.zip", data)


def test_zip_slip_rejected():
    data = _zip_bytes({"../evil.py": "x = 1\n"})
    with pytest.raises(PluginError, match="非法路径"):
        read_manifest_from_bytes("evil.zip", data)


@pytest.mark.parametrize("entry", ["..\\..\\evil.py", "C:\\evil.py", "dir\\evil.py"])
def test_zip_windows_paths_rejected(entry):
    """反斜杠与盘符在 Linux 上不算路径分隔符，必须显式拒绝（纵深防御）。

    Windows 上 zipfile 写条目时先把反斜杠归一成斜杠，条目就成了普通相对路径，
    拒绝理由变成「找不到 plugin.toml」——同样不会解压到目录外。
    """
    data = _zip_bytes({entry: "x = 1\n"})
    with pytest.raises(PluginError, match="非法路径" if os.sep == "/" else None):
        read_manifest_from_bytes("evil.zip", data)


def test_zip_root_ignores_lookalike_manifest_name():
    """xplugin.toml 这类怪名字不能被当成清单根目录。"""
    data = _zip_bytes(
        {
            "xplugin.toml": 'name = "evil"\n',
            "weather/plugin.toml": 'name = "weather"\npermissions = ["network"]\n',
            "weather/__init__.py": "def setup(ctx):\n    return None\n",
        }
    )
    manifest = read_manifest_from_bytes("weather.zip", data)
    assert manifest.name == "weather"


def test_zip_with_only_lookalike_manifest_is_rejected():
    data = _zip_bytes({"xplugin.toml": 'name = "evil"\n'})
    with pytest.raises(PluginError, match="plugin.toml"):
        read_manifest_from_bytes("evil.zip", data)


def test_unsupported_extension_rejected():
    with pytest.raises(PluginError, match="不支持"):
        read_manifest_from_bytes("weather.tar.gz", b"")
