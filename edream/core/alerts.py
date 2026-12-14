"""下线提醒：平台接入从「可连接」掉成「不可连接」时给管理员发邮件。

判定只看「可连接 → 不可连接」这一次转变：

- 启动时就没连上的（启动失败、一直连不上）不算掉线，不发；
- 掉线要持续 ``alerts.grace_seconds`` 才发，网络抖动时不会刷屏；
- 一次掉线只发一封，恢复连接后重新武装；发信失败会隔一会儿重试；
- 用户主动停用 / 删除的实例不算掉线。

发信用标准库 smtplib（阻塞），放到线程里执行，不卡事件循环。
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import smtplib
import ssl
import time
from email.message import EmailMessage
from typing import Any, Awaitable, Callable

from edream.config.loader import AlertsConfig, AppConfig

logger = logging.getLogger("edream.alerts")

CHECK_INTERVAL_SECONDS = 10.0  # 采样间隔：状态变化最迟这么久被发现
RETRY_SECONDS = 60.0  # 发信失败后的重试间隔
ALERT_COOLDOWN_SECONDS = 1800.0  # 同一实例两次提醒的最小间隔（反复抖动时不刷屏）
_MAX_REASON_CHARS = 500


class MailError(Exception):
    """发信失败（连接、鉴权、协议或地址问题）；错误文本里不会带密码。"""


def _header_text(value: Any, limit: int = 200) -> str:
    """邮件头里的文本：空白（含 CR / LF）压成单个空格并限长，堵住邮件头注入。"""
    return " ".join(str(value).split())[:limit]


def _safe_error(config: AlertsConfig, exc: Exception) -> str:
    text = str(exc).strip() or type(exc).__name__
    if config.smtp_password:
        text = text.replace(config.smtp_password, "***")
    return text[:_MAX_REASON_CHARS]


def build_message(config: AlertsConfig, subject: str, body: str) -> EmailMessage:
    """按发信配置拼一封纯文本邮件（主题里的换行会被压掉）。"""
    message = EmailMessage()
    message["Subject"] = _header_text(subject)
    message["From"] = config.from_addr or config.smtp_user
    message["To"] = ", ".join(config.emails)
    message.set_content(body)
    return message


def send_mail(config: AlertsConfig, message: EmailMessage) -> None:
    """阻塞发信；失败抛 :class:`MailError`。"""
    context = ssl.create_default_context()
    try:
        if config.security == "ssl":
            client: smtplib.SMTP = smtplib.SMTP_SSL(
                config.smtp_host, config.smtp_port, timeout=config.timeout, context=context
            )
        else:
            client = smtplib.SMTP(config.smtp_host, config.smtp_port, timeout=config.timeout)
        with client:
            if config.security == "starttls":
                client.starttls(context=context)
                client.ehlo()
            if config.smtp_user:
                client.login(config.smtp_user, config.smtp_password)
            client.send_message(message)
    except (smtplib.SMTPException, OSError, ValueError) as exc:
        raise MailError(_safe_error(config, exc)) from exc


async def send_mail_async(config: AlertsConfig, message: EmailMessage) -> None:
    """在线程里发信；迟迟不返回就放弃等待（线程自己会按超时退出）。"""
    try:
        await asyncio.wait_for(
            asyncio.to_thread(send_mail, config, message), timeout=config.timeout * 4 + 10
        )
    except (TimeoutError, asyncio.TimeoutError) as exc:
        raise MailError("发信超时") from exc


def offline_email(config: AlertsConfig, state: Any, *, now: float | None = None) -> EmailMessage:
    """某个平台实例的掉线提醒。"""
    name = _header_text(getattr(state, "name", "") or getattr(state, "id", ""), 60)
    reason = str(
        getattr(state, "error", "") or getattr(state, "detail", "") or "连接已断开"
    ).strip()[:_MAX_REASON_CHARS]
    when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))
    body = (
        f"平台接入「{name}」已从可连接变为不可连接。\n\n"
        f"实例 id：{getattr(state, 'id', '')}\n"
        f"平台类型：{getattr(state, 'type', '')}\n"
        f"时间：{when}\n"
        f"原因：{reason}\n\n"
        "忆梦仍在运行，但这个平台暂时收不到消息。\n"
        "请到管理面板「设置 → 平台接入」查看，并按需要重启或修正配置。\n"
    )
    return build_message(config, f"【忆梦】平台接入「{name}」已掉线", body)


def build_test_email(config: AlertsConfig) -> EmailMessage:
    """面板「发送测试邮件」用的邮件。"""
    body = (
        "这是一封来自忆梦的测试邮件：发信配置可用。\n\n"
        "平台接入从可连接掉成不可连接时，你会收到同样发件人的提醒邮件。\n"
    )
    return build_message(config, "【忆梦】下线提醒测试邮件", body)


@dataclasses.dataclass
class _Track:
    """一个实例的掉线跟踪状态。"""

    was_online: bool = False  # 之前是否见过它可连接
    offline_since: float | None = None  # 本次掉线的起点（monotonic）
    alerted: bool = False  # 本次掉线已提醒过
    last_alert_at: float = float("-inf")
    next_try_at: float = 0.0


class AdapterOfflineMonitor:
    """轮询平台接入的可连接状态，掉线时发提醒邮件。

    ``supervisor`` 只需提供 ``states()``（返回带 id / name / type / enabled /
    running / connected / error / detail 的状态对象）；``send`` 可注入（测试用）：
    ``async def send(config, message) -> None``，失败抛 :class:`MailError`。
    """

    def __init__(
        self,
        supervisor: Any,
        config: AppConfig,
        *,
        send: Callable[[AlertsConfig, EmailMessage], Awaitable[None]] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._supervisor = supervisor
        self._config = config
        self._send = send or send_mail_async
        self._clock = clock
        self._tracks: dict[str, _Track] = {}
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _run(self) -> None:
        while True:
            try:
                await self.check_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — 提醒失败不能掀掉服务
                logger.exception("下线提醒检查异常")
            await asyncio.sleep(CHECK_INTERVAL_SECONDS)

    async def check_once(self) -> None:
        """采样一次全部实例的状态，按状态机决定要不要发提醒。"""
        alerts = self._config.alerts
        if not alerts.enabled:
            return
        now = self._clock()
        states = {state.id: state for state in self._supervisor.states()}
        for instance_id in set(self._tracks) - set(states):
            del self._tracks[instance_id]  # 实例被删掉：状态清零
        for instance_id, state in states.items():
            if not state.enabled:
                self._tracks.pop(instance_id, None)  # 用户主动停用：不是掉线
                continue
            track = self._tracks.setdefault(instance_id, _Track())
            if state.running and state.connected:
                track.was_online = True
                track.offline_since = None
                track.alerted = False
                continue
            if not track.was_online:
                continue  # 从没连上过：不是「可连接 → 不可连接」
            if track.offline_since is None:
                track.offline_since = now
            if track.alerted or now - track.offline_since < alerts.grace_seconds:
                continue
            if now < track.next_try_at or now - track.last_alert_at < ALERT_COOLDOWN_SECONDS:
                continue
            try:
                await self._send(alerts, offline_email(alerts, state))
            except MailError as exc:
                track.next_try_at = now + RETRY_SECONDS
                logger.error("平台接入 %s 掉线提醒发送失败：%s", instance_id, exc)
                continue
            track.alerted = True
            track.last_alert_at = now
            logger.warning(
                "平台接入 %s 已掉线，已邮件通知 %d 个管理员", instance_id, len(alerts.emails)
            )
