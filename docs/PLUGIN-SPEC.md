# 插件开发手册（api_version = 1）

0.2.0 起，忆梦支持**用户自己安装、自己编写**插件。插件与主服务同进程运行，能注册五类能力：

| 能力 | 注册方式 | 说明 |
|---|---|---|
| 指令 | `ctx.register_command` | 用户发 `/指令 参数` 时直接执行，**不进 LLM** |
| AI 工具 | `ctx.register_tool` | 模型自己决定何时调用（function calling） |
| 事件钩子 | `ctx.on` | `message` / `reply` / `start` / `stop` |
| 定时任务 | `ctx.schedule` | 按秒间隔在后台跑 |
| 平台接入（0.4.6） | `ctx.register_adapter` | 注册一种可添加的平台，用户在面板「设置 → 平台接入」里添加实例 |

## 1. 插件长什么样

目录包（推荐）：

```
plugins/
  weather/
    plugin.toml      # 清单（必填）
    __init__.py      # 入口，暴露 setup(ctx)
```

单文件（随手写）：

```
plugins/
  weather.py         # 顶层 PLUGIN_META = {...}（可选，缺省按文件名与 docstring 推导）
```

插件目录与 `edream.toml` 同级（`plugins/`），内置插件不在磁盘上。

### plugin.toml

```toml
name = "weather"            # 唯一标识：小写字母/数字/下划线/连字符，字母或数字开头
version = "1.0.0"
description = "查天气"
author = "你"
api_version = 1             # 插件 API 版本，不匹配会被拒绝加载
entry = "__init__"          # 入口模块（目录包默认 __init__，可写子模块如 tools.weather）
permissions = ["commands", "tools", "network"]
```

`permissions` 可选值：`commands` `tools` `hooks` `schedule` `network` `storage` `messages` `adapters`（0.4.6，注册平台接入适配器）。
**权限是告知，不是沙箱**：插件与主服务同进程，装上就拥有这些能力；`ctx.require()` 只在开发期拦下「用了没声明的能力」。所以安装来源必须可信。

## 2. 入口与 ctx API

```python
def setup(ctx):
    ...
```

| ctx 成员 | 说明 |
|---|---|
| `ctx.register_command(name, handler, *, description, usage, aliases, admin_only)` | 需 `commands` 权限；`admin_only=True`（0.4.5）表示仅管理员可执行 |
| `ctx.register_tool(name, handler, *, description, parameters)` | 需 `tools` 权限；`parameters` 是 JSON Schema |
| `ctx.on(event, handler)` | 需 `hooks` 权限 |
| `ctx.schedule(interval_seconds, handler, *, name)` | 需 `schedule` 权限 |
| `ctx.register_adapter(type, factory, *, label, description, fields, risk, docs_url)` | 0.4.6：需 `adapters` 权限；注册一种可添加的平台，见第 10 节 |
| `await ctx.send(platform, user_id, text)` | 主动发消息，需 `messages` 权限 |
| `ctx.commands()` | 0.4.5：全部已注册指令的只读快照（`CommandEntry` 列表，含别名与 `admin_only`） |
| `ctx.manager` / `ctx.config_path` | 0.4.5：插件管理器 / 配置文件路径（写配置、触发重载时用） |
| `ctx.data_dir` | 插件私有数据目录（自动创建）；需 `storage` 权限 |
| `ctx.logger` | 独立 logger（`edream.plugins.<name>`） |
| `ctx.config` / `ctx.agent` / `ctx.profiles` | 宿主对象，逃生舱 |
| `ctx.require(permission)` | 未声明权限时抛 `PluginError` |

### handler 签名

| 类型 | 签名 | 返回 |
|---|---|---|
| 指令 | `async def h(ctx, event, args: str)` | `str` 回复；`None` 不回复 |
| 工具 | `async def h(args: dict, event)` | `str`（回喂给模型） |
| `message` 钩子 | `async def h(ctx, event)` | `None` 照常；`HookResult(stop=True)` 丢弃；`HookResult(reply="...")` 直接回复 |
| `reply` 钩子 | `async def h(ctx, event, reply)` | 新文本（改写）或 `None` 保持 |
| `llm_request` 钩子（0.4.2） | `async def h(ctx, request)` | 无；就地改写 `request.system_prompt` / `request.prompt` / `request.contexts` |
| `start` / `stop` 钩子 | `async def h(ctx)` | 无 |
| 定时任务 | `async def h(ctx)` | 无 |

