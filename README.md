# 慕寒忆梦（EDream）

> MuHan Studio 年度巨献 · 全面开源 · 主动式跨平台 AI 陪伴伙伴

你想拥有一个 24 小时随时在线、跨平台陪伴的朋友吗？
能陪你打游戏（Beta），能陪你聊天，能主动给你投喂大份视频；懂你的情绪，会主动回复，拥有长期记忆，还能自我进化。

**我们将打破传统 AI 一问一答的对话模式，让 AI 能停下来，看看你的消息。**

## 当前状态：核心 0.5.0 / 启动器 1.0.0.7 — 启动卡点定位版（每步落盘 + 看门狗抓主线程栈，`%TEMP%\edream-startup.log`）；1.0.0.6 的 10 项整批修复；启动流程窗口；忆梦图标（详见 [CHANGELOG](CHANGELOG.md)）✅

| 里程碑 | 内容 | 状态 |
|---|---|---|
| M0 | Agent Core：注意力队列 + 心跳调度 + 决策引擎 + LLM 抽象层 + 配置系统 + CLI | ✅ |
| M1 | 三层记忆 + 情绪引擎 + QQ 双轨接入（官方 Bot 主线 / OneBot 扩展轨） | ✅ |
| M2 | 自我进化（反思任务）+ B站视频投喂 + WebUI 管理面板（0.4.0 起为蔚蓝档案风格） | ✅ |
| M3 | 对话隔离（私聊/群共享/群内隔离）+ 好感信任关系系统 + 主动回复引擎 | ✅ |
| M4 | 配置热更新（WebUI 在线改，区分热更/需重启）+ B站投喂 WBI 签名 + 发布工程 | ✅ |
| M5 | 插件系统（可安装 / 可自编写 / 可更新回滚）✅；Agent 文档助手 ✅；MCP 客户端 ✅ | ✅ |
| M6 | 微信 / 企业微信 / 抖音 / B站 接入（0.4.6）✅；游戏陪玩（Beta）、插件市场 | ⏳ |

## 快速开始

```bash
# 安装（开发模式）
pip install -e ".[dev]"

# 想要 Agent 文档助手 / MCP 客户端时，带上可选依赖
pip install -e ".[agent,mcp]"

# 离线体验（无需任何 API Key）
edream chat

# 接入任意 OpenAI 兼容 API（云端 / Ollama / llama.cpp / vLLM 均可）
edream chat --provider openai_compat --base-url http://127.0.0.1:11434/v1 --model qwen3

# 服务模式：启动所有启用的平台 adapter + 大脑心跳（M1）
edream start -c edream.toml
```

### 配置文件（可选）

`edream.toml`（当前目录）或 `~/.edream/edream.toml`：

