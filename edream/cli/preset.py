"""预设 CLI：``edream preset list`` / ``edream preset set <模式>``。

切换预设会把该模式对应的全部共管字段覆盖写进配置（与 WebUI 的「预设」页同一套逻辑）。
"""

from __future__ import annotations

import argparse
import sys

from edream.config import AppConfig
from edream.config.presets import PRESET_KEYS, apply_preset, preset_status


def build_preset_parser(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser("preset", help="查看 / 切换预设（激进 / 均衡 / 经济）")
    sub = parser.add_subparsers(dest="preset_command", required=True)

    lister = sub.add_parser("list", help="列出三种预设与当前模式")
    lister.add_argument("-c", "--config", default=None, help="配置文件路径（默认自动探测）")

    setter = sub.add_parser("set", help="切换预设（会覆盖该模式对应的配置字段）")
    setter.add_argument("mode", choices=PRESET_KEYS, help="预设模式")
    setter.add_argument("-c", "--config", default=None, help="配置文件路径（默认自动探测）")


def run_preset(args: argparse.Namespace) -> int:
    try:
        config = AppConfig.load(args.config)
    except FileNotFoundError:
        # 预设会写出整份配置：目标文件不存在就按出厂默认起步，而不是报错
        config = AppConfig()
    config.validate()

    if args.preset_command == "list":
        status = preset_status(config)
        print(f"当前预设：{status['active_label']}（{status['active']}）")
        if status["customized"]:
            print(f"  注意：有 {status['customized']} 个共管字段与预设不一致（已自定义）")
        for mode in status["modes"]:
            mark = "*" if mode["key"] == status["active"] else " "
            print(f"{mark} {mode['key']:11s} {mode['label']}：{mode['desc']}")
            for line in mode["highlights"]:
                print(f"      - {line}")
        return 0

    # 落盘复用 WebUI 的写入（临时文件 + 权限收紧 + 失败不抛）
    from edream.webui_api import resolve_config_path, save_config_file

    result, changed = apply_preset(config, args.mode)
    path = resolve_config_path(args.config)
    saved = save_config_file(result.saved_config, path)
    print(f"已切换到 {args.mode}：{len(changed)} 个字段发生变化")
    for item in changed:
        print(f"  - {item}")
    if result.restart_required:
        print(f"以下字段需要重启服务才生效：{', '.join(result.restart_required)}")
    if not saved:
        print(f"配置落盘失败：{path}", file=sys.stderr)
        return 1
    print(f"已写入 {path}")
    return 0
