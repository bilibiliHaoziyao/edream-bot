"""edream wechat-login：微信官方 iLink / ClawBot 扫码登录，拿到 Bot Token。"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import tomllib
from pathlib import Path
from typing import Any

import httpx

from edream.adapters.wechat import (
    ILINK_BASE_URL,
    ILinkLogin,
    is_trusted_ilink_host,
    is_trusted_ilink_url,
)
from edream.config import DEFAULT_CONFIG_FILENAME, dump_config_toml

_MAX_QR_REFRESH = 3


def resolve_config_path(arg: str | None) -> Path:
    """与 AppConfig.load 同序探测：显式路径优先，其次 cwd，最后 ~/.edream。"""
    if arg:
        return Path(arg)
    cwd_candidate = Path.cwd() / DEFAULT_CONFIG_FILENAME
    return cwd_candidate if cwd_candidate.is_file() else Path.home() / ".edream" / DEFAULT_CONFIG_FILENAME


def save_token(path: Path, instance_id: str, token: str, base_url: str) -> None:
    """把 Bot Token 写进配置里指定 id 的平台实例（只改这一个实例的 config）。"""
    with open(path, "rb") as fh:
        data = tomllib.load(fh)
    instances = (data.get("adapters") or {}).get("instances")
    target = next(
        (
            item
            for item in instances or []
            if isinstance(item, dict) and item.get("id") == instance_id
        ),
        None,
    )
    if target is None:
        raise ValueError(f"配置 {path} 里没有 id 为 {instance_id} 的平台实例")
    config = target.setdefault("config", {})
    config["bot_token"] = token
    if base_url:
        if not is_trusted_ilink_url(base_url):
            raise ValueError(f"接口地址 {base_url!r} 不是腾讯官方域名，拒绝写入（bot_token 会发到那里）")
        config["base_url"] = base_url
    # 临时文件 + 回读校验 + 原子替换：写到一半失败也不会留下半截配置
    temp = path.with_name(f"{path.name}.tmp")
    temp.write_text(dump_config_toml(data), encoding="utf-8")
    tomllib.loads(temp.read_text(encoding="utf-8"))
    try:
        os.chmod(temp, 0o600)  # 配置里有密钥，本机其它用户不能读
    except OSError:
        pass
    temp.replace(path)


async def login(login_client: ILinkLogin) -> dict[str, Any]:
    """跑完整个扫码流程，返回 confirmed 时的状态（含 bot_token）。"""
    qrcode, url = await login_client.fetch_qrcode()
    print("请用手机微信扫描下面链接里的二维码（微信 → 我 → 设置 → 插件 → ClawBot）：")
    print(url)
    scanned = False
    verify_code = ""
    base_url = ILINK_BASE_URL
    refreshes = 0
    while True:
        status = await login_client.poll(qrcode, verify_code, base_url)
        state = str(status.get("status") or "")
        if state == "wait":
            continue
        if state == "scaned":
            if not scanned:
                print("已扫码，请在手机上确认登录")
                scanned = True
            verify_code = ""
            continue
        if "need_verifycode" in state:
            verify_code = (await asyncio.to_thread(input, "请输入手机微信上显示的数字：")).strip()
            continue
        if state == "scaned_but_redirect":
            host = str(status.get("redirect_host") or "")
            if host:
                # 之后 bot_token 会发到这个地址：不是腾讯官方域名就拒绝，不能跟着跳
                if not is_trusted_ilink_host(host):
                    raise RuntimeError(f"登录失败：服务器返回了不受信任的跳转地址 {host!r}")
                base_url = f"https://{host}"
            continue
        if state in ("expired", "verify_code_blocked"):
            refreshes += 1
            if refreshes > _MAX_QR_REFRESH:
                raise RuntimeError("二维码多次失效，请稍后再试")
            print("二维码已失效，正在刷新…")
            qrcode, url = await login_client.fetch_qrcode()
            print(url)
            scanned = False
            verify_code = ""
            continue
        if state == "binded_redirect":
            raise RuntimeError("该微信已连接过这个机器人，无需重复连接")
        if state == "confirmed":
            if not status.get("bot_token"):
                raise RuntimeError("登录失败：服务器未返回 bot_token")
            return status
        raise RuntimeError(f"登录失败：未知状态 {state!r}")


async def run_wechat_login(args: argparse.Namespace) -> int:
    login_client = ILinkLogin()
    try:
        status = await login(login_client)
    except EOFError:
        print("微信登录失败: 需要输入验证码，但当前不是交互终端", file=sys.stderr)
        return 1
    except (RuntimeError, OSError, httpx.HTTPError) as exc:
        print(f"微信登录失败: {exc}", file=sys.stderr)
        return 1
    finally:
        await login_client.close()

    token = str(status["bot_token"])
    base_url = str(status.get("baseurl") or "")
    if base_url and not is_trusted_ilink_url(base_url):
        print(
            f"警告：服务器返回的接口地址 {base_url!r} 不是腾讯官方域名，已忽略（继续用默认地址）",
            file=sys.stderr,
        )
        base_url = ""
    print("登录成功！")
    print(f"  Bot ID: {status.get('ilink_bot_id') or '（未返回）'}")
    if base_url:
        print(f"  接口地址: {base_url}")
    if args.instance:
        path = resolve_config_path(args.config)
        try:
            save_token(path, args.instance, token, base_url)
        except (OSError, ValueError, TypeError, tomllib.TOMLDecodeError) as exc:
            print(f"写入配置失败: {exc}", file=sys.stderr)
            print(f"请手动把 Bot Token 填进平台实例 {args.instance}", file=sys.stderr)
            return 1
        print(f"已写入 {path} 的平台实例 {args.instance}，重启服务后生效。")
    else:
        print(f"  Bot Token: {token}")
        print("在管理面板「设置 → 平台接入」添加「微信个人号（官方 ClawBot）」并填入 Bot Token。")
    return 0