```toml
[llm]
provider = "openai_compat"        # mock / openai_compat（旧字段：当前服务的镜像）
base_url = "http://127.0.0.1:11434/v1"
api_key = ""
model = "qwen3"
temperature = 0.8
# 0.4.6 起模型服务是「添加式」的：在面板「设置 → 模型服务」里添加多个服务并一键切换。
# 也可以直接写：
# active = "ollama"               # 当前使用的服务 id
# [[llm.providers]]
# id = "ollama"
# type = "openai_compat"
# base_url = "http://127.0.0.1:11434/v1"
# model = "qwen3"

[core]
heartbeat_interval = 30.0         # 心跳间隔（秒）：忆梦"停下来看消息"的节奏
attention_queue_maxsize = 256
decision_batch_size = 16
short_term_window = 20

[reply]                            # 分段回复（0.3.2）
segmented = true                   # 允许模型用 send_message 把一次回复拆成多条依次发
segment_delay = 0.6                # 段与段之间的基础停顿（秒），按上一段字数递增
segment_delay_max = 1.5            # 单次停顿上限（秒）；都设 0 即立即连发
max_segments = 6                   # 单轮最多发几条，超出的并入最后一条

[persona]
name = "忆梦"
prompt = "你是忆梦，一个混在群里的群友……"   # 不写这一行就用内置默认人格

[memory]
enabled = true                    # 长期记忆（SQLite 落盘）
top_k = 3                         # 决策时注入的相关记忆条数
db_path = "~/.edream/memory.db"
embedder = "hashing"              # hashing（本地离线）/ openai（OpenAI 兼容 /embeddings）

[emotion]
enabled = true                    # 情绪感知：情绪标签注入回复指引
llm_fallback = false              # 规则命中强度超阈值时是否交 LLM 精判

[wake]                            # 唤醒门控（0.4.5）
enabled = true                    # 只有被唤醒的消息才交给模型判断；false = 每条消息都判断
words = []                        # 额外唤醒词：句首出现即唤醒，如 ["忆梦"]
private_always = true             # 私聊一律唤醒（群里才需要点名）

[admin]                           # 管理员（0.4.5）：能执行敏感指令的用户 id
users = []                        # OneBot 填 QQ 号，官方机器人填 openid；面板对话与 CLI 始终是管理员

# 平台接入（0.4.6）：添加式实例，在面板「设置 → 平台接入」里添加 / 编辑；也可以直接写
# [[adapters.instances]]
# id = "qq"                       # 实例 id：消息的路由键，添加后不能改
# type = "qq_onebot"              # 平台类型：qq_official / qq_onebot / wechat_ilink / wecom / douyin / bilibili
# name = "我的 QQ"
# enabled = true
# [adapters.instances.config]     # 各平台自己的参数，面板会按平台类型生成表单
# ws_url = "ws://127.0.0.1:3001"

[agent]                          # Agent 文档助手（默认关闭）
enabled = false
workspace = "~/.edream/workspace"  # 沙箱工作区：所有文件操作限制在此目录内
allow_write = true               # false 则只能读与搜索
max_tool_rounds = 8

[mcp]                            # MCP 客户端（默认关闭）
enabled = false
tool_timeout = 60.0
# servers = [{ name = "files", transport = "stdio", command = "npx", args = ["-y", "@modelcontextprotocol/server-filesystem", "."] }]
# servers = [{ name = "remote", transport = "sse", url = "https://example.com/sse" }]
```

## 架构

```
消息 → 注意力队列 → 心跳唤醒 → 决策引擎（回/不回/何时回，按会话分组）→ 脱敏 → 回复分发 → 会话记忆
         ↑ 平台 adapter（QQ 双轨）         ↑ 情绪感知 · 全局长期记忆（带来源身份）
                                          ↑ 关系引擎（好感/信任 → 开放档位）
                                          ↑ 主动回复引擎（静默计时 → 分段间隔 → 三道闸门）
```

