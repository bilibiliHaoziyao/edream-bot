"""下线提醒：发信（mock SMTP）、掉线状态机、配置校验与热更。"""

from __future__ import annotations

import asyncio
import re
import smtplib
import threading

import pytest

from edream.config import AlertsConfig, AppConfig
from edream.core import alerts
from edream.core.alerts import (
    ALERT_COOLDOWN_SECONDS,
    RETRY_SECONDS,
    AdapterOfflineMonitor,
    MailError,
    build_message,
    build_test_email,
    offline_email,
    send_mail,
)


def make_alerts(**overrides) -> AlertsConfig:
    base = dict(
        enabled=True,
        emails=["admin@example.com"],
        smtp_host="smtp.example.com",
        smtp_port=465,
        security="ssl",
        smtp_user="bot@example.com",
        smtp_password="s3cret",
        from_addr="bot@example.com",
    )
    base.update(overrides)
    return AlertsConfig(**base)


# ---------- 发信 ----------


class FakeSMTP:
    """记录调用的假 SMTP 客户端。"""

    def __init__(self, host, port, *, timeout=None, context=None) -> None:
        self.host, self.port, self.timeout, self.context = host, port, timeout, context
        self.tls = False
        self.ehlo_calls = 0
        self.login_calls: list[tuple[str, str]] = []
        self.sent: list[object] = []
        self.quit_called = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.quit_called = True
        return False

    def starttls(self, *, context=None):
        self.tls = True

    def ehlo(self):
        self.ehlo_calls += 1

    def login(self, user, password):
        self.login_calls.append((user, password))

    def send_message(self, message):
        self.sent.append(message)


@pytest.fixture
def smtp(monkeypatch):
    """把 smtplib 的两个客户端换成假实现；返回 ``{"ssl": [...], "plain": [...]}``。"""
    used: dict[str, list[FakeSMTP]] = {"ssl": [], "plain": []}

    def make_ssl(host, port, **kwargs):
        client = FakeSMTP(host, port, **kwargs)
        used["ssl"].append(client)
        return client

    def make_plain(host, port, **kwargs):
        client = FakeSMTP(host, port, **kwargs)
        used["plain"].append(client)
        return client

    monkeypatch.setattr(alerts.smtplib, "SMTP_SSL", make_ssl)
    monkeypatch.setattr(alerts.smtplib, "SMTP", make_plain)
    return used


def test_send_mail_over_ssl_logs_in_and_sends(smtp):
    config = make_alerts()
    message = build_message(config, "主题", "正文")

    send_mail(config, message)

    assert len(smtp["ssl"]) == 1 and not smtp["plain"]
    client = smtp["ssl"][0]
    assert (client.host, client.port, client.timeout) == ("smtp.example.com", 465, 15.0)
    assert client.context is not None
    assert client.login_calls == [("bot@example.com", "s3cret")]
    assert client.sent == [message]
    assert client.quit_called is True


def test_send_mail_starttls_and_plain(smtp):
    starttls = make_alerts(security="starttls", smtp_port=587)
    send_mail(starttls, build_message(starttls, "主题", "正文"))
    assert len(smtp["plain"]) == 1 and not smtp["ssl"]
    assert smtp["plain"][0].tls is True
    assert smtp["plain"][0].ehlo_calls == 1
    assert smtp["plain"][0].login_calls == [("bot@example.com", "s3cret")]

    anonymous = make_alerts(security="none", smtp_user="", smtp_password="", from_addr="bot@example.com")
    send_mail(anonymous, build_message(anonymous, "主题", "正文"))
    assert smtp["plain"][1].tls is False
    assert smtp["plain"][1].login_calls == []  # 没填用户名就不登录


def test_send_mail_failure_never_leaks_password(smtp, monkeypatch):
    def failing_login(self, user, password):
        raise smtplib.SMTPAuthenticationError(535, f"密码 {password} 不对".encode())

    monkeypatch.setattr(FakeSMTP, "login", failing_login)

    with pytest.raises(MailError) as excinfo:
        send_mail(make_alerts(), build_message(make_alerts(), "主题", "正文"))
    assert "535" in str(excinfo.value)
    assert "s3cret" not in str(excinfo.value)
    assert "***" in str(excinfo.value)


