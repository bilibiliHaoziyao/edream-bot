# 启动器实施 Spec — 慕寒忆梦 Windows Desktop Launcher v0.1

> 日期：2026-12-12　状态：实施契约（前后端据此并行开发）
> 目标：一个可双击的自包含 Windows 桌面启动器，管理 edream 服务；GUI 风格对齐 AstrBot Launcher。
> 硬约束：Linux 沙箱不能交叉编译 Windows exe——exe 由 GitHub Actions `windows-latest` 构建并附到 Release。

## 0. 目录与边界

```
edream/                        # 仓库根
├── launcher/                  # 启动器子系统（唯一新增顶层目录）
│   ├── __init__.py
│   ├── main.py                # 入口：GUI 模式 / --headless-serve 隐藏服务模式
│   ├── core/                  # 后端领地（贝洛奇）
│   │   ├── __init__.py
│   │   ├── config_editor.py   # 读写 edream.toml（复用 edream.config.toml_writer）
│   │   ├── process.py         # 子进程管理：启动/停止/状态/退出码
│   │   ├── log_buffer.py      # 线程安全环形日志缓冲
│   │   ├── readiness.py       # 服务就绪探测（轮询 /api/status）
│   │   ├── autostart.py       # 开机自启（Windows 注册表 Run，跨平台 no-op 降级）
│   │   └── paths.py           # 路径解析（bundle 模式 sys._MEIPASS / 源码模式）
│   ├── gui/                   # 前端领地（贾思敏）
│   │   ├── __init__.py
│   │   ├── main_window.py     # QMainWindow：侧栏导航 + 堆叠页面 + 托盘
│   │   ├── style.py           # QSS 样式（AstrBot 风格：深色侧栏 + 蓝主色）
│   │   └── widgets.py         # 可复用小部件（状态卡/日志视图/配置表单）
│   ├── requirements.txt       # PySide6>=6.6, pyinstaller>=6.0（仅启动器用，不进主依赖）
│   └── launcher.spec          # PyInstaller 配置（主理人写）
├── .github/workflows/launcher.yml  # Windows 构建（主理人写）
└── tests/test_launcher_*.py   # core 单测（GUI 逻辑抽纯函数可测）
```

**依赖方向**：`gui → core → edream.config`；core 不许 import gui；edream 主包不许 import launcher（启动器是可选子系统，打包时才带入）。

## 1. 运行模式（关键设计）

单个 exe 双模式，靠命令行参数区分：

| 模式 | 命令 | 行为 |
|---|---|---|
| GUI（默认） | `edream-launcher.exe` | 显示窗口，管理子进程 |
| 隐藏服务 | `edream-launcher.exe --headless-serve [--config PATH]` | 无 GUI，直接 `asyncio.run(run_start(...))` 跑 edream 服务，stdout 输出日志供父进程捕获 |

GUI 启动子进程用 `subprocess.Popen([sys.executable, "--headless-serve", ...])`——PyInstaller onefile 下 `sys.executable` 是 exe 自身，源码模式下是 python 解释器（此时命令为 `[sys.executable, "-m", "launcher.main", "--headless-serve", ...]`），用 `paths.is_bundled()` 判定并以 `paths.serve_argv()` 统一生成。

**进程生命周期**：GUI 退出时 stop() 子进程（terminate → 等待 → kill），不留孤儿。子进程崩溃时状态栏变红 + 日志留最后 100 行。

## 2. Core 契约（贝洛奇实现，逐字签名）

### 2.1 `paths.py`
```python
def is_bundled() -> bool: ...          # getattr(sys, "frozen", False) or hasattr(sys, "_MEIPASS")
def app_dir() -> Path: ...             # bundle: exe 所在目录；源码: 仓库根（launcher 的父目录）
def config_path() -> Path: ...         # 默认 app_dir()/"edream.toml"；源码模式同
def serve_argv(config: Path) -> list[str]: ...  # 见 §1
```