- **注意力队列**：消息不直接触发回复，先进队列排队等待"被看见"。
- **唤醒门控（0.4.5）**：群里只有 @ 他、句首 `/`、句首唤醒词的消息会让忆梦开口；其余消息只进短期上下文（被唤醒时看得见前情），不调模型、不写长期记忆、不动关系分。主动回复引擎不受影响，照常"自己醒来"。
- **心跳调度器**：可配置间隔唤醒大脑，是"让 AI 停下来看看你的消息"的落点。
- **决策引擎**：立即回复 / 延迟 / 沉默 / 主动开口四动作，LLM 异常静默降级；消息按会话键分组（`private:{uid}` / `group:{gid}` / `group:{gid}:{uid}`），互不串线。
- **长期记忆**：SQLite 落盘 + 可插拔向量嵌入（本地哈希 / OpenAI 兼容 /embeddings）；检索为全局召回，每条记忆带来源身份（QQ号+昵称），忆梦能"分清谁是谁"。
- **情绪引擎**：关键词规则打分（开心/难过/愤怒/焦虑/求助/中性），命中强度超阈值可选 LLM 兜底精判，情绪标签自动注入回复指引（如"先关怀再解决问题"）。
- **关系系统（M3）**：好感 / 信任双维度各 0-100 分（LLM 评估 + 规则兜底），30/60/85 分四档（陌生/熟悉/亲近/挚友）——分数越高，忆梦越愿意聊起别人的事（隐私脱敏后），分数越低越守口如瓶。
- **隐私脱敏（M3）**：提及他人经历前先 LLM 改写去标识，再硬规则二次扫描（昵称/QQ号/群号/时间地点），疑似残留整条丢弃——宁可少说，不可泄露。
- **主动回复（M3）**：用户静默后按关系档位主动搭话（<40 分不主动 / 8h / 3h / 1h），免打扰时段 + 无回应退避 + 群聊更保守三道闸门，与视频投喂统一节流。
- **平台接入（0.4.6 添加式）**：每种平台是一个「类型」（配置字段表 + 工厂），用户添加任意多个「实例」；添加 / 修改 / 停用 / 删除都即时生效。内置 QQ 官方 Bot、OneBot v11、微信个人号（官方 ClawBot）、企业微信智能机器人、抖音私信、哔哩哔哩私信；插件可以用 `ctx.register_adapter` 注册自己的平台。
- **视频投喂（M2）**：B站公开 API + WBI 签名（M4），按用户兴趣画像打分，(bvid, user) 去重，频率控制。
- **配置热更新（M4）**：WebUI 改配置实时生效（人格 / 记忆 / 情绪 / 关系 / 主动参数），涉及连接与端点的字段明确提示"重启后生效"。
- **模型服务（0.4.6 添加式）**：内置 19 个预设（OpenAI / DeepSeek / 硅基流动 / Kimi / 百炼 / 火山方舟 / Anthropic / Gemini / Ollama / vLLM …），填好密钥就能拉模型列表、测试连通、一键设为当前；切换即时生效，所有组件一起跟着换。
- **自我进化（M2）**：定时反思任务蒸馏近期记忆 → 人格微调 → 持久化，重启恢复。

## QQ 接入说明（M1）

忆梦的 QQ 接入采用 **双轨制**：

| 轨道 | 说明 |
|---|---|
| QQ 官方开放平台 Bot | 合规主线，永续稳定；@触发 + 限流，主动能力降级 |
| OneBot v11 | 协议端由用户自备（Lagrange / LLOneBot 等），全自由度；**逆向协议风险自担** |

**忆梦自身不分发任何 QQ 协议端程序。** 0.4.6 起这两个轨道与微信、企业微信、抖音、B站一起在面板「设置 → 平台接入」里添加，见上文「平台接入」。

## 插件系统（0.2.0）

用户可以自己安装、自己编写插件，能力面对齐 AstrBot：

| 能力 | 说明 |
|---|---|
| 指令 | `/指令 参数` 直接执行，不进 LLM；被点名后（@ 他 / 唤醒词）可以省略斜杠；可标成仅管理员（0.4.5） |
| AI 工具 | 模型自主调用（function calling） |
| 事件钩子 | `message` / `reply` / `start` / `stop` / `llm_request`（0.4.2，调用 LLM 前改写请求） |
| 定时任务 | 按秒间隔在后台运行 |

- **安装**：WebUI 插件页上传 `.zip` / `.py` 或填直链 URL（先预览权限声明，再确认安装）；CLI `edream plugin install <路径或URL>`
- **自己写**：`edream plugin new 名字` 生成骨架，改完重启即可生效；完整手册见 [docs/PLUGIN-SPEC.md](docs/PLUGIN-SPEC.md)
- **更新（0.3.0）**：在 `plugin.toml` 写 `update_url`（发布清单 JSON 或插件包直链），或从 URL 安装；`edream plugin check-update` 只读清单比版本，`update` 先备份旧版再装新版，`rollback` 一键回退
- **安全**：插件与主服务同进程运行，权限声明是告知而非沙箱——只装你信任的插件

## 平台接入（0.4.6）

平台接入重做成像 AstrBot 一样的**添加式**：面板「设置 → 平台接入」里点「添加」，按平台类型生成的表单填完保存就立即启动；改参数、停用、删除、重启都即时生效，不用重启服务。同一种平台可以添加多个实例（实例 id 是消息的路由键）。

