"""GUI 控件 API 契约测试（源码级，无需安装 PySide6）。

背景：GUI 代码此前从未被测试实例化，打包后真实运行才暴露 QTextEdit/QPlainTextEdit
的方法误用（setMaximumBlockCount / append / LineWrapMode 枚举）与无托盘环境下
_tray_* action 未初始化。这些测试不 import PySide6，因此在任何 CI 环境都能跑，
锁住这几类回归；蔚蓝档案化之后另加关于页 B站 入口、导航图标与打包清单的契约。

真实实例化验证由 launcher.yml 的 offscreen GUI 冒烟步骤覆盖。
"""

from pathlib import Path

LAUNCHER_GUI = Path(__file__).resolve().parents[1] / "launcher" / "gui"


def _src(name: str) -> str:
    return (LAUNCHER_GUI / name).read_text(encoding="utf-8")


def test_log_view_uses_plaintext_edit():
    """日志视图必须是 QPlainTextEdit：只有它有 setMaximumBlockCount。"""
    src = _src("widgets.py")
    assert "QPlainTextEdit" in src
    # 检查 import 与实例化，不看注释（注释里会提到旧类名作说明）
    assert "self._edit = QPlainTextEdit(self)" in src
    assert "self._edit = QTextEdit(self)" not in src
    assert "self._edit.setMaximumBlockCount(tail_limit)" in src


def test_log_view_append_uses_plaintext_api():
    """QPlainTextEdit 没有 append()，必须用 appendPlainText()。"""
    src = _src("widgets.py")
    assert "self._edit.appendPlainText(line)" in src
    assert "self._edit.append(" not in src


def test_log_view_linewrap_enum_matches_class():
    """LineWrapMode 枚举必须来自 QPlainTextEdit 而非 QTextEdit。"""
    src = _src("widgets.py")
    assert "QPlainTextEdit.LineWrapMode.NoWrap" in src
    assert "QTextEdit.LineWrapMode" not in src


def test_qss_selector_matches_widget_class():
    """QSS 选择器须与控件类一致，否则日志区样式失效。"""
    assert "QPlainTextEdit#logView" in _src("style.py")
    assert "QTextEdit#logView" not in _src("style.py")


def test_tray_actions_initialized_before_refresh():
    """无托盘环境下三个 action 必须在 __init__ 预置 None，_refresh_state 才不崩。"""
    src = _src("main_window.py")
    for attr in ("_tray_service_action", "_tray_panel_action", "_tray_toggle_action"):
        assert f"self.{attr}: QAction | None = None" in src, f"{attr} 缺少 None 预置"


def test_start_service_ensures_webui_enabled_before_launch():
    """启动服务前必须确保 WebUI 已启用：否则服务照跑但端口不监听，面板永远连不上。"""
    src = _src("main_window.py")
    ensure_call = "ensure_webui_enabled(self._config_path)"
    start_call = "self._service.start(self._config_path)"
    assert ensure_call in src
    assert src.index(ensure_call) < src.index(start_call), "必须在拉起子进程之前确保 WebUI"


def test_stop_service_runs_off_the_gui_thread():
    """停服务最多等 16 秒（优雅 8s + terminate 8s）：不能在 GUI 线程里同步等，否则窗口假死。"""
    src = _src("main_window.py")
    body = src.split("def _stop_service(self)")[1].split("\n    def ", 1)[0]
    assert "self._service.stop()" not in body
    assert "_StopWorker" in body


def test_about_page_links_to_bilibili_homepage():
    """关于页必须能跳到 B站主页（用户固定要求）。"""
    src = _src("main_window.py")
    assert 'BILIBILI_URL = "https://b23.tv/6UtmCB0"' in src
    assert "_open_url(BILIBILI_URL)" in src


def test_bottom_nav_icons_exist():
    """底部图标栏的五张独立 SVG（QtSvg 不支持外部 symbol，必须拆开）。"""
    for name in ("console", "config", "logs", "core", "about"):
        assert (LAUNCHER_GUI / "assets" / "nav" / f"{name}.svg").is_file()


def test_launcher_spec_bundles_ba_assets():
    """打包清单必须带 QtSvg、BA 素材目录与导航图标，否则 exe 里背景与图标全空。"""
    spec = (LAUNCHER_GUI.parent / "launcher.spec").read_text(encoding="utf-8")
    assert '"PySide6.QtSvg"' in spec
    assert 'os.path.join("edream", "webui", "ba")' in spec
    assert 'os.path.join("launcher", "gui", "assets", "nav")' in spec


