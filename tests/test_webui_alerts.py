"""管理面板的下线提醒接口：读取（密码掩码）、整体替换（校验 / 热更 / 落盘）、测试发信。"""

from __future__ import annotations

import tomllib

import httpx
import pytest

from edream.config import AlertsConfig, AppConfig, MemoryConfig
from edream.core import AgentCore
from edream.core.alerts import MailError
from edream.llm import MockProvider
from edream.webui_api import SECRET_MASK, create_webui_app


def make_app(tmp_path):
    config = AppConfig(memory=MemoryConfig(enabled=False, db_path=str(tmp_path / "mem.db")))
    agent = AgentCore(config=config, llm=MockProvider())
    config_file = tmp_path / "edream.toml"
    app = create_webui_app(agent, config, config_path=config_file)
    return agent, config, app, config_file


def make_client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:6185")


def payload(**overrides) -> dict:
    base = {
        "enabled": True,
        "emails": ["admin@example.com"],
        "smtp_host": "smtp.example.com",
        "smtp_port": 465,
        "security": "ssl",
        "smtp_user": "bot@example.com",
        "smtp_password": "s3cret",
        "from_addr": "bot@example.com",
        "timeout": 15.0,
        "grace_seconds": 60.0,
    }
    base.update(overrides)
    return base


async def test_alerts_get_defaults(tmp_path):
    agent, _config, app, _file = make_app(tmp_path)
    async with make_client(app) as client:
        body = (await client.get("/api/alerts")).json()
    assert body == {
        "enabled": False,
        "emails": [],
        "smtp_host": "",
        "smtp_port": 465,
        "security": "ssl",
        "smtp_user": "",
        "smtp_password": "",
        "from_addr": "",
        "timeout": 15.0,
        "grace_seconds": 60.0,
    }


async def test_alerts_put_validates_hot_applies_and_persists(tmp_path):
    agent, config, app, config_file = make_app(tmp_path)
    async with make_client(app) as client:
        resp = await client.put(
            "/api/alerts",
            json=payload(emails=["  admin@example.com ", "", "ops@example.com", "admin@example.com"]),
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["saved"] is True
        assert body["alerts"]["emails"] == ["admin@example.com", "ops@example.com"]
        assert body["alerts"]["smtp_password"] == SECRET_MASK  # 响应里不回明文
        # 运行时对象与落盘内容一致（保存即生效，不用重启）
        assert config.alerts.enabled is True
        assert config.alerts.smtp_password == "s3cret"
        assert tomllib.loads(config_file.read_text(encoding="utf-8"))["alerts"] == {
            **payload(),
            "emails": ["admin@example.com", "ops@example.com"],
        }

        listed = (await client.get("/api/alerts")).json()
        assert listed["smtp_password"] == SECRET_MASK
        assert listed["emails"] == ["admin@example.com", "ops@example.com"]


async def test_alerts_put_keeps_masked_password_and_clears_empty_one(tmp_path):
    agent, config, app, _file = make_app(tmp_path)
    async with make_client(app) as client:
        await client.put("/api/alerts", json=payload())
        # 原样回传掩码 = 保留原密码
        kept = await client.put("/api/alerts", json=payload(smtp_password=SECRET_MASK, smtp_host="smtp2.example.com"))
        assert kept.status_code == 200
        assert config.alerts.smtp_password == "s3cret"
        assert config.alerts.smtp_host == "smtp2.example.com"

        # 清空 = 清除
        cleared = await client.put("/api/alerts", json=payload(smtp_password=""))
        assert cleared.status_code == 200
        assert cleared.json()["alerts"]["smtp_password"] == ""
        assert config.alerts.smtp_password == ""


async def test_alerts_put_rejects_invalid_config_without_polluting_runtime(tmp_path):
    agent, config, app, config_file = make_app(tmp_path)
    async with make_client(app) as client:
        for bad, expected in (
            (payload(smtp_host=""), "smtp_host"),
            (payload(emails=[]), "emails"),
            (payload(emails=["a@example.com\r\nBcc: x@y.z"]), "邮箱地址"),
            (payload(smtp_port=70000), "smtp_port"),
            (payload(security="tls"), "security"),
        ):
            resp = await client.put("/api/alerts", json=bad)
            assert resp.status_code == 400, bad
            assert "校验失败" in resp.json()["detail"] and expected in resp.json()["detail"]
        # 类型不对由请求模型拒绝（数字字符串会被 pydantic 自动转成整数，不算类型错误）
        assert (await client.put("/api/alerts", json=payload(emails="a@example.com"))).status_code == 422
        assert (await client.put("/api/alerts", json=payload(emails=[123]))).status_code == 422
        assert (await client.put("/api/alerts", json=payload(smtp_port="不是数字"))).status_code == 422
    assert config.alerts == AlertsConfig()  # 失败的请求不污染内存里的配置
    assert not config_file.exists()


async def test_full_config_endpoint_masks_and_restores_alerts_password(tmp_path):
    agent, config, app, _file = make_app(tmp_path)
    async with make_client(app) as client:
        await client.put("/api/alerts", json=payload())
        full = (await client.get("/api/config")).json()
        assert full["alerts"]["smtp_password"] == SECRET_MASK

        full["alerts"]["grace_seconds"] = 30.0  # 整份配置写回时密码仍是掩码：保留原值
        resp = await client.put("/api/config", json=full)
        assert resp.status_code == 200
    assert config.alerts.smtp_password == "s3cret"
    assert config.alerts.grace_seconds == 30.0


async def test_alerts_test_requires_enabled_config(tmp_path):
    agent, _config, app, _file = make_app(tmp_path)
    async with make_client(app) as client:
        resp = await client.post("/api/alerts/test")
    assert resp.status_code == 400
    assert "请先启用" in resp.json()["detail"]


async def test_alerts_test_sends_with_saved_config(tmp_path, monkeypatch):
    import edream.webui_api as webui_api

    seen = []

    async def fake_send(config, message):
        seen.append((config, message))

    monkeypatch.setattr(webui_api, "send_mail_async", fake_send)
    agent, config, app, _file = make_app(tmp_path)
    async with make_client(app) as client:
        await client.put("/api/alerts", json=payload(emails=["admin@example.com", "ops@example.com"]))
        resp = await client.post("/api/alerts/test")
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "detail": "测试邮件已发送到 2 个邮箱"}
    assert len(seen) == 1
    sent_config, message = seen[0]
    assert sent_config is config.alerts
    assert message["To"] == "admin@example.com, ops@example.com"
    assert message["Subject"] == "【忆梦】下线提醒测试邮件"


async def test_alerts_test_reports_send_failure(tmp_path, monkeypatch):
    import edream.webui_api as webui_api

    async def failing_send(config, message):
        raise MailError("SMTP 认证失败")

    monkeypatch.setattr(webui_api, "send_mail_async", failing_send)
    agent, _config, app, _file = make_app(tmp_path)
    async with make_client(app) as client:
        await client.put("/api/alerts", json=payload())
        resp = await client.post("/api/alerts/test")
    assert resp.status_code == 200
    assert resp.json() == {"ok": False, "detail": "SMTP 认证失败"}


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/api/alerts"), ("PUT", "/api/alerts"), ("POST", "/api/alerts/test")],
)
async def test_alerts_endpoints_require_token_when_configured(tmp_path, method, path):
    agent, config, app, _file = make_app(tmp_path)
    config.webui.token = "tok"
    async with make_client(app) as client:
        resp = await client.request(method, path, json=payload() if method == "PUT" else None)
    assert resp.status_code == 401