### 2.2 `config_editor.py`
```python
@dataclass
class ConfigView:
    provider: str
    base_url: str
    api_key: str
    model: str
    persona_name: str
    webui_host: str
    webui_port: int
    webui_token: str
    qq_official_enabled: bool
    qq_onebot_enabled: bool
def load_config(path: Path) -> ConfigView: ...          # 用 AppConfig.load 或 tomllib 直接读，字段缺失给默认
def save_config(path: Path, view: ConfigView) -> None:  # 复用 edream.config.toml_writer 序列化，保留未展示字段（深合并）
def webui_url(view: ConfigView) -> str: ...             # http://{host}:{port}/webui/（host=0.0.0.0 时用 127.0.0.1）
```
**安全**：api_key/token 存明文到 edream.toml（与现有配置一致）；GUI 输入框用密码模式，不回显。

### 2.3 `process.py`
```python
class ServiceProcess:
    def start(self, config: Path) -> None: ...   # 已运行则抛 RuntimeError
    def stop(self, timeout: float = 8.0) -> None:  # terminate→等待→kill
    @property
    def running(self) -> bool: ...
    @property
    def returncode(self) -> int | None: ...
    def pid(self) -> int | None: ...
```
stdout/stderr 合并流由 `log_buffer.attach(process)` 消费（见 2.4）。

### 2.4 `log_buffer.py`
```python
class LogBuffer:
    def __init__(self, maxlen: int = 2000) -> None: ...
    def attach(self, proc: subprocess.Popen) -> None:  # 起 daemon 线程逐行读，带 ANSI 去除
    def lines(self, tail: int = 200) -> list[str]: ...
    def subscribe(self, cb: Callable[[str], None]) -> None: ...  # 新行回调（GUI 自动滚动）
```
线程安全（Lock）；日志只记 edream 自己输出的内容（无额外隐私处理）。

### 2.5 `readiness.py`
```python
def wait_ready(port: int, token: str, timeout: float = 30.0, poll: float = 0.5) -> bool:
    # 轮询 GET /api/status（带 Bearer token 若配），200 即就绪；超时 False；不抛异常
```

### 2.6 `autostart.py`
```python
class Autostart:
    def is_enabled(self) -> bool: ...
    def enable(self) -> None: ...     # Windows: winreg HKCU\...\Run 写入 exe 路径；其他平台 no-op
    def disable(self) -> None: ...
```
**Windows 注册表**用标准库 `winreg`（Linux 上 import 失败时降级 no-op，测试可 mock）。

## 3. GUI 契约（贾思敏实现，逐字引用 core）

> **v0.1.1 方向修正（用户 2026-12-12 拍板）**：对齐 AstrBot 桌面端真实形态——**原生启动首页 + WebView 面板入口的套壳**，不是手搓三页原生管理界面。启动器窗口默认显示原生首页（启停/状态），点「打开管理面板」后在**同一窗口内**用 `QWebEngineView` 内嵌加载现有 WebUI（`edream/webui`），不跳外部浏览器、不重写 WebUI 界面。理由：复用已有 AstrBot 风格 WebUI 五视图，界面零重写，且 PySide6 + PyInstaller + Windows CI 能出货（Tauri 沙箱无法构建 exe）。

PySide6（`PySide6.QtWidgets/QtCore/QtGui/QtWebEngineWidgets`）。窗口 1100×720 最小 900×600。

**布局**（原生首页 + 内嵌面板，AstrBot Launcher 风格）：
- 左侧深色侧栏（宽 180，#1b2735）：顶部品牌「慕寒忆梦 · 启动器」+ 导航（控制台 / 配置 / 日志）；底部服务状态圆点（绿=运行/灰=停止/红=崩溃）
- 右侧浅色内容区（#f5f7fa），QStackedWidget 多页：
  1. **控制台（默认原生首页）**：大号「启动服务」/「停止服务」按钮（互斥启用）+ 状态卡（服务状态 / 版本 0.2.1 / 端口 / WebUI 地址）+ **「打开管理面板」按钮**（先 `readiness.wait_ready(port, token)`；就绪则把**管理面板页置顶**并 `QWebEngineView.load(QUrl(webui_url(view)))`；超时则状态栏红字提示「服务未就绪，请检查日志」）+ 实时日志尾部预览
  2. **管理面板（WebView 套壳页）**：整页一个 `QWebEngineView` 加载 WebUI；页顶细工具条：返回控制台 / 刷新 / 在浏览器打开（可选）；服务停止时该页显示提示遮罩，避免空白 WebView
  3. **配置**：ConfigView 全字段表单（api_key/token 用 QLineEdit.Password），分组（LLM / 服务 / 人格 / QQ），保存按钮调 save_config + toast；保存后若服务运行中提示"重启服务生效"
  4. **日志**：只读 QTextEdit 显示全部 LogBuffer.lines(2000)，自动滚动开关 + 清空按钮（只清视图不清 buffer）
