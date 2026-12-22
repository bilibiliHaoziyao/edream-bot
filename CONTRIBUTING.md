# 贡献指南

感谢关注「慕寒忆梦」！提交贡献前请先阅读本指南。

## 开发环境

```bash
git clone https://github.com/bilibiliHaoziyao/edream-bot.git && cd edream-bot
python3.11 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/pytest -v          # 全量测试必须全绿
```

- Python 3.11+，全异步架构（asyncio）。
- 离线可用：默认 `mock` provider 与本地哈希嵌入器，无需任何 API Key 即可跑通全部测试。

## 分支协作流程

- `main`：稳定发布分支，开启分支保护，**禁止直接推送**；所有改动必须通过 Pull Request 合并进入。
- `develop`：日常开发与测试分支。功能、修复、文档改动先提交到 `develop`（或从 `develop` 拉出功能分支再合并回来），推送后 CI 会自动运行测试。
- 发布流程：确认 `develop` 测试通过后，由 `develop` 向 `main` 提交 Pull Request；合并后在 `main` 上打版本标签（核心 `v*`、启动器 `launcher-v*`），由标签触发构建与 Release。

## 提交前检查

1. **测试全绿**：`pytest -q`，不许 skip、不许删除既有测试来迁就新实现。
2. **分层纪律**：依赖方向必须为 `adapters → core → memory/emotion → llm`，下层禁止 import 上层。
3. **最小改动**：一次 PR 解决一件事；diff 应能用一句话解释。
4. **新功能必须带测试**，测试要断言真实行为（非恒真断言、非只测 mock 自身）。
5. **隐私红线**：任何涉及用户对话内容的功能，日志只记计数与事件类型，不记原文；新增脱敏相关逻辑必须有 fail-closed 测试。
6. **文案**：界面与文档使用真实中文文案，不用占位文本；图标用内联 SVG，不用 emoji。

## 代码风格

- 类型标注完整（dataclass + `from __future__ import annotations`）。
- 单文件尽量不超过 300 行，单一职责；入口文件只做装配。
- 注释用中文，简洁说明"为什么"，不逐行复述代码。

## 平台接入贡献（adapter）

- 忆梦自身**不分发任何逆向协议端程序**；QQ 协议端由用户自备。
- 新平台 adapter 只实现标准/官方协议，并遵循 `edream/adapters/base.py` 的消息抽象。
- 涉及平台风控的能力（如 B站 WBI 签名）请附实现依据与降级路径。

## 提交信息

格式：`类型: 摘要`，类型取 `feat / fix / refactor / docs / test / chore`。
例如：`feat: 主动回复引擎支持免打扰时段`。

## 报告问题

请附：复现步骤、期望行为、实际行为、`pytest` 输出与运行环境（Python 版本 / OS / provider）。
涉及隐私的问题请勿直接粘贴他人对话原文。