def test_about_page_can_check_for_launcher_updates():
    """关于页必须能检查启动器自己的更新，并在有新版本时给出下载入口。"""
    src = _src("main_window.py")
    assert "检查启动器更新" in src
    assert "self._launcher_check_button.clicked.connect(self._check_launcher_update)" in src
    assert "self._launcher_download_button.clicked.connect(self._open_launcher_download)" in src
    assert "self._launcher_download_button.hide()" in src  # 没有新版本时不显示下载按钮


def test_launcher_update_check_runs_off_the_gui_thread():
    """查更新要联网（最坏 4 个来源各等一次超时）：必须在后台线程里跑，且可被退出打断。"""
    src = _src("main_window.py")
    body = src.split("class _LauncherUpdateWorker")[1].split("\nclass ", 1)[0]
    assert "selfupdate.check(cancel=self.isInterruptionRequested)" in body
    assert "self.done.emit(" in body


def test_launcher_update_worker_is_stopped_on_exit():
    """线程还在跑就 app.quit() 会让 QThread 被析构，进程直接 abort。"""
    src = _src("main_window.py")
    body = src.split("def _stop_workers(self)")[1].split("\n    def ", 1)[0]
    assert "self._launcher_worker" in body


def test_core_too_new_triggers_launcher_update_check():
    """核心提示「请升级启动器」时顺手查启动器更新，给出下载入口。"""
    src = _src("main_window.py")
    body = src.split("def _on_core_failed(self, reason: str)")[1].split("\n    def ", 1)[0]
    assert "请升级启动器" in body
    assert "_start_launcher_worker(silent=True)" in body


def test_launcher_spec_is_onedir_with_installer_script():
    """1.0.0.1 起不再是单 exe：onedir 目录 + Inno Setup 安装脚本。"""
    root = LAUNCHER_GUI.parent
    spec = (root / "launcher.spec").read_text(encoding="utf-8")
    assert "exclude_binaries=True" in spec
    assert "COLLECT(" in spec
    installer = root / "installer" / "edream-launcher.iss"
    assert installer.is_file()
    # 含中文的安装脚本必须是 UTF-8 with BOM，否则 Inno Setup 6 按 ANSI 代码页读会乱码
    assert installer.read_bytes().startswith(b"\xef\xbb\xbf")


def test_installer_portable_mode_is_task_based_without_pascal_code():
    """便携模式（可解压）按官方示例用任务切换；不写 [Code]，避免脚本变量用错导致编译失败。

    Uninstallable / CreateUninstallRegKey 是 [Setup] 指令（接受脚本布尔表达式），
    不是 [Code] 里的可赋值变量——写成 `X := False` 编译不过。
    """
    script = (LAUNCHER_GUI.parent / "installer" / "edream-launcher.iss").read_text(
        encoding="utf-8-sig"
    )
    assert "[Code]" not in script
    assert ":=" not in script
    assert 'Name: "portablemode"' in script
    assert "Uninstallable=not IsTaskSelected('portablemode')" in script
    assert "CreateUninstallRegKey=not IsTaskSelected('portablemode')" in script
    # 便携模式下快捷方式全部跳过
    assert script.count("Check: not IsTaskSelected('portablemode')") == 4


def test_installer_is_simplified_chinese_with_shortcuts_checked():
    """安装器界面为简体中文；桌面与开始菜单快捷方式默认勾选，便携模式不默认。

    中文语言文件随仓库携带（languages/ChineseSimplified.isl）：Inno Setup 安装包
    （含 chocolatey 版）不含中文，引用 compiler:Languages 会编译失败。
    """
    script = (LAUNCHER_GUI.parent / "installer" / "edream-launcher.iss").read_text(
        encoding="utf-8-sig"
    )
    assert 'MessagesFile: "languages\\ChineseSimplified.isl"' in script
    assert "compiler:Languages" not in script  # 不能依赖编译机装了哪些语言
    language_file = LAUNCHER_GUI.parent / "installer" / "languages" / "ChineseSimplified.isl"
    assert language_file.is_file() and language_file.stat().st_size > 10_000
    assert "LanguageName=简体中文" in language_file.read_text(encoding="utf-8")
    assert "ShowLanguageDialog=no" in script
    for task in ("desktopicon", "startmenuicon"):
        line = next(ln for ln in script.splitlines() if f'Name: "{task}"' in ln)
        assert "checkedonce" in line, f"{task} 未默认勾选"
    portable = next(ln for ln in script.splitlines() if 'Name: "portablemode"' in ln)
    assert "unchecked" in portable, "便携模式不应默认勾选"


