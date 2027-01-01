# 慕寒忆梦（EDream）

> MuHan Studio 年度巨献 · 全面开源 · 主动式跨平台 AI 陪伴伙伴

你想拥有一个 24 小时随时在线、跨平台陪伴的朋友吗？
能陪你打游戏（Beta），能陪你聊天，能主动给你投喂大份视频；懂你的情绪，会主动回复，拥有长期记忆，还能自我进化。

**我们将打破传统 AI 一问一答的对话模式，让 AI 能停下来，看看你的消息。**

当前版本：核心 0.7.3.1 / 启动器 1.1.0.0（详见 [CHANGELOG](CHANGELOG.md)）

## 功能一览

| 模块 | 内容 |
|---|---|
| Agent Core | 注意力队列 + 心跳调度 + 决策引擎 + LLM 抽象层 + 配置系统 + CLI |
| 记忆与情绪 | 三层记忆 + 情绪引擎 + 长期记忆（带来源身份） |
| 关系系统 | 好感 / 信任双维度 + 隐私脱敏 + 主动回复引擎 |
| 平台接入 | QQ 双轨（官方 Bot / OneBot v11）、微信个人号、企业微信智能机器人、抖音私信、哔哩哔哩私信 |
| 拓展能力 | 插件系统（可安装 / 可自编写 / 可更新回滚）、Agent 文档助手、MCP 客户端、AstrBot 插件兼容 |
| 内容与进化 | 自我进化（反思任务）+ B站视频投喂 + 配置热更新 |
| 管理界面 | WebUI 管理面板（Microsoft Fluent 2 风格）+ Windows 启动器（Fluent 2 风格） |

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

# 服务模式：启动所有启用的平台 adapter + 大脑心跳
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
# 模型服务是「添加式」的：在面板「设置 → 模型服务」里添加多个服务并一键切换。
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

[reply]                            # 分段回复
segmented = true                   # 框架按句末标点与换行把一次回复切成多条依次发
segment_delay = 0.6                # 段与段之间的基础停顿（秒），按上一段字数递增
segment_delay_max = 1.5            # 单次停顿上限（秒）；都设 0 即立即连发
max_segments = 6                   # 单轮最多发几条，超出的并入最后一条
segment_min_chars = 4              # 短于该字数的片段并入相邻消息，避免「？」单独成条

[persona]
name = "忆梦"
prompt = "你是忆梦……"              # 不写这一行就用内置默认人格
private_prompt = ""              # 私聊专属人设补充（留空不追加）
group_prompt = ""                # 群聊专属人设补充（留空不追加）
show_time = true                 # 每次决策把当前时间写进提示词
timezone = ""                    # 注入时间的时区（如 Asia/Shanghai），留空用系统本地时区

[tts]                             # 语音播报：把回复合成语音发出去（OneBot 发语音，其它平台降级文本）
mode = "off"                      # off（始终关）/ always（始终开）/ probability（按概率）
probability = 0.3                 # 「按概率」模式下的合成概率
api_style = "auto"                # auto（按接口地址识别）/ openai_speech（/audio/speech）/ mimo_chat（MiMo chat 音频）
base_url = "https://api.xiaomimimo.com/v1"
api_key = ""                      # 语音接口密钥
model = "mimo-v2.5-tts"
voice = "mimo_default"            # 音色：mimo_default / 冰糖 / 茉莉 / 苏打 / 白桦 …
format = "wav"                    # wav / mp3 / opus

[stickers]                        # 本地表情包库 + 回复附带（默认关闭）
enabled = false                   # 开启后回复可附带一张表情图片
dir = "~/.edream/stickers"        # 表情目录：文件名即表情名，下划线 / 连字符分隔词作触发词
auto_probability = 0.0            # 未点名表情时随机附带一张的概率（0 ~ 1）
max_size_kb = 1024                # 单张表情大小上限（KB）

[search]                          # 联网搜索（内置 web_search / web_fetch）
backend = "off"                   # off / bocha / tavily / deepseek / custom
api_key = ""                      # 搜索服务密钥（deepseek 后端可复用当前模型服务密钥）
max_results = 5                   # 模型没指定条数时使用
fetch_enabled = true              # 允许 web_fetch 抓取公开网页正文（不能访问内网地址）

[memory]
enabled = true                    # 长期记忆（SQLite 落盘）
top_k = 3                         # 决策时注入的相关记忆条数
db_path = "~/.edream/memory.db"
embedder = "hashing"              # hashing（本地离线）/ openai（OpenAI 兼容 /embeddings）

[emotion]
enabled = true                    # 情绪感知：情绪标签注入回复指引
llm_fallback = false              # 规则命中强度超阈值时是否交 LLM 精判