`event` 是 `MessageEvent`：`platform` / `user_id` / `content` / `group_id` / `sender_name` / `chat_type` / `timestamp` / `event_id` / `is_at`（0.4.5，这条消息是否 @ 了机器人自己）。

`llm_request` 钩子在决策引擎调用 LLM 之前触发，`request` 是 `edream.core.decision.LLMRequest`（字段与 AstrBot 的 `ProviderRequest` 对齐：`system_prompt` / `prompt` / `contexts` / `session_id` / `image_urls` / `func_tool` / `event`），改完按新值重新组装消息。

所有调用都包了超时（默认 15 秒）与异常捕获：插件出错只会得到一条错误文本或日志，不会拖垮主服务。

**handler 必须是 `async def`**，注册时就会校验——同步函数会阻塞事件循环、拖住心跳，直接拒绝并给出明确原因。

工具返回的内容回喂模型前会按 `core.max_tool_output_chars`（默认 2000 字）截断；`core.sanitize_tool_output`（默认关闭）开启后，还会把疑似 QQ/群号与具体时间替换成占位符，避免插件工具绕过回复层的隐私脱敏。

## 3. 完整示例

```python
"""天气插件。"""

from __future__ import annotations

import httpx
from typing import Any


def setup(ctx: Any) -> None:
    async def weather_command(_ctx: Any, event: Any, args: str) -> str:
        city = args.strip() or "北京"
        return f"{city}：晴，18℃（示例数据）"

    ctx.register_command("weather", weather_command, description="查天气", usage="/weather 城市")

    async def weather_tool(args: dict[str, Any], event: Any) -> str:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get("https://example.com/api", params={"city": args["city"]})
            return resp.text[:500]

    ctx.register_tool(
        "get_weather",
        weather_tool,
        description="查询指定城市的实时天气",
        parameters={
            "type": "object",
            "properties": {"city": {"type": "string", "description": "城市名"}},
            "required": ["city"],
        },
    )

    async def on_start(_ctx: Any) -> None:
        ctx.logger.info("天气插件已就绪")

    ctx.on("start", on_start)
```

## 4. 安装与管理

| 方式 | 操作 |
|---|---|
| WebUI | 插件页 → 选 `.zip`/`.py` 或填直链 URL →「预览权限」→ 确认安装；列表里可启用/停用/重载/卸载 |
| CLI | `edream plugin new 名字`（生成骨架）、`list`、`install <路径或URL> [-y]`、`remove`、`enable`、`disable` |
| 手动 | 把目录包或 `.py` 丢进 `plugins/`，重启服务 |

CLI 只做文件与状态操作，**不执行插件代码**；真正加载在 `edream start`（或 WebUI 的重载）。

## 5. 调试

- 启动日志会打印「插件: 已加载 N 个（指令 x / 工具 y / 定时 z）」，加载失败的插件会逐条给出原因。
- WebUI 插件页每个卡片显示权限、已注册能力数量与错误信息。
- 常见错误：清单字段不合法、`api_version` 不匹配、用了未声明的权限、缺少 `setup(ctx)`、指令/工具重名。
- 工具没被模型调用？确认 provider 支持 function calling——不支持的 provider（如 mock）会自动降级为纯文本对话。
- 打包版（`edream-launcher.exe`）只带 edream 自身依赖：插件要用第三方库时，把它放进插件目录并自行 `sys.path` 处理，或改用标准库实现。

## 6. 兼容

`api_version` 目前只有 `1`。edream 升级插件 API 时会新增版本号，旧插件继续按旧版本加载，直到对应版本被移除。

## 7. 更新与回滚（0.3.0）

插件作者只需要提供一个「更新地址」，忆梦负责比较版本、备份与回滚。

### 7.1 声明更新地址

两种方式任选其一（`update_url` 优先于安装来源）：

```toml
# plugin.toml
name = "weather"
version = "1.2.0"
update_url = "https://example.com/weather.json"
```

或者从 URL 安装时，忆梦会把安装地址记进 `plugins/state.json` 的 `sources`，之后按同一地址检查更新。

### 7.2 发布清单 JSON（推荐）

更新地址指向一份小清单时，**检查更新只下载这份清单**，不下载插件包、不执行任何代码：

