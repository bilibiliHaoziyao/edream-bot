# 更新日志

本项目的所有重要变更都会记录在此文件中。
格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [Unreleased]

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

[Unreleased]: https://github.com/bilibiliHaoziyao/edream-bot/compare/v0.2.1...HEAD
[0.2.1]: https://github.com/bilibiliHaoziyao/edream-bot/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/bilibiliHaoziyao/edream-bot/compare/v0.1.0...v0.2.0