[wake]                            # 唤醒门控
enabled = true                    # 只有被唤醒的消息才交给模型判断；false = 每条消息都判断
words = []                        # 额外唤醒词：句首出现即唤醒，如 ["忆梦"]
private_always = true             # 私聊一律唤醒（群里才需要点名）

[admin]                           # 管理员：能执行敏感指令的用户 id
users = []                        # OneBot 填 QQ 号，官方机器人填 openid；面板对话与 CLI 始终是管理员

# 平台接入：添加式实例，在面板「设置 → 平台接入」里添加 / 编辑；也可以直接写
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
- **唤醒门控**：群里只有 @ 他、句首 `/`、句首唤醒词的消息会让忆梦开口；其余消息只进短期上下文（被唤醒时看得见前情），不调模型、不写长期记忆、不动关系分。主动回复引擎不受影响，照常"自己醒来"。
- **心跳调度器**：可配置间隔唤醒大脑，是"让 AI 停下来看看你的消息"的落点。
- **决策引擎**：立即回复 / 延迟 / 沉默 / 主动开口四动作，LLM 异常静默降级；消息按会话键分组（`private:{uid}` / `group:{gid}` / `group:{gid}:{uid}`），互不串线。
- **长期记忆**：SQLite 落盘 + 可插拔向量嵌入（本地哈希 / OpenAI 兼容 /embeddings）；检索为全局召回，每条记忆带来源身份（QQ号+昵称），忆梦能"分清谁是谁"。面板「设置 → 长期记忆」可搜索、新增、编辑（重新嵌入）、删除记忆，并一键执行反思。
- **反思要点**：反思任务产出的稳定结论写入记忆库的要点表，常驻 system prompt；记忆库带递增版本号（任何增删改 / 反思都会 +1），版本变化时下一轮自动重新注入，不需要重启。
- **情绪引擎**：关键词规则打分（开心/难过/愤怒/焦虑/求助/中性），命中强度超阈值可选 LLM 兜底精判，情绪标签自动注入回复指引（如"先关怀再解决问题"）。
- **关系系统**：好感 / 信任双维度各 0-100 分（LLM 评估 + 规则兜底），30/60/85 分四档（陌生/熟悉/亲近/挚友）——分数越高，忆梦越愿意聊起别人的事（隐私脱敏后），分数越低越守口如瓶。
- **隐私脱敏**：提及他人经历前先 LLM 改写去标识，再硬规则二次扫描（昵称/QQ号/群号/时间地点），疑似残留整条丢弃——宁可少说，不可泄露。
- **主动回复**：用户静默后按关系档位主动搭话（<40 分不主动 / 8h / 3h / 1h），免打扰时段 + 无回应退避 + 群聊更保守三道闸门，与视频投喂统一节流。**群聊主动回复默认关闭**，需要在「配置 → 主动回复」里单独打开 `proactive.group_reply_enabled`（开启后群间隔倍率、群免打扰、群未回应退避照常生效）。
- **平台接入**：每种平台是一个「类型」（配置字段表 + 工厂），用户添加任意多个「实例」；添加 / 修改 / 停用 / 删除都即时生效。内置 QQ 官方 Bot、OneBot v11、微信个人号（官方 ClawBot）、企业微信智能机器人、抖音私信、哔哩哔哩私信；插件可以用 `ctx.register_adapter` 注册自己的平台。
- **视频投喂**：B站公开 API + WBI 签名，按用户兴趣画像打分，(bvid, user) 去重，频率控制。
- **配置热更新**：WebUI 改配置实时生效（人格 / 记忆 / 情绪 / 关系 / 主动参数），涉及连接与端点的字段明确提示"重启后生效"。
- **模型服务**：内置 19 个预设（OpenAI / DeepSeek / 硅基流动 / Kimi / 百炼 / 火山方舟 / Anthropic / Gemini / Ollama / vLLM …），填好密钥就能拉模型列表、测试连通、一键设为当前；切换即时生效，所有组件一起跟着换。
- **自我进化**：定时反思任务蒸馏近期记忆 → 人格微调 → 持久化，重启恢复；每轮产出的稳定结论会沉淀为反思要点，常驻 system prompt。

## QQ 接入说明

忆梦的 QQ 接入采用 **双轨制**：

| 轨道 | 说明 |
|---|---|
| QQ 官方开放平台 Bot | 合规主线，永续稳定；@触发 + 限流，主动能力降级 |
| OneBot v11 | 协议端由用户自备（Lagrange / LLOneBot 等），全自由度；**逆向协议风险自担** |