```json
{
  "name": "weather",
  "version": "1.3.0",
  "url": "https://example.com/weather-1.3.0.zip",
  "notes": "新增空气质量接口"
}
```

`url` 省略时表示「更新地址本身就是插件包」（`.zip` / `.py` 直链）：检查更新会下载包并用 AST / tomllib 读清单，同样不执行代码。清单里的 `name` 必须与本地插件名一致，否则拒绝更新。

### 7.3 版本比较

按语义化版本：`1.10.0 > 1.9.9`（数值比较）、`1.0.0-beta < 1.0.0`（预发布低于正式版）、`v` 前缀与缺省段（`1.2` ≡ `1.2.0`）都能识别。解析不了的版本号退化为字符串比较，不会让更新流程崩掉。

### 7.4 命令

| 操作 | CLI | WebUI |
|---|---|---|
| 检查更新 | `edream plugin check-update [名字]`（留空查全部） | `POST /api/plugins/{name}/check-update` |
| 更新到最新 | `edream plugin update 名字 [--force] [--no-backup]` | `POST /api/plugins/{name}/update` |
| 回滚 | `edream plugin rollback 名字 [--version X]` | `POST /api/plugins/{name}/rollback` |

- 远端版本不比本地新时，`update` 直接报错（`--force` 可强制重装）。
- 更新前自动把旧版备份到 `plugins/.backup/<名字>/<版本>/`；`rollback` 默认回到最近一次备份。
- 内置插件随主程序更新，不支持单独更新。

## 8. AstrBot 插件兼容（0.4.2）

忆梦可以加载 AstrBot 生态的插件：插件页分「原生插件」与「AstrBot 插件」两栏，安装方式相同（上传 `.zip` 或填直链），后端按清单文件自动识别——有 `metadata.yaml` / `metadata.yml` 的按 AstrBot 插件处理，否则按原生插件。

### 8.1 识别与加载

```
plugins/
  my_plugin/
    metadata.yaml     # name / desc / version / repo / author
    main.py           # 继承 Star 的插件类（可带 @register 装饰器）
```

- 加载前会把 `astrbot.api.*` 桩模块装进 `sys.modules`，所以插件里的 `from astrbot.api.star import Star` 等导入照常可用；`main.py` 作为包内模块导入，`from .utils import x` 可用。
- 找到继承 `Star` 的类后实例化并调用 `initialize()`；卸载 / 停用时调用 `terminate()`。
- 名字取 `metadata.yaml` 的 `name`，要求是合法的 Python 标识符。

### 8.2 已转译的 API

| AstrBot | 忆梦 |
|---|---|
| `@filter.command("x", alias={...})` | 指令（`/x 参数`）；处理器签名里的额外参数按类型注解从参数串解析 |
| `@filter.llm_tool("name")` | 模型工具；参数 schema 从函数注释的 `Args:` 段解析（`名字(类型): 说明`） |
| `@filter.event_message_type(...)` / `@filter.regex(...)` | `message` 钩子（带类型 / 正则过滤）；`event.stop_event()` 终止事件 |
| `@filter.permission_type(ADMIN)` | 管理员判定：`[admin] users` 与 `[plugins.astrbot] admins` 里的用户 id，控制台始终算管理员；非管理员执行时回一条「仅管理员可用」（0.4.5 起不再是静默不回应）。只标 `GROUP_ADMIN` / `SHARED_GROUP_ADMIN` 也按仅管理员处理（拿不到平台的群管理员信息，保守判定）；带 `MEMBER` 位按人人可执行 |
| `@filter.platform_adapter_type(...)` | 平台过滤，按平台类型判定（`qq_official` / `qq_onebot` / `console`），不是实例 id |
| `@filter.on_llm_request()` | `llm_request` 钩子，可改写 `req.system_prompt` / `req.prompt` / `req.contexts` |
| `@filter.on_decorating_result()` | `reply` 钩子（改写最终出站文本） |
| `@filter.on_astrbot_loaded()` / `on_plugin_loaded()` | `start` 钩子（运行期安装 / 启用 / 重载的插件也会触发） |
| `@filter.on_plugin_unloaded()` | `stop` 钩子 |
| `event.plain_result` / `chain_result` / `set_result` / `send` / `request_llm` | 结果落地（多条 yield 逐条发送；`request_llm` 用给定 prompt 调一次主模型，带上 `system_prompt` / `contexts`） |
| `context.get_config()` / `send_message()` / `register_llm_tool()` / `register_task()` / `get_using_provider().text_chat()` / `llm_generate()` / `get_all_stars()` / `reload_star()` | 对接宿主 |

