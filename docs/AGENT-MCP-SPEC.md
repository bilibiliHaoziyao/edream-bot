# Agent 文档助手与 MCP 客户端 — 0.3.0 实施 Spec

> 日期：2026-12-13　状态：已实施（默认关闭）
> 目标：让忆梦「能动手完成文档任务」（对齐 AstrBot 的 Agent 形态），并能把外部 MCP server 的工具接进来。

## 1. Agent 文档助手

### 1.1 配置

```toml
[agent]
enabled = false                    # 默认关闭
workspace = "~/.edream/workspace"  # 沙箱工作区：所有文件操作限制在此目录内
allow_write = true                 # false 时只有读取与搜索类工具
max_tool_rounds = 8                # 单次决策最多几轮工具调用（默认决策引擎是 3）
max_read_chars = 8000              # 单次读文本的截断长度
max_file_bytes = 8388608           # 单文件 8MB 上限
max_list_entries = 200             # 列目录最多返回多少项
```

`agent.*` 在启动时装配，改动只落盘并标记「需重启」。

可选依赖：`pip install "edream[agent]"`（python-docx / openpyxl / reportlab / pypdf）。缺少时对应工具返回明确报错与安装命令，不影响其余工具。

### 1.2 工具

| 工具 | 作用 | 写操作 |
|---|---|---|
| `workspace_list` | 列目录（返回路径 / 类型 / 大小 / 修改时间） | 否 |
| `workspace_read` | 读纯文本文件（md / txt / 代码） | 否 |
| `workspace_search` | 按关键词或正则搜索文本文件，返回文件、行号与内容 | 否 |
| `doc_read_docx` / `doc_read_xlsx` / `doc_read_pdf` | 读取 Office / PDF 内容 | 否 |
| `workspace_write` | 写文本文件（可追加） | 是 |
| `doc_create_docx` | 生成 Word：标题 + 段落（`#` / `##` 开头自动变标题） | 是 |
| `doc_create_xlsx` | 生成 Excel：二维数组，首行加粗为表头 | 是 |
| `doc_create_pdf` | 生成 PDF：内置 CJK 字体，不依赖系统字体 | 是 |

`allow_write = false` 时写类工具既不出现在工具表里，被强行调用也会被拒绝。

### 1.3 沙箱边界

`edream/agent_tools/workspace.py`：先用 `Path.resolve()`（同时解析符号链接）再判定是否落在根目录内，因此以下全部拒绝：

- `../` 形式的越界、绝对路径、`~` 开头路径；
- 指向工作区外的软链接；
- 超过 `max_file_bytes` 的读写；
- 二进制文件用 `workspace_read` 读取（提示改用对应的 doc_read_* 工具）。

### 1.4 与模型的关系

- 启用后 system prompt 追加一段工作区说明（路径、能做什么、完成后如何答复）。
- 工具通过 `ToolRouter` 与插件工具、MCP 工具合并后交给决策引擎；同名先到先得。
- 工具输出与插件工具走同一套限长（`core.max_tool_output_chars`）与可选脱敏策略。

## 2. MCP 客户端

### 2.1 配置

```toml
[mcp]
enabled = false          # 默认关闭
tool_timeout = 60.0      # 单次工具调用超时

# stdio：以子进程启动
# servers = [{ name = "files", transport = "stdio", command = "npx", args = ["-y", "@modelcontextprotocol/server-filesystem", "."], env = { TOKEN = "x" } }]
# sse / http：连接远端
# servers = [{ name = "remote", transport = "sse", url = "https://example.com/sse" }]
```

`name` 只允许字母 / 数字 / 下划线 / 连字符，且不能重复；`mcp.*` 同样是启动时装配。

可选依赖：`pip install "edream[mcp]"`（官方 `mcp` SDK）。没装时 `start()` 记一条错误日志后返回，不影响服务启动。

### 2.2 行为

- 只做客户端：连接配置里的 server，`initialize` → `list_tools` → 把工具以 `mcp_<server>_<tool>`（非法字符替换为 `_`，最长 64，重名加序号）登记进工具表。
- 调用失败、超时、server 返回 `is_error` 时，错误信息原样回喂模型，让它自己决定怎么办。
- 单个 server 连不上只记日志并在启动输出里标 `⚠`，其余 server 照常可用。
- 生命周期：`start()` 与 `stop()` 必须在同一个任务里调用（底层 stdio / SSE 由 anyio 任务组托管，跨任务关闭会报 cancel scope 错误）；`edream start` 已保证这一点。

## 3. 工具路由

`edream/core/tool_router.py`：每个来源实现 `tool_schemas()` 与 `run_tool_call(call, event)`（可选 `tool_timeout`）。路由负责合并、去重、按来源超时与异常隔离。插件管理器、Agent 工具集、MCP 管理器都满足这份契约。

## 4. 测试

- `tests/test_agent_tools.py`：沙箱越界（含软链接）、读写搜索、docx / xlsx / pdf 往返、只读模式、缺依赖报错、路由合并与隔离、AgentCore 端到端（模型要工具 → 真的生成 docx → 回喂 → 回复）。
- `tests/test_mcp_client.py`：配置校验、TOML 往返、**真实 stdio server**（`tests/fixtures/mcp_echo_server.py`）的工具发现与调用、坏 server 隔离、工具名清洗。