- **系统托盘**：QSystemTrayIcon（图标用 Qt 绘制的简洁 SVG/内置图标，禁 emoji），菜单：显示/隐藏、启动/停止、打开管理面板、退出；关闭窗口 = 最小化到托盘（首次提示）
- 所有状态切换用 QTimer 轮询（500ms）刷新按钮/圆点，不阻塞 GUI 线程；`LogBuffer.subscribe` 回调追加日志（Qt.QueuedConnection 保证线程安全）
- **WebView 注意**：QWebEngineView 需在 QApplication 创建后实例化；加载失败/服务崩溃时显示原生错误提示而非白屏；`webui_url` 带 token 时按需拼 query（若前端需 token，按现有 WebUI 鉴权约定处理）
- **禁 emoji 图标**，图标用 QStyle 标准图标或内联 SVG；文案全中文真实；QSS 用变量化色板（在 style.py 集中定义常量）

## 4. 打包（主理人写）

`launcher/launcher.spec`：PyInstaller onefile，`--name edream-launcher`，hiddenimports 覆盖 PySide6 插件平台、**PySide6.QtWebEngineWidgets / QtWebEngineCore**（QtWebEngine 资源目录 resources 必须带入，否则 WebView 白屏）、uvicorn、cryptography、numpy、httpx、websockets；把 `edream/` 包与 `edream/webui/` 静态资源作为数据带入；输出 `dist/edream-launcher.exe`。注意 QtWebEngine 不可与 `PyQt5` 混装；Windows onefile 首次启动解压大体积属正常。

`.github/workflows/launcher.yml`：
- 触发：`push tags: v*` + `workflow_dispatch`（可指定 tag，默认 v0.2.1）
- `runs-on: windows-latest` → setup-python 3.11 → pip install -e . + launcher/requirements.txt + pyinstaller → pyinstaller launcher/launcher.spec → `softprops/action-gh-release@v2` 附带 exe 到目标 tag
- 上传 artifact 便于失败排查

## 5. 测试（可离线验证部分）

- config：load/save 往返、缺字段默认、深合并保留未知字段、webui_url 的 0.0.0.0→127.0.0.1
- process：用 `sys.executable -c "print(...);sleep"` 模拟，start/stop/running/returncode；崩溃态
- log_buffer：多线程写入 1000 行不丢行、tail 截取、ANSI 去除
- readiness：mock httpx 200/超时
- autostart：mock winreg，enable/disable/is_enabled
- paths：bundle 判定与 serve_argv 两模式
- GUI 纯函数（若抽离）：颜色常量、状态文案映射

## 6. 交付验收

- Linux：core 单测全绿（GUI 无法真实渲染，明确标注未验证项）
- Windows CI：workflow 跑通、Release 出现 `edream-launcher.exe`（可下载）
- 文档：README 增启动器章节（下载/使用/自启、取消自启、卸载）

---

# 0.3.0 补充：启动器空壳化（Shell + Core）

> 日期：2026-12-13　状态：已实施
> 目标：exe 只做「下载 → 解压 → 启动」，服务代码与依赖全部来自 GitHub Release 上的核心包；中国用户走镜像。

## 1. 为什么要空壳

旧版把 Python + edream + 全部依赖打进 exe：体积约 205MB，任何一次依赖或服务代码改动都要重发整个 exe。空壳化之后：

- exe 只含 GUI（PySide6 + QtWebEngine）与 `edream.config`（读写 `edream.toml`，纯标准库）；
- 服务由 `edream-core-win64.zip` 提供：CI 用 PyInstaller onedir 打出 `edream/edream.exe`（含 Agent / MCP 可选依赖），连同 `core.json` 一起压缩附到 Release；
- 启动器下载、解压到 `runtime/core`，之后直接 `edream.exe start --config ...`；
- 更新核心 = 换一份 zip，启动器本体不用重装。