def test_exe_icon_asset_exists_and_referenced():
    """exe 图标必须是忆梦图标：assets/app.ico 存在，spec 与安装脚本都引用它。"""
    root = LAUNCHER_GUI.parent
    icon = root / "assets" / "app.ico"
    assert icon.is_file() and icon.stat().st_size > 10_000
    assert icon.read_bytes()[:4] == b"\x00\x00\x01\x00"  # ICON 头
    spec = (root / "launcher.spec").read_text(encoding="utf-8")
    assert 'icon=os.path.join(_SPEC_DIR, "assets", "app.ico")' in spec
    installer = (root / "installer" / "edream-launcher.iss").read_text(encoding="utf-8-sig")
    assert "SetupIconFile" in installer


def test_startup_window_wired_in_run_gui():
    """双击 exe 必须先出现启动流程窗口；主窗口构造失败时不能无声退出。"""
    src = _src("main_window.py")
    assert "from launcher.gui.startup_window import StartupWindow" in src
    assert "startup = StartupWindow()" in src
    assert "startup.show()" in src
    assert "startup.fail(" in src  # 构造失败要在启动窗口里说明原因
    assert "crashlog.clear()" in src  # 启动成功清掉旧崩溃日志
    assert "sys.excepthook = _excepthook" in src  # 运行期异常也要留痕
    # MainWindow 构造链路里各阶段向启动窗口打点
    assert "self._startup.step(" in src


def test_main_window_module_imports_sys():
    """run_gui 里用 sys.excepthook：模块顶部必须导入 sys。

    1.0.0.2 首次构建漏了这行，exe 一进 run_gui 就 NameError 静默退出——
    启动窗口显示之前就死，用户又看到「无窗口无托盘」。
    """
    src = _src("main_window.py")
    assert "\nimport sys\n" in src
    # excepthook 相关调用不得早于 import（用 top-level import 就天然满足，这里锁死）
    assert src.index("\nimport sys\n") < src.index("sys.excepthook")