| 平台 | 类型 | 说明 |
|---|---|---|
| QQ 官方机器人 | `qq_official` | q.qq.com 开放平台 Bot：Webhook 回调 + Ed25519 验签 + token 自动刷新 |
| OneBot v11 | `qq_onebot` | 连接自备的协议端（NapCat / Lagrange 等），全自由度；**逆向协议风险自担** |
| 微信个人号 | `wechat_ilink` | **只做官方通道**（微信 → 我 → 设置 → 插件 → ClawBot）：`edream wechat-login` 扫码拿 Bot Token。只有私聊、没有群聊；只能在用户发来消息后的 24 小时内回复；会话过期要重新扫码 |
| 企业微信智能机器人 | `wecom` | 管理后台开启「API 模式 → 长连接」后填 Bot ID + Secret：免公网 IP、免加解密，收单聊与群里 @ 机器人的消息；同一机器人同时只能有一条长连接 |
| 抖音私信 | `douyin` | 抖音开放平台官方 IM：Webhook 收私信、按消息回复。需要企业主体 + 认证企业号并申请私信能力；回复场景 24 小时内最多 6 条，文本不能带外链 |
| 哔哩哔哩私信 | `bilibili` | **非官方接口，高风险**：轮询网页端私信接口。必须先确认风险、默认只收不发、轮询不低于 6 秒、回复标明 AI、触发风控立即停止。请只用独立小号 |

- **插件也能当平台适配器**：`ctx.register_adapter(type, factory, label=..., fields=[...], risk=...)`（需 `adapters` 权限）。用户就能像添加内置平台一样添加它；插件卸载 / 重载时，它的实例自动停掉 / 按新实现重建。微信群聊这类官方通道做不到的能力，由你自己装的插件对接第三方桥接服务，**主程序不内置任何外挂 / 逆向客户端**。详见 [docs/PLUGIN-SPEC.md](docs/PLUGIN-SPEC.md) 第 10 节。
- **密钥只回掩码**：平台配置里的密钥（Secret / Token / Cookie）在接口与页面上只回 `********`，原样提交即保留，清空即清除。
- **启动失败只影响那一个实例**：错误显示在实例卡片上（缺必填、端口占用、Cookie 失效……），其它平台照常运行；同一份配置不会反复重试，改配置或点「重启」才再来。
- **旧配置自动迁移**：0.4.5 的 `[adapters.qq_official]` / `[adapters.qq_onebot]` 段会迁移成同 id 的实例，出站路由不变。

## 模型服务（0.4.6）

LLM 接入同样是**添加式**的：面板「设置 → 模型服务」里选一个预设、填 API Key，就能「获取模型列表」→ 选模型 →「测试连接」→ 保存并设为当前。

- **19 个内置预设**：OpenAI、DeepSeek、硅基流动、智谱、Kimi、阿里云百炼、火山方舟、阶跃星辰、腾讯混元、百度千帆、讯飞星辰、Anthropic、Gemini，以及本地的 Ollama / LM Studio / llama.cpp / vLLM，还有「自定义 OpenAI 兼容」与离线 Mock。接口地址自动填好；没有模型列表接口的服务会标出「模型名手填」。
- **切换即时生效**：`llm.*` 不再需要重启。当前服务由一个路由器持有，决策、情绪兜底、关系打分、隐私改写、反思任务都从它取，切换时不会「一半组件用旧服务」；旧服务等在途调用结束后再关闭。
- **各家参数差异自动兼容**：被服务方点名拒绝时自动降级（`max_tokens` → `max_completion_tokens` → 不传，去掉 `temperature`），并记住结果；测试请求不带 `temperature` / `tools`，以 HTTP 200 为连通。
- **旧配置照常可用**：`[llm] provider / base_url / api_key / model` 仍是当前服务的镜像，CLI 的 `--provider` / `--model` / `--base-url` / `--api-key` 覆盖参数与启动器配置页都照常工作。

## 唤醒词、指令与管理员（0.4.5）

忆梦不再对每一条群消息都"看一眼就回"：默认只有**被唤醒**的消息才交给模型判断。

