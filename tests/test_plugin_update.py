"""插件更新：版本比较、来源记录、检查更新、备份更新与回滚。"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest

from edream.config import AppConfig
from edream.plugins import PluginError, PluginHost, PluginManager
from edream.plugins.manifest import parse_manifest
from edream.plugins.version import compare_versions, is_newer, parse_version


class FakeAgent:
    async def deliver_reply(self, event, reply: str, *, remember: bool = True) -> bool:
        return True

    async def deliver_proactive(self, platform: str, user_id: str, text: str) -> bool:
        return True


def make_manager(tmp_path: Path) -> PluginManager:
    plugins_dir = tmp_path / "plugins"
    host = PluginHost(
        agent=FakeAgent(), config=AppConfig(), profiles=None, plugins_dir=plugins_dir
    )
    return PluginManager(host, plugins_dir, timeout=5.0)


def zip_package(name: str, version: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr(
            f"{name}/plugin.toml",
            f'name = "{name}"\nversion = "{version}"\npermissions = ["commands"]\n',
        )
        zf.writestr(
            f"{name}/__init__.py",
            "def setup(ctx):\n"
            "    async def h(_c, e, a):\n        return 'v'\n"
            "    ctx.register_command('hi', h)\n",
        )
    return buffer.getvalue()


def serve(manager: PluginManager, routes: dict[str, tuple[str, bytes]]) -> None:
    """把 manager._download 换成查表，不触网。"""

    async def fake_download(url: str) -> tuple[str, bytes]:
        if url not in routes:
            raise PluginError(f"下载失败: {url}")
        return routes[url]

    manager._download = fake_download  # type: ignore[method-assign]


# ---------- 版本比较 ----------

def test_parse_version_variants():
    assert parse_version("1.2.3").major == 1
    assert parse_version("v2.0").minor == 0
    assert parse_version("1.2.3-beta.1").is_prerelease is True
    assert parse_version("1.2.3").is_prerelease is False
    assert parse_version("not-a-version") is None


def test_compare_versions_semver_order():
    assert compare_versions("1.2.4", "1.2.3") == 1
    assert compare_versions("1.2.3", "1.2.3") == 0
    assert compare_versions("1.10.0", "1.9.9") == 1  # 数值比较而非字典序
    assert compare_versions("1.0.0-beta", "1.0.0") == -1  # 预发布低于正式版
    assert compare_versions("1.0.0-beta.2", "1.0.0-beta.10") == -1
    assert compare_versions("1.0.0-alpha", "1.0.0-beta") == -1


def test_is_newer_and_unparsable_fallback():
    assert is_newer("0.3.0", "0.2.9") is True
    assert is_newer("0.2.1", "0.2.1") is False
    # 解析不了的版本号退化为字符串比较，不抛异常
    assert compare_versions("abc", "abd") == -1
    assert is_newer("zzz", "abc") is True


def test_manifest_update_url_validated():
    manifest = parse_manifest(
        {"name": "alpha", "update_url": "https://example.com/alpha.json"},
        source=Path("x"),
    )
    assert manifest.update_url == "https://example.com/alpha.json"
    assert manifest.to_dict()["update_url"] == "https://example.com/alpha.json"
    with pytest.raises(PluginError):
        parse_manifest({"name": "alpha", "update_url": "ftp://x"}, source=Path("x"))


# ---------- 检查更新 / 更新 / 回滚 ----------

async def test_install_url_records_source_and_check_update_from_json(tmp_path):
    manager = make_manager(tmp_path)
    manifest_url = "https://example.com/alpha.json"
    routes = {
        "https://example.com/alpha-1.0.0.zip": (
            "alpha-1.0.0.zip",
            zip_package("alpha", "1.0.0"),
        ),
        "https://example.com/alpha-1.1.0.zip": (
            "alpha-1.1.0.zip",
            zip_package("alpha", "1.1.0"),
        ),
    }
    routes[manifest_url] = (
        "alpha.json",
        json.dumps(
            {"name": "alpha", "version": "1.0.0", "url": "https://example.com/alpha-1.0.0.zip"}
        ).encode(),
    )
    serve(manager, routes)

    installed = await manager.install_url(manifest_url, load=False)
    assert installed["version"] == "1.0.0"
    assert installed["source_url"] == manifest_url
    state = json.loads(manager.state_path.read_text(encoding="utf-8"))
    assert state["sources"] == {"alpha": manifest_url}

    # state.json 里的来源会在新管理器上恢复
    reloaded = make_manager(tmp_path)
    reloaded.scan()
    assert reloaded.update_source("alpha") == manifest_url

    # 发布方更新清单后，检查更新只读这份清单：不下插件包、不安装
    routes[manifest_url] = (
        "alpha.json",
        json.dumps(
            {
                "name": "alpha",
                "version": "1.1.0",
                "url": "https://example.com/alpha-1.1.0.zip",
                "notes": "修了点东西",
            }
        ).encode(),
    )
    info = await manager.check_update("alpha")
    assert info["current"] == "1.0.0"
    assert info["latest"] == "1.1.0"
    assert info["has_update"] is True
    assert info["notes"] == "修了点东西"
    assert manager.describe("alpha")["version"] == "1.0.0"  # 只检查不安装


async def test_update_backs_up_old_version_and_rollback_restores(tmp_path):
    manager = make_manager(tmp_path)
    manifest_url = "https://example.com/alpha.json"
    routes = {
        "https://example.com/alpha-1.0.0.zip": (
            "alpha-1.0.0.zip",
            zip_package("alpha", "1.0.0"),
        ),
        "https://example.com/alpha-1.2.0.zip": (
            "alpha-1.2.0.zip",
            zip_package("alpha", "1.2.0"),
        ),
    }
    routes[manifest_url] = (
        "alpha.json",
        json.dumps(
            {"name": "alpha", "version": "1.0.0", "url": "https://example.com/alpha-1.0.0.zip"}
        ).encode(),
    )
    serve(manager, routes)
    await manager.install_url(manifest_url, load=True)
    assert manager.describe("alpha")["loaded"] is True

    routes[manifest_url] = (
        "alpha.json",
        json.dumps(
            {"name": "alpha", "version": "1.2.0", "url": "https://example.com/alpha-1.2.0.zip"}
        ).encode(),
    )
    result = await manager.update("alpha")
    assert result["previous"] == "1.0.0"
    assert result["plugin"]["version"] == "1.2.0"
    assert manager.describe("alpha")["loaded"] is True
    assert manager.backups("alpha") == ["1.0.0"]
    # 更新后来源仍是同一份清单，方便下次继续检查
    assert manager.update_source("alpha") == manifest_url

    rolled = await manager.rollback("alpha")
    assert rolled["restored"] == "1.0.0"
    assert manager.describe("alpha")["version"] == "1.0.0"
    assert (manager.plugins_dir / "alpha" / "plugin.toml").is_file()


async def test_update_refuses_when_not_newer_and_force_reinstalls(tmp_path):
    manager = make_manager(tmp_path)
    url = "https://example.com/alpha-1.0.0.zip"
    serve(manager, {url: ("alpha-1.0.0.zip", zip_package("alpha", "1.0.0"))})
    await manager.install_url(url, load=False)

    with pytest.raises(PluginError, match="已是最新"):
        await manager.update("alpha")
    forced = await manager.update("alpha", force=True)
    assert forced["plugin"]["version"] == "1.0.0"


async def test_check_update_requires_source_and_rejects_name_mismatch(tmp_path):
    manager = make_manager(tmp_path)
    manager.plugins_dir.mkdir(parents=True, exist_ok=True)
    target = manager.plugins_dir / "alpha"
    target.mkdir()
    (target / "plugin.toml").write_text(
        'name = "alpha"\nversion = "1.0.0"\npermissions = ["commands"]\n', encoding="utf-8"
    )
    (target / "__init__.py").write_text("def setup(ctx):\n    return None\n", encoding="utf-8")
    manager.scan()

    with pytest.raises(PluginError, match="没有更新地址"):
        await manager.check_update("alpha")

    serve(
        manager,
        {
            "https://example.com/other.zip": ("other.zip", zip_package("other", "2.0.0")),
        },
    )
    (target / "plugin.toml").write_text(
        'name = "alpha"\nversion = "1.0.0"\npermissions = ["commands"]\n'
        'update_url = "https://example.com/other.zip"\n',
        encoding="utf-8",
    )
    manager.scan()
    with pytest.raises(PluginError, match="不一致"):
        await manager.check_update("alpha")


async def test_builtin_plugin_cannot_update(tmp_path):
    manager = make_manager(tmp_path)
    manager.register_builtin({"name": "builtin_demo", "version": "1.0.0"}, lambda ctx: None)
    with pytest.raises(PluginError, match="内置插件"):
        manager.update_source("builtin_demo")
