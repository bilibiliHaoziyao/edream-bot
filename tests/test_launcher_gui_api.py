"""GUI 控件 API 契约测试（源码级，无需安装 PySide6）。

背景：GUI 代码此前从未被测试实例化，打包后真实运行才暴露 QTextEdit/QPlainTextEdit
的方法误用（setMaximumBlockCount / append / LineWrapMode 枚举）与无托盘环境下
_tray_* action 未初始化。这些测试不 import PySide6，因此在任何 CI 环境都能跑，
锁住这几类回归；Microsoft Fluent 2 化之后另加关于页 B站 入口、导航图标与打包清单的契约。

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


def test_nav_icons_exist():
    """顶部导航的五张独立 Fluent SVG（QtSvg 不支持外部 symbol，必须拆开）。"""
    for name in ("console", "config", "logs", "core", "about"):
        assert (LAUNCHER_GUI / "assets" / "nav" / f"{name}.svg").is_file()
    # 许可文件随图标一起分发
    assert (LAUNCHER_GUI / "assets" / "nav" / "Fluent-System-Icons-LICENSE.txt").is_file()


def test_launcher_spec_bundles_fluent_assets():
    """打包清单必须带 QtSvg 与 Fluent 导航图标，且不再打包 BA 素材。"""
    spec = (LAUNCHER_GUI.parent / "launcher.spec").read_text(encoding="utf-8")
    assert '"PySide6.QtSvg"' in spec
    assert 'os.path.join("launcher", "gui", "assets", "nav")' in spec
    assert 'os.path.join("edream", "webui", "ba")' not in spec
    assert not (LAUNCHER_GUI / "ba.py").exists()
    assert (LAUNCHER_GUI / "fluent.py").is_file()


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


def test_launcher_icons_are_unified():
    """托盘 / 任务栏 / 启动窗口 / 桌面快捷方式必须是同一套图标（1.0.0.9）。"""
    root = LAUNCHER_GUI.parent
    png = root / "assets" / "app.png"
    assert png.is_file() and png.stat().st_size > 1_000
    assert png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"  # PNG 头
    src = _src("main_window.py")
    # 托盘不再 QPainter 手绘旧图标，统一走 app_icon()
    assert "QSystemTrayIcon(self._make_tray_icon(), self)" in src
    tray_body = src.split("def _make_tray_icon()")[1].split("\n    def ", 1)[0]
    assert "app_icon()" in tray_body
    assert "drawRoundedRect" not in tray_body
    assert "style.NAVY" not in tray_body and "style.CYAN" not in tray_body
    # 任务栏取窗口图标：QApplication 必须显式 setWindowIcon
    assert "app.setWindowIcon(app_icon())" in src
    # 打包后运行期要能读到 app.png
    spec = (root / "launcher.spec").read_text(encoding="utf-8")
    datas = spec.split("fluent_datas = [", 1)[1].split("]", 1)[0]
    assert '"app.png"' in datas


def test_topbar_brand_mark_uses_app_icon():
    """左上角品牌标记必须直接画启动器 / 托盘图标，而不是自绘「忆」字方块。"""
    fluent_src = _src("fluent.py")
    body = fluent_src.split("class BrandMark(QWidget)")[1].split("\ndef brand_mark_label", 1)[0]
    assert "QPixmap(str(icon_path))" in body
    assert "drawRoundedRect" not in body and "drawText" not in body
    factory = fluent_src.split("def brand_mark_label(", 1)[1].split("class ElidedLabel", 1)[0]
    assert "_icon_resource_path()" in factory
    main_src = _src("main_window.py")
    assert "fluent.brand_mark_label(self._topbar)" in main_src
    assert 'brand_mark_label("忆"' not in main_src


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
    impl = next(
        n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_run_gui_impl"
    )
    for func in (run_gui, impl):
        _assert_no_missing_names(func, tree, imported)


def _assert_no_missing_names(run_gui, tree, imported: set[str]) -> None:
    """核对某个函数体内引用的名字都能在模块级或局部找到。"""
    import ast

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
    assert not missing, f"{run_gui.name} 引用了未定义的全局名: {missing}"


def test_run_gui_main_path_is_inside_try():
    """run_gui 必须先进入事件循环，再把构造主窗口排进事件循环（splash 模式）。

    1.0.0.3 的「未响应」教训：构造链路全部跑在 app.exec() 之前，事件循环没泵
    消息，任何一步耗时（WebEngine 初始化、杀软扫描）Windows 就标未响应。
    """
    src = _src("main_window.py")
    body = src.split("def _run_gui_impl()", 1)[1].split("\ndef ", 1)[0]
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
    body = src.split("def _run_gui_impl()", 1)[1].split("\ndef ", 1)[0]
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


def test_panel_page_control_flow_is_reachable():
    """面板页的三行收尾必须留在 _build_panel_page 里，不能掉进 _ensure_web_view。

    1.0.0.4 那次 Edit 把 ``layout.addWidget(toolbar)`` / ``layout.addWidget(self._panel_stack, 1)``
    / ``self._stack.addWidget(page)`` 落在 ``_ensure_web_view`` 的 ``return`` 之后：结果
    _stack 只有 5 页、索引整体错位（点「配置」显示日志页），点「打开管理面板」直接抛
    「Internal C++ object already deleted」。
    """
    src = _src("main_window.py")
    panel = src.split("def _build_panel_page(self)", 1)[1].split("def _ensure_web_view", 1)[0]
    for needle in (
        "layout.addWidget(toolbar)",
        "layout.addWidget(self._panel_stack, 1)",
        "self._stack.addWidget(page)",
    ):
        assert needle in panel, f"{needle} 不在 _build_panel_page 里（掉进死代码了）"
    # overlay 已加进 _panel_stack 之后才把它装进页面：顺序错了首屏就是空白
    assert panel.index("self._panel_stack.addWidget(self._panel_overlay)") < panel.index(
        "layout.addWidget(self._panel_stack, 1)"
    )


def test_ui_builds_six_pages_in_declared_order():
    """六个页面必须按 PAGE_* 常量顺序逐个构建，否则索引与导航错位。

    构建顺序直接决定 setCurrentIndex 落到哪一页：漏一页或换顺序，
    「核心」页会显示成「关于」页。
    """
    src = _src("main_window.py")
    build_ui = src.split("def _build_ui(self)", 1)[1].split("\n    def ", 1)[0]
    builders = [
        "_build_console_page",
        "_build_panel_page",
        "_build_config_page",
        "_build_log_page",
        "_build_core_page",
        "_build_about_page",
    ]
    positions = [build_ui.index(f"self.{name}") for name in builders]
    assert positions == sorted(positions), "页面构建顺序必须与控制台/面板/配置/日志/核心/关于一致"
    # 每页前有打点与强制刷新，慢页才看得见
    assert "self._startup.step(f\"正在构建「{label}」页…\")" in build_ui
    # PAGE_* 常量与构建顺序对齐
    for index, name in enumerate(
        ("PAGE_CONSOLE", "PAGE_PANEL", "PAGE_CONFIG", "PAGE_LOG", "PAGE_CORE", "PAGE_ABOUT")
    ):
        assert f"{name} = {index}" in src, f"{name} 应为 {index}"


def test_startup_window_close_quits_process():
    """主窗口还没出来就关掉启动窗口：进程必须退出，否则持单实例锁留在后台。

    1.0.0.3 用户关掉启动窗口后，进程带着锁在后台存活（无窗口、无托盘），
    之后每次双击都被判「已在运行」并三秒自退——表现就是「启动器再也打不开」。
    """
    src = (LAUNCHER_GUI / "startup_window.py").read_text(encoding="utf-8")
    assert "def closeEvent(self, event: QCloseEvent)" in src
    close_body = src.split("def closeEvent(self, event: QCloseEvent)", 1)[1].split("\n    def ", 1)[0]
    assert "if not self._handed_over:" in close_body
    assert "app.quit()" in close_body
    # 事件循环还没起来时 quit() 是空操作：必须补一个 0 毫秒定时器，等 exec 起来再退
    assert "QTimer.singleShot(0, app.quit)" in close_body
    # 程序交接路径：先置标记再 close，closeEvent 就不会把进程一起退掉
    hand_over = src.split("def hand_over(self)", 1)[1].split("\n    def ", 1)[0]
    assert hand_over.index("self._handed_over = True") < hand_over.index("self.close()")
    # run_gui 交接主窗口时必须走 hand_over，不能直接 close
    main_src = _src("main_window.py")
    assert "startup.hand_over()" in main_src


def test_startup_pump_excludes_user_input_and_guards_reentry():
    """构造期间强制刷新：只刷绘制、不处理输入，且防重入。

    不加防重入时，processEvents 触发的定时器/信号回调会再次进来，形成嵌套
    事件循环；传 ExcludeUserInputEvents 则是避免构造中途响应用户点击。
    """
    src = (LAUNCHER_GUI / "startup_window.py").read_text(encoding="utf-8")
    assert "_pumping = False" in src
    pump = src.split("def pump(self)", 1)[1].split("\n    def ", 1)[0]
    assert "if StartupWindow._pumping:" in pump
    assert "StartupWindow._pumping = True" in pump
    assert "StartupWindow._pumping = False" in pump  # finally 里复位
    assert "ExcludeUserInputEvents" in pump
    # 每个步骤都刷新一次，并标出上一步耗时
    step = src.split("def step(self, text: str)", 1)[1].split("\n    def ", 1)[0]
    assert "self.pump()" in step
    assert "上一步耗时" in step


def test_start_service_always_clears_busy_flag():
    """_start_service 里 _busy 置位后必须无论成败都复位。

    端口取值（int）、端口探测（socket.gaierror）曾落在 try 之外：一次异常就把
    _busy 永久留在 True，启动/停止/保存/打开面板全部失效，界面看着像死了。
    """
    src = _src("main_window.py")
    body = src.split("def _start_service(self)", 1)[1].split("\n    def ", 1)[0]
    busy_at = body.index("self._busy = True")
    for needle in ("except ValueError", "except OSError"):
        assert needle in body, f"端口取值/探测缺少 {needle} 兜底"
        assert body.index(needle) > busy_at
    # 真正拉起子进程的那段有 finally 兜底
    tail = body.split("self._service.start(self._config_path)", 1)[1]
    assert "finally:" in tail and "self._busy = False" in tail


def test_open_panel_resets_busy_on_failure():
    """_open_panel 起线程要兜底：异常不复位 _busy 就再也点不动任何按钮。"""
    src = _src("main_window.py")
    body = src.split("def _open_panel(self)", 1)[1].split("\n    def ", 1)[0]
    assert "self._busy = True" in body
    start_at = body.index("worker.start()")
    tail = body[start_at:]
    assert "except Exception" in tail and "self._busy = False" in tail


def test_shutdown_stops_service_off_the_gui_thread():
    """退出时停服务不能在 GUI 线程同步等（优雅 8s + terminate 8s → 窗口冻结）。"""
    src = _src("main_window.py")
    body = src.split("def _shutdown(self)", 1)[1].split("\n    def ", 1)[0]
    assert "self._service.stop()" not in body
    assert "_ExitWorker" in body
    assert "self._quit_now" in body
    exit_worker = src.split("class _ExitWorker", 1)[1].split("\nclass ", 1)[0]
    assert "self._service.stop()" in exit_worker


def test_detect_latest_accepts_cancel():
    """核心版本探测要可被打断：四来源各 8 秒，不可打断时退出最坏卡 32 秒。"""
    from launcher.core import bootstrap

    detect = bootstrap.detect_latest.__code__
    assert "cancel" in detect.co_varnames[: detect.co_argcount + detect.co_kwonlyargcount]
    status = bootstrap.CoreManager.status.__code__
    assert "cancel" in status.co_varnames[: status.co_argcount + status.co_kwonlyargcount]
    src = (Path(__file__).resolve().parents[1] / "launcher" / "core" / "bootstrap.py").read_text(
        encoding="utf-8"
    )
    assert "tag, error = detect_latest(cancel=cancel)" in src


def test_ready_probe_timeout_is_not_poll_interval():
    """单次探测超时必须给足：用轮询间隔(0.5s)当超时会让冷启动的每次探测都超时。"""
    src = (Path(__file__).resolve().parents[1] / "launcher" / "core" / "readiness.py").read_text(
        encoding="utf-8"
    )
    assert "probe_timeout = max(2.0, poll)" in src
    assert "_probe_once(url, headers, probe_timeout)" in src


def test_launcher_spec_does_not_collect_missing_qtweb_dir():
    """PySide6 6.8 的资源在 PySide6/Qt/* 与包根，旧的 QtWebEngine 子目录已不存在。

    继续按 subdir="QtWebEngine" 收集是空转（PyInstaller 的 hook 才是真正生效的）；
    app.ico 运行期无代码读取，不必进包。
    """
    spec = (LAUNCHER_GUI.parent / "launcher.spec").read_text(encoding="utf-8")
    assert 'subdir="QtWebEngine"' not in spec
    assert "collect_data_files" not in spec
    assert "app.ico" in spec  # EXE(icon=...) 仍要用
    datas = spec.split("fluent_datas = [", 1)[1].split("]", 1)[0]
    assert "app.ico" not in datas, "app.ico 不该进 datas（运行期不读，白带 270KB）"


def test_installer_runs_launcher_as_original_user():
    """管理员安装（装进 Program Files）时首启必须降回普通用户身份。

    否则首启会把 runtime/core（GB 级）与 edream.toml 写进 Program Files，
    之后用户普通双击时 app_dir() 回退到 %LOCALAPPDATA%，读不到核心与配置。
    """
    script = (LAUNCHER_GUI.parent / "installer" / "edream-launcher.iss").read_text(
        encoding="utf-8-sig"
    )
    run_line = next(ln for ln in script.splitlines() if ln.startswith('Filename: "{app}'))
    assert "runasoriginaluser" in run_line
    # 卸载要清掉配置文件与备份，否则重装读到上一次的旧配置
    for name in ("edream.toml", "edream.toml.bak"):
        assert f'Name: "{{app}}\\{name}"' in script


def test_run_gui_has_outer_fallback():
    """QApplication / 样式 / 启动窗口构造失败时也要留痕并返回非 0，不能静默退出。"""
    src = _src("main_window.py")
    outer = src.split("def run_gui()", 1)[1].split("def _run_gui_impl", 1)[0]
    assert "return _run_gui_impl()" in outer
    assert "except BaseException" in outer
    assert "crashlog.write(" in outer
    assert "return 1" in outer
    # 兜底覆盖在启动窗口建立之前：_run_gui_impl 里才 import 启动窗口
    impl = src.split("def _run_gui_impl()", 1)[1].split("\n    def ", 1)[0]
    assert "from launcher.gui.startup_window import StartupWindow" in impl


def test_main_entry_wraps_gui_and_restores_stdio():
    """main.py 的 GUI 分支也要兜底：import/初始化失败不能静默退出。"""
    main_src = (LAUNCHER_GUI.parent / "main.py").read_text(encoding="utf-8")
    body = main_src.split("def _run_gui()", 1)[1].split("\ndef ", 1)[0]
    assert "_ensure_stdio()" in body
    assert "from launcher.gui.main_window import run_gui" in body
    assert "except BaseException" in body
    assert "crashlog.write(" in body


def test_excepthook_tolerates_missing_stderr():
    """console=False 打包后 stderr 可能是 None：直接 print 会二次抛 AttributeError。"""
    src = _src("main_window.py")
    hook = src.split("def _excepthook(", 1)[1].split("\ndef ", 1)[0]
    assert "stream = sys.stderr" in hook
    assert "if stream is not None:" in hook
    assert "file=stream" in hook


def test_startup_watchdog_dumps_main_thread_stack():
    """主线程卡住时，必须能把栈写进文件日志。

    1.0.0.6 的教训：窗口卡住时**不会重绘**，截图看到的最后一行只是最后一次
    成功绘制的内容，不一定是真正卡住的那一步。只有落盘日志 + 主线程栈才是证据。
    """
    src = (LAUNCHER_GUI / "startup_window.py").read_text(encoding="utf-8")
    assert "WATCHDOG_INTERVAL" in src and "BLOCK_WARN_SECONDS" in src
    assert "sys._current_frames()" in src, "必须取主线程当前栈"
    assert "traceback.format_stack(" in src
    assert "def _hang_report(self, blocked: float)" in src
    # 步骤名要记下来，看门狗才能说清卡在哪一步
    assert "self._step_name = text" in src
    assert "threading.Thread(" in src and "startup-watchdog" in src
    # 日志落盘在后台线程：GUI 线程只入队
    loop = src.split("def _watch_loop(self)", 1)[1].split("\n    def ", 1)[0]
    assert "_open_log_once" in loop and "_drain_queue" in loop
    log_body = src.split("def log(self, text: str)", 1)[1].split("\n    def ", 1)[0]
    assert "self._log_queue.put(" in log_body, "日志不能由 GUI 线程直接写盘"


def test_startup_log_file_does_not_need_app_dir():
    """启动日志必须写在临时目录：不能依赖 paths.app_dir() 的可写性探测。

    那条探测会在 exe 目录建临时文件，本身就可能被 Defender / 同步盘拖住——
    诊断日志要是也走这条路，恰好在最需要它的时候写不出来。
    """
    src = (LAUNCHER_GUI / "startup_window.py").read_text(encoding="utf-8")
    assert "tempfile.gettempdir()" in src
    assert "LOG_FILE_NAME" in src
    # 模块根本不导入 paths：从根上杜绝「日志路径依赖应用目录探测」
    assert "import paths" not in src


def test_startup_watchdog_stops_when_startup_finishes():
    """交接主窗口后必须停掉看门狗，否则它会把「空闲」误报成「卡住」。"""
    src = (LAUNCHER_GUI / "startup_window.py").read_text(encoding="utf-8")
    for block in ("def hand_over(self)", "def closeEvent(self, event: QCloseEvent)",
                  "def _quit(self)"):
        body = src.split(block, 1)[1].split("\n    def ", 1)[0]
        assert "_watchdog_stop.set()" in body, f"{block} 没有停掉看门狗"


def test_data_dir_resolution_is_a_named_step():
    """数据目录解析单独打点：它要做一次临时文件探测，是启动期唯一的磁盘阻塞点。"""
    src = _src("main_window.py")
    step = 'self._startup.step("正在解析数据目录…")'
    assert step in src
    assert src.index(step) < src.index("self._config_path: Path = config_path()")
    # 配置与核心设置分开打点：两者都是读盘，卡住时要能区分
    assert 'self._startup.step("正在读取核心设置…")' in src
    assert src.index('self._startup.step("正在读取核心设置…")') < src.index(
        "self._core = CoreManager()"
    )


def test_data_dir_preflight_is_async_with_timeout():
    """数据目录探测必须在后台线程跑、主线程只等有限时间。

    1.0.0.7 的栈证明 `paths.app_dir()` → `is_writable()` 在 Program Files 里
    会长时间不返回（实测 >80 秒），主线程同步等它就是整窗「未响应」。所以：
    后台线程探测 + 超时强制回退，界面始终可刷新。
    """
    src = _src("main_window.py")
    assert "DATA_DIR_TIMEOUT" in src
    body = src.split("def step_data_dir()", 1)[1].split("\n    def ", 1)[0]
    assert "threading.Thread(" in body and "paths.app_dir()" in body
    assert "finished.is_set()" in body and "startup.pump()" in body
    assert "paths.force_fallback_dir()" in body, "超时必须强制回退，不能继续等"
    # 阶段链：单实例锁 → 数据目录探测 → 构建主窗口
    assert "QTimer.singleShot(0, step_data_dir)" in src
    assert "QTimer.singleShot(0, step_build)" in body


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