def test_send_mail_connection_error_becomes_mail_error(monkeypatch):
    def refuse(host, port, **kwargs):
        raise OSError("Connection refused")

    monkeypatch.setattr(alerts.smtplib, "SMTP_SSL", refuse)
    with pytest.raises(MailError, match="Connection refused"):
        send_mail(make_alerts(), build_message(make_alerts(), "主题", "正文"))


def test_build_message_headers_are_injection_safe():
    config = make_alerts(emails=["a@example.com", "b@example.com"], from_addr="", smtp_user="bot@example.com")
    message = build_message(config, "主题\r\nBcc: 偷发@example.com", "正文")

    assert message["Subject"] == "主题 Bcc: 偷发@example.com"  # 换行被压成空格，注入不进去
    assert message["From"] == "bot@example.com"  # 没填发件人地址时用登录用户名
    assert message["To"] == "a@example.com, b@example.com"
    assert message.get_content().strip() == "正文"


def test_offline_email_carries_instance_details():
    state = SimpleState("bot-a", name="我的\n机器人", error="被踢下线")
    message = offline_email(make_alerts(), state, now=0.0)
    body = message.get_content()

    assert message["Subject"] == "【忆梦】平台接入「我的 机器人」已掉线"
    assert "实例 id：bot-a" in body
    assert "平台类型：fake" in body
    assert "原因：被踢下线" in body
    assert re.search(r"时间：\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", body)
    # 没有错误时退而用运行细节
    reconnecting = SimpleState("bot-a", connected=False, detail="连接中…")
    assert "原因：连接中…" in offline_email(make_alerts(), reconnecting).get_content()


def test_test_email_is_addressed_to_admins():
    message = build_test_email(make_alerts())
    assert message["Subject"] == "【忆梦】下线提醒测试邮件"
    assert message["To"] == "admin@example.com"


async def test_send_mail_async_runs_off_the_event_loop(monkeypatch):
    loop_thread = threading.get_ident()
    seen: list[int] = []

    def fake_send(config, message):
        seen.append(threading.get_ident())

    monkeypatch.setattr(alerts, "send_mail", fake_send)
    config = make_alerts()
    await alerts.send_mail_async(config, build_message(config, "主题", "正文"))

    assert len(seen) == 1 and seen[0] != loop_thread  # 阻塞发信不在事件循环线程上


# ---------- 掉线状态机 ----------


class SimpleState:
    def __init__(
        self,
        id: str,
        *,
        name: str = "",
        type: str = "fake",
        enabled: bool = True,
        running: bool = True,
        connected: bool = True,
        error: str = "",
        detail: str = "",
    ) -> None:
        self.id, self.name, self.type = id, name or id, type
        self.enabled, self.running, self.connected = enabled, running, connected
        self.error, self.detail = error, detail


class FakeSupervisor:
    def __init__(self, *states: SimpleState) -> None:
        self._states = list(states)

    def states(self) -> list[SimpleState]:
        return list(self._states)


class Sender:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.sent: list[object] = []
        self.attempts = 0

    async def __call__(self, config, message) -> None:
        self.attempts += 1
        if self.fail:
            raise MailError("发信失败")
        self.sent.append(message)


class Rig:
    """一个带假时钟的提醒器：``tick(t)`` 把时间拨到 t 并采样一次。"""

    def __init__(self, state: SimpleState, *, grace: float = 60.0, sender: Sender | None = None) -> None:
        self.now = 0.0
        self.state = state
        self.sender = sender or Sender()
        self.config = AppConfig(alerts=make_alerts(grace_seconds=grace))
        self.supervisor = FakeSupervisor(state)
        self.monitor = AdapterOfflineMonitor(
            self.supervisor, self.config, send=self.sender, clock=lambda: self.now
        )

    async def tick(self, at: float) -> None:
        self.now = at
        await self.monitor.check_once()