**忆梦自身不分发任何 QQ 协议端程序。** 两个轨道与微信、企业微信、抖音、B站一起在面板「设置 → 平台接入」里添加，见下文「平台接入」。

## 插件系统

用户可以自己安装、自己编写插件，能力面对齐 AstrBot：

| 能力 | 说明 |
|---|---|
| 指令 | `/指令 参数` 直接执行，不进 LLM；被点名后（@ 他 / 唤醒词）可以省略斜杠；可标成仅管理员 |
| AI 工具 | 模型自主调用（function calling） |
| 事件钩子 | `message` / `reply` / `start` / `stop` / `llm_request`（调用 LLM 前改写请求） |
| 定时任务 | 按秒间隔在后台运行 |

- **安装**：WebUI 插件页上传 `.zip` / `.py` 或填直链 URL（先预览权限声明，再确认安装）；CLI `edream plugin install <路径或URL>`
- **自己写**：`edream plugin new 名字` 生成骨架，改完重启即可生效；完整手册见 [docs/PLUGIN-SPEC.md](docs/PLUGIN-SPEC.md)
- **更新**：在 `plugin.toml` 写 `update_url`（发布清单 JSON 或插件包直链），或从 URL 安装；`edream plugin check-update` 只读清单比版本，`update` 先备份旧版再装新版，`rollback` 一键回退
- **安全**：插件与主服务同进程运行，权限声明是告知而非沙箱——只装你信任的插件

### 插件配置（声明式表单）

插件可以声明自己有哪些配置项，WebUI 插件页会据此给卡片加一个「配置（N 项）」按钮，点开是声明式表单，保存后落盘到 `<插件目录>/.data/<插件名>/config.json` 并自动重载插件。

- **原生插件**：在 `plugin.toml` 里写 `[[config]]`（`key` / `label` / `type` / `default` / `options` / `hint`），或单文件插件的 `PLUGIN_META["config"]`；支持 `str` / `text` / `int` / `float` / `bool` / `select` / `strlist`。
- **AstrBot 插件**：自动读取插件目录里的 `_conf_schema.json`（`string` / `text` / `int` / `float` / `bool` / `list`），转成同一套字段；加载 Star 时把配置作为第二个参数传入 `__init__(context, plugin_config)`，`context.get_config()` 也优先返回本插件的配置。
- **插件内读取**：`ctx.plugin_config` 返回当前插件配置的副本，`ctx.config_schema()` 返回字段表；`GET /api/plugins/{name}/config` 与 `PUT /api/plugins/{name}/config`（body `{"values": {...}}`）是面板用的接口，非法值会返回 400。
- 未声明配置的插件卡片不显示「配置」按钮。

## 平台接入

平台接入是**添加式**的：面板「设置 → 平台接入」右上角点「添加平台」→ 在弹窗里选一种平台类型 → 填好配置（必填项没填完时保存按钮不可用）→ 保存即立即启动；改参数、停用、删除、重启都即时生效，不用重启服务。同一种平台可以添加多个实例（实例 id 是消息的路由键）。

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
- **旧配置自动迁移**：旧的 `[adapters.qq_official]` / `[adapters.qq_onebot]` 段会迁移成同 id 的实例，出站路由不变。
- **OneBot 自动同意好友**：`qq_onebot` 实例的「自动同意好友」开关（`auto_accept_friend`，默认关闭）打开后，协议端上报好友请求（`post_type = request` + `request_type = friend`）时会自动发 `set_friend_add_request` 同意。默认关闭，请自行评估风险。

## 模型服务

LLM 接入同样是**添加式**的：面板「设置 → 模型服务」右上角点「添加模型服务」→ 在弹窗里选一个预设 → 填 API Key 与模型（接口地址 / 模型必填，未填完保存按钮不可用），就能「获取模型列表」→ 选模型 →「测试连接」→ 保存并设为当前。预设与类型选择都收在弹窗里，页面只展示已添加的服务。

- **19 个内置预设**：OpenAI、DeepSeek、硅基流动、智谱、Kimi、阿里云百炼、火山方舟、阶跃星辰、腾讯混元、百度千帆、讯飞星辰、Anthropic、Gemini，以及本地的 Ollama / LM Studio / llama.cpp / vLLM，还有「自定义 OpenAI 兼容」与离线 Mock。接口地址自动填好；没有模型列表接口的服务会标出「模型名手填」。
- **切换即时生效**：`llm.*` 不需要重启。当前服务由一个路由器持有，决策、情绪兜底、关系打分、隐私改写、反思任务都从它取，切换时不会「一半组件用旧服务」；旧服务等在途调用结束后再关闭。
- **各家参数差异自动兼容**：被服务方点名拒绝时自动降级（`max_tokens` → `max_completion_tokens` → 不传，去掉 `temperature`，去掉 `reasoning_effort` / `thinking`），并记住结果；测试请求不带 `temperature` / `tools`，以 HTTP 200 为连通。
- **旧配置照常可用**：`[llm] provider / base_url / api_key / model` 仍是当前服务的镜像，CLI 的 `--provider` / `--model` / `--base-url` / `--api-key` 覆盖参数与启动器配置页都照常工作。