## 2. 目录约定

```
<exe 同目录>/
├── edream-launcher.exe
├── edream.toml                 # 服务配置（首次启动服务时自举）
└── runtime/
    ├── settings.json           # 镜像列表 / 直连优先 / 自动检查更新
    ├── core/                   # 核心包解压目录（edream.exe、_internal/、core.json）
    └── core.zip                # 下载中转（装完即删）
```

## 3. 下载策略

1. 目标地址：`https://github.com/bilibiliHaoziyao/edream-bot/releases/download/<tag>/edream-core-win64.zip`。
2. tag 来源：GitHub API `releases/latest`；查不到（离线 / 被墙）时退回启动器自带版本 `v{APP_VERSION}`，保证「至少能装上自己这一版」。
3. 候选地址 = 各镜像前缀 + 原始链接（`直连优先` 开关决定直连排第一还是最后）。
4. 并发测速（只取前 1KB）→ 按延迟排序 → 逐个流式下载，失败自动换下一个；全部失败才报错。
5. 解压到 `runtime/core.new`（拒绝绝对路径、`..` 与越界路径，限制总大小）→ 读 `core.json` 校验 → 原子切换：`core` → `core.old`，`core.new` → `core`；切换失败把旧核心放回去，绝不留空目录。

内置镜像前缀（可在「核心」页改写）：`gh-proxy.com`、`ghfast.top`、`gh.llkk.cc`、`github.moeyy.xyz`、`ghproxy.net`。

## 4. Core 契约（新增）

```python
# launcher/core/settings.py
@dataclass
class LauncherSettings:
    mirrors: list[str]; direct_first: bool; auto_update: bool
    def normalize(self) -> "LauncherSettings": ...
    @classmethod
    def load(cls, path: Path) -> "LauncherSettings": ...
    def save(self, path: Path) -> None: ...

# launcher/core/downloader.py（只用标准库）
def candidate_urls(asset_url: str, mirrors: Sequence[str], *, direct_first: bool = False) -> list[str]: ...
def probe(url: str, timeout: float = 6.0) -> float | None: ...
def rank_urls(urls: Iterable[str], timeout: float = 6.0) -> list[str]: ...
def download(url: str, dest: Path, *, progress=None, timeout: float = 60.0) -> int: ...
def download_with_fallback(urls: Sequence[str], dest: Path, *, progress=None, timeout: float = 60.0) -> tuple[str, int]: ...

# launcher/core/bootstrap.py
class CoreManager:
    def is_ready(self) -> bool: ...
    def installed_version(self) -> str: ...
    def status(self, *, check_remote: bool = False) -> CoreStatus: ...
    def install(self, *, tag: str = "", progress=None, report=None) -> dict: ...
    def uninstall(self) -> None: ...
```

`paths.py` 相应扩展：`runtime_dir()` / `core_dir()` / `core_manifest_path()` / `core_exe()` / `settings_path()` / `core_ready()`；`serve_argv()` 在 bundle 模式下改为 `[core_exe, "start", "--config", ...]`，源码模式保持 `python -m launcher.main --headless-serve`。就绪探测改用标准库 `urllib`，启动器不再依赖 httpx。

## 5. GUI

新增「核心」页：核心状态与版本、下载 / 更新 / 检查更新按钮、下载进度条与提示、镜像列表编辑器、「优先直连 GitHub」「启动时自动检查核心更新」开关。核心未就绪时控制台的「启动服务」置灰并引导到「核心」页；核心下载与检查都在 `QThread` 里跑，不阻塞界面。

## 6. CI

`launcher.yml` 拆成两个 job：

- `build-core`：装 `.[dev,agent,mcp]` → 全量测试门禁 → `pyinstaller launcher/core.spec`（onedir）→ 写 `core.json` → `edream.exe version` / `plugin list` 冒烟 → `Compress-Archive` 成 `edream-core-win64.zip` → 附到 Release。
- `build-launcher`：只装 `launcher/requirements.txt` + pytest → 启动器单测 + offscreen GUI 冒烟 → `pyinstaller launcher/launcher.spec` → `--selftest` → 附 exe 到 Release。
