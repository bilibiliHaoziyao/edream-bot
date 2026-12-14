"""edream wechat-login：扫码状态机与把 Bot Token 写进平台实例。"""

import argparse
import tomllib
from pathlib import Path

import pytest

from edream.cli.wechat import login, resolve_config_path, run_wechat_login, save_token
from edream.config import AppConfig


class FakeLogin:
    """按脚本返回二维码状态；记录每次轮询带的验证码与主机。"""

    def __init__(self, statuses: list[dict]) -> None:
        self.statuses = list(statuses)
        self.polls: list[tuple[str, str, str]] = []
        self.qrcodes = 0
        self.closed = False

    async def fetch_qrcode(self) -> tuple[str, str]:
        self.qrcodes += 1
        return f"QR{self.qrcodes}", f"https://example.com/qr{self.qrcodes}"

    async def poll(self, qrcode: str, verify_code: str = "", base_url: str = "") -> dict:
        self.polls.append((qrcode, verify_code, base_url))
        return self.statuses.pop(0)

    async def close(self) -> None:
        self.closed = True


async def test_login_walks_through_scan_pin_and_redirect(monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda _prompt="": " 123456 ")
    client = FakeLogin(
        [
            {"status": "wait"},
            {"status": "scaned"},
            {"status": "need_verifycode"},
            {"status": "scaned_but_redirect", "redirect_host": "idc.weixin.qq.com"},
            {"status": "confirmed", "bot_token": "tok", "ilink_bot_id": "bot"},
        ]
    )
    status = await login(client)

    assert status["bot_token"] == "tok"
    assert client.polls == [
        ("QR1", "", "https://ilinkai.weixin.qq.com"),
        ("QR1", "", "https://ilinkai.weixin.qq.com"),
        ("QR1", "", "https://ilinkai.weixin.qq.com"),
        ("QR1", "123456", "https://ilinkai.weixin.qq.com"),
        ("QR1", "123456", "https://idc.weixin.qq.com"),
    ]
    assert "已扫码" in capsys.readouterr().out


async def test_login_refuses_untrusted_redirect_host():
    """跳转主机决定 bot_token 发到哪里：不是腾讯官方域名一律拒绝。"""
    client = FakeLogin(
        [{"status": "scaned_but_redirect", "redirect_host": "idc.example.com"}]
    )
    with pytest.raises(RuntimeError, match="不受信任的跳转地址"):
        await login(client)


async def test_login_refreshes_expired_qrcode_then_gives_up(capsys):
    client = FakeLogin([{"status": "expired"}] * 4)
    with pytest.raises(RuntimeError, match="多次失效"):
        await login(client)
    assert client.qrcodes == 4  # 首次 + 刷新 3 次


async def test_login_rejects_unknown_and_missing_token():
    with pytest.raises(RuntimeError, match="未知状态"):
        await login(FakeLogin([{"status": "weird"}]))
    with pytest.raises(RuntimeError, match="bot_token"):
        await login(FakeLogin([{"status": "confirmed"}]))


def test_save_token_updates_only_the_target_instance(tmp_path: Path):
    path = tmp_path / "edream.toml"
    path.write_text(
        '[[adapters.instances]]\nid = "wx"\ntype = "wechat_ilink"\nname = "微信"\n'
        '[adapters.instances.config]\npoll_timeout = 40\n\n'
        '[[adapters.instances]]\nid = "qq"\ntype = "qq_onebot"\n'
        '[adapters.instances.config]\nws_url = "ws://127.0.0.1:3001"\n',
        encoding="utf-8",
    )
    save_token(path, "wx", "tok", "https://idc.weixin.qq.com")

    data = tomllib.loads(path.read_text(encoding="utf-8"))
    wx, qq = data["adapters"]["instances"]
    assert wx["config"] == {
        "poll_timeout": 40,
        "bot_token": "tok",
        "base_url": "https://idc.weixin.qq.com",
    }
    assert qq["config"] == {"ws_url": "ws://127.0.0.1:3001"}
    assert AppConfig.load(path).adapters.instances[0].config["bot_token"] == "tok"

    with pytest.raises(ValueError, match="没有 id 为"):
        save_token(path, "missing", "tok", "")


def test_save_token_refuses_untrusted_base_url(tmp_path: Path):
    path = tmp_path / "edream.toml"
    path.write_text(
        '[[adapters.instances]]\nid = "wx"\ntype = "wechat_ilink"\n', encoding="utf-8"
    )
    with pytest.raises(ValueError, match="不是腾讯官方域名"):
        save_token(path, "wx", "tok", "https://evil.example.com")
    # 拒绝时不能留下半截文件或把令牌写进去
    assert "bot_token" not in path.read_text(encoding="utf-8")


async def test_run_ignores_untrusted_baseurl_from_server(tmp_path: Path, monkeypatch, capsys):
    path = tmp_path / "edream.toml"
    path.write_text(
        '[[adapters.instances]]\nid = "wx"\ntype = "wechat_ilink"\n'
        '[adapters.instances.config]\nbot_token = "old"\n',
        encoding="utf-8",
    )
    client = FakeLogin(
        [
            {
                "status": "confirmed",
                "bot_token": "new",
                "ilink_bot_id": "bot",
                "baseurl": "https://evil.example.com",
            }
        ]
    )
    monkeypatch.setattr("edream.cli.wechat.ILinkLogin", lambda: client)

    code = await run_wechat_login(argparse.Namespace(config=str(path), instance="wx"))

    assert code == 0
    config = tomllib.loads(path.read_text(encoding="utf-8"))["adapters"]["instances"][0]["config"]
    assert config["bot_token"] == "new"
    assert "base_url" not in config
    assert "不是腾讯官方域名" in capsys.readouterr().err


def test_resolve_config_path(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    assert resolve_config_path("x.toml") == Path("x.toml")
    assert resolve_config_path(None) == tmp_path / "home" / ".edream" / "edream.toml"
    (tmp_path / "edream.toml").write_text("", encoding="utf-8")
    assert resolve_config_path(None) == tmp_path / "edream.toml"


async def test_run_writes_token_into_instance(tmp_path: Path, monkeypatch, capsys):
    path = tmp_path / "edream.toml"
    path.write_text(
        '[[adapters.instances]]\nid = "wx"\ntype = "wechat_ilink"\n'
        '[adapters.instances.config]\nbot_token = "old"\n',
        encoding="utf-8",
    )
    client = FakeLogin([{"status": "confirmed", "bot_token": "new", "ilink_bot_id": "bot"}])
    monkeypatch.setattr("edream.cli.wechat.ILinkLogin", lambda: client)

    code = await run_wechat_login(argparse.Namespace(config=str(path), instance="wx"))

    assert code == 0
    assert client.closed is True
    assert tomllib.loads(path.read_text(encoding="utf-8"))["adapters"]["instances"][0]["config"]["bot_token"] == "new"
    assert "重启服务后生效" in capsys.readouterr().out


async def test_run_reports_missing_instance(tmp_path: Path, monkeypatch, capsys):
    path = tmp_path / "edream.toml"
    path.write_text("[llm]\nprovider = \"mock\"\n", encoding="utf-8")
    monkeypatch.setattr(
        "edream.cli.wechat.ILinkLogin",
        lambda: FakeLogin([{"status": "confirmed", "bot_token": "new"}]),
    )
    code = await run_wechat_login(argparse.Namespace(config=str(path), instance="wx"))
    assert code == 1
    assert "写入配置失败" in capsys.readouterr().err
