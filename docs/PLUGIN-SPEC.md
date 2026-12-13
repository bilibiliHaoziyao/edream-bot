# 插件开发手册（api_version = 1）

0.2.0 起，忆梦支持**用户自己安装、自己编写**插件。插件与主服务同进程运行，能注册四类能力：

| 能力 | 注册方式 | 说明 |
|---|---|---|
| 指令 | `ctx.register_command` | 用户发 `/指令 参数` 时直接执行，**不进 LLM** |
| AI 工具 | `ctx.register_tool` | 模型自己决定何时调用（function calling） |
| 事件钩子 | `ctx.on` | `message` / `reply` / `start` / `stop` |
| 定时任务 | `ctx.schedule` | 按秒间隔在后台跑 |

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

`permissions` 可选值：`commands` `tools` `hooks` `schedule` `network` `storage` `messages`。
**权限是告知，不是沙箱**：插件与主服务同进程，装上就拥有这些能力；`ctx.require()` 只在开发期拦下「用了没声明的能力」。所以安装来源必须可信。

## 2. 入口与 ctx API

```python
def setup(ctx):
    ...
```

| ctx 成员 | 说明 |
|---|---|
| `ctx.register_command(name, handler, *, description, usage, aliases)` | 需 `commands` 权限 |
| `ctx.register_tool(name, handler, *, description, parameters)` | 需 `tools` 权限；`parameters` 是 JSON Schema |
| `ctx.on(event, handler)` | 需 `hooks` 权限 |
| `ctx.schedule(interval_seconds, handler, *, name)` | 需 `schedule` 权限 |
| `await ctx.send(platform, user_id, text)` | 主动发消息，需 `messages` 权限 |
| `ctx.data_dir` | 插件私有数据目录（自动创建） |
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
| `start` / `stop` 钩子 | `async def h(ctx)` | 无 |
| 定时任务 | `async def h(ctx)` | 无 |

`event` 是 `MessageEvent`：`platform` / `user_id` / `content` / `group_id` / `sender_name` / `chat_type` / `timestamp` / `event_id`。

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