### 思考强度

`[llm] thinking_effort` 有七个档位：`default`（不发送任何字段）/ `off`（关闭思考）/ `low` / `medium` / `high` / `xhigh`（极致）/ `custom`（用 `thinking_effort_custom` 的文本原样发送）。每个模型服务还能在表单里单独覆盖（留空跟随全局）。

| 服务 | 发送字段 |
|---|---|
| DeepSeek | `thinking: {"type": "enabled" \| "disabled"}` + `reasoning_effort`（low / medium / high / max） |
| 其它 OpenAI 兼容服务 | `reasoning_effort`（none / low / medium / high / max） |

面板「模型服务」页对当前服务是 DeepSeek 时会显示状态卡：北京时间周一至周五 9:00–12:00、14:00–18:00 判为高峰时段，其余（含周末）为空闲时段（空闲价格是高峰的一半），并调用 `GET /user/balance` 显示账户余额。

### 图片与视频识别

`[llm] vision` 默认开启：OneBot 收到的图片 / 视频消息会把地址透传到事件（`images` / `videos`，也支持 CQ 码与 `base64://`），决策时以 OpenAI 兼容的多模态内容数组（`image_url` / `video_url`）发给模型；模型不支持时请在「配置 → 语言模型」里关掉。只有媒体没有文字的消息会以 `[图片×N]` 占位进提示词。

### 语音播报（TTS）

`[tts]` 控制把回复合成语音发出去：`mode` 可选 `off`（始终关）/ `always`（始终开）/ `probability`（按 `probability` 概率）。接口风格 `api_style` 默认 `auto`：小米 MiMo 地址走 `chat/completions` 音频模式（`mimo-v2.5-tts`，返回 base64 音频），其它地址走 OpenAI 兼容 `POST /audio/speech`。OneBot 平台以 `record` 段发语音，其它平台或合成失败时自动降级为发文本。面板「配置 → 语音播报」里有「试听语音」按钮。

### /model 指令

管理员可用 `/model` 查看全部模型服务与当前服务，`/model <服务id>` 切换服务，`/model <服务id> <模型名>` 同时切换模型；改动写入配置并即时生效。

### 表情包

`[stickers]` 控制本地表情包库：`enabled`（默认关闭）、`dir`（默认 `~/.edream/stickers`，支持 `~`）、`auto_probability`（0~1，未点名时随机附带一张的概率）、`max_size_kb`（单张大小上限）。

- **文件名即表情名**：按 `_` / `-` / 空格 / 逗号切分出的词作为触发词（如 `开心_偷笑.png` → 开心、偷笑）。模型回复里写 `[表情:名字]`（也认 `[sticker:名字]`）可点名附带，标记会从文字里剥掉。
- **附带顺序**：先发文字（分段照常），再发一张表情图片；平台不支持发图时只发文字。
- **管理**：WebUI「设置 → 表情包」页上传 / 删除（`GET/POST/DELETE /api/stickers`），列出名称、文件名、大小与关键词；启用开关与随机概率在「配置项 → 表情包」里改。OneBot 平台以图片消息段发送（≤4MB）。

## 唤醒词、指令与管理员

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
| `/new`（别名 `新对话`） | 公开 | 开启新对话：清空当前会话的短期上下文（长期记忆保留） |
| `/reset` | 管理员 | 清空当前会话的短期上下文 |
| `/relations [数量]`（别名 `好感` / `好感度`） | 管理员 | 全服好感度排行（综合分 / 好感 / 信任 / 档位） |
| `/admin list \| add <id> \| remove <id>` | 管理员 | 查看 / 增删管理员名单（写入配置并落盘） |
| `/reload [插件名]` | 管理员 | 重载全部插件或指定插件 |
| `/preset [模式]` | 管理员 | 查看或切换预设 |
| `/restart` | 管理员 | 重启服务（先回一句「正在重启」，几秒后自动回来） |
| `/shutdown` | 管理员 | 关闭服务（需要手动重新启动） |
| `/model [服务id] [模型名]`（别名 `模型`） | 管理员 | 查看或切换模型服务 / 模型 |

定时重启在配置 `[ops]`（面板「设置 → 配置项 → 核心运维」）里设置：`restart_interval_hours`（固定间隔，小时）或 `restart_at`（每天 `HH:MM`），热更即时生效。

