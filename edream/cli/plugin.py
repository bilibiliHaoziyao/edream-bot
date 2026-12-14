"""edream plugin：插件的列出 / 安装 / 卸载 / 启停 / 脚手架。

CLI 只做文件与状态操作，**不执行插件代码**——加载与运行交给 `edream start`。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from edream.config import AppConfig
from edream.plugins import PluginError, PluginHost, PluginManager, default_plugins_dir
from edream.plugins.manifest import load_manifest, parse_manifest

_SCAFFOLD_TOML = """name = "{name}"
version = "0.1.0"
description = "{name} 插件"
author = ""
api_version = 1
entry = "__init__"
# 权限声明会在安装时展示给用户；用到什么就写什么
permissions = ["commands", "tools"]
"""

_SCAFFOLD_PY = '''"""__NAME__ 插件：改我就能用。"""

from __future__ import annotations

from typing import Any


def setup(ctx: Any) -> None:
    """插件入口：在这里注册指令 / 工具 / 钩子 / 定时任务。"""

    async def hello(_ctx: Any, event: Any, args: str) -> str:
        who = args.strip() or event.sender_name or event.user_id
        return f"你好，{who}！"

    ctx.register_command("hello", hello, description="打个招呼", usage="/hello [名字]")

    async def echo(args: dict[str, Any], event: Any) -> str:
        return f"工具收到：{args}"

    ctx.register_tool(
        "echo",
        echo,
        description="回显传入的参数",
        parameters={
            "type": "object",
            "properties": {"text": {"type": "string", "description": "要回显的文字"}},
            "required": ["text"],
        },
    )

    # 更多能力：
    #   ctx.on("message", handler)   # 监听入站消息，可返回 HookResult(stop=True / reply="...")
    #   ctx.on("reply", handler)     # 改写回复文本
    #   ctx.schedule(3600, handler)  # 定时任务（秒）
    #   ctx.data_dir                 # 插件私有数据目录（需在 permissions 里声明 storage）
    #   await ctx.send("console", "u1", "主动消息")
'''


def build_plugin_parser(sub: argparse._SubParsersAction) -> None:
    plugin = sub.add_parser("plugin", help="插件管理：列出 / 安装 / 卸载 / 启停 / 新建")
    plugin.add_argument("--config", "-c", default=None, help="配置文件路径（决定插件目录）")
    actions = plugin.add_subparsers(dest="plugin_command")

    actions.add_parser("list", help="列出已安装插件")

    install = actions.add_parser("install", help="从本地路径或 URL 安装插件")
    install.add_argument("source", help="插件目录 / .py / .zip 路径，或 http(s) 链接")
    install.add_argument("--yes", "-y", action="store_true", help="跳过权限确认")

    remove = actions.add_parser("remove", help="卸载插件")
    remove.add_argument("name")

    for action, help_text in (("enable", "启用插件"), ("disable", "禁用插件")):
        parser = actions.add_parser(action, help=help_text)
        parser.add_argument("name")

    check = actions.add_parser("check-update", help="检查插件更新（只读清单，不执行插件代码）")
    check.add_argument("name", nargs="?", default="", help="留空则检查全部已安装插件")

    update = actions.add_parser("update", help="更新插件到最新版（先备份旧版）")
    update.add_argument("name")
    update.add_argument("--force", action="store_true", help="远端版本不比本地新时也重装")
    update.add_argument("--no-backup", action="store_true", help="不备份旧版本")

    rollback = actions.add_parser("rollback", help="回滚到更新前的备份版本")
    rollback.add_argument("name")
    rollback.add_argument("--version", default="", help="指定备份版本（默认最近一次）")

    new = actions.add_parser("new", help="生成插件骨架")
    new.add_argument("name")
    new.add_argument("--dir", default=None, help="输出目录（默认插件目录）")


def _manager(config_path: str | None) -> PluginManager:
    plugins_dir = default_plugins_dir(config_path)
    host = PluginHost(agent=None, config=AppConfig(), profiles=None, plugins_dir=plugins_dir)
    manager = PluginManager(host, plugins_dir)
    manager.scan()
    return manager


def _confirm(manifest: dict[str, object], assume_yes: bool) -> bool:
    permissions = ", ".join(manifest.get("permissions") or []) or "（未声明）"
    print(f"插件: {manifest['name']} v{manifest['version']}")
    print(f"描述: {manifest.get('description') or '（无）'}")
    print(f"作者: {manifest.get('author') or '（未填）'}")
    print(f"权限: {permissions}")
    print("提示: 插件与主服务同进程运行，装上即拥有这些能力，请确认来源可信。")
    if assume_yes:
        return True
    try:
        answer = input("确认安装？[y/N] ").strip().lower()
    except EOFError:
        print("非交互环境请加 --yes 明确确认", file=sys.stderr)
        return False
    return answer in ("y", "yes")


async def run_plugin(args: argparse.Namespace) -> int:
    command = args.plugin_command or "list"
    manager = _manager(args.config)
    try:
        if command == "list":
            items = manager.list_plugins()
            print(f"插件目录: {manager.plugins_dir}")
            if not items:
                print("（还没有安装任何插件；用 `edream plugin new <名字>` 生成一个骨架）")
                return 0
            for item in items:
                state = "启用" if item["enabled"] else "禁用"
                flag = f"  ⚠ {item['error']}" if item["error"] else ""
                kind = " [AstrBot]" if item.get("kind") == "astrbot" else ""
                unsupported = item.get("unsupported") or []
                extra = f"  未转译: {', '.join(unsupported)}" if unsupported else ""
                print(
                    f"- {item['name']} v{item['version']} [{state}]{kind} "
                    f"权限={','.join(item['permissions']) or '无'} "
                    f"{item['description']}{flag}{extra}"
                )
            return 0

        if command == "install":
            source = args.source
            if source.lower().startswith(("http://", "https://")):
                manifest, data, filename = await manager.inspect_url(source)
                if not _confirm(manifest, args.yes):
                    print("已取消")
                    return 1
                # 把预览时下载好的包传下去：确认的清单与实际安装的是同一份数据
                installed = await manager.install_url(
                    source, load=False, data=data, filename=filename
                )
            else:
                path = Path(source).expanduser()
                if path.is_dir():
                    manifest = load_manifest(path).to_dict()
                else:
                    manifest = manager.inspect_bytes(path.name, path.read_bytes())
                if not _confirm(manifest, args.yes):
                    print("已取消")
                    return 1
                installed = await manager.install_path(path, load=False)
            print(f"已安装 {installed['name']} v{installed['version']} → {installed['source']}")
            print("重启服务（或在 WebUI 插件页点「重载」）后生效。")
            return 0

        if command == "remove":
            await manager.uninstall(args.name)
            print(f"已卸载 {args.name}")
            return 0

        if command in ("enable", "disable"):
            await getattr(manager, command)(args.name, load=False)
            print(f"已{'启用' if command == 'enable' else '禁用'} {args.name}")
            return 0

        if command == "check-update":
            names = [args.name] if args.name else [
                item["name"] for item in manager.list_plugins() if not item["builtin"]
            ]
            if not names:
                print("（没有可检查更新的用户插件）")
                return 0
            outdated = 0
            for name in names:
                try:
                    info = await manager.check_update(name)
                except PluginError as exc:
                    print(f"- {name}: 无法检查（{exc}）")
                    continue
                if info["has_update"]:
                    outdated += 1
                    print(f"- {name}: {info['current']} → {info['latest']}（有更新）")
                    if info["notes"]:
                        print(f"    {info['notes']}")
                else:
                    print(f"- {name}: {info['current']}（已是最新）")
            if outdated:
                print(f"共 {outdated} 个插件可更新，用 `edream plugin update <名字>` 更新。")
            return 0

        if command == "update":
            result = await manager.update(
                args.name, force=args.force, backup=not args.no_backup, load=False
            )
            print(
                f"已更新 {args.name}: {result['previous']} → {result['plugin']['version']}"
            )
            if result["backup"]:
                print(f"旧版已备份: {result['backup']}")
            print("重启服务（或在 WebUI 插件页点「重载」）后生效。")
            return 0

        if command == "rollback":
            result = await manager.rollback(args.name, args.version, load=False)
            print(f"已回滚 {args.name} 到 {result['restored']}（当前 {result['plugin']['version']}）")
            print("重启服务（或在 WebUI 插件页点「重载」）后生效。")
            return 0

        if command == "new":
            parse_manifest({"name": args.name}, source=Path("scaffold"))  # 校验名字
            target = Path(args.dir).expanduser() if args.dir else manager.plugins_dir / args.name
            if target.exists():
                raise PluginError(f"{target} 已存在")
            target.mkdir(parents=True)
            (target / "plugin.toml").write_text(
                _SCAFFOLD_TOML.format(name=args.name), encoding="utf-8"
            )
            (target / "__init__.py").write_text(
                _SCAFFOLD_PY.replace("__NAME__", args.name), encoding="utf-8"
            )
            print(f"已生成插件骨架: {target}")
            print(f"编辑 {target / '__init__.py'} 后重启服务即可生效。")
            return 0
    except PluginError as exc:
        print(f"插件操作失败: {exc}", file=sys.stderr)
        return 2
    print("未知子命令", file=sys.stderr)
    return 1


def run_plugin_sync(args: argparse.Namespace) -> int:
    return asyncio.run(run_plugin(args))
