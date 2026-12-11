# PROJECT_STATE — 慕寒忆梦

> 每次会话先读这份文件，再决定继续或改方向。

## 当前阶段

M4（配置热更 + B站签名修复 + 发布工程）已交付且通过验收（严过关初判 fail → 打回修复 → 复验 pass）—— 下一步 M5（游戏陪玩 Beta + 全平台 adapter + 插件市场/MCP，游戏陪玩为用户指定优先后续项）

## 已完成

- 方案定稿：`/workspace/慕寒忆梦项目方案-v0.2.md`；M3 专项设计 `/workspace/慕寒忆梦-对话隔离与关系系统专项设计-v0.5.md`；实施 Spec `docs/SPEC-v0.5.md`（1170 行，D0/B1-B6 裁决全锁）
- M0 核心大脑骨架：提交 309eb1e
- M1 三层记忆+情绪引擎+QQ双轨：提交 3e44a59，QA pass
- M2 反思进化+B站投喂+WebUI v1：提交 b21d352，142/142，QA pass（真浏览器双断点截图）
- M3 对话隔离+好感信任+主动回复：182/182，QA pass（2 次变异验证、B2 隐私端到端实证、6 端点契约）
- 改名「慕寒忆梦」(MuHan EDream)：提交 5c340a9，零旧名残留
- M4 配置热更+B站WBI签名+发布工程：**207/207 全绿，QA 复验 pass**
  - 热更：apply_runtime_patch 先校验后应用（失败零污染有测试），PUT 响应 {saved, reloaded, restart_required}，GET 键不变
  - WBI：官方 64 项混淆表 + 官方文档示例向量硬断言（QA 独立复算逐字节命中）；镜像测试已斩断（AST 硬断言+硬编码期望）
  - 发布工程：README 里程碑/架构段更新至 M4；新增 CHANGELOG.md、CONTRIBUTING.md

## 进行中

- 无

## 待决策

- ~~GitHub 推送~~ ✅ 2026-12-11 完成：https://github.com/bilibiliHaoziyao/edream-bot（GPL-3.0，tag v0.1.0 Release 已自动发布，含 sdist/wheel，CI 全绿）
- B站真实端到端冒烟：签名正确性已达离线最高证据等级，上线前建议连真实 B站跑一次 popular() 留档（-352 实际解除情况未实测）
- 主动回复"新用户首次打分前"：当前 50≥40 会低频主动（D0 意图）；若要禁止需加零互动闸门，待产品决策

## 下一步

1. M5：游戏陪玩（Beta，用户指定后续加）+ 微信/抖音/B站 adapter + 插件市场 + MCP
2. 仓库运维：Topics/About 完善、旧仓库 edream 阴影清理（已改名 edream-bot，旧 SHA 短期可访问，正式用户无感知）

## QA advisory 台账

- ~~M1 三条~~ / ~~M2#1/#2~~ / ~~M3#1~~（已清账）
- ~~M2#3 [P2] B站 -352~~（M4 已修：WBI 签名+cookie，QA 复验 pass；真实端到端未连网）
- ~~M4 P0×2~~（WBI 表抄错 + 镜像测试：已修复并复验 pass）
- [ ] M3#2 [P2] /api/logs 记录脱敏计数行（无隐私内容，设计允许，无需修）
- [ ] M3#3 [P2] QA 未亲自重跑 chromium 截图（视觉项由主理人负责，无需修）
- [ ] M4#1 [P3] 若干文件超 300 行属 M3 既有状态，后续重构里程碑处理
- [ ] M4#2 [P2] persona 热更不写 PersonaStore，反思任务可能覆盖手改 prompt——待产品确认意图

## 约定备忘

- WebUI 样式直接照搬 AstrBot（用户指定，防 AI 味）
- GPL-3.0 / CLI 构建 / 不出 debug 产物 / CI 成功发 Release 并自动清理失败 run
- 拿不准必追问；未提及的惯例自行按既定习惯补全
- **起草模式**：高性能模型只出方案不动项目，用户说"开工/开始实施"才切执行模式
- **用户授权"开工我睡觉了"时**：前端确认闸门跳过，autonomous 推进到验收，交付说明注明
- 游戏陪玩：用户 2026-12-11 指示"后续加"，排在 M5