async def test_never_connected_is_not_an_offline_event():
    """启动时就没连上（启动失败 / 一直连不上）：没有「可连接 → 不可连接」，不发。"""
    rig = Rig(SimpleState("bot-a", running=False, connected=False, error="启动失败"))
    for at in (0.0, 10.0, 100.0, 10_000.0):
        await rig.tick(at)
    assert rig.sender.sent == []


async def test_alert_only_after_grace_and_once_per_outage():
    rig = Rig(SimpleState("bot-a"))
    await rig.tick(0.0)  # 在线

    rig.state.connected = False
    rig.state.error = "被踢下线"
    await rig.tick(10.0)  # 掉线起点
    await rig.tick(69.0)  # 持续 59 秒：还没到确认时长
    assert rig.sender.sent == []
    await rig.tick(70.0)  # 持续 60 秒：发
    assert len(rig.sender.sent) == 1
    assert "被踢下线" in rig.sender.sent[0].get_content()

    await rig.tick(500.0)  # 同一次掉线不重复发
    assert len(rig.sender.sent) == 1


async def test_reconnect_within_grace_cancels_the_alert():
    rig = Rig(SimpleState("bot-a"))
    await rig.tick(0.0)
    rig.state.connected = False
    await rig.tick(10.0)  # 掉线
    await rig.tick(30.0)  # 持续 20 秒：还没到确认时长
    rig.state.connected = True
    await rig.tick(31.0)  # 抖动后重连上：计时清零
    rig.state.connected = False
    await rig.tick(40.0)  # 再次掉线
    await rig.tick(80.0)  # 这次只持续了 40 秒
    assert rig.sender.sent == []


async def test_running_but_disconnected_counts_as_offline():
    """断线重连中的接入 running 为真、connected 为假：对用户来说就是掉线。"""
    rig = Rig(SimpleState("bot-a"))
    await rig.tick(0.0)
    rig.state.connected = False  # 仍在跑，只是链路断了
    await rig.tick(5.0)
    await rig.tick(65.0)
    assert len(rig.sender.sent) == 1


async def test_alert_is_rearmed_after_recovery_with_cooldown():
    rig = Rig(SimpleState("bot-a"))
    await rig.tick(0.0)
    rig.state.connected = False
    await rig.tick(10.0)
    await rig.tick(70.0)
    assert len(rig.sender.sent) == 1

    rig.state.connected = True
    await rig.tick(80.0)  # 恢复
    rig.state.connected = False
    await rig.tick(90.0)
    await rig.tick(150.0)  # 又掉线 60 秒，但距上次提醒不足冷却时间
    assert len(rig.sender.sent) == 1
    await rig.tick(70.0 + ALERT_COOLDOWN_SECONDS)  # 冷却结束后仍在掉线：补发
    assert len(rig.sender.sent) == 2


async def test_disabled_instance_is_not_an_offline_event():
    rig = Rig(SimpleState("bot-a"))
    await rig.tick(0.0)
    rig.state.enabled = False  # 用户主动停用
    await rig.tick(10.0)
    await rig.tick(1000.0)
    assert rig.sender.sent == []

    rig.state.enabled = True  # 重新启用但没连上：重新跟踪，不算掉线
    rig.state.running = False
    rig.state.connected = False
    await rig.tick(1010.0)
    await rig.tick(2000.0)
    assert rig.sender.sent == []


async def test_removed_instance_clears_its_track():
    rig = Rig(SimpleState("bot-a"))
    await rig.tick(0.0)
    rig.supervisor._states = []
    await rig.tick(10.0)  # 实例被删
    rig.supervisor._states = [rig.state]
    rig.state.connected = False
    await rig.tick(20.0)
    await rig.tick(200.0)
    assert rig.sender.sent == []  # 新建的跟踪没见它在线过


async def test_disabled_alerts_send_nothing():
    rig = Rig(SimpleState("bot-a"))
    rig.config.alerts.enabled = False
    await rig.tick(0.0)
    rig.state.connected = False
    await rig.tick(10.0)
    await rig.tick(1000.0)
    assert rig.sender.attempts == 0