| 触发 | 说明 |
|---|---|
| `@ 他` | 群里 @ 忆梦（官方 Bot 群消息本身就是 @ 事件；OneBot 只认 @ 到机器人自己，@ 别人、@ 全体不算） |
| 句首 `/` | `/help` 这类指令消息 |
| 唤醒词 | `[wake] words` 里配置的词，句首出现即唤醒（大小写不敏感） |
| 私聊 | 默认一律唤醒（`private_always`） |
| 主动回复 | 主动引擎自己发起的搭话照常进行，不受门控影响 |

没被唤醒的消息只进短期上下文：忆梦被叫到时看得见前情，但不会插话，也不写长期记忆、不动关系分。`[wake] enabled = false` 可整体回到"每条消息都判断"的旧行为。

**系统指令**以内置插件 `system` 的形式提供，`/help` 输出全部指令的帮助（含其他插件注册的指令）：

| 指令 | 权限 | 说明 |
|---|---|---|
| `/help`（别名 `h` / `帮助`） | 公开 | 列出全部指令与用法，敏感指令带 🔒 |
| `/status`（别名 `状态`） | 公开 | 版本、模型、插件数量、**自己的用户 id**、是否是管理员 |
| `/admin list \| add <id> \| remove <id>` | 管理员 | 查看 / 增删管理员名单（写入配置并落盘） |
| `/reload [插件名]` | 管理员 | 重载全部插件或指定插件 |
| `/preset [模式]` | 管理员 | 查看或切换预设 |
| `/reset` | 管理员 | 清空当前会话的短期上下文 |

- **点名后可以省略斜杠**：`@忆梦 help` 与 `/help` 等价；没点名时 `help` 只是普通聊天。
- **管理员**：在面板「管理员」页填用户 id（OneBot 填 QQ 号，官方机器人填 openid；发一句 `/status` 就能看到自己的 id）。面板「对话」页与命令行始终是管理员。
- **其他插件也能新增指令**：`ctx.register_command(..., admin_only=True)` 标成敏感指令，它会自动出现在 `/help` 里；系统指令的指令名可让位（与加载顺序无关），用户插件同名时优先，升级不会弄坏现有插件。
- **插件钩子只看得到被唤醒的消息**：未唤醒的群消息直接进短期上下文，不再经过插件的 `message` 钩子（否则钩子一回复就等于没被叫到也开口）。需要每条消息都过钩子时把 `wake.enabled` 设为 `false`。

## 预设（0.4.4）

把「功能开多少」打包成三种模式，按词元预算选一档。面板新增「预设」页，CLI 用 `edream preset list` / `edream preset set <模式>`。

| 模式 | 一句话 | 主要差异 |
|---|---|---|
| 激进 `aggressive` | 功能全开，最费词元 | 主动回复更频繁（4h / 1.5h / 30min）、关系打分与情绪兜底都走 LLM、反思 12 小时、Agent + MCP 工具开启、上下文 40 条 / 召回 8 条 / 记忆窗口 180 天、回复上限 2048 |
| 均衡 `balanced` | 出厂默认，功能与词元平衡 | 主动回复默认间隔、关系打分走 LLM（冷却 5 分钟）、情绪走规则、反思 24 小时、工具关闭、上下文 20 条 / 召回 3 条 / 窗口 90 天、回复上限 1024 |
| 经济 `economy` | 每轮只调一次主模型 | 关闭主动回复、反思、情绪引擎、分段回复与全部工具；引用他人记忆直接丢弃不做改写；上下文 8 条 / 召回 1 条 / 窗口 30 天、回复上限 512 |

- **切换会覆盖**：切到某个模式时，该模式对应的 23 个字段会整体覆盖写进配置（之后仍可在「配置」页单独微调）；配置页里被预设接管的字段带「预设」标记，手动改过的标「已自定义」，预设页有「对齐到本预设」按钮。
- **不会动**：接口地址、密钥、模型名、平台接入、人格、数据库路径、面板端口等自己的设置。
- **需重启才生效的项**：上下文窗口、反思间隔、Agent / MCP / 主动回复开关在启动时被组件捕获，切换后要重启服务才真正生效——切换结果里会列出这些项。

