# -*- mode: python ; coding: utf-8 -*-
"""慕寒忆梦核心包 PyInstaller 打包配置（Windows CI 用，onedir）。

用法（Windows + 装好全部依赖后）：
    pyinstaller launcher/core.spec --noconfirm --distpath dist-core
产物：dist-core/edream/edream.exe（Python + edream + 全部依赖，含 Agent / MCP 可选依赖）

启动器本体不含这些代码：CI 把整个目录打成 edream-core-win64.zip 附到 Release，
用户从启动器的「核心」页下载并解压到 runtime/core 后由它提供 `edream start`。
"""

import os

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

# PyInstaller 执行 spec 时脚本路径相对 spec 所在目录（launcher/）解析，
# 且不注入 __file__，只注入 SPECPATH；统一用 SPECPATH 生成绝对路径。
_SPEC_DIR = os.path.abspath(SPECPATH)  # noqa: F821  PyInstaller spec 全局变量
_REPO_ROOT = os.path.dirname(_SPEC_DIR)

datas = collect_data_files("edream")  # WebUI 静态资源等
# Windows 没有系统 IANA 时区库，zoneinfo 依赖 tzdata 包里的数据文件
datas += collect_data_files("tzdata")
binaries = []
hiddenimports = [
    "edream",
    "edream.cli.main",
    "edream.cli.start",
    "edream.cli.plugin",
    "edream.cli.feed",
    "edream.agent_tools",
    "edream.mcp",
    "edream.plugins.builtin",
    "edream.plugins.feed_video",
    "edream.webui_api",
    "uvicorn",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.http.httptools_impl",
    "uvicorn.protocols.websockets.auto",
    "websockets",
    "websockets.asyncio.server",
    "fastapi",
    "anyio",
    "httpx",
    "tzdata",
]

# numpy 2.4+ 的 C 扩展在初始化时动态 import numpy._core._exceptions（字符串硬编码在
# .so/.dll 里），静态分析收不到 → 全量收集 numpy 子模块。
hiddenimports += collect_submodules("numpy")

# Agent / MCP 可选依赖：数据文件、动态导入的子模块都要带全，否则核心包里功能会缺。
for _package in ("docx", "openpyxl", "reportlab", "pypdf", "cryptography"):
    _datas, _binaries, _imports = collect_all(_package)
    datas += _datas
    binaries += _binaries
    hiddenimports += _imports

# mcp 的 cli 子包依赖 typer、server 子包只在跑 server 时用，核心包是纯客户端：
# 收子模块时把这两块过滤掉，否则分析阶段会因缺 typer 直接失败。
datas += collect_data_files("mcp")
hiddenimports += collect_submodules(
    "mcp",
    filter=lambda name: not (name.startswith("mcp.cli") or name.startswith("mcp.server")),
)

block_cipher = None

a = Analysis(
    [os.path.join(_REPO_ROOT, "edream", "cli", "main.py")],
    pathex=[_REPO_ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "pytest", "PySide6", "PyQt5", "PyQt6"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="edream",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,  # 核心包由启动器以子进程方式拉起，日志经管道回传，需要标准输出
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="edream",
)