消息链里的图片 / 语音 / 视频 / @ / 回复等富媒体组件会转成占位符（`[图片]`、`[语音]`…）。

0.4.7 起的行为：

- **指令过滤器不匹配时消息继续交给模型处理**（平台 / 权限 / 消息类型不匹配都不再把消息吞掉）。
- `event.send(...)` 不 await 也会发出去（同步处理器在线程里跑，没人 await 的协程以前会静默丢失）；`await event.send(...)` 照常。
- `context.register_task()` 登记给插件管理器，插件卸载 / 停用时随插件取消。
- `context.reload_star()` 只能重载插件自己。
- `context.get_config()` 返回的是整份配置（含模型密钥）——AstrBot 插件与主服务同进程，权限是告知而非沙箱，安装来源必须可信。
- 一个方法上叠多个 `@filter.command` 会全部登记；`@filter.command("x", sub_command="y")` 只在 `/x y` 时命中。

### 8.3 没转译的部分

- `command_group` / `custom_filter` / `after_message_sent` / `on_llm_response` / `on_agent_*` / `on_using_llm_tool` / `on_llm_tool_respond` / `on_waiting_llm_request` / `on_platform_loaded` / `on_plugin_error` / `button_action` / `ui_action`：**不报错、也不执行**，会列在插件卡片的「未转译的处理器」里。
- `context.get_db()` / `register_web_api()` / `get_platform()` / 自定义 Provider / 文转图 / 流式发送：调用时抛 `NotImplementedError`（同时也是 `AttributeError`，`hasattr` 探测按「没有这个属性」处理），错误信息写明缺的是哪个 API。
- 插件自己的 `_conf_schema.json` 配置项没有接入，`Star` 的 `config` 传入空字典。
- AstrBot 插件不支持在线更新（`repo` 是仓库主页而不是发布清单），重新安装即可。

## 9. 唤醒、指令与管理员（0.4.5）

### 9.1 指令什么时候会被执行

0.4.5 起忆梦默认开启唤醒门控：只有被唤醒的消息（@ 他、句首 `/`、句首唤醒词、私聊）才会走到插件层，未唤醒的消息只进短期上下文。

- **指令自带唤醒**：`/指令 参数` 的句首 `/` 本身就是唤醒触发，所以指令照常执行。
- **点名后可以省略斜杠**：消息 @ 了机器人或以唤醒词开头时，`@忆梦 help` 与 `/help` 等价；没点名时 `help` 只是普通聊天，不会被当成指令。
- **钩子只看得到被唤醒的消息**：`message` 钩子（含 AstrBot 的 `event_message_type` / `regex` 处理器）不再收到未唤醒的群消息——否则钩子一回复就等于没被叫到也开口。要让每条消息都过钩子，把 `[wake] enabled` 设为 `false`。
- **指令回复照常写进会话历史**，忆梦后续能接上；先清空会话的指令（如 `/reset`）清空后只留下它自己这一来一回。
- 指令没被唤醒机制拦截：只要 `[wake] enabled = false`，就是 0.4.4 之前的「每条消息都判断」。

### 9.2 管理员

`register_command(..., admin_only=True)` 的指令只对管理员执行，其余用户会收到一条「仅管理员可用」的提示。管理员 = `[admin] users` 与 `[plugins.astrbot] admins` 里的用户 id，外加面板「对话」页与命令行（平台标识为 `console`）。

```python
ctx.register_command(
    "clear",
    clear_command,
    description="清空自己的缓存",
    usage="/clear",
    admin_only=True,          # 非管理员执行时由主程序直接拒绝，不会进 handler
)
```

### 9.3 内置系统指令插件

`system` 是随主程序发布的内置插件（不出现在插件目录里、不可卸载），提供 `/help` `/status` `/admin` `/reload` `/preset` `/reset`。`/help` 汇总**全部插件**的指令，所以你的指令只要在启动时注册成功，就会自动出现在帮助里；带 `admin_only` 的指令会标 🔒。

