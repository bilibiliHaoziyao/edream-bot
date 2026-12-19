# -*- mode: python ; coding: utf-8 -*-
"""慕寒忆梦启动器 PyInstaller 打包配置（Windows CI 用）。

用法（Windows + 装好依赖后）：
    pyinstaller launcher/launcher.spec --noconfirm
产物：dist/edream-launcher/edream-launcher.exe + _internal/（onedir，多文件目录）

1.0.0.1 起不再是单 exe：先打成目录，再由 launcher/installer/edream-launcher.iss 编译成
安装程序（或直接压缩成便携 zip）。启动器是空壳：只带 GUI（PySide6 + QtWebEngine +
QtSvg）与 edream.config（读写 edream.toml 用，纯标准库）。服务代码在「核心」页下载的
edream-core-win64.zip 里。
"""

import os

from PyInstaller.utils.hooks import collect_submodules

# PyInstaller 执行 spec 时，Analysis 的脚本路径相对 spec 所在目录（launcher/）解析，
# 而非调用 pyinstaller 的 cwd。spec 不注入 __file__，但注入 SPECPATH（spec 所在目录）。
# 用 SPECPATH 生成绝对路径，避免拼成 launcher/launcher/main.py。
_SPEC_DIR = os.path.abspath(SPECPATH)  # noqa: F821  PyInstaller spec 全局变量
_REPO_ROOT = os.path.dirname(_SPEC_DIR)

# QtWebEngine 的 resources / 进程二进制由 PyInstaller 自带的 hook
# （hook-PySide6.QtWebEngineWidgets / QtWebEngineCore）收集；PySide6 6.8 的资源
# 在 PySide6/Qt/* 与包根（QtWebEngineProcess.exe），旧布局的 PySide6/QtWebEngine
# 子目录已不存在，按它收集是空转。这里只保留子模块收集（确保动态导入的模块被带上）。
qtweb_datas = []
qtweb_imports = collect_submodules("PySide6.QtWebEngineWidgets") + collect_submodules("PySide6.QtWebEngineCore")

# 蔚蓝档案风格素材：与 WebUI 共用的 edream/webui/ba（背景、贴图、主标题标志的
# 光环与交叉），以及底部图标栏用的独立 SVG（QtSvg 不支持外部 symbol 引用）。
# 忆梦图标：app.ico 只在打包期被 EXE(icon=...) 与安装脚本读取（运行期不读，
# 不进 datas）；app.png 是运行期托盘 / 任务栏 / 启动窗口图标的来源，必须进 datas。
ba_datas = [
    (os.path.join(_REPO_ROOT, "edream", "webui", "ba"), os.path.join("edream", "webui", "ba")),
    (os.path.join(_SPEC_DIR, "gui", "assets", "nav"), os.path.join("launcher", "gui", "assets", "nav")),
    (
        os.path.join(_SPEC_DIR, "assets", "app.png"),
        os.path.join("launcher", "assets"),
    ),
]

block_cipher = None

a = Analysis(
    [os.path.join(_SPEC_DIR, "main.py")],
    pathex=[_REPO_ROOT, _SPEC_DIR],
    binaries=[],
    datas=qtweb_datas + ba_datas,
    hiddenimports=[
        "PySide6.QtCore",
        "PySide6.QtGui",
        "PySide6.QtWidgets",
        "PySide6.QtSvg",
        "PySide6.QtWebEngineWidgets",
        "PySide6.QtWebEngineCore",
        "PySide6.QtNetwork",
        # 配置读写依赖 edream.config（纯标准库），不带 httpx / fastapi 等运行时依赖
        "edream",
        "edream.config",
        "edream.config.loader",
        "edream.config.hot_reload",
        "edream.config.m3",
        "edream.config.toml_writer",
    ] + qtweb_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "PyQt5",
        "PyQt6",
        "tkinter",
        "matplotlib",
        "pytest",
        "numpy",
        "fastapi",
        "uvicorn",
        "httpx",
        "websockets",
        "cryptography",
    ],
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
    # onedir：依赖与资源放进 _internal/，由 COLLECT 收拢成目录（不再是单 exe）
    exclude_binaries=True,
    name="edream-launcher",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,  # 隐藏控制台：GUI 启动器不应弹黑框；子进程日志经管道回传
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=os.path.join(_SPEC_DIR, "assets", "app.ico"),  # 忆梦图标（见 launcher/assets/app.ico）
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="edream-launcher",
)