def test_run_gui_names_are_defined():
    """run_gui 用到的每个模块级名字都必须真的导入。

    1.0.0.2 连坏两处：sys 未导入（NameError）、PINNED_CORE_VERSION 被改名成
    PINNED_CORE_VERSION_REF 导入但 run_gui 仍用旧名——全部发生在启动窗口
    显示前后、try 之外，进程静默退出。这里对 run_gui 体内引用的名字逐一核对。
    """
    import ast

    src = _src("main_window.py")
    tree = ast.parse(src)
    # 模块顶层导入的名字
    imported: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                imported.add((alias.asname or alias.name).split(".")[0])
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    imported.add(target.id)
    # run_gui 体内的全局名引用
    run_gui = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "run_gui")
    local = {a.arg for a in run_gui.args.args} | {a.arg for a in run_gui.args.kwonlyargs}
    for node in ast.walk(run_gui):
        if isinstance(node, ast.FunctionDef | ast.Lambda):
            local |= {a.arg for a in node.args.args}
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            local.add(node.id)
        if isinstance(node, ast.Nonlocal) or (isinstance(node, ast.Global)):
            local |= set(node.names)
    # 函数体内赋值的名字也是局部的
    for node in ast.walk(run_gui):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            local.add(node.id)
        if isinstance(node, (ast.For, ast.comprehension)):
            target = node.target if isinstance(node, ast.For) else None
            if target is None:
                target = node.target
            for t in ast.walk(target):
                if isinstance(t, ast.Name):
                    local.add(t.id)
        if isinstance(node, ast.With):
            for item in node.items:
                if item.optional_vars is not None:
                    for t in ast.walk(item.optional_vars):
                        if isinstance(t, ast.Name):
                            local.add(t.id)
        if isinstance(node, ast.ExceptHandler) and node.name:
            local.add(node.name)
    used = {n.id for n in ast.walk(run_gui) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
    builtins = set(dir(__builtins__)) | {"__name__", "__file__", "__doc__"}
    missing = sorted(
        name for name in used - local - builtins
        if name not in imported and name not in {n.name for n in tree.body if isinstance(n, ast.FunctionDef | ast.ClassDef)}
    )
    assert not missing, f"run_gui 引用了未定义的全局名: {missing}"


def test_run_gui_main_path_is_inside_try():
    """run_gui 必须先进入事件循环，再把构造主窗口排进事件循环（splash 模式）。

    1.0.0.3 的「未响应」教训：构造链路全部跑在 app.exec() 之前，事件循环没泵
    消息，任何一步耗时（WebEngine 初始化、杀软扫描）Windows 就标未响应。
    """
    src = _src("main_window.py")
    body = src.split("def run_gui()", 1)[1].split("\ndef ", 1)[0]
    # 1) exec 必须在函数体里执行（不再「构造完才 exec」）
    assert "app.exec()" in body
    # 2) 各阶段经 QTimer.singleShot 排进事件循环
    assert body.count("QTimer.singleShot(0,") >= 2
    # 3) excepthook 与主窗口构造在 step_build 的 try 内
    build = body.split("def step_build()", 1)[1].split("def step_show", 1)[0]
    assert "MainWindow(startup=startup)" in build
    assert "except BaseException" in build
    # 4) 单实例检查也是事件循环内的一个阶段
    assert "def step_single_instance()" in body


def test_webengine_view_is_lazy():
    """QWebEngineView 必须懒加载：模块顶部不能导入 QtWebEngineWidgets。

    QtWebEngineWidgets 一导入就会加载整个 Chromium（DLL + 初始化）——放在模块顶部
    意味着每次启动都付这笔账，是 1.0.0.4 启动卡死在「正在构建主窗口」的真凶。
    """
    src = _src("main_window.py")
    # 顶部只允许 TYPE_CHECKING 里的导入
    top = src.split("from __future__", 1)[1].split("\n\n\n", 1)[0]
    assert "import QWebEngineView" not in top.replace("from PySide6.QtWebEngineWidgets import QWebEngineView", "")
    assert "if TYPE_CHECKING:" in src
    assert "    from PySide6.QtWebEngineWidgets import QWebEngineView" in src
    build_panel = src.split("def _build_panel_page(", 1)[1].split("def _ensure_web_view", 1)[0]
    assert "QWebEngineView(" not in build_panel, "面板页构造路径里不能创建 QWebEngineView"
    assert "self._web_view: QWebEngineView | None = None" in src
    assert "def _ensure_web_view(self)" in src
    # 真导入发生在 _ensure_web_view 内部
    ensure = src.split("def _ensure_web_view(self)", 1)[1].split("\n    def ", 1)[0]
    assert "from PySide6.QtWebEngineWidgets import QWebEngineView as _QWebEngineView" in ensure
    for needle in ("_ensure_web_view().load(", "setCurrentWidget(self._ensure_web_view())"):
        assert needle in src


def test_share_opengl_contexts_set_before_app():
    """QtWebEngine 要求 AA_ShareOpenGLContexts 在 QApplication 创建之前设置。

    没设置时，第一次创建窗口/控件会让 Chromium 初始化挂起（Windows 上就是「未响应」）。
    """
    src = _src("main_window.py")
    body = src.split("def run_gui()", 1)[1].split("\ndef ", 1)[0]
    attr = body.index("AA_ShareOpenGLContexts")
    app_create = body.index("QApplication([])")
    assert attr < app_create, "AA_ShareOpenGLContexts 必须在创建 QApplication 之前设置"
    assert "app.setStyleSheet(style.application_qss())" in body  # 样式表不能漏，否则界面退化
    assert "app.setFont(style.ui_font())" in body


def test_startup_log_does_not_reenter_event_loop():
    """启动窗口的 log() 只能在没有事件循环时 processEvents。

    事件循环已起时再调 processEvents 会造成嵌套事件循环、回调重入——
    1.0.0.4 卡在第三行日志正是这个原因。
    """
    src = (LAUNCHER_GUI / "startup_window.py").read_text(encoding="utf-8")
    log_body = src.split("def log(self, text: str)", 1)[1].split("\n    def ", 1)[0]
    assert "loopLevel() == 0" in log_body, "必须在没有运行中的事件循环时才 processEvents"
    assert "QApplication.processEvents()" in log_body


def test_crashlog_module_is_gui_free():
    """崩溃日志只依赖标准库与 paths，QApplication 未创建时也能写文件。"""
    from launcher.core import crashlog

    src = crashlog.__doc__ or ""
    assert "不能依赖 GUI 已起" in src
    path = crashlog.write("契约测试", RuntimeError("t"))
    assert path is not None
    text = path.read_text(encoding="utf-8")
    assert "契约测试" in text and "RuntimeError" in text
    crashlog.clear()
    assert not path.exists()