- 系统指令的指令名**可让位**：你的插件无论全量加载、重载还是启用，都能拿到 `help` / `status` 等名字——撞到主名时系统那条整条摘除，只撞到别名时仅让出别名，不会让你的插件加载失败；系统自己后加载撞名则跳过那一条。
- 想知道当前注册了哪些指令，可在 handler 里调 `ctx.commands()`。
- 需要重载插件或写配置时用 `ctx.manager`（`reload` / `load_all` / `list_plugins`）与 `ctx.config_path`（配合 `edream.webui_api.save_config_file`）。

## 10. 注册平台接入适配器（0.4.6）

平台接入是「添加式」的：每种平台是一个**类型**（字段表 + 工厂函数），用户在面板「设置 → 平台接入」里添加任意多个**实例**。插件可以用 `ctx.register_adapter` 注册自己的平台类型——比如对接你自己部署的第三方桥接服务。

```python
from edream.adapters.base import BaseAdapter, ParsedInbound, ReplyTarget


class BridgeAdapter(BaseAdapter):
    platform_type = "my_bridge"        # 平台类型；实例 id 由用户在面板里定

    def __init__(self, instance_id: str, config: dict, agent) -> None:
        super().__init__(agent, instance_id)
        self._url = config["url"]

    async def start(self) -> None:     # 启动接入（幂等）
        self.register()                # 挂上出站通道：回复按实例 id 路由回来
        self._running = True

    async def stop(self) -> None:      # 停止并释放资源（幂等）
        self._running = False

    async def send(self, target: ReplyTarget, text: str) -> None:
        ...                            # target.chat_type / chat_id / msg_id / meta

    def parse(self, raw: dict) -> ParsedInbound | None:
        ...                            # 平台消息 -> ParsedInbound，再 self.ingest(parsed)


def setup(ctx):
    ctx.register_adapter(
        "my_bridge",
        lambda instance_id, config, agent: BridgeAdapter(instance_id, config, agent),
        label="我的桥接",
        description="对接自建的桥接服务",
        risk="桥接服务由你自己部署并承担风险",       # 面板会醒目展示
        docs_url="https://example.com/bridge",
        fields=[
            {"name": "url", "label": "地址", "required": True, "hint": "ws://主机:端口"},
            {"name": "token", "label": "令牌", "type": "secret"},
            {"name": "interval", "label": "轮询间隔", "type": "float", "default": 8.0},
        ],
    )
```

- **需要 `adapters` 权限**；宿主没有接入平台注册表（只有 `edream start` 服务模式有）时抛 `PluginError`。
- **`fields`**：`FieldSpec` 或同结构的 dict（`name` / `label` / `type` / `required` / `default` / `hint` / `placeholder` / `options`）。`type` 可选 `str` `text` `secret` `int` `float` `bool` `select` `strlist`；`secret` 字段在面板与接口里只回掩码。面板据此生成「添加平台」表单，后端据此校验配置（未知键、缺必填、类型不对都拒绝）。
- **工厂签名**：`factory(instance_id: str, config: dict, agent) -> BaseAdapter`，`config` 已按字段表校验并补好默认值。实例 id（`self.platform`）是消息的路由键，事件里的 `platform` 字段与出站通道都用它；`self.platform_type` 是类型名。
- **入站**：`ParsedInbound(chat_type, chat_id, sender_id, content, msg_id=, sender_name=, is_at=, meta=)`，然后 `self.ingest(parsed)`。`meta` 是平台专有的出站上下文（如会话令牌），回复时原样放在 `ReplyTarget.meta` 里带回 `send`。
- **热插拔**：注册后用户就能添加这种平台的实例；插件卸载 / 停用 / 重载时，它注册的类型一并摘掉，正在跑的实例由托管器停掉，重新加载后按新实现重建。启动失败的实例只影响它自己，错误显示在面板的实例卡片上。
- **不能抢内置类型的名字**（`qq_official` / `qq_onebot` / `wechat_ilink` / `wecom` / `douyin` / `bilibili`）；同名注册会让插件加载失败。
- `BaseAdapter` 还提供 `running`（面板状态）、`detail`（一行运行细节）、`discard_targets(event_ids)`（出站目标清理，默认实现即可）。
- `connected`（0.5.0，只读属性，默认等同 `running`）：是否真的连着平台。会自己重连的适配器可以覆盖它——断线重连期间 `running` 为真、`connected` 为假，面板会显示「重连中」，掉线邮件提醒也按它判定。**它是只读属性，子类不要用 `self.connected = ...` 赋值。**