## AstrBot 插件兼容（0.4.2）

插件页分成「原生插件」和「AstrBot 插件」两栏，安装方式相同（上传 `.zip` 或填直链），后端按清单文件自动识别：有 `metadata.yaml` 的按 AstrBot 插件处理，经转译层加载。

- **能跑的**：`@filter.command`（含别名与按类型注解解析参数）、`@filter.llm_tool`（schema 取自函数注释的 `Args:` 段）、`@filter.event_message_type` / `regex` / `permission_type` / `platform_adapter_type`、`@filter.on_llm_request`、`@filter.on_decorating_result`、`@filter.on_astrbot_loaded`、`terminate()`，以及 `event.plain_result` / `chain_result` / `set_result` / `send` / `request_llm` 与 `context` 的常用方法。
- **管理员**：`[admin] users` 与 `[plugins.astrbot] admins` 里的用户 id 都算管理员（控制台始终算管理员），标了「仅管理员」的指令只对他们生效。
- **没转译的**：`command_group` / `custom_filter` / `after_message_sent` / 各类 `on_agent_*` 等不执行也不报错，会列在插件卡片的「未转译的处理器」里；`get_db()` / `register_web_api()` / 自定义 Provider / 文转图 / 流式发送调用时抛 `NotImplementedError`。
- **限制**：富媒体组件（图片 / 语音 / 视频 / @）转成占位符；插件自带的 `_conf_schema.json` 配置项未接入；AstrBot 插件不支持在线更新。
- 完整对照表见 [docs/PLUGIN-SPEC.md](docs/PLUGIN-SPEC.md) 第 8 节。

## Agent 文档助手（0.3.0，默认关闭）

打开 `[agent] enabled = true` 后，忆梦可以真正动手完成文档任务：

| 工具 | 说明 |
|---|---|
| `workspace_list` / `workspace_read` / `workspace_search` | 列目录、读文本、按关键词搜索（0.4.1 起不解析正则） |
| `workspace_write` | 写入 md / txt 等文本（可追加） |
| `doc_create_docx` / `doc_read_docx` | 生成与读取 Word 文档 |
| `doc_create_xlsx` / `doc_read_xlsx` | 生成与读取 Excel 表格 |
| `doc_create_pdf` / `doc_read_pdf` | 生成与读取 PDF |

- **沙箱**：所有路径限制在 `agent.workspace`（默认 `~/.edream/workspace`）内，`../`、绝对路径、指向外部的软链接一律拒绝（搜索也不会跟随软链接）；`allow_write = false` 可切成只读
- **依赖**：`pip install "edream[agent]"`（python-docx / openpyxl / reportlab / pypdf），没装时工具会明确告诉你怎么装

## MCP 客户端（0.3.0，默认关闭）

打开 `[mcp] enabled = true` 并在 `servers` 里列出 MCP server（`stdio` 子进程 / `sse` / `http`），它们的工具会以 `mcp_<server>_<tool>` 的名字进入模型的工具表，与插件工具、Agent 内置工具同等。忆梦只做客户端，不实现 server；`pip install "edream[mcp]"` 安装 SDK。

## 设置页（0.3.1）

两个配置页都改成了能直接读懂的表单，不用再对着英文键名猜：

| 位置 | 说明 |
|---|---|
| WebUI「设置 → 配置项」 | 左侧 18 个中文分组侧栏 + 搜索框（按中文名 / 说明 / 字段名过滤）；每个字段有中文标签与说明，字段名默认隐藏、可开「显示字段名」；开关 / 数字 / 下拉 / 长文本按类型渲染；`mcp.servers` 与 `feed.keywords` 是可增删的列表编辑器，逐群配置保留三态；需重启的字段带「需重启」标记，保存后明确区分即时生效与需重启。平台实例与模型服务由各自的页面管理，这里不重复展示 |
| 启动器「配置」页 | 语言模型 / 人格 / 长期记忆 / 情绪 / 文档助手 / MCP 客户端 / 管理面板共 33 项 + MCP 服务器列表，每项带中文说明；保存前做配置校验，不合法不写盘。平台接入是添加式实例，在管理面板里添加；模型服务表单改的是「当前服务」 |