async def test_send_failure_is_retried_later():
    sender = Sender(fail=True)
    rig = Rig(SimpleState("bot-a"), sender=sender)
    await rig.tick(0.0)
    rig.state.connected = False
    await rig.tick(10.0)
    await rig.tick(70.0)  # 第一次尝试：失败
    assert sender.attempts == 1 and sender.sent == []
    await rig.tick(70.0 + RETRY_SECONDS - 1)  # 重试间隔内不再试
    assert sender.attempts == 1
    sender.fail = False
    await rig.tick(70.0 + RETRY_SECONDS)
    assert sender.attempts == 2 and len(sender.sent) == 1


async def test_monitor_start_and_stop():
    rig = Rig(SimpleState("bot-a"))
    await rig.monitor.start()
    await asyncio.sleep(0)  # 循环跑过一次采样
    await rig.monitor.stop()
    assert rig.monitor._task is None
    await rig.monitor.stop()  # 幂等


# ---------- 配置校验与热更 ----------


def test_enabled_alerts_require_sender_server_and_recipients():
    make_alerts().validate()
    with pytest.raises(ValueError, match="smtp_host"):
        make_alerts(smtp_host="").validate()
    with pytest.raises(ValueError, match="emails"):
        make_alerts(emails=[]).validate()
    with pytest.raises(ValueError, match="from_addr"):
        make_alerts(from_addr="", smtp_user="").validate()
    # 留空发件人地址时，登录用户名必须是邮箱地址
    with pytest.raises(ValueError, match="from_addr"):
        make_alerts(from_addr="", smtp_user="bot").validate()


def test_alerts_reject_injection_and_out_of_range_values():
    for bad in (
        "a@example.com\r\nBcc: x@y.z",
        "a@example.com\nBcc: x@y.z",
        "a b@example.com",
        "a@localhost",  # 没有域名点
        "管理员@example.com",  # 非 ASCII：smtplib 不支持
        "a@-example.com",
        "a@example..com",
        ".a@example.com",
        "a" * 65 + "@example.com",
        "a@" + "b" * 250 + ".com",
    ):
        with pytest.raises(ValueError, match="邮箱地址"):
            make_alerts(emails=[bad]).validate()
    with pytest.raises(ValueError, match="from_addr"):
        make_alerts(from_addr="bot\r\nX: y").validate()
    with pytest.raises(ValueError, match="smtp_host"):
        make_alerts(smtp_host="smtp.example.com:465").validate()
    with pytest.raises(ValueError, match="smtp_host"):
        make_alerts(smtp_host="https://smtp.example.com").validate()
    with pytest.raises(ValueError, match="smtp_port"):
        make_alerts(smtp_port=70000).validate()
    with pytest.raises(ValueError, match="security"):
        make_alerts(security="tls").validate()
    with pytest.raises(ValueError, match="timeout"):
        make_alerts(timeout=0.5).validate()
    with pytest.raises(ValueError, match="grace_seconds"):
        make_alerts(grace_seconds=-1).validate()


def test_disabled_alerts_keep_values_but_still_validate_formats():
    AlertsConfig().validate()
    AlertsConfig(smtp_password="暂存", smtp_host="smtp.example.com").validate()  # 没启用：缺收件人也行
    with pytest.raises(ValueError, match="邮箱地址"):
        AlertsConfig(emails=["不是邮箱"]).validate()


def test_alerts_are_hot_reloadable():
    config = AppConfig()
    result = config.apply_runtime_patch(
        {
            "alerts": {
                "enabled": True,
                "emails": ["admin@example.com"],
                "smtp_host": "smtp.example.com",
                "smtp_user": "bot@example.com",
                "smtp_password": "pw",
                "grace_seconds": 30.0,
            }
        }
    )
    assert result.restart_required == []
    assert "alerts.enabled" in result.reloaded
    assert config.alerts.enabled is True
    assert config.alerts.grace_seconds == 30.0

    with pytest.raises(ValueError, match="smtp_host"):
        config.apply_runtime_patch({"alerts": {"smtp_host": ""}})  # 先校验后应用：失败不污染内存对象
    assert config.alerts.smtp_host == "smtp.example.com"