- **点名后可以省略斜杠**：`@忆梦 help` 与 `/help` 等价；没点名时 `help` 只是普通聊天。
- **管理员**：在面板「管理员」页填用户 id（OneBot 填 QQ 号，官方机器人填 openid；发一句 `/status` 就能看到自己的 id）。面板「对话」页与命令行始终是管理员。
- **其他插件也能新增指令**：`ctx.register_command(..., admin_only=True)` 标成敏感指令，它会自动出现在 `/help` 里；系统指令的指令名可让位（与加载顺序无关），用户插件同名时优先，升级不会弄坏现有插件。
- **插件钩子只看得到被唤醒的消息**：未唤醒的群消息直接进短期上下文，不再经过插件的 `message` 钩子（否则钩子一回复就等于没被叫到也开口）。需要每条消息都过钩子时把 `wake.enabled` 设为 `false`。

## 预设

把「功能开多少」打包成三种模式，按词元预算选一档。面板有「预设」页，CLI 用 `edream preset list` / `edream preset set <模式>`。

| 模式 | 一句话 | 主要差异 |
|---|---|---|
| 激进 `aggressive` | 功能全开，最费词元 | 主动回复更频繁（4h / 1.5h / 30min）、关系打分与情绪兜底都走 LLM、反思 12 小时、Agent + MCP 工具开启、上下文 40 条 / 召回 8 条 / 记忆窗口 180 天、回复上限 2048 |
| 均衡 `balanced` | 出厂默认，功能与词元平衡 | 主动回复默认间隔、关系打分走 LLM（冷却 5 分钟）、情绪走规则、反思 24 小时、工具关闭、上下文 20 条 / 召回 3 条 / 窗口 90 天、回复上限 1024 |
| 经济 `economy` | 每轮只调一次主模型 | 关闭主动回复、反思、情绪引擎、分段回复与全部工具；引用他人记忆直接丢弃不做改写；上下文 8 条 / 召回 1 条 / 窗口 30 天、回复上限 512 |

- **切换会覆盖**：切到某个模式时，该模式对应的 23 个字段会整体覆盖写进配置（之后仍可在「配置」页单独微调）；配置页里被预设接管的字段带「预设」标记，手动改过的标「已自定义」，预设页有「对齐到本预设」按钮。
- **不会动**：接口地址、密钥、模型名、平台接入、人格、数据库路径、面板端口等自己的设置。
- **需重启才生效的项**：上下文窗口与 Agent / MCP / 主动回复开关在启动时被组件捕获，切换后要重启服务才真正生效——切换结果里会列出这些项（反思间隔与每轮取用条数支持热更，即时生效）。

## AstrBot 插件兼容

插件页分成「原生插件」和「AstrBot 插件」两栏，安装方式相同（上传 `.zip` 或填直链），后端按清单文件自动识别：有 `metadata.yaml` 的按 AstrBot 插件处理，经转译层加载。

- **能跑的**：`@filter.command`（含别名与按类型注解解析参数）、`@filter.llm_tool`（schema 取自函数注释的 `Args:` 段）、`@filter.event_message_type` / `regex` / `permission_type` / `platform_adapter_type`、`@filter.on_llm_request`、`@filter.on_decorating_result`、`@filter.on_astrbot_loaded`、`terminate()`，以及 `event.plain_result` / `chain_result` / `set_result` / `send` / `request_llm` 与 `context` 的常用方法。
- **管理员**：`[admin] users` 与 `[plugins.astrbot] admins` 里的用户 id 都算管理员（控制台始终算管理员），标了「仅管理员」的指令只对他们生效。
- **没转译的**：`command_group` / `custom_filter` / `after_message_sent` / 各类 `on_agent_*` 等不执行也不报错，会列在插件卡片的「未转译的处理器」里；`get_db()` / `register_web_api()` / 自定义 Provider / 文转图 / 流式发送调用时抛 `NotImplementedError`。
- **限制**：富媒体组件（图片 / 语音 / 视频 / @）转成占位符；插件自带的 `_conf_schema.json` 配置项已接入面板「配置」弹窗（见上文「插件配置」）；AstrBot 插件不支持在线更新。
- 完整对照表见 [docs/PLUGIN-SPEC.md](docs/PLUGIN-SPEC.md) 第 8 节。

## Agent 文档助手（默认关闭）

打开 `[agent] enabled = true` 后，忆梦可以真正动手完成文档任务：