WebUI 配置页的字段表在 `edream/webui/config_schema.json`，新增配置字段时补一条中文说明即可，漏登记会被测试拦下。

## 分段回复（0.3.2）

忆梦不必一次把话说完：模型自己决定要不要分段。

| 机制 | 说明 |
|---|---|
| 工具式 | 系统给模型一个内置工具 `send_message`（`messages` 数组，一条一段）。模型调用它就表示这一轮回复已经发出，决策循环立即结束；一次能说完就正常回复，整条发 |
| 发送节奏 | 段与段之间按上一段字数停顿：`segment_delay`（默认 0.6s）起，随字数增长到 `segment_delay_max`（默认 1.5s）；都设 0 即立即连发 |
| 条数上限 | `max_segments`（默认 6）：超出的内容并入最后一条，防止刷屏 |
| 兼容 | 不支持 function calling 的 provider 看不到工具，自然退回整条回复；`segmented = false` 可整体关闭 |
| 落地范围 | QQ 两个 adapter、CLI `edream chat` 逐条发送；WebUI「对话」页按 `messages` 数组逐条显示气泡 |

会话历史与长期记忆仍按整轮回复（各段用换行拼起来）记录，所以上下文不会因为分段而断裂。

## 默认人格（0.4.0）

`persona.prompt` 的出厂值是角色卡「忆梦 · 群友腔」的 prompt.txt 全文，未做删减：短句、一句一条、直接、嘴硬、爱玩梗，公告腔用于真发广告 / 真做宣传；被问是不是 AI 时搪塞过去，不承认。
风格学自真实群友「耗子药｜贺新春」的 6474 条本人消息，只提炼说话方式，不含任何真实个人信息；默认文本在 `edream/config/persona_default.py`，可在 WebUI「配置 → 人格」里随时改。反思任务只往后追加建议，不会截断这份原文。

## 界面风格（0.4.0）

WebUI 管理面板与 Windows 启动器都换成了蔚蓝档案（Blue Archive）风格，业务逻辑、路由与接口契约不变。

| 位置 | 说明 |
|---|---|
| WebUI | 白底顶栏 + 左侧三角拼片、网格场景背景与呼吸亮带；主标题标志「慕寒忆梦」现场绘制；底部图标栏导航（仪表盘 / 对话 / 设置 / 插件 / 日志，0.4.6 起配置、预设、管理员收进「设置」中心）；斜面入口卡与按钮；配置页是浅青分类侧栏 + 浅灰内框的设置外壳；鼠标点击光效（ba-click-fx 原版引擎） |
| 启动器 | 顶栏（主标题标志 + 服务状态 + 最近消息）、底部图标栏（控制台 / 配置 / 日志 / 核心 / 关于）、QPainter 自绘的斜面按钮 / 标题牌 / 入口卡、场景背景；「关于」页可跳转 B站主页与 GitHub |

