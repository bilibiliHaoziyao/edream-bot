"""启动器入口（Spec §1）：默认 GUI 模式 / --headless-serve 隐藏服务 / --selftest。

core 不依赖 PySide6；GUI 只在默认模式延迟导入，保证无 GUI 环境也能跑 core 单测。
"""

from __future__ import annotations

import argparse
import sys


def _ensure_stdio() -> None:
    """保证 stdout / stderr 能写出中文并逐行刷新。

    两种坑都要处理：PyInstaller console=False 时流可能是 None（从 fd 1/2 重建）；
    流存在但编码是系统 ANSI 代码页时（CI 的 cp1252、被重定向的管道），中文 print 会抛
    UnicodeEncodeError——统一改成 UTF-8（errors=replace）。父进程按 UTF-8 读子进程
    日志（见 core/process.py），两边一致。
    """
    import io
    import os

    for name, fd in (("stdout", 1), ("stderr", 2)):
        stream = getattr(sys, name, None)
        if stream is None:
            try:
                stream = io.TextIOWrapper(
                    os.fdopen(fd, "wb"), encoding="utf-8", errors="replace", line_buffering=True
                )
            except OSError:
                stream = io.StringIO()
            setattr(sys, name, stream)
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        except (AttributeError, ValueError, OSError):
            pass  # 不是 TextIOWrapper（已被别处换成自定义流）：保持原样


def _run_gui() -> int:
    # console=False 打包后 stderr 为 None：先重建，异常回溯与提示才有地方写
    _ensure_stdio()
    try:
        # 延迟导入：无 PySide6 的测试环境不会触发
        from launcher.gui.main_window import run_gui

        result = run_gui()
        return int(result) if result is not None else 0
    except BaseException as exc:  # noqa: BLE001 — 导入/初始化失败也必须留下痕迹
        if isinstance(exc, KeyboardInterrupt):
            return 0
        from launcher.core import crashlog

        crashlog.write("启动器 GUI 入口失败（import 或初始化）", exc)
        try:
            print(f"启动器无法启动：{type(exc).__name__}: {exc}", file=sys.stderr)
        except Exception:  # noqa: BLE001 — stderr 异常时忽略，crashlog 已留痕
            pass
        return 1


def _headless_serve(config_path: str | None) -> int:
    import asyncio

    from edream.cli.main import build_parser
    from edream.cli.start import run_start

    # 逐行刷 stdout，父进程（GUI）能实时捕获日志
    _ensure_stdio()

    # 与 edream/cli/main.py 的 start 分支同构：用 build_parser 构造 args
    argv = ["start"]
    if config_path:
        argv += ["--config", config_path]
    args = build_parser().parse_args(argv)
    try:
        return int(asyncio.run(run_start(args)))
    except ValueError as exc:
        print(f"配置错误: {exc}", file=sys.stderr)
        return 2


def _selftest() -> int:
    import importlib.util

    # console=False 打包后 stdout 为 None，重建后再打印，否则 CI 冒烟恒空转
    _ensure_stdio()

    from launcher import PINNED_CORE_VERSION, __version__
    from launcher.core import paths
    from launcher.core.bootstrap import CoreManager

    print("慕寒忆梦启动器 · 环境自检")
    print(f"  启动器版本: {__version__}（内置核心版本 {PINNED_CORE_VERSION}）")
    print(f"  Python: {sys.version.split()[0]}")
    print(f"  运行模式: {'bundle' if paths.is_bundled() else 'source'}")
    print(f"  应用目录: {paths.app_dir()}")
    print(f"  配置路径: {paths.config_path()}")
    print(f"  配置存在: {paths.config_path().is_file()}")
    manager = CoreManager()
    print(f"  核心目录: {manager.core_dir}")
    print(f"  核心就绪: {manager.is_ready()}")
    print(f"  核心版本: {manager.installed_version() or '（未安装）'}")
    print(f"  下载镜像: {len(manager.settings.mirrors)} 个")
    for name in ("PySide6", "PyInstaller"):
        print(f"  打包/GUI {name}: {'ok' if importlib.util.find_spec(name) else '缺失（非阻断）'}")

    blocking = _selftest_blocking(paths)
    for problem in blocking:
        print(f"  [阻断] {problem}")
    return 1 if blocking else 0


def _selftest_blocking(paths) -> list[str]:
    """阻断项：命中任意一条就说明这个 exe 装上去也用不了，CI 冒烟必须失败。"""
    problems: list[str] = []
    if not paths.is_writable(paths.app_dir()):
        problems.append(
            f"数据目录不可写：{paths.app_dir()}（exe 所在目录与用户数据目录都无法写入）"
        )
    exe = paths.core_exe()
    manifest = paths.core_manifest_path()
    if exe.exists() != manifest.exists():
        problems.append(
            "核心包不完整：可执行文件与 core.json 只存在其一，请在「核心」页重新下载"
        )
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="edream-launcher", description="慕寒忆梦 Windows 启动器")
    parser.add_argument("--headless-serve", action="store_true", help="无 GUI 运行服务（供父进程捕获日志）")
    parser.add_argument("--config", default=None, help="配置文件路径（配合 --headless-serve）")
    parser.add_argument("--selftest", action="store_true", help="打印环境自检信息")
    args = parser.parse_args(argv)

    if args.headless_serve:
        return _headless_serve(args.config)
    if args.selftest:
        return _selftest()
    return _run_gui()


if __name__ == "__main__":
    raise SystemExit(main())
