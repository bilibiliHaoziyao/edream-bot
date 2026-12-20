# 更新日志

本项目的所有重要变更都会记录在此文件中。
格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [Unreleased]

## [v0.5.1] - 2026-12-20

核心版本（启动器 1.0.0.9 无需更新）。**分段改由框架决定**——模型不再调内置 `send_message` 工具，切不切、切几条由框架按标点算，修复「？」这类碎片被单独发成一条气泡的问题（参考 AstrBot 的 `segmented_reply`）。

### Changed

1. **切分搬到框架**：`edream/core/segments.py` 新增 `split_reply()`，按句末标点（`。！？!?…~～`）与换行切段。半角 `.` 不参与切分（小数 / 域名 / 文件名不会被切碎），连写标点（`？！`、`……`）等最后一个标点再切，含代码块（\`\`\`）的回复整条不切。
2. **防碎片**：新增 `reply.segment_min_chars`（默认 4），短于该字数的片段并入相邻段（首段过短则并入下一段）——截图里单独的「？」不会再成为一条消息。
3. **内置工具下线**：删除 `SEND_MESSAGE_TOOL` / `SEGMENT_DIRECTIVE` / `parse_send_message`，模型侧不再感知分段；插件使用同名 `send_message` 工具不再被保留名拒绝，调用照常执行。
4. **提示词同步**：默认人格里 5 处「用 send_message 传数组」改为「用句末标点或换行断开，框架会切成几条依次发」。
5. **配置与面板**：`ReplyConfig` 增加 `segment_min_chars`（校验 ≥ 1）；WebUI「配置 → 回复出站」新增「分段最短字数」。

### Tests

- 重写 `tests/test_reply_segments.py`：`split_reply` 的标点 / 换行 / 碎片合并 / 代码块 / 条数上限用例，框架切分端到端，热更开关，`segment_min_chars` 默认值与校验。
- 只关心「一次决策一条消息」的旧用例在测试夹具里显式 `segmented=False`，分段行为统一由 `test_reply_segments.py` 覆盖；插件同名工具用例改为「照常执行」。
- 全量 pytest：984 passed, 1 skipped。

## [launcher-v1.0.0.9] - 2026-12-19

启动器独立版本（核心 0.5.0 不需要更新）。**启动器图标全链路统一为新图标**（蓝紫对话气泡 + 三点省略号 + 右上角通知徽标圆点）。

### Fixed

1. **exe / 安装程序 / 桌面与开始菜单快捷方式图标**：`launcher/assets/app.ico` 按新图重新生成多尺寸（16 / 24 / 32 / 48 / 64 / 128 / 256），`launcher.spec` 的 `EXE(icon=...)` 与安装脚本的 `SetupIconFile` 均指向它；快捷方式指向 `edream-launcher.exe`，自动沿用新 exe 图标——修复「属性窗口里还是旧的藏青底三根信号条」的不一致。
2. **托盘图标**：`MainWindow._make_tray_icon()` 不再 QPainter 手绘旧图标，统一从 `app.png` 加载（源码模式 `launcher/assets/app.png`，打包后 `_MEIPASS/launcher/assets/app.png`）。
3. **任务栏 / 窗口标题栏图标**：`QApplication` 显式 `setWindowIcon(app_icon())`（Windows 任务栏取窗口图标而非 exe 资源），启动窗口与主窗口自动继承，避免「桌面是新图标、任务栏还是默认图标」。
4. **打包清单**：`app.png`（512×512 源图）加入 `datas`，保证运行期能读到；`app.ico` 仍只供打包期使用，不进 datas。

### Tests

- 新增契约：`app.png` 存在且为合法 PNG；托盘图标走 `app_icon()`、不再手绘信号条；`app.setWindowIcon` 存在；spec 的 datas 带 `app.png`。
- 全量 pytest 通过。

## [launcher-v1.0.0.8] - 2026-12-19

启动器独立版本（核心 0.5.0 不需要更新）。**修复启动阶段永久卡死（「未响应」）**——这次是按 1.0.0.7 看门狗抓到的栈直接定位，不再猜。

### 根因（用户提供的启动日志，栈逐帧指向同一处）

```
core\paths.py:51  in is_writable
tempfile.py:580   in NamedTemporaryFile
tempfile.py:257   in _mkstemp_inner   ← os.open 永不返回
```

`paths.app_dir()` 为了判断「exe 目录能不能写」，会在 exe 目录里**新建一个临时文件**。用户把启动器装在 `C:\Program Files\EDream`：这台机器上「在受保护目录新建文件」这个调用**挂住 80 秒以上不返回**（看门狗每 15 秒补一份栈，五次采样全停在同一行），主线程因此永久阻塞，窗口被 Windows 标成「未响应」。读取 DLL、读配置都不受影响——只有「创建文件」这条路径被挡住，所以前面几版一直看起来像「卡在某个随机位置」。

### Fixed

1. **可写性探测不再创建任何文件**：Windows 改为 `CreateFileW(dir, GENERIC_WRITE, …, FILE_FLAG_BACKUP_SEMANTICS)` 只向系统要目录的写权限——没有权限立刻返回 `ERROR_ACCESS_DENIED`，不分配磁盘空间，也不会触发安全软件对「新建文件」的处理链；其它平台用 `os.access`。异常一律按「不可写」保守处理，回退到 `%LOCALAPPDATA%\EDream`。
2. **探测改为后台线程 + 5 秒超时**：`_run_gui_impl` 新增阶段「正在检查数据目录…」，探测在 `data-dir-probe` 线程里跑，主线程只负责 `pump()` 刷新界面；超时立即 `paths.force_fallback_dir()` 强制回退并写日志，启动继续。哪怕目录句柄本身也被过滤驱动挂住，界面依然可刷新、不会「未响应」。
3. **强制回退优先于缓存**：`app_dir()` 先看强制标记，再走缓存；新增 `paths.forced_fallback()` 供界面/测试查询。回退后配置、核心、崩溃日志、停机信号全部落在用户目录，不再碰 Program Files。

### Tests

- `is_writable` 契约：不得出现 `NamedTemporaryFile(` / `mkstemp(`，探测后目录里不能多出任何文件。
- 强制回退契约：即使缓存已认定 exe 目录可写，`force_fallback_dir()` 后 `app_dir()` 必须返回回退目录。
- 阶段链契约：单实例锁 → **数据目录探测（异步 + 超时 + 强制回退）** → 构建主窗口。
- 实测复现：把 `is_writable` 改成「卡 30 秒」，`run_gui` 在 **5.2 秒**进入主窗口、返回 0、强制回退生效。
- 全量 pytest **995 项绿**；`gui_smoke`（含看门狗真实验证）与 `run_gui` 三场景离屏冒烟通过。

### 升级提示

装在 `C:\Program Files` 时，数据（配置 / 核心包）会放在 `%LOCALAPPDATA%\EDream`；若之前从未成功启动，首次进入会提示下载核心，属正常。

## [launcher-v1.0.0.7] - 2026-12-19

启动器独立版本（核心 0.5.0 不需要更新）。**启动阶段的卡点定位版**：用户实测 1.0.0.6 仍卡在「正在设置窗口…」并「未响应」，而且**一直不恢复**。截图只能看到「最后一次成功绘制的一行」——主线程一旦卡在阻塞调用里，窗口根本不会重绘，看到的最后一行不一定是真正卡住的那一步。这一版把「看到哪一行」升级为「拿到卡住的栈」。

### Added（诊断）

- **启动日志落盘**：每一步都写进 `%TEMP%\edream-startup.log`（窗口里会显示完整路径），不再依赖窗口重绘。正常启动也会留下完整时间线，卡住时日志会停在真正的那一步。
- **看门狗线程**：任一步骤超过 3 秒，自动把**主线程 Python 栈**（`sys._current_frames()` + `traceback.format_stack`）和其余线程的栈追加进日志；同一步骤每 15 秒补一份。栈里会直接指出是 `setWindowTitle` / `config_path()` / `processEvents` / 某个页面构造等具体哪一行。
- **磁盘 IO 全部移出 GUI 线程**：日志由看门狗线程写盘（GUI 线程只入队），日志文件放在系统临时目录，**不依赖** `paths.app_dir()` 的可写性探测——那条探测本身就可能被 Defender / 云端同步盘拖住，诊断手段不能反过来依赖它。
- **更细的启动打点**：新增「正在解析数据目录…」「正在读取核心设置…」，把「设置窗口」与「读配置 / 读核心设置 / 建界面 / 托盘 / 同步状态」逐段隔开。

### Tests

- 契约测试 4 项：看门狗必须取主线程栈并写盘、日志不得依赖应用目录、交接/关窗必须停掉看门狗（否则会把空闲误报成卡住）、数据目录解析必须是独立步骤。
- `launcher/gui_smoke.py` 新增真实验证：主线程故意阻塞 5 秒后，启动日志里必须出现 `[watchdog]` 与主线程栈。
- 全量 pytest **992 项绿**；`run_gui` 三场景离屏冒烟（正常 / 构造失败 / 关窗退出）通过。

### 说明

本版**不宣称修好了卡住**：先拿到栈，下一版按栈定位修。若仍卡住，请把 `%TEMP%\edream-startup.log` 发给我（窗口里也会显示路径）。

## [launcher-v1.0.0.6] - 2026-12-19

启动器独立版本（核心 0.5.0 不需要更新）。**全量代码排查后的整批修复**：不是再猜一个点，而是把 `launcher/` 下 13 个 core 模块、GUI、打包与安装脚本全部读了一遍，逐个核实哪些真能导致「未响应」或「打不开」，能复现的先复现再改。

### Fixed（能独立导致「界面异常 / 再也打不开」）

1. **面板页三行收尾掉进死代码**（`_build_panel_page` → `_ensure_web_view` 的 `return` 之后）：`_stack` 只有 5 页、索引整体错位（点「配置」显示日志页、首次运行落不到「核心」页），点「打开管理面板」直接抛 `Internal C++ object already deleted`。已恢复并逐页验证 6 个索引。
2. **关掉启动窗口后进程带着单实例锁留在后台**：`setQuitOnLastWindowClosed(False)` 且无 `closeEvent`，关窗后进程存活但无窗口无托盘，之后每次双击都被判「已在运行」并在 3 秒后自退——用户看到的就是「启动器再也打不开」。现在关窗即退出（含「事件循环还没起来时 `quit()` 是空操作」的补偿），程序交接主窗口走 `hand_over()` 不误退。
3. **启动失败静默退出**：`run_gui` 的 `QApplication` / 字体 / 样式表 / 启动窗口构造都在 `try` 之外，`main.py` 的 GUI 分支无兜底也不重建 stdout/stderr。现在拆成外层兜底 `run_gui` + `_run_gui_impl`，任何异常都写崩溃日志并返回非 0。
4. **构造期间界面不刷新**：`log()` 只在 `loopLevel() == 0` 时刷新，而窗口构造跑在事件循环里 → 全程不重绘，Windows 判「未响应」。新增 `pump()`（`ExcludeUserInputEvents` + 类级防重入），每步打点并标出「上一步耗时 N 秒」，慢在哪一步一眼可见。
5. **`_busy` 一旦卡住所有按钮永久失效**：`int(webui_port)` / 端口探测（可抛 `socket.gaierror`）在 `try` 之外，一次异常就让启动、停止、保存、打开面板全部点不动，界面看着像死了。启动与打开面板整体兜底，`_busy` 必然复位。
6. **退出时同步停服务最长卡 31 秒**（优雅 8s + terminate 8s + 收线程 15s）：改为先隐藏窗口、停服务放后台 `_ExitWorker`，停完再 `quit`。
7. **启动自动检查核心更新不可打断**：四个来源各 8 秒，最坏 32 秒挡住退出。`cancel` 现在透传到 `CoreManager.status` / `install` / `detect_latest`。
8. **冷启动误判「服务未就绪」**：`wait_ready` 的单次请求超时等于轮询间隔（0.5s），首个 `/api/status` 稍慢就每次探测都超时。改为 `max(2.0, poll)`。
9. **`__excepthook` 二次抛**：`console=False` 打包后 `sys.stderr` 可能为 `None`，直接 `print_exception(file=None)` 抛 `AttributeError` 吞掉真实回溯。
10. **打包/安装三处**：spec 里按 `subdir="QtWebEngine"` 收集是空转（PySide6 6.8 已换布局，真正生效的是 PyInstaller 自带 hook）；`app.ico` 不再塞进 datas（运行期不读，白带 270KB）；安装脚本 `[Run]` 补 `runasoriginaluser`（管理员安装后首启会把 GB 级核心与 `edream.toml` 写进 Program Files，普通用户之后读不到）；`[UninstallDelete]` 补 `edream.toml` 与 `.bak`。

### Tests

- 契约测试补 15 项，锁住上面每一条（含「面板页收尾不得掉进死代码」「页面构建顺序与 `PAGE_*` 对齐」「关窗即退出」「pump 防重入」「`_busy` 必有兜底」「`cancel` 透传」「探测超时不得等于轮询间隔」「spec 不再收集不存在的目录」「iss 的 runasoriginaluser / 卸载删配置」）。
- **全量 pytest 988 项绿**；offscreen GUI 真实实例化冒烟通过（新增断言：页面栈 6 页、索引逐页切换、面板页两页占位）。
- `run_gui` 全链路离屏冒烟三场景：正常启动返回 0、主窗口构造失败返回 1 且留崩溃日志、用户关掉启动窗口后进程立即退出不持锁。

## [launcher-v1.0.0.5] - 2026-12-19

启动器独立版本（核心 0.5.0 不需要更新）。**修复启动仍卡在「正在加载配置并构建主窗口…」且未响应**（1.0.0.4 撤包）。

### Fixed（Chromium 仍在启动路径上）

1.0.0.4 把 `QWebEngineView` 的**实例化**改成懒加载，但 `from PySide6.QtWebEngineWidgets import QWebEngineView` 仍在模块顶部——**导入这个模块本身就会加载整个 Chromium（DLL + 初始化）**，等于每次启动都还是付这笔账，只是把耗时从「创建控件」挪到了「导入模块」。用户截图证实：日志停在第三行、连 `MainWindow.__init__` 第一条打点都没出现。

- **QtWebEngineWidgets 改为函数内导入**：只在 `_ensure_web_view()`（首次真正打开管理面板）里 import；顶部仅保留 `TYPE_CHECKING` 的注解导入。已用 `sys.modules` 断言验证：导入 `main_window` 与构造主窗口全程不加载 Chromium。
- **补上 `AA_ShareOpenGLContexts`**：QtWebEngine 要求它在 `QApplication` 创建**之前**设置；缺失时第一次建窗口会让 Chromium 初始化挂起（Windows 上即「未响应」）。现在在 `run_gui` 创建 app 前设置。
- **修掉嵌套事件循环**：启动窗口 `log()` 原先无条件 `QApplication.processEvents()`；1.0.0.4 已进事件循环后再调会重入回调，导致日志卡在第三行。现在仅在 `QThread.currentThread().loopLevel() == 0`（还没进 exec）时手动刷新。
- **补回全局字体 / 调色板 / 样式表**：1.0.0.4 重构 `run_gui` 时漏掉了 `app.setFont / setPalette / setStyleSheet` 三行，界面会退化成系统默认样式。
- 打点前移：`MainWindow.__init__` 的第一条打点在 `super().__init__()` **之前**，窗口构造本身若阻塞也能看到。

### 撤包说明

- **launcher-v1.0.0.4 已撤**（Release 连资产删除、tag 删除）。
- 1.0.0.1 ~ 1.0.0.3 同样不可用。**请只使用 launcher-v1.0.0.5。**

## [launcher-v1.0.0.4] - 2026-12-19

启动器独立版本（核心 0.5.0 不需要更新）。**修复启动阶段窗口「未响应」**（1.0.0.3 已撤包）。用户截图确认：启动窗口能显示、日志停在第一行，标题栏「未响应」。

### Fixed（启动阶段未响应）

- **根因**：主窗口构造与全部准备步骤都跑在 `app.exec()` 之前——事件循环没泵消息，只要任何一步耗时（QtWebEngine 初始化、杀软扫描 exe 目录、读配置），Windows 就把窗口标成「未响应」。这是 splash 模式缺失的设计缺陷，不是某个单点 bug。
- **run_gui 改为事件循环驱动**：启动窗口先显示、**立即进入事件循环**；之后「单实例锁 → 构造主窗口 → 显示」各阶段经 `QTimer.singleShot(0, …)` 排进事件循环依次执行，阶段之间消息得以处理，窗口不再未响应。构造失败落在启动窗口（原因 + 重试），重试按钮接回同一链路。
- **QtWebEngine 懒加载**：`QWebEngineView` 首次实例化会初始化整个 Chromium（GPU 探测、字体扫描，部分机器十几秒），是启动未响应的主要耗时源。现在面板页构造只放占位，**首次真正要显示网页时**（点「打开管理面板」且服务就绪）才创建——启动路径不再碰 Chromium。
- 防回归契约测试：run_gui 必须先 exec 再分步构造（singleShot 阶段链）；面板页构造路径禁止直接实例化 QWebEngineView。

### 撤包说明

- **launcher-v1.0.0.3 已撤**（Release 连资产一并删除、tag 已删）：它修好了「无窗口」但仍有「未响应」问题。
- 1.0.0.2 / 1.0.0.1 同样不可用（分别有启动 NameError 与旧打包问题）。**请只使用 launcher-v1.0.0.4。**

## [launcher-v1.0.0.3] - 2026-12-19

启动器独立版本（核心 0.5.0 不需要更新）。**修复 1.0.0.2 的启动崩溃：exe 一进 GUI 入口就 NameError 静默退出**——正是用户报告的「无窗口无托盘」的根因之一，撤包重发。

### Fixed

- `run_gui()` 里三处未定义名，全部发生在启动窗口显示前后、try 保护之外，进程无声退出：
  1. `sys` 未导入——`sys.excepthook = _excepthook` 直接 `NameError`（用户报告的崩溃点）；
  2. `PINNED_CORE_VERSION` 被 alias 成 `PINNED_CORE_VERSION_REF` 导入，函数体仍用旧名；
  3. `crashlog` 在成功路径未导入——就算前面都过了，主窗口起来后仍会在 `crashlog.clear()` 再崩一次。
- `sys.excepthook` 的设置移进 try/except 保护；恢复钩子的赋值也包上兜底。
- 冒烟盲区补上：此前只真实构造了 `MainWindow(startup=...)`，没真实调用 `run_gui()` 本体；现在离屏全链路执行通过（返回 0）。
- 新增契约测试锁死三类回归：模块必须导入 `sys`；`run_gui` 体内引用的全局名逐一 AST 核对（防改名后函数体漏改）；excepthook 设置与主窗口构造必须在 try 保护内。

### 已知限制

- 1.0.0.2 的 exe 不要用（它会一进 GUI 就退出）；直接下载 1.0.0.3。
- 安装器与图标改动沿用 1.0.0.2（简体中文界面、快捷方式默认勾选、忆梦图标）。

## [launcher-v1.0.0.2] - 2026-12-19

启动器独立版本（核心仍是 0.5.0，不需要更新）。

### Fixed（启动器无法启动的 bug）

- **双击 exe 后进程在后台运行、无窗口无托盘**：启动链路（单实例锁 → 读配置 → 构造主窗口（含 QtWebEngine）→ 建托盘）任何一环抛异常，进程都会静默退出——没有任何可见痕迹。
  - 新增**启动流程小窗口**：双击后第一个出现，逐步显示「读配置 → 建界面 → 建托盘 → 打开主窗口」，每步都打点；主窗口就绪后自动交接关闭。
  - 构造失败不再无声退出：失败原因与回溯显示在启动窗口里，亮出「重试」按钮，并写崩溃日志到 `runtime/startup-error.log`（含版本号、时间、Python、完整堆栈；成功启动后自动清除）。
  - 运行期未捕获异常同样接住：`sys.excepthook` 写同一份日志，进程不再无声消失。
  - 单实例锁被占用时的提示从 QMessageBox（可能弹不出来）改为启动窗口内文字。

### Changed（外观与安装器）

- **exe 图标换成忆梦图标**（藏青圆角底 + 青色信号条，多分辨率 `.ico`）：安装程序、卸载项与快捷方式同步使用；图标随包携带，托盘与启动窗口可复用。
- **安装器界面改为简体中文**（Inno Setup 自带 ChineseSimplified.isl，不再弹语言选择框）。
- **桌面快捷方式与「开始」菜单快捷方式默认勾选**（此前默认不勾选，要手动勾）；便携模式仍默认不勾选。
- 安装器新增 `[UninstallDelete]`：卸载时清理 `{app}\runtime`（核心包、设置、崩溃日志）。

### 已知限制

- 启动器只能检查、不能静默自更新：升级要用户自己运行下载到的安装程序（或重新解压便携 zip）。
- 1.0.0.1 及更早的启动器没有这个检查功能，需要手动到 Release 页下载 1.0.0.2。
- 安装程序只编译过、未在真机安装验证；启动失败的具体根因待用户用 1.0.0.2 的启动窗口日志确认。

## [launcher-v1.0.0.1] - 2026-12-14

启动器独立版本（核心仍是 0.5.0，不需要更新）。

### Changed（不再是单 exe）

- **启动器拆成多文件目录**：PyInstaller 由 onefile 改为 onedir（`edream-launcher.exe` + `_internal/`），启动不再每次把整个程序解压到临时目录。
- **新增安装程序** `edream-launcher-setup-1.0.0.1.exe`（Inno Setup）：可选安装到当前用户或所有用户、默认不建快捷方式、可选「立即启动」；已装旧版时直接运行安装程序覆盖升级。
  - **可解压（免安装）**：`edream-launcher-setup-1.0.0.1.exe /TASKS="portablemode" /VERYSILENT /DIR=D:\EDream` 只把文件铺到目标目录，不写注册表、不建快捷方式、不装卸载器、装完不自动启动；也可以在安装向导里勾选「便携模式」。
  - 同时发布便携版 `edream-launcher-1.0.0.1-win64.zip`：解压即用，Windows 自带解压即可。
- Release 资产从单个 `edream-launcher.exe` 改为「安装程序 + 便携 zip」两个文件。

### Added（启动器自更新检查）

- **「关于」页新增「检查启动器更新」**：查到新版本时显示版本号并给出「下载新版本」按钮（用浏览器打开安装程序下载地址；取不到直链时打开 Release 页面）。启动器不自己替换正在运行的自己。
- 开启「启动时自动检查更新」时，启动后顺带在后台查一次启动器更新（查不到只在关于页提示，不弹窗、不报错）。
- 核心更新 / 安装提示「请升级启动器」时，自动查一次启动器更新。
- 查询只认 `launcher-v*` tag，核心的 Release 不会被当成启动器更新；四段式版本号（1.0.0.1）按段比较。

### 已知限制

- 启动器只能检查、不能静默自更新：升级要用户自己运行下载到的安装程序（或重新解压便携 zip）。
- 1.0.0 及更早的启动器没有这个检查功能，需要手动到 Release 页下载 1.0.0.1。

## [0.5.0] - 2026-12-14

### Added（下线提醒）

- **平台掉线邮件提醒**：某个平台接入从「可连接」掉成「不可连接」时，给管理员发邮件。发信配置（收件邮箱、SMTP 服务器 / 端口 / 加密方式 / 账号 / 密码、发件人、超时）在管理面板「设置 → 下线提醒」里自己填，保存后立即生效，不用重启；「发送测试邮件」按已保存的配置发一封验证信。
  - 判定只看「可连接 → 不可连接」这一次转变：启动时就没连上的（启动失败、一直连不上）不算掉线；用户主动停用 / 删除的实例也不算。
  - 掉线要持续 `alerts.grace_seconds`（默认 60 秒）才发，网络抖动不会刷屏；一次掉线只发一封，恢复连接后重新武装；发信失败隔 60 秒重试；同一实例两次提醒至少间隔 30 分钟。
  - 「可连接」按适配器的真实链路判定：OneBot / 企业微信 / 微信 / B 站私信在断线重连期间是「在跑但不可连接」（`running` 为真、`connected` 为假），同样会提醒；面板的连接状态与实例卡片（「重连中」）同步。
  - 发信走标准库 smtplib，在线程里执行，不卡事件循环；密码在面板与接口里只回掩码，错误信息里不带密码；邮箱地址只接受 ASCII 且不允许换行（挡住邮件头注入）。
  - 配置段 `[alerts]`：`enabled` / `emails` / `smtp_host` / `smtp_port` / `security`（`ssl` / `starttls` / `none`）/ `smtp_user` / `smtp_password` / `from_addr` / `timeout` / `grace_seconds`。接口：`GET / PUT /api/alerts`、`POST /api/alerts/test`。

### Changed（启动器与核心独立编号）

- **启动器与核心从 0.5.0 起各自独立编号、版本号不再相同**：核心 `0.5.0`，启动器 `1.0.0`。
  - 核心声明自己需要的最低启动器版本（`edream.MIN_LAUNCHER_VERSION`，写进核心包的 `core.json`），启动器按它判断「核心太新」；不再拿启动器自己的版本号当核心版本。
  - 启动器内置的兜底核心版本改为 `launcher.PINNED_CORE_VERSION`（GitHub 查不到最新核心时用它），不再用启动器版本号拼 tag。
  - **发布通道分开**：核心 tag `v*`（wheel / sdist / `edream-core-win64.zip` + `.sha256`），启动器 tag `launcher-v*`（`edream-launcher.exe`）。启动器查最新核心时会跳过启动器自己的 Release（API latest → API 列表里最近一条正式的核心版本 → 重定向 → Atom 订阅），预发布与草稿不会被当成最新版。
  - **发布顺序**：先推 `launcher-v1.0.0`，等启动器的 Release 出来后再推 `v0.5.0`。GitHub 的「最新 Release」是最后发布的那条——让核心 Release 排在最后，0.4.7 及更早的启动器检查更新时看到的是「核心需要启动器 1.0.0 或更新版本」而不是找不到包。旧启动器无法自动升级，**请直接到 Release 页下载新启动器**。
  - 启动器「关于」页与自检输出改为明确标注「启动器版本」。
- `BaseAdapter` 新增 `connected` 属性（默认等同 `running`）：插件适配器可以覆盖它来报告真实链路状态，下线提醒与面板状态都读它。**注意**：它是只读属性，适配器子类不要再用 `self.connected = ...` 赋值。
- `/api/status` 里适配器的 `connected` 改为真实可连接状态（原先是「在跑」）。

### 已知限制

- 下线提醒只在 `edream start` 服务模式生效（要有平台接入托管器）；面板对话 / CLI 模式没有平台实例。
- 邮件能否送达取决于用户自己填的发信服务器；提醒只在服务运行期间检测，服务没启动时平台掉线不会补发。
- 启动器没有自更新：启动器自己的新版本要手动到 Release 页下载（核心仍可在启动器里一键更新）。
- 0.4.7 及更早的启动器不认识 `launcher-v*`：启动器 Release 晚于核心 Release 发布的那段时间里，它们检查更新会报下载失败（装上 1.0.0 启动器后不再有这个问题）。

## [0.4.7] - 2026-12-14

### Fixed（全量代码审查：逻辑冲突 / 缺陷 / 安全 / bug）

**平台适配层**

- Webhook 端口被占用时 uvicorn 的 `SystemExit` 会掀掉整个 `edream` 进程：内嵌服务不再抢信号，端口没监听上如实报错。
- B 站私信：发送路径撞上风控后仍继续打接口（现在立即停下并摘掉出站通道）；限速的「检查 → 等待 → 记账」加锁，并发不再击穿；WBI 密钥改从 nav 返回的 `img_url` / `sub_url` 取——此前读的是不存在的 `img_key` / `sub_key`，**签名从未生效**（视频投喂的关键词搜索同样受影响）。
- 企业微信：`start()` 被取消时留下仍连着的孤儿，孤儿注销时会把新实例的通道摘掉（面板显示已连接、回复全丢）；现在取消时先停再注销，被踢下线按「摘自己的通道 + 上报」处理。
- QQ 官方：手动填的 Access Token 会被首次刷新覆盖（现在原样使用）；没有 app_id / secret 时 401 给出可读原因；端口占用 / 启动失败会摘通道并上报，而不是留一个「已连接」的假状态。
- 抖音：非 ASCII 的签名头让 `compare_digest` 抛 `TypeError`（单请求 500）；改为按字节比较。
- OneBot：非对象的帧不再掀掉整条连接。
- 微信：iLink 响应里的跳转主机与 `baseurl` 先校验域名再使用（Bot Token 不会被发往被劫持的地址）；游标改原子写；会话过期上报。
- 公共：适配器注销只摘自己挂的通道；启动失败的实例停掉、摘通道、记错误，同一份配置不反复重试。

**CLI 与启动**

- `edream start`：WebUI 端口被占用时进程挂死（没人等 WebUI 任务、停机信号永不置位，清理全被跳过）；现在同时等两者，WebUI 先结束就以退出码 1 结束，并保证收尾一定执行。
- `edream chat --provider/--model/--base-url/--api-key`：已有服务列表时覆盖参数被静默忽略；现在写进当前服务。

**配置 / 模型 / 记忆 / MCP**

- `conversation.groups` 热更后运行时被重置成默认值（落盘值却是对的，要重启才对得上）。
- 换嵌入器（维度变化）后召回每轮报「向量维度不一致」并被吞掉，等于永久没有长期记忆；现在停写停查并明确报错。
- OpenAI 兼容层的参数降级：失败的请求也会改写降级状态、错误文本里只是提到字段名就降级；现在只在成功后才记住，没点名就原样抛错。
- 反思任务：画像更新不再允许写本次记忆里没有的用户；人格建议限长并过滤注入词（它会进 system prompt 并落库）。
- strict 模式不再静默丢弃未知顶层段、`plugins` 未知键、`mcp.servers` 里的非对象元素；旧平台段迁移后会重新校验。
- 预设切换：`before` 快照被热更原地改写导致漏报变化项；自定义 `familiar` 门槛时切「激进」不再抛错。
- 其它：嵌入响应限长、`LongTermMemory.close()` 关掉嵌入器（httpx 客户端不再泄漏）、召回少复制一份矩阵、MCP `stop()` 清空错误。

**核心对话**

- 共享群会话里，锚点本人的长期记忆以无来源标注的文本注入且不进脱敏层，回复却发给全群（私聊存的内容可能在群里被原文引用）；群会话现在只用本群产生的记忆。
- 投喂 / 插件在同一次调用里连发多条时，只送达第一条，其余静默丢弃；现在明确要发的消息不受主动层的最小间隔限制（间隔照常记账）。
- 主动消息在「检查 → 生成 → 投递」之间不复查静默时间；投递前会再确认一次。
- 确定性异常（坏画像、坏配置）每轮重跑模型形成活锁，还会顶掉别人的消息；同一会话连续 3 轮失败就丢弃本批。
- 沉默 / 隐私丢弃 / 钩子终止等出口不再滞留出站目标；会话表与主动状态表加上限。
- 共享群同一批有多人发言时不提供工具（后发言者不能借首发言者的身份调工具）；异常原文不再进决策原因，也不回喂模型。

**插件与 Agent 工具**

- 指令别名撞上不让位的持有方时整条注册失败（用户插件占了 `h` 后重载系统指令，`/help`、`/帮助` 一起消失）；现在只放弃冲突的别名，主名冲突才拒绝。别名也压不过别人的主指令。
- 处理器不可哈希时 `/help`、`/status` 与插件列表同时挂掉（去重用了 `set()`）；改按对象身份去重。
- 定时任务间隔拒绝 NaN / Inf / 非数字（`sleep(nan)` 会空转）。
- 内置插件被禁用后重启又自己活了（禁用状态现在同样持久化）。
- 文档读取加上限：`max_rows` / `max_pages` 是模型自己传的，不设上限能用一份大文档把内存和事件循环线程一起拖死。
- 工作区 `append` 按「追加后的总大小」校验，不能一小段一小段突破上限。
- 面板的插件列表与投喂触发读当前在跑的实例（重载 / 禁用后不再调用已经关闭的旧实例）。
- 视频投喂的搜索结果取简介改用 `description`（搜索接口的字段名与热门列表不同）。

**AstrBot 兼容层**

- **指令过滤器不匹配时消息被静默吞掉**（既不进模型也没有任何提示）；现在回落给模型处理。
- `platform_adapter_type` 过滤器拿实例 id 去比适配器类型名，实例 id 不是 `qq_onebot` / `qq_official` / `console` 时永久不匹配；改按平台类型判定。
- 只标 `GROUP_ADMIN` / `SHARED_GROUP_ADMIN` 的指令：注册时标成公开、运行时却要求全局管理员；现在统一按仅管理员注册（群管理员信息拿不到，保守处理）。
- 加载到一半失败时模块没清，改完代码再重载仍然跑旧代码。
- 插件自己的基类（`from .base import BaseStar`）会被当成插件类实例化：0 个处理器却显示「已加载」；现在只取最派生的类。
- `on_decorating_result` 里调 `event.send()` 会重入回复钩子形成无限任务链，一条都发不出去。
- 同步处理器里的 `event.send()` 产生的协程没人 await，消息静默丢失；现在不 await 也会发出去。
- 同步 `initialize()` 放线程执行并带超时（运行期重载不再卡住心跳与所有适配器）。
- `context.register_task()` 登记给管理器，卸载 / 禁用时随插件取消；运行期才加载的插件会补触发 `on_plugin_loaded`。
- 其它：`metadata.yaml` 接受与键同列的块列表；一个方法叠多个 `@filter.command` 全部登记；`sub_command` 按子指令匹配；`request_llm` 保留 `system_prompt` / `contexts`；`reload_star()` 只能重载自己；未转译的 API 同时抛 `AttributeError`（`hasattr` 探测不再被异常掀掉）。

**WebUI**

- 后端：确认安装时没有有效预览令牌一律重新预览（不会拿远端现在的包直接装）；配置落盘改原子写 + 回读校验；所有写配置的端点共用一把锁；首次写服务列表时把旧 `[llm]` 迁成条目（旧密钥不再被空值覆盖）；鉴权比较按字节；预设模式先校验再应用；模型服务热切换失败返回警告而不是 500。
- 前端：收到 `confirm_required` 时重新渲染预览并要求再次确认（不再误报「已安装」）；外链只放行 http(s)（插件注册的平台类型不能塞 `javascript:`）；仪表盘轮询不跨页泄漏；对话接口超时放宽到 5 分钟。

**启动器**

- 「有更新」按版本号比较（本地比远端新时不再判成有更新，一点就降级；`0.10.0` 与 `0.9.0` 不再比反）。
- 解压核心包时剥掉 setuid / setgid 位。
- 安装 / 卸载互斥；设置文件原子写；配置临时文件名带随机后缀。
- 停止服务放到后台线程（优雅停机最多等 16 秒，GUI 线程不再假死）。

### Changed

- **`ctx.data_dir` 现在需要声明 `storage` 权限**（与其它能力一致：用到没声明的能力会在开发期被 `ctx.require()` 拦下）。现有插件如果用了 `ctx.data_dir` 却没在 `plugin.toml` 的 `permissions` 里写 `storage`，加载会失败并给出原因。
- AstrBot 指令过滤器不匹配时消息交给模型处理（见上）。

### 已知限制

- AstrBot 插件与主服务同进程运行：`context.get_config()` 返回整份配置（含模型密钥），安装来源必须可信——这与 AstrBot 自身的行为一致，权限是告知而非沙箱。
- AstrBot 消息链里的图片 / 语音等富媒体仍只能降级成占位符（出站只有文本）。
- `register_llm_tool` 只支持普通函数；`FunctionTool` 对象未转译。
- 配置页整份保存是「快照覆盖」：页面开着时别处改了隐藏字段（平台实例 / 模型服务）再保存会被旧快照回退。
- 免打扰时段用进程时区，没有时区配置项。

## [0.4.6] - 2026-12-14

### Added（平台接入与模型服务重做：添加式、热插拔）

- **平台接入改成「添加式」**（像 AstrBot 一样）：每种平台是一个类型（配置字段表 + 工厂函数），用户在面板「设置 → 平台接入」里添加任意多个实例。实例 id 是消息的路由键；添加 / 修改 / 停用 / 删除 / 重启都即时生效，不用重启服务。
  - 配置从 `[adapters.qq_official]` / `[adapters.qq_onebot]` 两个固定段改为 `[[adapters.instances]]`（`id` / `type` / `name` / `enabled` / `config`）。旧配置段在加载时迁移成同 id 的实例，出站路由不变；旧段与 `instances` 并存时直接拒绝（不静默丢掉旧段）。
  - `AdapterRegistry`（内置类型 + 插件类型，同名后注册不能抢内置）与 `AdapterSupervisor`（按实例指纹对账；启动失败只影响那一个实例、同一份配置不反复重试、面板可手动重试；类型消失时停掉实例、类型重现时按新实现重建）。
  - 面板 API：`GET / POST /api/adapters`、`PUT / DELETE /api/adapters/{id}`、`POST /api/adapters/{id}/restart`；按平台类型的字段表校验配置，密钥字段只回掩码。
  - **插件也能作为平台接入适配器**：`ctx.register_adapter(type, factory, *, label, description, fields, risk, docs_url)`，需 `adapters` 权限；插件卸载 / 加载失败时它注册的类型一并摘掉。`BaseAdapter` 新增 `platform_type`；`ParsedInbound.meta` / `ReplyTarget.meta` 承载平台专有的出站上下文（如会话令牌）。
- **新增四个平台**：
  - **微信个人号**（`wechat_ilink`，只做官方 iLink / ClawBot 通道）：长轮询收私聊文本、原样带回 `context_token` 回复；游标落盘、重启不回放旧消息；会话过期（`-14` / 401）自动停下并提示重新扫码。CLI `edream wechat-login [--instance <id>]` 走扫码流程（取二维码 → 轮询 → 配对码 → 确认），可把 Bot Token 写进指定实例。**没有群聊**；群聊由用户自装插件对接第三方桥接服务，主程序不内置任何外挂 / 逆向客户端。
  - **企业微信智能机器人**（`wecom`，长连接 API 模式）：`wss://openws.work.weixin.qq.com` 订阅（Bot ID + Secret）、30 秒心跳、指数退避重连；收单聊与群里 @ 机器人的消息（语音取官方转写），被动回复透传 `req_id`、主动推送走 `aibot_send_msg`；认证失败直接让实例显示错误；被新连接踢下线后不抢回。
  - **抖音私信**（`douyin`，官方开放平台 IM）：Webhook 校验 `X-Douyin-Signature`（sha1(client_secret + 原始请求体)）、`verify_webhook` 挑战、按 `Msg-Id` 去重；回复走 `im_reply_msg` 场景，access_token 失效时用 refresh_token 刷新重试一次；出站文本去外链、截到 1000 字。
  - **哔哩哔哩私信**（`bilibili`，**非官方接口，高风险**）：轮询新会话 + 拉消息（带 Cookie 与 WBI 签名），启动时记基线不回放历史；**必须先确认风险**、默认只收不发、轮询间隔不低于 6 秒、同会话发送间隔不低于 5 秒、每分钟最多 2 条、每条回复末尾标明 AI（限速与标识是硬底线，配置改不掉）；登录失效（`-101`）与风控（`-352` / `-412`）立即停止并摘掉出站通道。
- **LLM 接入改成「添加式」**：面板「设置 → 模型服务」里选预设、填 API Key，「获取模型列表」→ 选模型 →「测试连接」→ 保存并设为当前。
  - 配置新增 `[[llm.providers]]` 与 `llm.active`；`llm.provider / base_url / api_key / model` 是当前服务的镜像（旧配置、CLI 覆盖参数、启动器配置页照常工作）。
  - `LLMRouter`：所有组件持有同一个路由器，切换当前服务时热替换，旧服务等在途调用结束后再关闭；构建失败保持原服务不动。`llm.*` 不再是「需重启」字段。
  - 19 个内置预设（OpenAI / DeepSeek / 硅基流动 / 智谱 / Kimi / 百炼 / 火山方舟 / 阶跃星辰 / 混元 / 千帆 / 讯飞 / Anthropic / Gemini / Ollama / LM Studio / llama.cpp / vLLM / 自定义 / Mock）；`/api/providers`、`/probe`、`/test`、`/active`。
  - OpenAI 兼容层自动兼容各家参数差异：被服务方 400 点名时降级（`max_tokens` → `max_completion_tokens` → 不传，去掉 `temperature`）并记住结果；错误信息脱敏截断；连接走系统代理。
- **面板「设置」中心**：底部导航收敛为 仪表盘 / 对话 / 设置 / 插件 / 日志；设置中心含 平台接入 / 模型服务 / 预设 / 管理员 / 配置项 五个页签，旧 hash（`#/config`、`#/presets`、`#/admins`）自动落到对应页签。
- 公共部件：`ReplayGuard`（按事件 id 去重）与 `WebhookServer`（当前事件循环里的 uvicorn 服务，端口没监听上会如实标成未运行）抽到 `edream/adapters/` 公共模块；B 站 WBI 签名抽到 `edream/bilibili_wbi.py`，视频投喂与私信接入共用。

### Changed

- **破坏性变更：平台专有参数不再由配置层校验**。`AppConfig.validate()` 只管实例结构（id 合法、不重复、不占保留名 `console`）；`app_id` / `ws_url` 这类参数由平台类型的字段表与工厂在启动时校验。启用一个缺必填项的平台不再拒绝整份配置，而是该实例显示「启动失败」并给出原因，其它平台照常运行。
- 启动器配置页去掉 10 个平台字段（平台接入改到管理面板）；已有服务列表时，表单里的模型字段写的是「当前服务」；保存旧配置时不再注入空的 `instances`（否则会跳过旧段迁移）。
- `PUT /api/config` 写入整份配置时，平台实例的专有参数按平台类型的字段表过一遍（类型不可用时跳过）；类型不可用的实例按字段名兜底掩码可能的密钥。
- `ReplyTarget` / `ParsedInbound` 新增 `meta` 字段；`BaseAdapter.ingest` 把它带给回复目标。
- `/api/status` 的 `adapters` 改为实例列表（`id` / `type` / `name` / `enabled` / `connected` / `error`）；默认没有任何实例时为空数组。

### 已知限制

- 微信官方通道只有私聊、没有群聊，且只能在用户发来消息后的 24 小时内回复；会话过期要重新扫码。
- 抖音私信需要企业主体 + 认证企业号并申请私信能力；access_token 15 天、refresh_token 30 天，过期后要重新授权（刷新后的令牌只在内存里，服务重启后用配置里的旧令牌）。
- B 站私信是非官方接口，账号可能被风控或封禁；只读模式也会轮询，只是不会发消息。限速与 AI 标识是硬底线，不可配置放宽。
- 微信扫码登录需要交互终端（配对码要手动输入），二维码以链接形式给出（没有引入终端二维码依赖）。
- 企业微信同一机器人同时只能有一条长连接：被踢下线的一方不会自动抢回，需要在面板上手动重启。
- 插件注册的平台类型只在 `edream start` 服务模式可用；类型名不能与内置类型同名。
- 没启用且全是默认值的旧 `[adapters.qq_*]` 段不迁移（启动器生成的配置就是这样），面板从空列表开始；填过参数的旧段会迁成停用的实例。

## [0.4.5] - 2026-12-14

### Added（唤醒词、指令与管理员）

- **唤醒门控**（`edream/core/wake.py`）：默认只有被唤醒的消息才进模型决策——@ 他、句首 `/`、句首唤醒词、私聊（`private_always`），以及主动回复引擎自己发起的搭话。没被唤醒的消息只进短期上下文（被叫到时看得见前情），不调模型、不写长期记忆、不动关系分。
  - `MessageEvent.is_at` / `ParsedInbound.is_at`：官方 Bot 的群消息事件本身就是 @ 事件；OneBot 解析消息段与 CQ 串，只认 @ 到机器人自己（@ 别人、@ 全体不算），拿不到 `self_id` 时保守按「有 @ 就是在叫机器人」处理。
  - 配置 `[wake]`：`enabled`（关闭即回到「每条消息都判断」的旧行为）、`words`（额外唤醒词，句首命中、大小写不敏感）、`private_always`。
- **内置系统指令插件**（`edream/plugins/system.py`，随主程序发布、不可卸载）：
  - `/help`（别名 `h` / `帮助`）：按插件分组列出全部已注册指令与用法，敏感指令带 🔒——其他插件（含 AstrBot 插件）注册的指令自动出现在帮助里。
  - `/status`（别名 `状态`）：版本、模型、插件与指令数量、唤醒门控状态、**自己的用户 id**、是否是管理员。
  - `/admin list | add <用户id> | remove <用户id>`、`/reload [插件名]`、`/preset [模式]`、`/reset`：仅管理员可用，名单变更与预设切换写入配置并落盘。
- **指令能力扩展**：`register_command(..., admin_only=True)` 标成敏感指令，非管理员执行时得到「仅管理员可用」的提示；被点名之后（@ 他 / 唤醒词）可以省略斜杠，`@忆梦 help` 与 `/help` 等价；`ctx.commands()` 给出全部已注册指令的只读快照。
- **管理员**（`edream/core/admin.py`）：配置 `[admin] users`（OneBot 填 QQ 号，官方机器人填 openid），与 `[plugins.astrbot] admins` 取并集；面板「对话」页与命令行始终是管理员。
- **管理面板「管理员」页**：`GET / PUT /api/admins`（去空白、去重、校验后热更并落盘）；页面写明各平台该填什么 id，并提示用 `/status` 查自己的 id。

### Changed

- 心跳、面板对话与兼容模式（`conversation.enabled = false`）三条入站路径都过唤醒门控；未唤醒事件的出站目标立即释放，不在适配器里堆积。
- **破坏性变更：插件的 `message` 钩子（含 AstrBot 的 `event_message_type` / `regex` 处理器）只看得到被唤醒的消息**。未唤醒的群消息直接进短期上下文，不再经过插件层——否则钩子一回复就等于没被叫到也开口。需要「每条消息都过钩子」时把 `[wake] enabled` 设为 `false`。
- AstrBot 转译层的管理员判定改用同一套名单；标了 `PermissionType.ADMIN` 的指令在注册表里也标成仅管理员（`ADMIN | MEMBER` 按人人可执行处理，群管理员类过滤仍按「放行」，因为拿不到平台群管理员信息）。
- 系统指令的指令名**可让位**（`register_builtin(..., yield_commands=True)`）：用户插件无论全量加载、重载还是启用，都能拿到 `help` / `status` 这类常见指令名；撞到主名时系统那条整条摘除，只撞到别名时仅让出别名。系统自己后加载撞名则跳过那一条。升级不会让现有插件加载失败。
- `/reload` 超出指令执行超时（15 秒）时改为在后台跑完，用户看到超时提示但插件系统不会停在「卸了一半」的状态。
- WebUI 底部导航新增「管理员」入口（7 项），窄屏放开单项最小宽度，360px / 320px 下不溢出。

### 已知限制

- 群内隔离会话（`conversation.default_group_isolated = true`）下，未唤醒的消息只进发言者自己的会话窗口；共享群会话才会成为所有人的前情。
- 点名后省略斜杠依赖「第一个词就是指令名」：`@忆梦 status 怎么样` 会执行 `/status` 而不是当成闲聊。
- 唤醒词只匹配句首（可带前导标点），出现在句中不算。
- 句首 `/` 即唤醒、不看是否匹配到指令：群里发给别的机器人的斜杠指令也会让忆梦醒一次。
- OneBot 事件缺 `self_id`（实现不规范）时无法判断 @ 的是不是机器人，暂按「有 @ 即唤醒」处理并告警一次。
- `/reset` 之后会话里会留下「`/reset` → 已清空」这一来一回。

## [0.4.4] - 2026-12-14

### Added（预设：按词元预算选功能）

- **三种预设模式**（`edream/config/presets.py`）：激进 / 均衡 / 经济，共管 23 个影响词元消耗的字段（LLM 调用次数、上下文与召回规模、工具轮数、主动回复频率、回复长度上限）。
  - 激进：功能全开——主动回复更频繁（4h / 1.5h / 30min）、关系打分与情绪兜底都走 LLM、反思 12 小时、Agent + MCP 工具开启、上下文 40 条 / 召回 8 条 / 记忆窗口 180 天、回复上限 2048。
  - 均衡：与出厂默认完全一致——主动回复默认间隔、关系打分走 LLM（冷却 5 分钟）、情绪走规则、反思 24 小时、工具关闭、上下文 20 条 / 召回 3 条 / 窗口 90 天、回复上限 1024。
  - 经济：每轮只调一次主模型——关闭主动回复、反思、情绪引擎、分段回复与全部工具，引用他人记忆直接丢弃不做改写，上下文 8 条 / 召回 1 条 / 窗口 30 天、回复上限 512。
- **WebUI「预设」页**：三张模式卡（说明、词元消耗档位、要点、切换会改几项）+ 当前预设接管的字段表（当前值 / 预设值 / 是否一致）；切换前确认，切换后提示「N 项变化、M 项需重启」。
- **配置页标注**：被预设接管的字段带「预设：X」标记，手动改过的标「已自定义」；改配置页的 `preset.mode` 等于切换预设（会把该模式的字段一并覆盖）。
- **CLI**：`edream preset list`（三种模式与当前模式）、`edream preset set <模式>`（覆盖并落盘，目标文件不存在时按默认起步）。
- **配置**：新增 `[preset] mode`（`aggressive` / `balanced` / `economy`）。

### Changed

- 切换预设时，需重启的字段（上下文窗口、反思间隔、Agent / MCP / 主动回复开关）也会同步进内存里的配置对象：这些值启动时已被各组件捕获，改配置对象不影响运行中的行为，但面板读到的配置与落盘内容保持一致，不会切完预设看到一堆「已自定义」。

### 已知限制

- 预设只动词元相关字段，不动接口地址、密钥、模型名、平台接入、人格、数据库路径、面板端口。
- 需重启的项在切换后要重启服务才真正生效（切换结果会列出）。
- 预设是全局的（整个忆梦同一种模式）；按用户 / 按群分别设模式需要把配置视图下沉到会话，改动较大，暂未做。

## [0.4.2] - 2026-12-13

### Added（AstrBot 插件生态兼容）

- **插件页分两栏**：「原生插件」与「AstrBot 插件」，安装方式不变（上传 `.zip` / 填直链），后端按清单文件自动识别——有 `metadata.yaml` / `metadata.yml` 的按 AstrBot 插件处理。
- **转译层**（`edream/plugins/astrbot/`）：加载前把 `astrbot.api.*` 桩模块装进 `sys.modules`（组件、消息链、事件、上下文、`Star`、`filter` 装饰器），导入 `main.py` 找到 `Star` 子类，实例化并调用 `initialize()`，卸载时调用 `terminate()`。
  - `@filter.command`（含别名、额外参数按类型注解解析）、`@filter.llm_tool`（schema 取自函数注释的 `Args:` 段）、`@filter.event_message_type` / `regex` / `permission_type` / `platform_adapter_type`、`@filter.on_llm_request`、`@filter.on_decorating_result`、`@filter.on_astrbot_loaded` / `on_plugin_loaded`、`@filter.on_plugin_unloaded`。
  - `event.plain_result` / `chain_result` / `set_result` / `send` / `stop_event` / `should_call_llm` / `request_llm`，`context` 的 `get_config` / `send_message` / `register_llm_tool` / `register_task` / `get_using_provider().text_chat()` / `llm_generate` / `get_all_stars` / `reload_star`。
- **`llm_request` 钩子**（原生插件也能用）：调用 LLM 前让插件改写 `system_prompt` / `prompt` / `contexts`，字段与 AstrBot 的 `ProviderRequest` 对齐。
- **管理员配置**：`[plugins.astrbot] admins` 列出视为 AstrBot 管理员的用户 id（控制台始终算管理员），标了「仅管理员」的指令只对他们生效。
- **未转译项如实展示**：`command_group` / `custom_filter` / `after_message_sent` / `on_agent_*` 等不执行也不报错，列在插件卡片的「未转译的处理器」里；`get_db()` / `register_web_api()` / 自定义 Provider / 文转图 / 流式发送调用时抛 `NotImplementedError` 并写明缺哪个 API。

### Changed

- 插件注册表新增 `llm_request` 钩子事件与 `remove_tool`；插件清单新增 `kind`（`native` / `astrbot`），`GET /api/plugins/manage` 与 `edream plugin list` 都会标出 AstrBot 插件。
- WebUI 配置页新增「插件」分组（AstrBot 管理员）。

### 已知限制

- 富媒体组件（图片 / 语音 / 视频 / @ / 回复）转成占位符文本，不发送真实媒体。
- AstrBot 插件自带的 `_conf_schema.json` 配置项没有接入，`Star` 的 `config` 传入空字典。
- AstrBot 插件不支持在线更新（`repo` 是仓库主页而不是发布清单），重新安装即可。
- 平台对象（`event.bot`）、数据库接口、插件自建 Web API 等 AstrBot 运行时能力没有转译。

## [0.4.1] - 2026-12-13

全仓通读审计后的安全与逻辑修复（5 个并行审计 + 逐条复核，630 项测试全绿）。

### Fixed（安全）

- **WebUI 无鉴权 + 无 Host 校验 → DNS rebinding 可跨站读走全部密钥**：新增请求守卫——Host 头只接受 IP 字面量 / localhost / 配置的监听地址（挡 DNS rebinding，局域网用 IP 访问不受影响）；写操作校验 Origin / Referer 同源（挡跨站表单 POST 卸载 / 停用插件）；请求体 64MB 上限。
- **`GET /api/config` 明文回显全部密钥**：密钥字段（`llm.api_key`、`feed.cookie`、QQ secret / token、OneBot access_token、`webui.token`、`mcp.servers[].env` 的值）改为回掩码 `********`；保存时原样提交掩码即保留原值，清空表示清除。
- **改 `webui.token` 后旧 token 长期有效**：鉴权改为每次请求读当前值，改完立即生效（不再标记「需重启」）；比较改用 `secrets.compare_digest`。
- **非回环监听 + 空 token**：WebUI 拒绝启动并给出明确原因；启动器保存配置时同样拒绝。
- **插件 `version` 字段未校验 → 更新时任意目录删除**（`version = "/home/user"` 会被拼进备份路径后 `rmtree`）：清单加白名单，备份目标校验必须落在 `.backup` 内。
- **`state.json` 非原子写入 + 解析 fail-open**：改临时文件 + `os.replace`；内容为 `[]` / `"x"` / `null` 不再让服务起不来，解析失败不再静默清空禁用集。
- **Agent 工作区 `search` 跟随软链接 → 沙箱读越界**：候选路径复检是否在根内，`list_dir` 改 `lstat` 并把软链标成 `symlink`。
- **`workspace_search` 任意正则 → ReDoS 卡死事件循环**（实测 `(a+)+$` 阻塞 10.8 秒）：移除模型可用的正则能力，只保留关键词搜索——Python `re` 没有超时，指数 / 多项式回溯无法靠长度限制兜住。
- **插件下载 SSRF + 内存耗尽**：改流式下载并逐跳校验地址，拒绝内网 / 回环 / 链路本地 / 保留地址；体积超限立刻中断。
- **预览与安装两次下载（TOCTOU）**：WebUI 预览返回 `install_token`，确认安装复用同一份字节，远端无法在两次请求之间换包。
- **插件模块名把 `-` 归一成 `_` → 两个插件共用模块命名空间**：改用不会碰撞的模块名并校验占用。
- **其它**：插件工具名校验并保留 `send_message`；`doc_create_xlsx` 公式注入转文本；MCP stdio 子进程不再继承宿主全部环境变量；`/api/plugins/{name}/{action}` 校验插件名；配置文件落盘收紧到 `0600`；前端支持令牌（sessionStorage + 401 登录框 + 启动器 `#token=`）。

### Fixed（逻辑与 bug）

- **`/api/chat` 会返回其它会话 / 其它平台用户的回复**（跨会话内容泄漏）：改为只处理本次提交的事件，不再复用全局 `run_once()` 拿「本批第一个非沉默决策」。
- **`/api/conversations` 的 `user_id` 过滤对短期会话无效** → 跨用户泄漏：改为按该用户的私聊会话键取历史。
- **QQ 官方 Webhook 签名实现与官方规范三处不符**（端到端不可用）：seed 改为重复拼接截断（原来用 sha256）、头部签名改十六进制解码（原来用 base64）、op=13 改签 `event_ts + plain_token` 并返回扁平响应；官方 DEMO 向量写进测试。顺带加时间戳新鲜度（5 分钟）与事件 id 去重，监听地址改为可配置（默认 `127.0.0.1`，不再硬编码 `0.0.0.0`）。
- **分段回复第 2 段起丢 `msg_id`**（官方平台被动回复必须带，否则只有第一段能送达）：回复目标改为出站结束后统一清理。
- **插件指令与钩子在真实运行里完全失效**：`edream start` 从未调用 `attach_plugin_manager`，`/feed` 等指令与 message / reply 钩子从来没跑过。
- **单个会话出站抛异常会连带丢掉同批次其它会话的全部消息**：出站异常收敛为「未送达」，会话级异常隔离并把消息放回队列。
- **脱敏层「整条丢弃」时仍把未脱敏原文返回给调用方**（fail-closed 被绕过）：改为返回沉默决策。
- **关系打分**：冷却可被并发会话绕过 → 先占位再调 LLM，同一轮同一用户只排一个打分任务；`tier_spec` 对 stranger 档不再抛 KeyError（`/api/relations` 500）；初始分不再被第一次打分打回 50。
- **热更「骗人」**：`core.max_tool_output_chars` 与会话上下文窗口热更后真正生效；`webui.token` 改成立即生效。
- **配置校验被绕过**：bool 冒充 int、NaN / Infinity、巨型数、类型混淆一律拒绝；`dump_config_toml` 的键加引号（不再写出无法解析或结构被改写的配置）；显式 `--config` 路径不存在时报错而不是静默用全默认配置跑起来。
- **WebUI 状态页在平台接入热更后永远显示「未连接」**：保留活列表引用（并修掉 OneBot 类名写错）。
- **`asyncio.wait_for` 在取消竞态里吞掉 `CancelledError`**（定时任务卸载、停机时等待后台任务会永久挂起；Launcher Build 门禁在 Windows 上实测卡死）：全仓 15 处换成 `edream.async_utils.run_with_timeout`（`asyncio.wait` + 显式管理内层任务），取消如实传播；定时任务间隔加 0.05 秒下限，插件写多小的间隔都不会把事件循环跑满。
- **启动器**：
  - 核心下载改为「下载 → sha256 校验 → 解压 → 清单校验」同一回退循环，校验值只从 GitHub 官方来源取，取不到时标记「未校验」并告警；镜像只接受 https。
  - 核心切换失败回滚 + 启动自愈；停止服务改为优雅停机信号文件（Windows 上不再直接 `TerminateProcess`）；exe 目录不可写时回退 `%LOCALAPPDATA%\EDream`；单实例保护；`--selftest` 遇阻断项返回非 0；`core.json` 增加 `launcher_version` 握手。
- **CI**：清理失败记录的分页 bug（删完第 1 页后仍翻页，会把前移补位的那批永久跳过）。

### Changed

- `websockets` 下限抬到 14（`additional_headers` 在 13.x 的 `websockets.connect` 上不存在，表现是无限重连）。
- 前端：对话页历史真正显示（原来恒为「暂无会话记录」）、配置页搜索框不再误标「未保存」、输入法组合期回车不误发、轮询在页面隐藏时暂停、422 错误可读、ba 素材补来源标注。

### 已知限制

- 核心包校验依赖 GitHub 官方发布的 `.sha256` 资产；旧 Release 没有该资产时安装标记「未校验」（带警告，不阻断）。
- 插件权限声明仍是「告知」而非沙箱：插件与主服务同进程，装上即拥有宿主进程权限。
- `workspace_search` 不再支持正则（安全取舍）。

## [0.4.0] - 2026-12-13

### Added（平台接入热重载 + 关于页）

- **平台接入改设置无需重启**：新增 `AdapterSupervisor`——配置热更后按平台停掉被关的、重建参数变了的、启动新开的，停止时摘掉出站通道；`hot_reload` 支持嵌套路径就地写入，`adapters.*` 不再标记「需重启」，WebUI 状态读活列表。
- **启动器「关于」页**：B站主页与 GitHub 仓库一键跳转，并列出作者、许可证与界面素材来源。

### Changed（界面全面蔚蓝档案化）

- **WebUI 管理面板**：
  - 外壳换成 BA 主题（`edream/webui/ba/`，ba-frontend-style v3.3.3，MIT）：白底顶栏 + 左侧渐淡三角拼片、网格场景背景与两层呼吸亮带（单程 1.25 秒、透明度 0.2 ↔ 0.5，只动背景）。
  - 全程序唯一的主标题标志「慕寒忆梦」用系统字体现场绘制（nulla2011/bluearchive-logo 的 Canvas 算法，MIT，不带字体文件）。
  - 主导航从深色侧栏换成底部图标栏（仪表盘 / 对话 / 配置 / 插件 / 日志，`aria-current="page"` 选中）；仪表盘首屏加 30° 斜面入口卡；配置页改成浅青分类侧栏 + 白色选中 + 浅灰内框的设置外壳。
  - 按钮只用青蓝 / 浅蓝 / 白 / 黄四种底色，危险操作用白底红字红描边；表格、徽标、对话气泡、Toast 全部换主题。路由、业务逻辑与接口契约不变。
- **点击光效**：WebUI 接入未修改的 ba-click-fx 1.3.9 原版引擎（MIT，ES 模块，需通过 HTTP 访问）；系统开启「减少动态效果」时自动停用。
- **启动器**：
  - 顶栏（现场绘制的主标题标志 + 服务状态胶囊 + 最近一条消息）、底部图标栏（控制台 / 配置 / 日志 / 核心 / 关于）、场景背景与呼吸亮带。
  - 斜面按钮、斜面标题牌、入口卡用 QPainter 自绘（文字正立，命中区与键盘行为不变，焦点环只在键盘聚焦时出现）；配置页改成浅青分类栏 + 浅灰内框的设置外壳；日志与表单换成浅色主题。
  - 管理面板页铺满窗口（WebUI 自带外壳），工具条保留返回 / 刷新 / 在浏览器打开。
  - 打包：`launcher.spec` 带入 `edream/webui/ba` 与导航图标，新增 `PySide6.QtSvg`。
- **默认人格**：`persona.prompt` 出厂值换成角色卡「忆梦 · 群友腔」prompt.txt 全文（未删减）。

### Fixed

- **启动器核心下载的不是最新版本**：`latest_tag` 依次尝试 GitHub API → releases/latest 重定向 → Atom 订阅，全部失败才退回启动器自带版本；查不到最新版本时状态带错误原因，不再把探测失败显示成「已是最新」。
- **反思任务会截断长人格**：旧上限 6000 字会把角色卡原文截断；现在基础人格原样保留，反思建议只追加在「反思进化记录」区，记录区超过 2000 字时丢最旧的建议。

### 已知限制

- 启动器（Qt）没有系统级「减少动态效果」接口：背景呼吸在窗口不可见时暂停，其余时间照常播放。
- 点击光效只在 WebUI（HTTP）里生效；启动器是原生界面，没有移植粒子层。

## [0.3.2] - 2026-12-13

### Added（分段回复：模型自己决定要不要一次说完）

- **分段回复**：决策引擎给模型内置 `send_message` 工具（`messages` 数组，一条一段）。模型调用它就表示这一轮回复已经发出，工具循环立即结束、同轮其它工具不再执行；不调用就是整条回复。不支持 function calling 的 provider 看不到工具，自动退回整条回复。
- **发送节奏**：`edream/core/segments.py` 按上一段字数算停顿——从 `reply.segment_delay`（默认 0.6s）线性增长到 `reply.segment_delay_max`（默认 1.5s），两者都设 0 即立即连发；逐条投递，中途失败即停。
- **配置**：`[reply]` 新节——`segmented`（默认 true）、`segment_delay`、`segment_delay_max`、`max_segments`（默认 6，超出并入最后一条防刷屏）；全部支持热更，WebUI 配置页新增「回复出站」分组。
- **WebUI 对话页**：`/api/chat` 响应新增 `messages` 数组（`reply` 保留），前端按数组逐条渲染气泡。

### Changed（默认人格）

- **`persona.prompt` 出厂值换成「忆梦 · 群友腔」**（`edream/config/persona_default.py`）：短句、一句一条、直接、嘴硬、爱玩梗；公告腔用于真发广告 / 真做宣传，不是玩梗；被问是不是 AI 时搪塞过去、不承认。风格学自真实群友「耗子药｜贺新春」的 6474 条本人消息，只提炼说话方式，不含任何真实个人信息。
- **跨用户记忆脱敏逐段执行**：分段后每段都是一条独立消息，脱敏按段进行并把结果同步回决策对象，避免控制台路径拿到未脱敏文本。
- **契约**：`GET /api/config` 新增 `reply` 节（契约测试同步更新）。

## [0.3.1] - 2026-12-13

### Changed（设置页重做：WebUI 与启动器都改成能直接读懂的表单）

- **WebUI 配置页重做**：分组导航 + 单分组卡片 + 搜索框（按中文名 / 说明 / 字段名过滤并显示命中数），字段名默认隐藏、可用「显示字段名」开关打开。全部 13 个配置节、每个字段的中文标签 / 说明 / 控件类型 / 取值范围 / 是否需重启改由 `edream/webui/config_schema.json` 数据驱动；`tests/test_webui_config_schema.py` 断言说明表与配置模型逐字段一致，模型新增字段漏登记会直接测试失败。
- **专用编辑器**：`mcp.servers` 列表编辑器（增删服务器、传输方式切换命令 / 端点、参数与环境变量按行编辑）；`feed.keywords` 列表编辑器；`conversation.groups` 逐群隔离三态；未知数组与 null 走 JSON 编辑器原样往返。
- **保存反馈**：按后端热更判定给每个字段标「需重启」；保存结果区分「即时生效 / 需重启」并列出需重启项；数字为空或非整数、列表空项、环境变量格式错误在提交前就地报错；「重新载入」可放弃未保存修改。
- **启动器配置页扩展**：从 10 个字段扩到 43 项 + MCP 服务器列表（语言模型 / 人格 / 长期记忆 / 情绪 / 平台接入 / 文档助手 / MCP 客户端 / 管理面板），每项带中文说明，控件类型与取值范围由 `config_editor.FIELD_SPECS` 统一声明（表单与读写共用一份）。
- **启动器保存前校验**：`save_config` 写盘前跑一遍模型校验，不合法直接报错、不写盘，避免写出服务启动时拒绝加载的配置。

### Fixed

- **旧配置页会写坏配置**：`mcp.servers`（对象数组）在旧页面渲染成 `[object Object]`、`feed.keywords` 被当成普通文本，保存后配置结构损坏；现在分别由专用编辑器按原类型回填。
- **需重启字段静默落盘**：旧页面没有任何「需重启」提示，改了 `agent.*` / `mcp.*` / `adapters.*` 看似生效、实际要重启才生效。

## [0.3.0] - 2026-12-13

### Added（Agent 文档助手 + MCP 客户端 + 插件更新，默认全部关闭）

- **Agent 文档助手**（`[agent] enabled = true` 开启）：模型可调用内置工具完成文档任务——沙箱工作区读写（`workspace_list` / `workspace_read` / `workspace_write` / `workspace_search`）与 Office / PDF 文档的生成与读取（`doc_create_docx` / `doc_read_docx` / `doc_create_xlsx` / `doc_read_xlsx` / `doc_create_pdf` / `doc_read_pdf`）。所有路径限制在 `agent.workspace`（默认 `~/.edream/workspace`）内，`../`、绝对路径、指向外部的软链接一律拒绝；`agent.allow_write = false` 可切成只读。Office / PDF 依赖是可选 extras：`pip install "edream[agent]"`。
- **MCP 客户端**（`[mcp] enabled = true` 开启）：只做客户端，把配置里的 MCP server（`stdio` 子进程 / `sse` / `http`）的工具以 `mcp_<server>_<tool>` 暴露给模型，与插件工具、Agent 内置工具同等；单个 server 连不上只记日志，不影响其余。SDK 是可选 extras：`pip install "edream[mcp]"`。
- **工具路由**：`ToolRouter` 合并插件 / Agent / MCP 三类工具来源（同名先到先得），`agent.max_tool_rounds` 控制单次决策的工具轮数。
- **插件更新与版本比较**：`edream/plugins/version.py` 语义化版本解析与比较；清单可选 `update_url`；`state.json` 记录安装来源 URL；`edream plugin check-update`（只读清单比版本，不执行插件代码）/ `update`（先备份旧版到 `.backup/<名>/<版本>`）/ `rollback`；WebUI 新增 `/api/plugins/{name}/check-update`、`update`、`rollback`。
- **启动器空壳化**：exe 只含 GUI 与配置读写，首次进入从 GitHub Release 下载预打包核心 `edream-core-win64.zip`（Python + edream + 全部依赖），解压到 `runtime/core` 后由它提供服务；内置多个 GitHub 加速镜像并发测速、失败自动回退，镜像列表与「直连优先」可在「核心」页改写。

### Changed

- **启动器依赖瘦身**：就绪探测改用标准库 `urllib`，`launcher.spec` 不再打包 httpx / fastapi / numpy 等运行时依赖（体积大幅下降）；CI 拆成 `build-core`（onedir 核心包 → zip）与 `build-launcher`（空壳 exe）两个任务。
- **配置**：`GET /api/config` 新增 `agent` 与 `mcp` 两节；这两节改动静默落盘、标记为「需重启」（工具集在启动时装配）。`dump_config_toml` 支持数组内联表，`mcp.servers` 可正常往返。
- **CI**：`ci.yml` 安装 `.[dev,agent,mcp]`，Agent 与 MCP 的测试进主门禁。

## [0.2.1] - 2026-12-13

### Fixed

- **同步 handler 在注册时就被拒绝**：此前写 `def` 的 handler 会先阻塞事件循环，再在超时包装里抛类型错；现在 `register_command` / `register_tool` / `on` / `schedule` 统一校验 handler 必须是 `async def`，否则插件加载失败并给出明确原因。
- **工具输出限长 + 可选脱敏**：工具返回内容回喂模型前按 `core.max_tool_output_chars`（默认 2000 字）截断；`core.sanitize_tool_output`（默认关闭）开启后把疑似 QQ/群号与具体时间替换成占位符，避免插件工具绕过回复层的隐私脱敏。
- **CI 清理范围修正**：`cleanup-failed-runs` 此前只清 CI 自己的失败记录，Launcher Build 等其他工作流的失败记录会一直堆积；现在清全仓。

## [0.2.0] - 2026-12-13

### Added（插件系统：可安装 / 可自编写，能力面对齐 AstrBot）

- **插件运行时**：`edream/plugins/` 新增 manifest / context / registry / manager 四件套——目录包（`plugin.toml` + `__init__.py`）与单文件 `.py` 两种形态；清单校验（名字、`api_version`、权限、入口）；注册项按插件命名空间登记与摘除，卸载不残留。
- **能力面**：指令（`/xxx`，命中即短路 LLM）、事件钩子（`message` 可丢弃/直接回复、`reply` 可改写、`start`/`stop`）、**AI 工具（function calling）**、定时任务。
- **agent function calling**：LLM 抽象层新增 `chat_with_tools` / `ToolCall` / `ChatResult`（默认降级为纯文本，mock 无需改动）；OpenAI 兼容 provider 解析 `tool_calls`；决策引擎内置工具循环（默认最多 3 轮），工具结果回喂模型。
- **安装与管理**：WebUI 插件页升级为管理页（上传 `.zip`/`.py` 或填直链 URL → 预览权限 → 确认安装；启用/停用/重载/卸载）；新增 `/api/plugins/manage`、`/api/plugins/inspect`、`/api/plugins/install`、`/api/plugins/{name}/{action}`；CLI `edream plugin list|install|remove|enable|disable|new`（只做文件与状态操作，不执行插件代码）。
- **隔离与兜底**：指令/工具/钩子全部包超时（默认 15s）与异常捕获，单个插件失败不影响主服务；加载失败在 WebUI 与启动日志里可见。
- **内置插件迁移**：`feed_video` 改用新接口注册（`/feed` 指令 + 定时投喂），成为新接口的活样本；WebUI 插件页的「立即投喂」按钮下线，改用 `/feed` 指令或 `edream feed`。
- **文档**：`docs/PLUGIN-SPEC.md` 插件作者手册。

### Fixed（Windows 启动器：启动服务后管理面板进不去）

- **根因**：启动器从不启用 WebUI。`webui.enabled` 默认 `false`，启动器的配置视图没有该开关，`save_config` 写出的配置恒为 `false`；README 宣称的「首次运行自动生成 `edream.toml`」此前并无实现。服务照常运行但端口不监听，状态卡却仍显示面板地址，浏览器表现为「无法连接到 127.0.0.1:6185」。
- **修复**：新增 `ensure_webui_enabled()`——启动服务前自举缺失配置、只翻 `webui.enabled` 开关（其余字段含未知字段原样保留，已为 `true` 时不写盘）；`save_config` 由启动器托管恒写 `enabled = true`；`_start_service` 在拉起子进程前调用，并在状态栏提示已自动启用。
- **验证**：247 项测试全绿（新增 5 项）；启动器 offscreen 真实实例化 + 真实启动路径端到端（无配置 → 自动生成 → 就绪探测 200 → 面板 `ready`）；Linux 同构 PyInstaller 包自检、headless 服务、`/api/status` 与 `/webui/` 均 200，并确认修复代码已进包。

### Added（M5-Launcher）

- **Windows 桌面启动器**：对齐 AstrBot 桌面端形态——原生启动首页（一键启停 + 状态 + 日志预览）+「打开管理面板」在窗口内嵌 WebView 加载现有 WebUI（非外部浏览器）。PySide6 + QtWebEngine 实现，双击 exe 即用、内置 Python 运行时。
- **启动器核心**：服务子进程托管（启停/崩溃态/退出码）、线程安全环形日志缓冲、HTTP 就绪探测、配置深合并编辑、开机自启（Windows 注册表，跨平台降级）、系统托盘。
- **打包与分发**：PyInstaller onefile（`launcher.spec`，带入 QtWebEngine 资源与 WebUI），`.github/workflows/launcher.yml` 在 tag push 时用 windows-latest 构建、冒烟自检并附 `edream-launcher.exe` 到 Release；锁定 PySide6==6.8.3 / pyinstaller==6.11.1 防 WebView 白屏。

### Added（M4）

- **配置热更新**：WebUI `PUT /api/config` 实时生效——人格、记忆、情绪、关系、主动回复参数等值类字段在线更新（响应 `reloaded` 列出）；连接类字段（LLM 端点、数据库路径、WebUI 端口、平台 adapter）落盘后提示"重启后生效"（响应 `restart_required` 列出）。校验失败时内存对象零污染。
- **B站投喂 WBI 签名**：实现完整 WBI 签名算法（nav 密钥获取 + 混淆表置换 + 参数排序签名），修复热门/搜索接口被 -352 风控拦截的问题；密钥缓存 12 小时自动刷新。
- **B站 Cookie 支持**：`[plugins.feed_video]` 新增 `cookie` 字段，配置 SESSDATA 后以登录态请求；未配置保持游客模式。
- **发布工程**：新增 CONTRIBUTING.md 与本变更日志。

### Added（M3）

- **对话隔离**：会话按 `private:{uid}` / `group:{gid}` / `group:{gid}:{uid}` 三态分片，决策按会话分组互不串线；群聊可按群配置隔离开关与共享上下文窗口。
- **全局长期记忆**：新增 `search_global` 全局召回（原按用户检索语义保留），每条记忆带来源身份标注，忆梦能分清"谁是谁"。
- **好感与信任系统**：双维度各 0-100 分，LLM 评估 + 规则兜底（增量限幅 ±5，防刷分）；综合分映射陌生/熟悉/亲近/挚友四档，控制忆梦"愿意聊起别人多少事"。
- **隐私脱敏**：提及他人经历前 LLM 改写去标识 + 硬规则二次扫描（昵称/QQ号/群号/时间地点），疑似残留整条丢弃（fail-closed）；本人记忆零脱敏。
- **主动回复引擎**：静默计时 + 分段间隔（陌生 <40 分不主动 / 熟悉 8h / 亲近 3h / 挚友 1h）+ 免打扰时段 + 无回应退避 + 群聊更保守，与视频投喂统一节流防撞车。
- **WebUI**：配置页新增对话/关系/主动三组字段；仪表盘新增关系分数卡片与主动状态表格；对话页展示关系档位。

### Added（M2）

- **反思任务**：定时蒸馏近期记忆 → 人格微调 → SQLite 持久化，重启恢复；LLM 失败静默降级。
- **视频投喂插件**：B站公开 API + 兴趣画像打分 + (bvid, user) 推送去重 + 频率控制；CLI `edream feed`。
- **WebUI 管理面板 v1**：AstrBot 风格（深色侧边栏 + 蓝主色 + 白卡片），仪表盘/对话/配置/插件/日志五视图，原生 HTML/CSS/JS 零构建。
- **WebUI API**：状态 / 仪表盘 / 配置 / 日志 / 会话 / 对话 / 插件七组端点，127.0.0.1 绑定 + 可选 token 鉴权。

### Added（M1）

- **三层记忆**：SQLite 长期向量记忆（可插拔嵌入器：本地哈希离线 / OpenAI 兼容）+ 用户画像库 + 反思任务骨架。
- **情绪引擎 v1**：规则打分 + 可选 LLM 兜底，情绪标签注入回复指引。
- **QQ 双轨 adapter**：官方开放平台 Bot（Webhook + Ed25519 验签）与 OneBot v11 反向 WebSocket（断线退避重连），默认关闭，配置启用。
- **CLI** `edream start`：启动全部启用 adapter + 大脑心跳，优雅退出。

### Added（M0）

- **Agent Core**：注意力队列 + 心跳调度 + 决策引擎（reply / defer / silence / proactive），LLM 异常静默降级不崩心跳。
- **LLM 抽象层**：provider 可插拔（mock 离线 / OpenAI 兼容），端侧与云端同构。
- **配置系统**：TOML 加载，全字段默认值 + 严格校验。
- **CLI** `edream chat` / `edream version`。
- **CI**：测试 → Tag 自动 Release；成功时自动清理历史失败工作流记录。

[Unreleased]: https://github.com/bilibiliHaoziyao/edream-bot/compare/v0.5.0...HEAD
[launcher-v1.0.0.5]: https://github.com/bilibiliHaoziyao/edream-bot/releases/tag/launcher-v1.0.0.5
[launcher-v1.0.0.4]: https://github.com/bilibiliHaoziyao/edream-bot/releases/tag/launcher-v1.0.0.4
[launcher-v1.0.0.3]: https://github.com/bilibiliHaoziyao/edream-bot/releases/tag/launcher-v1.0.0.3
[launcher-v1.0.0.2]: https://github.com/bilibiliHaoziyao/edream-bot/releases/tag/launcher-v1.0.0.2
[launcher-v1.0.0.1]: https://github.com/bilibiliHaoziyao/edream-bot/releases/tag/launcher-v1.0.0.1
[0.5.0]: https://github.com/bilibiliHaoziyao/edream-bot/compare/v0.4.7...v0.5.0
[0.4.7]: https://github.com/bilibiliHaoziyao/edream-bot/compare/v0.4.6...v0.4.7
[0.4.6]: https://github.com/bilibiliHaoziyao/edream-bot/compare/v0.4.5...v0.4.6
[0.4.5]: https://github.com/bilibiliHaoziyao/edream-bot/compare/v0.4.4...v0.4.5
[0.4.4]: https://github.com/bilibiliHaoziyao/edream-bot/compare/v0.4.2...v0.4.4
[0.4.2]: https://github.com/bilibiliHaoziyao/edream-bot/compare/v0.4.1...v0.4.2
[0.4.1]: https://github.com/bilibiliHaoziyao/edream-bot/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/bilibiliHaoziyao/edream-bot/compare/v0.3.2...v0.4.0
[0.3.2]: https://github.com/bilibiliHaoziyao/edream-bot/compare/v0.3.1...v0.3.2
[0.3.1]: https://github.com/bilibiliHaoziyao/edream-bot/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/bilibiliHaoziyao/edream-bot/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/bilibiliHaoziyao/edream-bot/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/bilibiliHaoziyao/edream-bot/compare/v0.1.0...v0.2.0
