"""CLI 入口：edream chat / edream version。"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

from edream import __version__
from edream.cli.feed import run_feed
from edream.cli.plugin import build_plugin_parser, run_plugin
from edream.cli.preset import build_preset_parser, run_preset
from edream.cli.start import run_start
from edream.cli.wechat import run_wechat_login
from edream.config import AppConfig
from edream.core import AgentCore, MessageEvent
from edream.llm import create_provider

CONSOLE_PLATFORM = "console"
CONSOLE_USER = "me"
# API Key 的环境变量：命令行传密钥会进 ps 输出，优先用环境变量
API_KEY_ENV = "EDREAM_LLM_API_KEY"
# 配置层抛出的异常：校验失败、未知字段、显式路径不存在
_CONFIG_ERRORS = (ValueError, TypeError, FileNotFoundError)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="edream",
        description="慕寒忆梦 — 主动式跨平台 AI 陪伴伙伴",
    )
    sub = parser.add_subparsers(dest="command")

    chat = sub.add_parser("chat", help="终端对话模式（M0）")
    chat.add_argument("--config", "-c", default=None, help="配置文件路径（TOML），默认探测 ./edream.toml 或 ~/.edream/edream.toml")
    chat.add_argument("--provider", default=None, help="覆盖配置中的 LLM provider（mock / openai_compat）")
    chat.add_argument("--model", default=None, help="覆盖配置中的模型名")
    chat.add_argument("--base-url", default=None, help="覆盖 OpenAI 兼容 API 的 base_url")
    chat.add_argument("--api-key", default=None, help=f"覆盖 API Key（也可用环境变量 {API_KEY_ENV}）")

    start = sub.add_parser("start", help="启动服务：全部启用的 adapter + 大脑心跳（M1）")
    start.add_argument("--config", "-c", default=None, help="配置文件路径（TOML），默认探测 ./edream.toml 或 ~/.edream/edream.toml")

    feed = sub.add_parser("feed", help="手动触发一次视频投喂（M2）")
    feed.add_argument("--user", "-u", required=True, help="目标用户 id")
    feed.add_argument("--config", "-c", default=None, help="配置文件路径（TOML），默认探测 ./edream.toml 或 ~/.edream/edream.toml")

    build_plugin_parser(sub)
    build_preset_parser(sub)

    wechat = sub.add_parser("wechat-login", help="微信个人号（官方 ClawBot）扫码登录，获取 Bot Token")
    wechat.add_argument("--config", "-c", default=None, help="配置文件路径（TOML），默认探测 ./edream.toml 或 ~/.edream/edream.toml")
    wechat.add_argument("--instance", default="", help="把 Bot Token 写进配置里这个 id 的平台实例（先在面板添加微信实例）")

    sub.add_parser("version", help="显示版本")
    return parser


def apply_overrides(config: AppConfig, args: argparse.Namespace) -> None:
    """命令行覆盖写进「当前服务」。

    已有服务列表时 ``llm.provider / base_url / api_key / model`` 只是当前服务的镜像，
    只改这四个字段不会生效，所以直接改当前服务再同步回去。
    """
    current = config.llm.active_provider()
    if args.provider:
        current.type = args.provider
    if args.model:
        current.model = args.model
    if args.base_url:
        current.base_url = args.base_url
    api_key = args.api_key or os.environ.get(API_KEY_ENV, "")
    if api_key:
        current.api_key = api_key
    config.llm.sync_legacy()
    config.validate()


async def run_chat(args: argparse.Namespace) -> int:
    config = AppConfig.load(args.config)
    apply_overrides(config, args)
    provider = create_provider(config.llm)
    agent = AgentCore(config=config, llm=provider)

    def print_reply(event: MessageEvent, reply: str) -> None:
        print(f"\n{config.persona.name}: {reply}")

    loop = asyncio.get_running_loop()
    agent.register_reply_handler(
        CONSOLE_PLATFORM,
        lambda event, reply: loop.run_in_executor(None, print_reply, event, reply),
    )
    await agent.start()

    print(f"忆梦 v{__version__} | provider={config.llm.provider} model={config.llm.model}")
    print("开始聊天吧（输入 /quit 退出，/reset 清空记忆）：")
    try:
        while True:
            try:
                line = await asyncio.to_thread(input, "> ")
            except EOFError:
                break
            line = line.strip()
            if not line:
                continue
            if line == "/quit":
                break
            if line == "/reset":
                agent.reset_memory()
                print("（短期会话已清空；长期记忆保留在记忆库里）")
                continue
            agent.submit(
                MessageEvent(
                    platform=CONSOLE_PLATFORM,
                    user_id=CONSOLE_USER,
                    content=line,
                )
            )
            await agent.run_once()
    except KeyboardInterrupt:
        print("\n（下次见）")
    finally:
        await agent.stop()
        await provider.close()
        if agent.memory is not None:
            agent.memory.close()
    return 0


def ensure_unicode_stdio() -> None:
    """Windows 控制台默认 cp1252/cp437，直接 print 中文会抛 UnicodeEncodeError。

    统一把标准输出/错误改成 UTF-8（不可改时退化为 replace），冻结包里同样生效。
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            try:
                reconfigure(errors="replace")
            except (ValueError, OSError):
                pass


def main(argv: list[str] | None = None) -> int:
    ensure_unicode_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "version" or args.command is None:
        print(f"edream v{__version__}")
        return 0
    if args.command == "chat":
        try:
            return asyncio.run(run_chat(args))
        except _CONFIG_ERRORS as exc:
            print(f"配置错误: {exc}", file=sys.stderr)
            return 2
    if args.command == "start":
        try:
            return asyncio.run(run_start(args))
        except _CONFIG_ERRORS as exc:
            print(f"配置错误: {exc}", file=sys.stderr)
            return 2
    if args.command == "feed":
        try:
            return asyncio.run(run_feed(args))
        except _CONFIG_ERRORS as exc:
            print(f"配置错误: {exc}", file=sys.stderr)
            return 2
    if args.command == "plugin":
        return asyncio.run(run_plugin(args))
    if args.command == "preset":
        try:
            return run_preset(args)
        except _CONFIG_ERRORS as exc:
            print(f"配置错误: {exc}", file=sys.stderr)
            return 2
    if args.command == "wechat-login":
        return asyncio.run(run_wechat_login(args))
    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
