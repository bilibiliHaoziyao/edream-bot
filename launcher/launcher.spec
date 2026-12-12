# -*- mode: python ; coding: utf-8 -*-
"""慕寒忆梦启动器 PyInstaller 打包配置（Windows CI 用）。

用法（Windows + 装好依赖后）：
    pyinstaller launcher/launcher.spec --noconfirm
产物：dist/edream-launcher.exe（onefile，双击即用）
"""

import os

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

# PyInstaller 执行 spec 时，Analysis 的脚本路径相对 spec 所在目录（launcher/）解析，
# 而非调用 pyinstaller 的 cwd。spec 不注入 __file__，但注入 SPECPATH（spec 所在目录）。
# 用 SPECPATH 生成绝对路径，避免拼成 launcher/launcher/main.py。
_SPEC_DIR = os.path.abspath(SPECPATH)  # noqa: F821  PyInstaller spec 全局变量
_REPO_ROOT = os.path.dirname(_SPEC_DIR)

# QtWebEngine 的 resources / 平台插件必须随包带入，否则内嵌 WebUI 白屏。
qtweb_datas = collect_data_files("PySide6", subdir="QtWebEngine")
qtweb_imports = collect_submodules("PySide6.QtWebEngineWidgets") + collect_submodules("PySide6.QtWebEngineCore")

# edream 包源码 + WebUI 静态资源作为数据带入（子进程 --headless-serve 需要 import 它们）。
edream_datas = collect_data_files("edream")

# numpy 2.4+ 的 C 扩展 _multiarray_umath 在初始化时动态 import numpy._core._exceptions
# （字符串硬编码在 .so/.dll 里），PyInstaller 静态分析收不到 → 服务子进程启动即崩。
# 全量收集 numpy 子模块，覆盖一切 C 侧动态导入。
numpy_imports = collect_submodules("numpy")

block_cipher = None

a = Analysis(
    [os.path.join(_SPEC_DIR, "main.py")],
    pathex=[_REPO_ROOT, _SPEC_DIR],
    binaries=[],
    datas=qtweb_datas + edream_datas,
    hiddenimports=[
        "PySide6.QtCore",
        "PySide6.QtGui",
        "PySide6.QtWidgets",
        "PySide6.QtWebEngineWidgets",
        "PySide6.QtWebEngineCore",
        "PySide6.QtNetwork",
        "edream",
        "edream.cli.main",
        "edream.cli.start",
        "edream.config.loader",
        "edream.config.toml_writer",
        "uvicorn",
        "uvicorn.protocols.http.h11_impl",
        "uvicorn.protocols.http.httptools_impl",
        "httpx",
        "numpy",
        "cryptography",
        "cryptography.hazmat.backends.openssl",
        "websockets",
        "websockets.asyncio.server",
        "fastapi",
        "anyio",
    ] + qtweb_imports + numpy_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["PyQt5", "PyQt6", "tkinter", "matplotlib", "pytest"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="edream-launcher",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,  # 隐藏控制台：GUI 启动器不应弹黑框；子进程日志经管道回传
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=None,  # 后续可放 launcher/assets/app.ico
)