| 工具 | 说明 |
|---|---|
| `workspace_list` / `workspace_read` / `workspace_search` | 列目录、读文本、按关键词搜索（不解析正则） |
| `workspace_write` | 写入 md / txt 等文本（可追加） |
| `doc_create_docx` / `doc_read_docx` | 生成与读取 Word 文档 |
| `doc_create_xlsx` / `doc_read_xlsx` | 生成与读取 Excel 表格 |
| `doc_create_pdf` / `doc_read_pdf` | 生成与读取 PDF |

- **沙箱**：所有路径限制在 `agent.workspace`（默认 `~/.edream/workspace`）内，`../`、绝对路径、指向外部的软链接一律拒绝（搜索也不会跟随软链接）；`allow_write = false` 可切成只读
- **依赖**：`pip install "edream[agent]"`（python-docx / openpyxl / reportlab / pypdf），没装时工具会明确告诉你怎么装

## MCP 客户端（默认关闭）

打开 `[mcp] enabled = true` 并在 `servers` 里列出 MCP server（`stdio` 子进程 / `sse` / `http`），它们的工具会以 `mcp_<server>_<tool>` 的名字进入模型的工具表，与插件工具、Agent 内置工具同等。忆梦只做客户端，不实现 server；`pip install "edream[mcp]"` 安装 SDK。

## 设置页

两个配置页都是能直接读懂的表单，不用再对着英文键名猜：

| 位置 | 说明 |
|---|---|
| WebUI「设置 → 配置项」 | 左侧 21 个中文分组侧栏 + 搜索框（按中文名 / 说明 / 字段名过滤）；每个字段有中文标签与说明，字段名默认隐藏、可开「显示字段名」；开关 / 数字 / 下拉 / 长文本按类型渲染；`mcp.servers` 与 `feed.keywords` 是可增删的列表编辑器，逐群配置保留三态；需重启的字段带「需重启」标记，保存后明确区分即时生效与需重启。平台实例与模型服务由各自的页面管理，这里不重复展示 |
| WebUI「设置 → 长期记忆」 | 记忆列表（按时间倒序、分页、可按 user_id 过滤）、关键词 / 向量搜索、新增 / 编辑（重新嵌入）/ 删除、一键「立即反思」，下方列出反思要点（可逐条删除） |
| WebUI「设置 → 表情包」 | 本地表情包库：上传 / 删除表情图片，列出名称、文件名、大小与触发关键词（见上文「表情包」） |
| 启动器「配置」页 | 语言模型 / 人格 / 长期记忆 / 情绪 / 文档助手 / MCP 客户端 / 管理面板共 33 项 + MCP 服务器列表，每项带中文说明；保存前做配置校验，不合法不写盘。平台接入是添加式实例，在管理面板里添加；模型服务表单改的是「当前服务」 |

WebUI 配置页的字段表在 `edream/webui/config_schema.json`，新增配置字段时补一条中文说明即可，漏登记会被测试拦下。

## 分段回复

忆梦不必一次把话说完：切不切、切几条由框架决定，模型只负责把话说完（参考 AstrBot 的 segmented_reply）。