- 按钮只用青蓝 / 浅蓝 / 白 / 黄四种底色，错误与警告只用文字、图标、描边表达。
- 素材与代码来源：[ba-frontend-style](https://github.com/Tommhy0/ba-frontend-style) v3.3.3（MIT）、[bluearchive-logo](https://github.com/nulla2011/bluearchive-logo)（MIT）、[ba-click-fx](https://github.com/CialloKing/ba-click-fx) 1.3.9（MIT），许可文件随 `edream/webui/ba/` 一起分发；不带任何字体文件，标题用系统字体绘制。
- 限制：点击光效需要通过 HTTP 访问 WebUI（`file://` 下不初始化）；启动器是原生界面，没有移植粒子层，背景呼吸在窗口不可见时暂停。

## 开发

```bash
pip install -e ".[dev,agent,mcp]"
pytest -v                # 836 个单元测试
```

欢迎贡献！请先阅读 [CONTRIBUTING.md](CONTRIBUTING.md)；变更记录见 [CHANGELOG.md](CHANGELOG.md)。

## Windows 桌面启动器（0.3.0 起为「空壳 + 核心包」）

不想碰命令行？到 Release 页下载启动器（`launcher-v*`）：**`edream-launcher-setup-<版本>.exe`** 安装程序，或 **`edream-launcher-<版本>-win64.zip`** 便携版（解压即用）。1.0.0.1 起启动器是「exe + `_internal/`」的多文件目录，不再是单个 exe。

| 功能 | 说明 |
|---|---|
| 核心包引导 | 启动器本体是空壳：首次进入从 GitHub Release 下载预打包核心（Python + edream + 全部依赖），解压到 `runtime/core` 后由它提供服务；之后在「核心」页一键检查更新 |
| 完整性校验（0.4.1） | 下载后先比对 GitHub 官方发布的 `edream-core-win64.zip.sha256` 再解压；校验失败自动换下一个源，取不到官方校验值时标记「未校验」并告警 |
| 中国用户镜像 | 内置多个 GitHub 加速前缀（只接受 https），下载前并发测速选最快，失败自动换下一个；镜像列表与「直连优先」可在「核心」页改写 |
| 启停服务 | 控制台页一键启动 / 停止 edream 服务，实时状态与日志预览 |
| 管理面板 | 点「打开管理面板」在窗口内嵌加载 WebUI（仪表盘 / 对话 / 设置 / 插件 / 日志），非外部浏览器 |
| 配置编辑 | 图形表单改语言模型 / 人格 / 记忆 / 情绪 / 文档助手 / MCP / 面板参数（含 MCP 服务器列表），每项带中文说明，密钥密码框不回显；平台接入与多个模型服务在管理面板里添加 |
| 系统托盘 | 最小化到托盘、开机自启、托盘快捷启停 |
| 环境自举 | 首次启动服务自动生成默认 `edream.toml`（exe 同目录不可写时回退 `%LOCALAPPDATA%\EDream`），并确保启用 WebUI |
| 关于页 | 跳转 B站主页与 GitHub 仓库，列出作者、许可证与界面素材来源（0.4.0）；「检查启动器更新」查到新版本后给出下载入口（1.0.0.1） |
| 启动流程窗口 | 双击 exe 后第一个出现，显示启动步骤与日志；构造失败时展示原因与「重试」，崩溃日志写入 `runtime/startup-error.log`（1.0.0.2） |

实现对齐 AstrBot 桌面端的「原生启动首页 + WebView 面板套壳」形态（PySide6 + QtWebEngine + QtSvg，GPL-3.0），0.4.0 起界面为蔚蓝档案风格。源码在 `launcher/`，打包规格 `launcher/launcher.spec`（空壳，onedir）与 `launcher/core.spec`（核心包），安装脚本 `launcher/installer/edream-launcher.iss`（Inno Setup），Windows 构建 workflow 为 `.github/workflows/launcher.yml`。**0.5.0 起启动器与核心各自独立编号、分开发布**：核心打 tag `v*`（构建 `edream-core-win64.zip` + `.sha256` 附到核心 Release），启动器打 tag `launcher-v*`（构建 onedir 目录后编译成安装程序 `edream-launcher-setup-<版本>.exe` 与便携 zip `edream-launcher-<版本>-win64.zip`，附到启动器自己的 Release）；启动器版本号与核心版本号不再相同，核心仍可在启动器的「核心」页一键更新，启动器自己的新版本在「关于」页检查后手动下载安装。**免安装**：`edream-launcher-setup-<版本>.exe /TASKS="portablemode" /VERYSILENT /DIR=D:\EDream` 只解压文件，不写注册表、不建快捷方式（也可以在安装向导里勾选「便携模式」）。Linux / macOS 用户请直接使用命令行方式。

> 启动器配置与 QQ 风控免责声明同上：项目只做标准协议客户端，不分发、不内置任何 QQ 协议端。

## 许可证

[GPL-3.0](LICENSE) © MuHan Studio

> 本项目基于 GPL-3.0 开源：任何分发或修改版本均须以同协议开源并提供完整源代码。