| 机制 | 说明 |
|---|---|
| 框架切分 | 模型正常回复一段文本；开启 `segmented` 后，框架按句末标点（`。！？!?…~～`）与换行切段。半角 `.` 不参与切分，避免切碎小数 / 域名 / 文件名；含代码块（```）的回复整条不切 |
| 防碎片 | `segment_min_chars`（默认 4）：切出来不足这么多字的片段并入相邻段，单独的「？」不会再成为一条气泡 |
| 发送节奏 | 段与段之间按上一段字数停顿：`segment_delay`（默认 0.6s）起，随字数增长到 `segment_delay_max`（默认 1.5s）；都设 0 即立即连发 |
| 条数上限 | `max_segments`（默认 6）：超出的内容并入最后一条，防止刷屏 |
| 兼容 | `segmented = false` 可整体关闭，整条发送；插件同名工具（如自己的 `send_message`）照常作为普通工具执行 |
| 落地范围 | QQ 两个 adapter、CLI `edream chat` 逐条发送；WebUI「对话」页按 `messages` 数组逐条显示气泡 |

会话历史与长期记忆仍按整轮回复记录，所以上下文不会因为分段而断裂。

## 默认人格

`persona.prompt` 的出厂值是自然、真诚、简洁的陪伴型人格：清楚自己是 AI、像朋友一样说话、查资料时先用工具、不编造事实、不冒充真人。默认文本在 `edream/config/persona_default.py`，可在 WebUI「配置 → 人格」里随时改；「恢复默认人设」按钮可一键还原。反思任务只往后追加建议，不会截断这份原文。
旧版（0.5.x 群友玩梗角色卡）的出厂人设会在加载时自动迁移为新默认；用户自己改过的人设、或已追加的进化记录不会被覆盖。

### 提示词里的身份信息

每次决策时，系统提示词会按需追加几段上下文（见 `edream/core/prompt_context.py`）：

| 片段 | 来源 | 说明 |
|---|---|---|
| 当前时间 | `persona.show_time` + `persona.timezone` | 形如「当前时间：2026-12-25 14:30（周五）」；关掉 `show_time` 不注入 |
| 对话对象 | 事件里的昵称 / 头像，回落到用户画像 | 形如「正在和你对话的人：昵称「小明」（user_id: u1），头像：…」；记忆键仍用 user_id |
| 私聊 / 群聊人设 | `persona.private_prompt` / `persona.group_prompt` | 按本轮场景只追加对应那一条，留空不追加 |

平台给的昵称与头像会顺手记进用户画像（`UserProfileStore.remember_identity`，只在有变化时写盘）。

### 人设微调

在 WebUI「配置 → 人格」点「人设微调」：填 5–10 条他人说过的话 + 一句期望输出，模型会总结一段 1–3 句的人设补充，追加到「人格设定」末尾的「反思进化记录」区（不覆盖基础人格）。

- 后端接口：`POST /api/persona/tune`，入参 `{"messages": [...], "expected": "..."}`；成功返回 `suggestion` / `persona_prompt` / `applied` / `saved`，并热更 + 落盘。
- 条数不在 5–10 之间或期望输出为空时返回 400；模型输出经防注入清洗（与反思任务共用规则），解析失败返回空建议不写入。


## 联网搜索

内置插件 `web_search` 提供两个工具：

| 工具 | 说明 |
|---|---|
| `web_search` | 按配置的搜索后端查网页，返回标题、链接与摘要；`search.backend = off` 时不注册 |
| `web_fetch` | 抓取公开网页并提取标题与正文（上限 `search.max_fetch_chars`，每一跳重定向都校验公网地址，拒绝内网 / 回环） |

- 搜索后端：`bocha`（博查）、`tavily`、`deepseek`（可用模型服务里的 DeepSeek 密钥）、`custom`（地址 / 路径 / 字段名全部由用户填写）。配置在 WebUI「设置 → 配置项 → 联网搜索」里改，热更后插件自动重载。
- 模型原生联网：在模型服务表单里勾选「原生联网搜索」后，小米 MiMo / DeepSeek 服务会附加服务端的 `web_search` / `deepseek_web_search` 工具（其它服务不注入，避免 400）。

## 界面风格

WebUI 管理面板与 Windows 启动器都采用 **Microsoft Fluent 2** 设计语言（项目官网仍保留原有蔚蓝档案风格）。

| 位置 | 说明 |
|---|---|
| WebUI | Fluent 2 浅色 / 深色主题（跟随系统）、顶部 NavigationView 导航（仪表盘 / 对话 / 设置 / 插件 / 日志，3px 品牌色选中指示条），配置页是垂直 Pivot 分类 + 内容区，卡片与浮层用 4px / 8px 圆角与官方阴影阶梯；左上角品牌图标与浏览器页签图标使用启动器 / 托盘同一套应用图标 |
| 启动器 | Fluent 2 浅色界面：顶栏（应用图标 + 服务状态 + 最近消息）、顶部导航（控制台 / 配置 / 日志 / 核心 / 关于）、Fluent 按钮（primary / secondary / danger）、Fluent 勾选框与输入框；「关于」页可跳转 B站主页与 GitHub |

设计令牌与规范来源（均为微软官方文档 / 仓库）：

- **设计系统**：[Fluent 2 Design System](https://fluent2.microsoft.design/)（Color、Typography、Elevation、Motion、Design tokens）
- **颜色与主题令牌**：[@fluentui/tokens](https://github.com/microsoft/fluentui/tree/master/packages/tokens) 的 `webLightTheme` / `webDarkTheme`（品牌色 `brandWeb` `#0f6cbd` 色阶、中性色 `colorNeutral*` alias 令牌），组件样式参考 Fluent UI React（Button / Input / Switch / Badge / Card / Dialog）
- **圆角**：[Corner radius](https://learn.microsoft.com/en-us/windows/apps/design/style/rounded-corner)（控件 4px、浮层 8px）；**字号阶**：[Typography](https://learn.microsoft.com/en-us/windows/apps/design/style/typography)（Segoe UI Variable，简体中文回落 Microsoft YaHei UI）
- **控件尺寸与密度**：[Control size and density](https://learn.microsoft.com/en-us/windows/apps/design/style/spacing)（40px 网格）；**导航**：[NavigationView](https://learn.microsoft.com/en-us/windows/apps/design/controls/navigationview)；**对话框**：[Dialogs](https://learn.microsoft.com/en-us/windows/apps/design/controls/dialogs-and-flyouts/dialogs)
- **图标**：[Microsoft Fluent System Icons](https://github.com/microsoft/fluentui-system-icons)（MIT，许可随 `launcher/gui/assets/nav/Fluent-System-Icons-LICENSE.txt` 分发）
- **无障碍**：支持 `prefers-color-scheme: dark` 深色主题与 `prefers-reduced-motion: reduce` 减少动态效果

## 开发

```bash
pip install -e ".[dev,agent,mcp]"
pytest -v                # 1113 个单元测试
```

欢迎贡献！请先阅读 [CONTRIBUTING.md](CONTRIBUTING.md)；变更记录见 [CHANGELOG.md](CHANGELOG.md)。

## Windows 桌面启动器

不想碰命令行？到 Release 页下载启动器（`launcher-v*`）：**`edream-launcher-setup-<版本>.exe`** 安装程序，或 **`edream-launcher-<版本>-win64.zip`** 便携版（解压即用）。启动器是「exe + `_internal/`」的多文件目录。

| 功能 | 说明 |
|---|---|
| 核心包引导 | 启动器本体是空壳：首次进入从 GitHub Release 下载预打包核心（Python + edream + 全部依赖），解压到 `runtime/core` 后由它提供服务；之后在「核心」页一键检查更新 |
| 完整性校验 | 下载后先比对 GitHub 官方发布的 `edream-core-win64.zip.sha256` 再解压；校验失败自动换下一个源，取不到官方校验值时标记「未校验」并告警 |
| 中国用户镜像 | 内置多个 GitHub 加速前缀（只接受 https），下载前并发测速选最快，失败自动换下一个；镜像列表与「直连优先」可在「核心」页改写 |
| 启停服务 | 控制台页一键启动 / 停止 edream 服务，实时状态与日志预览 |
| 管理面板 | 点「打开管理面板」在窗口内嵌加载 WebUI（仪表盘 / 对话 / 设置 / 插件 / 日志），非外部浏览器 |
| 配置编辑 | 图形表单改语言模型 / 人格 / 记忆 / 情绪 / 文档助手 / MCP / 面板参数（含 MCP 服务器列表），每项带中文说明，密钥密码框不回显；平台接入与多个模型服务在管理面板里添加 |
| 系统托盘 | 最小化到托盘、开机自启、托盘快捷启停 |
| 环境自举 | 首次启动服务自动生成默认 `edream.toml`（exe 同目录不可写时回退 `%LOCALAPPDATA%\EDream`），并确保启用 WebUI |
| 关于页 | 跳转 B站主页与 GitHub 仓库，列出作者、许可证与界面素材来源；「检查启动器更新」查到新版本后给出下载入口 |
| 启动流程窗口 | 双击 exe 后第一个出现，显示启动步骤与日志；构造失败时展示原因与「重试」，崩溃日志写入 `runtime/startup-error.log`；每步同时写入 `%TEMP%\edream-startup.log`，某一步卡住超过 3 秒会把主线程栈追加进日志 |

实现对齐 AstrBot 桌面端的「原生启动首页 + WebView 面板套壳」形态（PySide6 + QtWebEngine + QtSvg，GPL-3.0）。源码在 `launcher/`，打包规格 `launcher/launcher.spec`（空壳，onedir）与 `launcher/core.spec`（核心包），安装脚本 `launcher/installer/edream-launcher.iss`（Inno Setup），Windows 构建 workflow 为 `.github/workflows/launcher.yml`。启动器与核心各自独立编号、分开发布：核心打 tag `v*`（构建 `edream-core-win64.zip` + `.sha256` 附到核心 Release），启动器打 tag `launcher-v*`（构建 onedir 目录后编译成安装程序 `edream-launcher-setup-<版本>.exe` 与便携 zip `edream-launcher-<版本>-win64.zip`，附到启动器自己的 Release）；核心可在启动器的「核心」页一键更新，启动器自己的新版本在「关于」页检查后手动下载安装。**免安装**：`edream-launcher-setup-<版本>.exe /TASKS="portablemode" /VERYSILENT /DIR=D:\EDream` 只解压文件，不写注册表、不建快捷方式（也可以在安装向导里勾选「便携模式」）。Linux / macOS 用户请直接使用命令行方式。

> 启动器配置与 QQ 风控免责声明同上：项目只做标准协议客户端，不分发、不内置任何 QQ 协议端。

## 许可证

[GPL-3.0](LICENSE) © MuHan Studio

> 本项目基于 GPL-3.0 开源：任何分发或修改版本均须以同协议开源并提供完整源代码。
