# PROJECT_STATE — 慕寒忆梦

> 每次会话先读这份文件，再决定继续或改方向。

## 当前阶段

**核心 0.7.5 已正式发布**：PR #20 已 squash 合入 main，tag `v0.7.5`，GitHub Release 标题为 `0.7.5`；wheel、sdist、`edream-core-win64.zip` + `.sha256` 已上传。PR CI、main CI 与 v0.7.5 的 CI Release / Launcher Build 均通过；本地 pytest 1209 通过、1 跳过。日常开发在 `develop`。

## 本轮补充（核心 0.7.5 受控分享授权，2027-01-02）

- **授权管理入口**：`edream/plugins/system.py` 新增 `/share`（别名 `/分享`），仅真实聊天平台的私聊可用；群聊、console / WebUI 管理员 token 均拒绝。`/share grant <记忆id> <接收人principal_id> <reply|proactive> <有效期小时>` 生成 5 分钟一次性确认码，`/share confirm <确认码>` 必须由同一授权人确认后才写库；同时支持 `/share list` 与 `/share revoke <授权id>`。
- **SharingGrantStore**：修复授权人分享后在私聊召回被 `sharing_grant_required` 拒绝的问题；`prepare` / `confirm` 一次性确认码；`create` 校验 `memory_subjects` 仅含授权人本人、重复有效授权幂等复用；`expire` 写 `expired` 审计并恢复无其他有效授权的记忆为 `principal`。
- **主动消息路径**：`ProactiveEngine` 接入 `SharingGrantStore`，`purpose=proactive` 的授权在 `prefilter` 开 / 关两条路径都按授权过滤，撤销后下一次主动召回立即拒绝。
- **WebUI**：`/api/sharing` 列表、创建、撤销保持关闭，由 501 占位改为 403，明确提示使用私聊 `/share` 管理，管理员 token 不代表主体同意。
- **版本与测试**：`pyproject.toml` / `edream/__init__.py` / `launcher/__init__.py::PINNED_CORE_VERSION` / `edream/plugins/system.py::MANIFEST` 升 0.7.5；全量 pytest **1209 passed, 1 skipped**；改动文件 ruff 无新增告警（`proactive.py` 仅保留 HEAD 已有 `UP041`）。
- **已发布**：PR #20 合入 main（`c7e3f5e`），tag `v0.7.5`；GitHub Release `v0.7.5` 标题 `0.7.5`，资产 `edream-0.7.5-py3-none-any.whl` / `edream-0.7.5.tar.gz` / `edream-core-win64.zip` + `.sha256`；CI 与 Launcher Build 均成功。

**核心 0.7.4 已正式发布**：PR #19 已 squash 合入 main，tag `v0.7.4`，GitHub Release 标题为 `0.7.4`；wheel 与 sdist 已上传。PR CI 与 main CI 通过；本地 pytest 1202 通过、1 跳过。

**核心 0.7.3.1 已发布**：`main` = 8593f34（PR #18 squash 合并），tag `v0.7.3.1` 已推，Release 已上传 `edream-0.7.3.1-py3-none-any.whl` / `edream-0.7.3.1.tar.gz` / `edream-core-win64.zip` + `.sha256`；CI 与 Launcher Build 均成功。启动器仍为 1.1.0.0 不变。日常开发在 `develop`（已合并 main 回 develop，`d50046e`）。

上一版本 **0.7.3 已正式发布**：`main` = 5692796，tag `v0.7.3`，Release 已上传资产；GitHub Actions 的 CI 与 Launcher Build 均成功。

## 本轮补充（核心 0.7.3.1 记忆归属与隐私隔离修复，2027-01-01）

针对 0.7.3 外部审查反馈的修复版本，只补记忆归属与隐私隔离缺口，不新增功能。

- **反思按用户隔离**：`edream/memory/reflect.py` 先经 `store.recent_users()` 取最近有记忆的用户（上限 `MAX_REFLECT_USERS=20`），再逐个用户单独发起反思请求（每条记忆带 `[user_id]` 前缀），只应用该用户自己的 `profile_updates`；不再生成 / 应用 `persona_suggestion`，不再写全局 `insights`；单用户失败只记日志不影响其余用户。`edream/memory/store.py` 新增 `recent_users()`；`edream/core/agent.py` 删除 `_insights_directive()` 及 `_insights_version`/`_insights_body` 缓存，旧表历史要点不再注入任何人的 system prompt
- **关闭群观察持久化**：迁移 v6 新增 `group_observe_state(space_id PRIMARY KEY, observe_off, updated_at, updated_by)`，`backup_tag="0.7.3.1"`；`edream/core/observer.py` 的 `__init__` 从库加载 `_group_off`；`set_group_off` 写入持久化 + 立即把该群 pending 候选全部改 `rejected`（`_reject_pending_for_space`）；`set_group_on` 清除持久化；`drain_candidates` 审核前再查一次 `space_id in _group_off` 直接拒绝
- **候选归属收紧**：`edream/core/observer.py` 的 `_FACT_RE` 只匹配第一人称事实句；新增 `_THIRD_PARTY_FACT_RE`（他/她/@某人 + 叫/是/喜欢等），命中直接不生成候选；`propose()` 去掉「记住」提示后必须以「我」开头才继续；候选统一 `epistemic_status="SELF_REPORTED"`，显式「记住」score 0.9、一般第一人称事实 0.6
- **置信度与认知状态落库**：`edream/memory/store.py::add()` 新增 `epistemic_status` / `confidence` 关键字参数（缺省仍按来源推导 + 0.5）；`observer.drain_candidates()` 审核通过时传入候选自己的值
- **权限补强**：`edream/core/access.py::PolicyService.check_memory` 中 `private` 只允许本人在私聊的 reply / proactive 读取，空间作用域一律拒绝；`audience_principal_ids` 含他人时拒绝个人作用域与非 `normal` 敏感度（原因 `audience_restricted`）；`edream/memory/store.py::_scoped_where` 同步：私聊只取自己的 `private` + `normal`（reply 额外可读自己的 `sensitive`），群 / 空间只取 `normal`，有外部听众时排除 `scope_type='principal'`
- **测试**：改写 `tests/test_reflect.py`（13 项）、`tests/test_phase5_memory.py`（全局要点不再注入）、`tests/test_access_policy.py`（+4）、`tests/test_passive_observer.py`（+4）、`tests/test_migrations.py`（v6）、`tests/test_memory_scoped.py`（+3）；全量 **1181 passed, 1 skipped**；改动文件 ruff 告警（15 项）全部为 HEAD 已有，无新增
- **版本与文档**：`pyproject.toml` / `edream/__init__.py` / `edream/plugins/system.py` / `launcher/__init__.py::PINNED_CORE_VERSION` 升 0.7.3.1；`CHANGELOG.md` 写入 `v0.7.3.1`；`README.md` 当前版本改为 0.7.3.1

## 上一版本（核心 0.7.3 群聊被动观察与发言分离，2027-01-01）

**已发布**：`main` = 5692796，tag `v0.7.3`，Release 已上传资产，CI 与 Launcher Build 均成功。

## 本轮补充（核心 0.7.3 群聊被动观察与发言分离，2027-01-01）

- **迁移 v5**：`edream/memory/migrations.py` 新增 `group_observations`（obs_id 主键 `obs-{hex}`、space_id、event_id、principal_id、content_hash、summary、observed_at、expires_at、status 默认 buffered；`ux_go_hash(content_hash)`、`idx_go_expires(expires_at)`、`idx_go_space_time(space_id, observed_at)`）与 `memory_candidates`（cand_id 主键 `cand-{hex}`、obs_id、target_principal_id、content、candidate_type、epistemic_status、score、status 默认 pending、created_at；`idx_mc_status(status, created_at)`、`idx_mc_obs(obs_id)`）；`Migration(version=5, name="passive_observer", backup_tag="0.7.3")`
- **观察器**：新增 `edream/core/observer.py` —— `PassiveObserver`（SQLite 直连 `memory.db_path`，`observe/propose/drain_candidates/prune_expired/set_group_off/set_group_on/enabled_groups/list_observations/status`）、`GroupObservationPolicy`（默认关；`mode` all/allowlist/denylist/off，`allow_principals`/`deny_principals`/`sensitive_words`/`space_policies` 按 space 的 `policy_id` 覆盖；`check_candidate` 交 0.7.2 `PolicyService` 判定）、`MemoryCandidate`/`Observation`；默认敏感词表（证件/银行卡/密码/验证码/住址/手机号/护照号）+ 手机号/身份证/邮箱正则；观察内容上限 500 字、摘要 120 字、候选同群默认 300 秒节流
- **配置**：`edream/config/m3.py` 的 `GroupConversationConfig` 增 `observe_enabled=False`、`observe_retention_hours=24`、`observe_max_buffer=200`、`observe_policy={}` 并校验（未知键/非法 mode/类型错误直接 ValueError，校验层 noqa TRY004）；`edream/webui/config_schema.json` 只加 `key_labels`（不加 fields 子路径，避免 schema 测试叶子不一致）；`edream/webui/app.js::groupMapHTML` 渲染这四项
- **调用链**：`edream/core/agent.py` 新增 `_observe_configured` / `_build_observer`（无群开启或构建失败返回 None）、`__init__` 装配 `self._observer`、`_absorb_asleep` 非唤醒分支调用 `_observe_asleep(event)`（observe + propose，异常只 warning，不改唤醒/回复）、`drain_observations()`（审核候选 + prune，Policy 通过才 `memory.add(...)` 写 `memory_records`，scope=space/group_id/normal）、`set_group_observe`（`/observe on|off` 白名单校验）、`_heartbeat_loop` 每轮后调 `drain_observations`、`sync_runtime_config` 的 conversation. 分支热更观察器（补建/换绑/关闭）、`stop()` 关闭观察器
- **指令**：`edream/plugins/system.py` 新增 `/observe off | on`（别名 `/观察`，默认不设 admin_only，由观察白名单 `allow_principals` 近似管理员）
- **WebUI**：`edream/webui_api.py` 新增只读 `GET /api/observations/status`
- **测试**：新增 `tests/test_passive_observer.py`（14 项：默认关不观察、开启后未 @ 消息不触发 LLM、候选不直接成长期记忆、默认策略拒绝敏感内容、过期清理、群隔离、私聊不观察、审核通过才入 `memory_records`、来源丢失被拒、白名单 `/observe off`、space policy 覆盖、审核阶段敏感兜底等）；更新 `tests/test_migrations.py`（v5 版本与两表）与 `tests/test_config_hot_reload.py`（逐群配置含观察字段）；全量 **1171 passed**（基线 1157 + 14）；改动文件 ruff 告警数与 HEAD 持平，新增文件清零
- **版本与文档**：`pyproject.toml` / `edream/__init__.py` / `edream/plugins/system.py` / `launcher/__init__.py::PINNED_CORE_VERSION` 升 0.7.3；`CHANGELOG.md` 写入 `v0.7.3`；`README.md` 当前版本改为 0.7.3

## 当前阶段（上一版本）

**核心 0.7.2 已发布**：`main` = 56fc406（PR #16 squash 合并），tag `v0.7.2` 已推。Release 资产已上传 `edream-0.7.2-py3-none-any.whl` / `edream-0.7.2.tar.gz` / `edream-core-win64.zip` + `.sha256`。启动器仍为 1.1.0.0 不变，0.7.2 只改核心，启动器不需要更新。日常开发在 `develop`（已合并 main 回 develop，`64e48a9`）。下一阶段按 ROADMAP §2.4 进入 0.7.3（群聊观察生成记忆候选，P1）。

## 本轮补充（核心 0.7.2 长期记忆核心重构，2027-01-01）

- **迁移 v4**：`edream/memory/migrations.py` 新增 `memory_records`（memory_id `mr_{uuid4.hex}` 主键、memory_type、content、source_principal_id、subject_ids、source_event_ids、scope_type/scope_id、epistemic_status、confidence、sensitivity、importance、occurred_at、learned_at、valid_until、expires_at、status、created_at、updated_at、vector、dim、embedding_model、metadata）、`memory_subjects`（PK(memory_id, principal_id)）、`memory_versions`（只建表不写）；索引 `idx_mr_scope(scope_type, scope_id, status)`、`idx_mr_valid`、`idx_mr_expires`、`idx_mr_created`、`idx_mr_source`、`idx_ms_principal`、`idx_mv_memory`；`Migration(version=4, name="memory_records", backup_tag="0.7.2")`
- **访问策略**：新增 `edream/core/access.py` —— `AccessContext(requester_principal_id, space_id, space_type, audience_principal_ids, purpose, now)`、`PolicyService.check_memory(record, ctx)`（状态 → 有效期 → 作用域 principal/space/global → 敏感度仅本人私聊 reply → 第三方主体，space 豁免）、`filter_context(hits, ctx) -> (allowed, denied_count)`（记录 `记忆预过滤后断言拦截`）、`record_of(hit)`
- **记忆存储切新表**：`edream/memory/store.py` 全部读写改走 `memory_records` / `memory_subjects` / `memory_evidence`；`add` 返回 `mr_...` 字符串，群聊推导 `scope_type='space' scope_id=group_id sensitivity='normal'`、私聊推导 `principal/user_id/private`，同时写 `memory_subjects` 与 `memory_evidence`；新增 `search_scoped(ctx, query, *, limit, window_days, top_k_scan)`（候选层 SQL 预过滤后打分）；`search` / `search_global` 标 DEPRECATED 保留兼容；`get/update/delete/list/count/recent/recent_count/search_admin` 全切新表并容忍整型 id 入参；`MemoryHit` 增补作用域 / 敏感度 / 有效期等字段且 `id` 即 `memory_id`
- **旧表冻结**：旧 `memories` 表不读、不写、不 DROP、不删，不导入新表（视为干扰）；`edream/core/event_store.py::evidence_for` 去掉 int 转换以兼容字符串 memory_id
- **调用链接入**：`edream/core/agent.py` 新增 `_access_context_for(events, key, purpose)`，`_recall_legacy` / `_recall_grouped` 改走 `search_scoped` + `filter_context`（`_key_for` 取会话键）；`edream/core/proactive.py::_compose` 同样切到 `search_scoped`（`purpose="proactive"`）
- **配置**：`edream/config/loader.py` 的 `MemoryConfig` 新增 `prefilter: bool = True`（可热更，不进 `_RESTART_REQUIRED_FIELDS`）；`edream/webui/config_schema.json` 登记 `memory.prefilter`
- **WebUI**：`edream/webui_api.py` 的 `PUT/DELETE /api/memories/{memory_id}` 改为 `str` 路径参数，列表 / 新增 / 搜索 / dashboard 计数 / 会话长期记忆全部切到新表（`_memory_item` 保持不变）
- **测试**：新增 `tests/test_access_policy.py`（10 项）、`tests/test_memory_scoped.py`（13 项）；更新 `tests/test_migrations.py`（v4 表集合与版本、旧记忆不导入）、`tests/test_identity.py`（归属写入 `memory_records`/`memory_subjects`）、`tests/test_phase5_memory.py`（id 改字符串按时间序断言）；全量 **1173 passed**；改动文件 ruff 告警数与 HEAD 持平（新增文件无新增告警）
- **版本与文档**：`pyproject.toml` / `edream/__init__.py` / `edream/plugins/system.py` / `launcher/__init__.py::PINNED_CORE_VERSION` 均升 0.7.2；`CHANGELOG.md` 写入 `v0.7.2`；`README.md` 当前版本改为 0.7.2
- **用户已确认的设计取舍**：旧记忆不导入新表；只写新表不双写；旧表保留但不读不写；归属键用运行时 `_owner_of`；群记忆 `scope_id` 用原始 `group_id`；`memory_versions` 只建表不写；`reflect.py` 本版不动；规则 5 对 `scope_type='space'` 豁免；`prefilter` 可回退但私聊跨用户召回不可恢复
- **已发布**：PR #16 合入 main（56fc406），tag `v0.7.2`，CI + Launcher Build 均通过，Release `v0.7.2` 含 whl / tar.gz / `edream-core-win64.zip` + `.sha256`；main 已合并回 develop（`64e48a9`）

## 当前阶段（上一版本）

**核心 0.7.1 已发布**：`main` = 5d3d1ab（PR #15 squash 合并），tag `v0.7.1` 已推。Release 资产已上传 `edream-0.7.1-py3-none-any.whl` / `edream-0.7.1.tar.gz` / `edream-core-win64.zip` + `.sha256`。启动器仍为 1.1.0.0 不变，0.7.1 只改核心，启动器不需要更新。日常开发在 `develop`（已合并 main 回 develop，`4065fb9`）。下一阶段按 ROADMAP §2.3 进入 0.7.2（MemoryRecord 与 AccessContext 前置权限过滤，P0）。

## 本轮补充（核心 0.7.1 事件标准化与证据链，2027-01-01）

- **事件模型**：`edream/core/events.py` 的 `MessageEvent` 新增可选字段 `platform_event_id: str = ""`；`edream/adapters/base.py` 的 `BaseAdapter.ingest` 透传 `parsed.msg_id`；`edream/adapters/onebot.py` 的 `parse_onebot_event` 读取 `message_id` 填入 `msg_id`（私聊与群聊都填）
- **迁移 v3**：`edream/memory/migrations.py` 新增 `events`（event_id 主键 `ev-{uuid4.hex}`、platform、platform_event_id、event_type、source_principal_id、participant_ids、space_id、occurred_at、received_at、content ≤512 字、content_reference、metadata、processing_status、dedup_hash）与 `memory_evidence`（evidence_id、memory_id、event_id、evidence_type、evidence_strength、created_at）；索引 `ux_events_dedup(platform, platform_event_id) WHERE platform_event_id != ''`、`ux_events_hash(dedup_hash)`、`idx_events_space_time(space_id, occurred_at)`、`idx_memory_evidence_memory(memory_id)`、`idx_memory_evidence_event(event_id)`；`LATEST_VERSION = 3`，本次不带 `backup_tag`
- **事件存储**：新增 `edream/core/event_store.py` —— `EventStore(db_path)` 与 `dedup_hash(...)`；`record(event, principal_id, space_id) -> str | None`（优先 `(platform, platform_event_id)` 查重，无平台 id 回退 `dedup_hash`，命中返回 None，并发重复由唯一索引兜底返回 None）、`mark_processed(event_id, status)`（状态集 `received/processed/failed/skipped`）、`prune(retention_days)`（不删被 `memory_evidence` 引用的事件，`<=0` 不清理）、`get(event_id)`、`evidence_for(memory_id)`（LEFT JOIN events 反查来源事件）、`close()`
- **AgentCore 接入**：`edream/core/agent.py` 新增 `_build_event_store(config)`（`events.persist` 关闭或记忆未启用时不构建；启动时按 `retention_days` 清理；初始化/清理失败降级为不记录并告警）、`_record_event`（重复命中丢弃不投递，异常降级仍投递并记 `事件记录失败: reason=event_store_error`）、`_evidence_ids`、`_mark_event`、`_mark_dropped`；`submit` 与 `run_for_event` 入口先记账去重；`run_once` / `_run_group` / `_run_legacy` / `_drop_stray_commands` / `_absorb_asleep` 回写处理状态（processed / failed / skipped）；内存事件 id 到持久化事件 id 用 `OrderedDict`（上限 4096）映射；`stop()` 关闭事件库
- **证据链写入**：`edream/memory/store.py` 的 `LongTermMemory.add(..., evidence_event_ids: list[str] | None = None)` 写入 `memory_evidence`（去重后写，evidence_type='quoted'、strength=1.0）；`edream/core/agent_delivery.py` 的 `_remember_user_message` / `_remember_reply` 传 `evidence_event_ids=self._evidence_ids(event)`，主动消息无入站事件故传空列表不伪造
- **配置**：`edream/config/loader.py` 新增 `EventsConfig(persist=True, retention_days=30)` + `validate()`，`AppConfig.events`；`edream/config/__init__.py` 导出 `EventsConfig`；`edream/config/hot_reload.py` 把 `events.persist` 加入 `_RESTART_REQUIRED_FIELDS`（`events.retention_days` 可热更）；`edream/webui/config_schema.json` 新增「事件记录」分组与 `events.persist` / `events.retention_days` 两个字段
- **测试**：新增 `tests/test_event_store.py`（12 项）；`tests/test_agent.py` 增补「记忆写入带 evidence_event_ids」；`tests/test_migrations.py` 与 `tests/test_config_hot_reload.py` 同步 v3 与 `events` 段；全量 **1150 passed**；改动文件 ruff 告警与 HEAD 一致（新增文件 All checks passed）
- **版本与文档**：`pyproject.toml` / `edream/__init__.py` / `edream/plugins/system.py` 0.7.1，`launcher/__init__.py` 的 `PINNED_CORE_VERSION` 0.7.1（启动器版本仍 1.1.0.0）；`CHANGELOG.md` 写入 `v0.7.1` 条目；`README.md` 当前版本改为 0.7.1
- **已发布**：PR #15 合入 main（5d3d1ab），tag `v0.7.1`，CI + Launcher Build 均通过，Release `v0.7.1` 含 whl / tar.gz / `edream-core-win64.zip` + `.sha256`；main 已合并回 develop（`4065fb9`）
- **遗留说明**：ROADMAP §2.2 第 8 条的 `backfill_memory_evidence(source='legacy', event_id=NULL)` 不写，旧记忆 evidence 保持为空表示「来源未知」

## 当前阶段（上一版本）

**核心 0.7.0 已发布**：`main` = 267e140（tag `v0.7.0`，PR #14 squash 合并），Release 资产已上传 `edream-0.7.0-py3-none-any.whl` / `edream-0.7.0.tar.gz` / `edream-core-win64.zip`（含 sha256）。启动器仍为 1.1.0.0（tag `launcher-v1.1.0.0` 指向 2cbbbee）不变，0.7.0 只改核心，启动器不需要更新。日常开发在 `develop`（已合并 main 回 develop）。下一阶段按 ROADMAP §2.2 进入 0.7.1（事件标准化与证据链）。

## 本轮补充（核心 0.7.0 身份系统，2027-01-01）

- **身份域数据表（迁移 v2）**：`edream/memory/migrations.py` 新增 `principals` / `identity_bindings` / `chat_spaces` / `space_memberships` 四表（部分唯一索引 `ux_binding_active`、`ux_space`、`ux_membership`）；`memories` / `user_profiles` 加可空列 `principal_id` 与 `ux_user_profiles_principal`（排除 `pr_legacy_system`）；`LATEST_VERSION = 2`
- **legacy 回填**：旧 `user_id` → 确定性 uuid5 `pr_` / `ib_`，`display_name` 前缀 `[legacy]`（有昵称用昵称）、binding `platform='legacy' / status='legacy'`；`__shared__` 与 `legacy:global` 共用 system principal `pr_legacy_system`（不建 binding）；只填 NULL、幂等、不删旧列、不自动合并
- **升级前备份**：`Migration.backup_tag = "0.7.0"` 挂在 v2 上；库里已有业务表时迁移前用 `conn.backup` 生成 `memory.db.pre-0.7.0.bak`（同目录、已有同名不覆盖、`:memory:` 与全新库跳过、备份失败只告警）
- **身份存储**：新增 `edream/core/identity.py` —— `IdentityStore(db_path)` 与 frozen dataclass `Principal / Binding / Space / Membership`；`get_or_create_binding / find_active_binding / resolve_principal / bind / revoke / merge_principals / get_or_create_space / get_space / join_space / leave_space / list_principals / list_bindings / list_members`；跨平台不同账号不自动合并，撤销后重新入站新建 binding 与 principal
- **会话键命名空间**：`conversation.py` 新增 `session_key_v2` / `session_key_of` / `platform_namespace` / `is_shared_group_key` / `session_group_id` / `session_window_of`，`parse_session_key` 与新 `resolve_session_window` 兼容 `p:{ns}:{uid}` / `g:{ns}:{gid}` / `g:{ns}:{gid}:{uid}` 与旧格式；配置 `core.session_key_namespace: bool = False`（默认关闭，关闭时行为与 0.6.x 一致）
- **AgentCore 归属切换**：`_principal_of(event)`（带缓存，失败退回原始 user_id + 告警 `身份解析失败，本轮退回原始 user_id 归属: reason=identity_error`）；`_owner_of` 在开关关闭时恒返回 `event.user_id`；`self.identity` 仅在开关打开且未注入时构建；热更打开 `core.session_key_namespace` 时补建 `self.identity`；出站仍用原始 `platform / user_id`；`ProactiveSession.owner_id`、`ScoreTurn`、`RelationEngine`、`UserProfileStore`、`LongTermMemory` 全按 owner 归属；`decision.py` 共享群多说话人按命名空间键判断
- **运行时写入 `principal_id`（本轮补齐）**：`LongTermMemory.add` 写 `memories.principal_id`；`UserProfileStore.update` 写 `user_profiles.principal_id`（`COALESCE` 保留既有回填值）；取值经 `migrations.resolve_principal_id(conn, owner)` —— 仅当归属键本身已在 `principals` 登记时填写，默认模式下为 NULL，不臆造 principal
- **WebUI 身份接口（本轮补齐，ROADMAP §2.1-1）**：`GET /api/identities`（principal 列表 + 名下 binding）、`POST /api/identities/bind`、`POST /api/identities/revoke`；沿用 `Depends(auth)` 与 `webui.token` 写保护（未配 token 返回 403「调试写入需要配置 webui.token」）；未开启开关时返回 400「身份系统未启用（需开启 core.session_key_namespace）」
- **旧库兼容**：`astrbot/shim.py` 的 `_parse_session` 兼容新旧会话键；`parse_session_key` 未知前缀降级为私聊
- **测试**：新增 `tests/test_identity.py`（10 项）、`tests/test_webui_identity.py`（3 项）；`tests/test_migrations.py` 增补 3 项升级前备份用例；`tests/test_conversation_store.py` 增补 2 项新会话键用例；全量 **1137 passed**
- **版本与文档**：`pyproject.toml` / `edream/__init__.py` / `edream/plugins/system.py` 0.7.0，`launcher/__init__.py` 的 `PINNED_CORE_VERSION` 0.7.0（启动器版本仍 1.1.0.0）；`CHANGELOG.md` 写入 `v0.7.0` 条目；`README.md` 当前版本改为 0.7.0
- **待办**：已发布（PR #14 → main 267e140、tag `v0.7.0`、Release 含核心包）；之后按 ROADMAP §2.2 进入 0.7.1（事件标准化与证据链）

## 本轮补充（核心 0.6.2 数据库迁移骨架，2026-12-31）

- **迁移骨架**：新增 `edream/memory/migrations.py` —— `schema_migrations(version, name, applied_at)` + `PRAGMA user_version` 同步；`Migration(version, name, steps, down)`（steps 支持 SQL 字符串或可调用对象）；`run_migrations(conn, target=None, migrations=MIGRATIONS) -> int`；`MIGRATIONS` 目前只有版本 1 `baseline`（0.6.1 的 7 张表：memories / memory_meta / memory_insights / user_profiles / persona_state / pushed_videos / feed_state），`LATEST_VERSION = 1`
- **事务与幂等**：每个版本 `BEGIN IMMEDIATE` 单事务内执行，SQL 按 `sqlite3.complete_statement` 逐条执行（不用 executescript，避免隐式 COMMIT 破坏事务），成功才插 `schema_migrations` 并写 `user_version`；任一步失败 ROLLBACK 且不写版本号；旧库 `user_version=0` 首次运行视为基准空迁移，只登记版本不改数据
- **接入**：`LongTermMemory` / `UserProfileStore` / `PersonaStore` / `FeedDedupStore` 构造时改调 `run_migrations`，删除各自的 `_SCHEMA` 与 `executescript`（`store.py` / `profile.py` / `persona.py` / `feed.py`）
- **测试**：新增 `tests/test_migrations.py`（6 项：旧库升级后表结构与行数不变、新库直接到最新、重复迁移幂等、中途失败回滚且 `user_version` 不变、四存储共库版本一致、升级后旧数据可读含 `memory_meta.version` 业务版本不受影响）；全量 **1119 passed**
- **版本与文档**：`pyproject.toml` / `edream/__init__.py` / `edream/plugins/system.py` 0.6.2，`launcher/__init__.py` 的 `PINNED_CORE_VERSION` 0.6.2（启动器版本仍 1.1.0.0）；`CHANGELOG.md` 写入 `v0.6.2` 条目；`README.md` 当前版本改为 0.6.2
- **内部文档不跟踪**：`docs/ARCHITECTURE.md`、`DATA_MODEL.md`、`DECISIONS.md`、`MIGRATION_GUIDE.md`、`ROADMAP.md`、`SECURITY_AND_PRIVACY.md`、`TESTING_STRATEGY.md` 加入 `.gitignore`，仅本地内部开发用
- **待办**：0.7.0 身份命名空间与 Principal 最小闭环（ROADMAP 优先 2），依赖优先 1 已完成

## 本轮补充（图标统一，2026-12-25）

- **启动器左上角图标**：`launcher/gui/fluent.py` 的 `BrandMark` 改为直接绘制启动器 / 托盘同一套 `launcher/assets/app.png`（`brand_mark_label()` 取 `_icon_resource_path()`），不再自绘「忆」字品牌方块；`main_window.py` 顶栏与 `gui_smoke.py` 同步改为无参调用
- **WebUI 左上角图标与页签图标**：`edream/webui/app-icon.png` 为 `launcher/assets/app.png` 的同字节副本；`index.html` 品牌标记改 `<img class="brand-mark" src="app-icon.png">`，`style.css` 的 `.brand-mark` 改为 36px 等比图标；`<link rel="icon" type="image/png" href="app-icon.png">` 取代空 `data:,` favicon（不再有 404）
- **测试**：`tests/test_webui_fluent_shell.py` 新增 `test_brand_icon_is_launcher_tray_icon`（品牌图标 / favicon 指向 app-icon.png 且与 `launcher/assets/app.png` 字节一致）；`tests/test_launcher_gui_api.py` 新增 `test_topbar_brand_mark_uses_app_icon`（BrandMark 用 QPixmap 画图标、顶栏无参调用）；全量 **1106 passed**
- **验证**：无头浏览器截图核对 WebUI 顶栏与 390px 窄屏（脚本 `/workspace/.scratch/phase8_verify.py`，加断言：`.brand-mark` 为已加载 512×512 的 IMG、favicon 指向 `/webui/app-icon.png`，PROBLEMS []）；离屏 Qt 重跑 `launcher/gui_smoke.py` 与启动器截图，顶栏显示应用图标
- **CI 测试包**：`develop` 上手动触发 `Launcher Build`（tag 留空，只上传 artifact 不建 Release）产出 `edream-launcher-windows`（安装版 + 便携 zip）与 `edream-core-windows`（`edream-core-win64.zip` + `.sha256`）；为手动触发加了条件 `if: github.event_name == 'push' || inputs.tag != ''`，留空 tag 时不建 Release
- **tzdata 修复**：Windows 上 `ZoneInfo("Asia/Shanghai")` 缺 IANA 时区库导致打包前测试失败 → `pyproject.toml` 依赖加 `tzdata>=2024.1`，`launcher/core.spec` 收集 `tzdata` 数据并加入 hiddenimports
- **待办**：无（已发版：`launcher-v1.1.0.0` 先发、`v0.6.0` 后发，两个 Release 说明均按 CHANGELOG 写入）

## 本轮补充（核心 0.6.1 修复误唤醒，2026-12-25）

- **OneBot 忽略 QQ 官方机器人**：`edream/adapters/onebot.py` 新增 `parse_robot_uin_ranges` / `in_robot_uin_ranges`；`_run_forever` 连上后先起接收循环再调 `get_robot_uin_range`（NapCat / LLBot 扩展），`_dispatch_frame` 里发送者落在号段内直接丢弃；协议端不支持时降级为不过滤（不阻断连接）
- **没登记的 /指令 不进模型**：`edream/core/wake.py` 新增 `unknown_commands`；`AgentCore._drop_stray_commands` 在心跳 / run_for_event / legacy 三条路径上放掉这类消息（已登记但过滤器不匹配的 AstrBot 指令照旧交给模型）
- **整条括号内心戏不发**：`edream/core/decision.py` 新增 `is_inner_monologue`（排除框架自己的工具兜底提示），命中则按 silence 处理
- **版本**：核心 0.6.1（pyproject / edream.__version__ / system 插件 / launcher PINNED_CORE_VERSION），启动器仍 1.1.0.0
- **测试**：全量 **1113 passed**（新增 OneBot 号段解析与忽略、未知指令判定与不进模型、@ 自己仍进模型、内心戏识别与不发送）
- **已发布**：PR #12 合入 main（7fef29c），tag `v0.6.1`，Release `v0.6.1`（whl / tar.gz / `edream-core-win64.zip` + `.sha256`，sha256 已核对一致，core.json 为 0.6.1）

## 已完成补充（0.6.0 路线图 · 阶段八：Microsoft Fluent 2，2026-12-25）

- 分支 `feat/phase-8-fluent`（基于 develop 3181cfb）
- **依据（微软官方文档与仓库，不凭印象）**：Fluent 2 设计系统 `fluent2.microsoft.design`（Color / Typography / Elevation / Motion / Design tokens）；令牌取自 `@fluentui/tokens`（`webLightTheme` / `webDarkTheme`，`brandWeb` 品牌色阶 `#0f6cbd` 16 级、中性色 `colorNeutral*` alias 令牌、`borderRadius`、`fontSizes/lineHeights/fontWeights/fontFamilies`、`spacings`、`strokeWidths`、`durations`、`curves`）；组件样式对照 Fluent UI React 的 `useButtonStyles / useInputStyles / useSwitchStyles / useBadgeStyles / useCardStyles / useDialogSurfaceStyles`；Windows 应用设计指南（圆角 4px 控件 / 8px 浮层、40px 网格密度、NavigationView 顶部导航与 3px 选中指示条、ContentDialog 三区结构、ToggleSwitch 40×20 轨道、Typography 的 Segoe UI Variable + 简体中文回落 Microsoft YaHei UI）；图标取自 Microsoft Fluent System Icons（24px Regular 用于 WebUI、20px Regular 用于启动器，MIT，许可随 `launcher/gui/assets/nav/Fluent-System-Icons-LICENSE.txt` 分发）
- **WebUI 主题层**：新建 `edream/webui/fluent.css`（Fluent 令牌 + Button / Input / Switch / Badge / Card / NavigationView / Pivot / Spinner，含 `prefers-color-scheme: dark` 深色与 `prefers-reduced-motion` 减弱动效）；重写 `style.css`（页面布局、表格、业务组件全部改用 Fluent 令牌与类名）；重写 `index.html`（`.fx-theme` 外壳、顶栏品牌标记、顶部 NavigationView 导航、Fluent System Icons 内联 `symbol`）；`app.js` 模板类名全部由 `ba-*` 换为 `fx-*`（按钮区分 `fx-button--primary / --secondary / --sm / btn-danger`），移除 BA 装饰 `ba-motifs` 与点击光效脚本
- **移除 BA 素材**：删除整个 `edream/webui/ba/`（CSS、贴图、点击光效、主标题生成器，约 1.3MB），`launcher/gui/ba.py` 删除
- **PySide6 启动器**：新建 `launcher/gui/fluent.py`（`FluentButton` 三变体 + danger + compact、`FluentCheckBox` 自绘白勾、`FluentBackground`、`FluentTopBar`、`BrandMark`、`NavigationBar / NavItem` 顶部导航 + 3px 指示条、`tinted_icon / nav_icon` 染色 SVG）；`style.py` 全部令牌换成 Fluent 2 浅色主题，新增 `button_qss(variant, danger, compact)`；`widgets.py` 的 `StatusCard` 由 `EntryCard` 改为 Fluent 面板、`ConfigForm` 侧栏改用 `colorNeutralBackground2`；`main_window.py` 迁移到 Fluent 部件与顶部导航（品牌标记 + 双行标题）；`gui_smoke.py` 与 `launcher/launcher.spec` 同步（`fluent_datas`，不再打包 `edream/webui/ba`）
- **测试**：新增 `tests/test_webui_fluent_shell.py`（6 项：Fluent 外壳与无 BA 资源、顶部 NavigationView 导航、设置中心页签与旧 hash、Fluent 组件类名与 BA 类名清零、官方令牌数值断言、Fluent System Icons）；`tests/test_phase2_config_modal.py` 遮罩断言改为 Fluent 令牌；`tests/test_launcher_gui_api.py` 改为 Fluent 打包清单与导航图标契约；删除 `tests/test_webui_ba_shell.py`；全量 **1104 passed**
- **验证**：无头浏览器（Chrome + playwright）走通 WebUI 仪表盘 / 对话 / 配置（Pivot）/ 插件 / 平台弹窗 / 日志 / 390px 窄屏，主色令牌 `--colorBrandBackground` 计算值为 `#0f6cbd`，控制台与网络零错误（脚本 `/workspace/.scratch/phase8_verify.py`，截图 `/workspace/.scratch/phase8-shots/`）；离屏 Qt（PySide6 6.12 + `QT_QPA_PLATFORM=offscreen`）跑通 `launcher/gui_smoke.py` 并渲染启动器六个页面截图核对（脚本 `/workspace/.scratch/phase8_launcher_shots.py`，截图 `/workspace/.scratch/phase8-launcher-shots/`）
- **发版准备**：`pyproject.toml` / `edream/__init__.py` 0.6.0；`launcher/__init__.py` 1.1.0.0（`PINNED_CORE_VERSION` 0.6.0）；`edream-launcher.iss` 1.1.0.0；`README.md` 界面风格章节重写为 Fluent 2 与官方来源链接；`CHANGELOG.md` 写入 `v0.6.0` 与 `launcher-v1.1.0.0` 条目
- **待办**：已推送并合并 PR #9（b6fe0cf，develop）；发版 PR #10（develop → main）已**关闭**，暂不发 `main`、不打 tag、不建 Release——等用户在 develop 分支测试通过后再正式发版（合入 `main` 后先推 `launcher-v1.1.0.0` tag，等 Release 出来再推 `v0.6.0`）

## 上一阶段（阶段七，已合并 develop 3181cfb）

- 分支 `feat/phase-7-plugins-messages`（基于 develop aa3893c）
- **声明式插件配置**（新模块 `edream/plugins/plugin_config.py`）：`ConfigField(key, label, type, default, options, hint)`；`normalize_native_schema` 读取 `plugin.toml` 的 `[[config]]` 或单文件插件 `PLUGIN_META["config"]`；`normalize_astrbot_schema` 读取 AstrBot 的 `_conf_schema.json`；`coerce_value` / `default_values` / `merge_values` 做类型归一与默认值合并（bool 只接受 bool 或 true/1/on/yes 字符串）；`load_config` / `save_config` 存到 `<plugins_dir>/.data/<插件名>/config.json`（临时文件 + `os.replace` 原子写）
- **插件管理器接入**：`PluginManager` 新增 `_config_fields` 表，`_load_record` 开头调用 `_discover_config_schema`（原生 / AstrBot / 单文件三类，异常记 warning 置空）；新增 `has_plugin` / `config_schema(name)` / `plugin_config(name)` / `set_plugin_config(name, values)`（校验 schema、未知键忽略、非法值抛 `PluginError`、落盘并写进 `host.plugin_configs`）；`describe()` 与 `load_errors` 条目带 `config`；`PluginHost.plugin_configs`（归一化已加载配置）与 `PluginContext.plugin_config` / `config_schema()`；AstrBot `star_cls(context, plugin_config)` 传配置、`Context.get_config()` 优先返回该插件配置
- **插件配置接口**（`edream/webui_api.py`）：`GET /api/plugins/{name}/config`（返回 `{fields, values}`，不存在或名字非法 404）、`PUT /api/plugins/{name}/config`（body `{"values": {...}}`，保存后自动 `manager.reload(name)`，失败只记日志）；插件页卡片在 `p.config.fields` 非空时加「配置（N 项）」按钮，弹窗按 `bool / select / text / int / float / strlist / str` 生成控件，保存后刷新列表
- **群聊主动回复独立开关**：`ProactiveConfig.group_reply_enabled=False`（默认关闭，validate 用 `_require_bool`）；`ProactiveScheduler._snapshot` 群 interval 关闭时归 0、`_check_once` 跳过群记录；`config_schema.json` 登记 `proactive.group_reply_enabled`
- **OneBot 自动同意好友**：`QQOneBotConfig.auto_accept_friend=False`；`ONEBOT_SPEC.fields` 增加「自动同意好友」bool 字段；`OneBotAdapter._dispatch_frame` 处理 `post_type=request` + `request_type=friend`，开启且有 `flag` 时发 `set_friend_add_request`（`approve: true`）；`stop()` 取消未完成的同意任务
- **表情包系统**（新模块 `edream/stickers.py`）：`StickersConfig(enabled=False, dir="~/.edream/stickers", auto_probability=0.0, max_size_kb=1024)` + `validate()`；`StickerStore`（`directory` / `list` / `find` / `match_text` / `pick_by_keywords` / `random_pick`）、`strip_marks`（去 `[表情:…]` / `[sticker:…]` 标记）、`choose_sticker(store, reply, rng)`、`mime_of`；文件名按 `[_\-,\s，]+` 切词作触发词。`AgentCore._dispatch_segments` 先发文字（`_prepare_stickers` 剥标记后过滤空段），`delivered` 时再 `_send_sticker`；`_sticker_store()` 按配置缓存；`BaseAdapter.send_sticker` 默认返回 False，`OneBotAdapter.send_sticker` 读文件（≤4MB）发图片段（`build_image_segment` / `build_send_image_msg`）
- **表情包接口与页面**：`GET /api/stickers`（`{enabled, dir, items}`）、`POST /api/stickers`（`filename` + `content_b64`，后缀限 png/jpg/jpeg/gif/webp、大小 ≤ `max_size_kb`）、`DELETE /api/stickers`（body `{"file": ...}`，不存在 404）；WebUI「设置 → 表情包」页签（上传 / 删除 / 卡片显示名称、文件、大小、关键词）；`config_schema.json` 新增「表情包」分组与 4 个字段；`.sticker-grid / .sticker-card` 等样式
- **测试**：新增 `tests/test_phase7_plugins_messages.py`（14 项：schema 归一化、`coerce_value` / `merge_values`、管理器配置发现与持久化、配置接口、AstrBot `_conf_schema.json` + `star_cls` 配置注入、群主动回复开关、OneBot 自动同意好友、表情包 store 匹配与剥标记、表情发送顺序 / 关闭时只剥标记、平台不支持仍发文字、OneBot 图片 payload + `/api/stickers` 上传删除流程、`StickersConfig` 校验）；`tests/test_config_hot_reload.py` 键集加 `stickers`；`tests/test_proactive.py` 群间隔测试显式开启 `group_reply_enabled`；全量 **1103 passed**
- **验证**：无头浏览器（Chrome + playwright）走通：表情包页上传 → 卡片显示关键词 → 删除；配置页主动回复有「启用群聊主动回复」开关且为开、表情包分组三个字段可见；插件页 greeter 卡片「配置（3 项）」弹窗改值保存后 `.data/greeter/config.json` 落盘；平台接入添加 OneBot 表单出现「自动同意好友」开关；控制台与网络零错误（脚本 `/workspace/.scratch/phase7_verify.py`，截图 `/workspace/.scratch/phase7-shots/`）
- **待办**：推送分支并开 PR 到 `develop`（阶段八已在当前会话完成，见顶部）

## 上一阶段（阶段六，已合并 develop aa3893c）

- 分支 `feat/phase-6-model-multimodal`（基于 develop 033e33b）
- **思考强度**：`[llm] thinking_effort`（`default` / `off` / `low` / `medium` / `high` / `xhigh` / `custom`）+ `thinking_effort_custom`；`ProviderConfig.thinking_effort` 服务级覆盖（留空跟随全局）；新模块 `edream/llm/thinking.py`（`thinking_payload`：DeepSeek 发 `thinking.type` + `reasoning_effort`，其它服务只发 `reasoning_effort`）；`OpenAICompatProvider` 发送并在 400 点名 `reasoning_effort` / `thinking` 时降级并记住；`/api/providers` 增删改查与卡片展示都带思考强度
- **DeepSeek 闲时高峰 + 余额**：新模块 `edream/llm/deepseek_status.py`（`peak_state`：北京时间工作日 9–12 / 14–18 为高峰、其余含周末为空闲，给出下一时段；`fetch_balance`：`GET {base_url}/user/balance` 解析 `balance_infos`）；`GET /api/providers/deepseek-status`；面板模型服务页对 DeepSeek 当前服务显示状态卡（高峰 / 空闲徽标 + 余额）
- **`/model` 指令**（`edream/plugins/system.py`）：`/model` 列出服务与当前模型；`/model <服务id> [模型名]` 切换并落盘；仅管理员
- **图片 / 视频识别**：`ParsedInbound` / `MessageEvent` 新增 `images` / `videos`；OneBot `extract_onebot_media`（消息段与 CQ 码、`base64://` 转 data URI）；`MessageEvent.media_placeholders`（`[图片×N]` / `[视频×N]` 占位）；`DecisionEngine` 新增 `vision` 开关与 `set_vision`，有媒体时 user 消息改为 OpenAI 兼容 content 数组（`image_url` / `video_url`），`llm_request` 钩子仍拿文本、`image_urls` 带图片地址；`[llm] vision` 配置热更同步
- **TTS 分页 / 语音播报**：新配置段 `[tts]`（`mode`: off / always / probability、`probability`、`api_style`: auto / openai_speech / mimo_chat、`base_url`、`api_key`、`model`、`voice`、`format`、`style_prompt`、`max_chars`、`timeout`）；新模块 `edream/tts.py`（`TtsClient` 支持小米 MiMo `chat/completions` 音频模式与 OpenAI 兼容 `/audio/speech`；`should_synthesize`、`clean_speak_text`、`TtsError`）；`AgentCore._try_voice` 在 `_dispatch_segments` 里优先发语音，`BaseAdapter.send_voice` 默认不支持、`OneBotAdapter.send_voice` 用 `record` 段发 `base64://`（`build_voice_segment` / `build_send_voice_msg`），失败或平台不支持自动降级文本；`POST /api/tts/preview` + 配置页「语音播报」分组「试听语音」按钮
- **WebUI**：`config_schema.json` 新增「语音播报」分组与 12 个字段、`llm.thinking_effort` / `llm.thinking_effort_custom` / `llm.vision`；模型服务卡片带思考强度徽标、编辑表单新增思考强度下拉与 DeepSeek 状态卡；配置页「语音播报」分组带试听按钮
- **测试**：新增 `tests/test_phase6_model_multimodal.py`（19 项：思考强度校验与映射、provider 发送与覆盖、400 降级记住、闲时高峰时段、余额解析、/model 列表与切换、OneBot 媒体解析、多模态 content 数组与开关、纯媒体占位与钩子 image_urls、ingest 透传、TTS 配置与概率、MiMo / OpenAI 两种接口、语音 payload、Agent 语音与降级占位、试听接口、DeepSeek 状态接口、providers API 思考强度往返）；全量 **1089 passed**
- **验证**：无头浏览器（Chrome + playwright）走通：模型服务页状态卡 / 思考强度徽标 / 编辑下拉回填、配置页语言模型思考强度与视觉开关、语音播报分组试听按钮生成 audio；控制台与网络零错误（脚本 `/workspace/.scratch/phase6_verify.py`，截图 `/workspace/.scratch/phase6-shots/`）
- **待办**：推送分支并开 PR 到 `develop`；阶段七～八继续

## 上一阶段（阶段五，已合并 develop 033e33b）

- 分支 `feat/phase-5-memory`（基于 develop 6d88d0b）
- **记忆库增删改查**（`edream/memory/store.py`）：
  - `MemoryHit` 新增 `id`；`_hits_from_rows` 兼容 6 列 `(id, text, metadata, vector, created_at, user_id)` 与旧 5 列元组；`search` / `search_global` / `recent` 全部带 id
  - 新增 `list(limit, offset, user_id)`、`get(id)`、`update(id, text)`（重嵌入 + 维度校验）、`delete(id)`、`search_admin(query, top_k)`（全库向量搜索）
  - 新增 `memory_meta` 表存 `version`：`version()` / `_bump_version()`，`add` / `update` / `delete` / 反思要点变更都会 +1
  - 新增 `memory_insights` 表（反思要点，去重 + 上限 100 条）：`add_insight`（已有/空白返回 False，不触发版本变化）、`list_insights`、`delete_insight`
- **反思要点常驻注入 + 版本号重注入**（`edream/core/agent.py`）：`_insights_directive()` 放在 `_prompt_directives` 末尾，按记忆库版本号缓存（版本一致不读表）；版本变化时重新读取要点并注入「记忆库版本 vN」段；无要点不注入；任何写入引起版本变化都会触发下一轮重注入
- **反思任务**（`edream/memory/reflect.py`）：`reflect()` 把 `insights` 写入 `memory_insights`（重复结论忽略）；`ReflectionTask` 新增 `interval` / `recent_count` 属性、`configure(interval=, recent_count=)` 热更（周期变化通过 `asyncio.Event` 立即按新间隔重新计时，不立即多跑一轮）、`running` / `cancel()`；`run_loop` 改为可唤醒的周期等待
- **反思周期热更**（`edream/config/hot_reload.py` + `config_schema.json`）：`memory.reflect_interval_hours` / `memory.reflect_recent_count` 移出需重启字段；`AgentCore._sync_reflection()` 与 `reflect_now()`：热更即时改周期 / 条数（关闭则取消循环，开启则重建 / 恢复循环）；`sync_runtime_config` 检测到字段变化调用
- **WebUI API**（`edream/webui_api.py`）：`GET /api/memories`（`limit/offset/user_id/q/search`，返回 items/total/version/insights）、`POST /api/memories`（新增，校验 user_id / 文本 / 会话类型）、`PUT /api/memories/{id}`（编辑重嵌入）、`DELETE /api/memories/{id}`、`POST /api/memories/reflect`（立即反思：返回 insights / profile_updates / persona_prompt / version）、`DELETE /api/memories/insights`（删除要点）；带 `{id}` 的路由注册在静态路径之后，避免 `memories/reflect` 等被当成 id
- **WebUI「设置 → 长期记忆」页签**（`edream/webui/app.js` + `style.css`）：列表（分页 / user_id 过滤）、关键词与向量搜索、新增 / 编辑记忆弹窗（复用 `openConfigModal` + `bindFormGuard`）、删除确认、立即反思按钮、反思要点列表与删除；记忆库版本徽标；配置页「反思间隔」不再标「需重启」
- **测试**：新增 `tests/test_phase5_memory.py`（13 项：CRUD + 版本 + 重嵌入、校验、列表 / 搜索 / 分页、要点去重、要点注入与版本重注入、缓存不读表、反思写要点去重、立即反思 API、反思字段热更、周期热更 / 关闭 / 恢复、循环按新间隔、API 全流程、分页校验）；全量 **1070 passed**
- **验证**：无头浏览器（Chrome + playwright）走通：长期记忆页列出记忆 → 新增 → 编辑重嵌入 → 关键词 / 向量搜索 → 立即反思出现要点 → 删除记忆 → 配置页反思间隔无「需重启」；控制台与网络零错误（脚本 `/workspace/.scratch/phase5_verify.py`，截图 `/workspace/.scratch/phase5-shots/`）
- **待办**：推送分支并开 PR 到 `develop`；阶段六～八继续

## 上一阶段（阶段四，已合并 develop 6d88d0b）

- 分支 `feat/phase-4-persona-prompt`（基于 develop 299dd27）
- **配置字段**（`edream/config/loader.py`）：`PersonaConfig` 新增 `private_prompt` / `group_prompt`（私聊 / 群聊专属人设补充，留空不追加）、`show_time`（默认 true）、`timezone`（时区名，留空用本地）；新增 `validate()`（name 非空、timezone 用 `zoneinfo` 校验）；`AppConfig.validate` 调用 `self.persona.validate()`；`config_schema.json` 登记四个新字段（schema 一致性测试通过）
- **提示词身份上下文**（新模块 `edream/core/prompt_context.py`）：`format_current_time(timezone)`、`build_scene_directive(chat_type, private_prompt, group_prompt)`、`build_identity_lines(speakers)`；全部经 `one_line` 压单行防伪造身份行
- **昵称 / 头像链路**：`ParsedInbound` / `MessageEvent` 新增 `avatar`；OneBot 解析 `sender.avatar`（或事件 avatar）透传；`UserProfileStore.DEFAULT_PROFILE` 新增 `avatar` 与 `remember_identity(user_id, nickname, avatar)`（有变化才写盘）；`AgentCore.submit` / `run_for_event` 调 `_remember_identity`；`AgentCore._prompt_directives` 拼出时间 + 对话对象（事件优先、画像回落）+ 场景人设
- **决策注入**（`edream/core/decision.py`）：`SessionDecisionInput` 新增 `extra_directives`（默认空元组，兼容既有 5 字段构造），`_assemble_and_call` 把它放在 sections 最前面；`decide()` 兼容入口也接受 `extra_directives`；`_decide_group` 与 `_run_legacy` 均传入
- **人设微调**（新模块 `edream/memory/persona_tune.py` + `POST /api/persona/tune`）：5–10 条他人消息 + 期望输出 → LLM 产出 JSON `suggestion` → `_sanitize_persona_suggestion` 防注入清洗 → `build_next_persona_prompt` 追加到「反思进化记录」区（不覆盖基础人格）→ 热更 + 落盘；条数 / 期望输出不合法返回 400；解析失败 / 注入内容返回空建议不写入。WebUI「配置 → 人格」新增「人设微调」按钮 + 弹窗（默认 5 行可加到 10 行，必填校验，保存后刷新配置）
- **测试**：新增 `tests/test_phase4_persona_prompt.py`（13 项：时间格式化 / 场景人设选择 / 身份行压单行 / 私聊群聊 system 注入 / show_time 关闭 / 画像记住身份 / 画像回落 / 配置校验 / 微调追加与条数校验 / 防注入与坏 JSON / 样例清洗 / API 应用落盘）；全量 **1057 passed**
- **验证**：无头浏览器（Chrome + playwright）走通：人格页四个新字段可见、人设微调弹窗默认 5 条（不足禁用保存）、生成并应用后人格设定追加、配置文件落盘；控制台与网络零错误（脚本 `/workspace/.scratch/phase4_verify.py`，截图 `/workspace/.scratch/phase4-shots/`）
- **待办**：推送分支并开 PR 到 `develop`；阶段五～八继续

## 上一阶段（阶段三，已合并 develop 299dd27）

- 分支 `feat/phase-3-ops`（基于 develop 3e54ba0）
- **运行控制**（`edream/core/runtime.py`）：`RuntimeControl`（shutdown_event / restart_event）+ `RESTART_EXIT_CODE = 75`；`PluginHost.runtime`、`PluginContext.runtime`、`AgentCore.runtime_control` 透出给插件；`run_start` 装配 control，`_watch_restart_signal` 等重启信号 → 主循环走完整清理后返回 75，`/restart` 指令延迟 0.8s 触发（先让回复送出）
- **定时重启**（`edream/core/ops.py`）：`parse_hhmm` / `next_restart_at` / `restart_due`；`OpsConfig`（`[ops]`：`restart_interval_hours`、`restart_at`）已入 AppConfig、validate、config_schema「核心运维」分组；`run_start` 的 `_watch_restart_schedule` 每 20s 轮询，支持间隔 / 每日时刻，热更即时按新值生效
- **系统指令**（`edream/plugins/system.py`，MANIFEST 升 0.6.0）：新增 `/new`（公开，清空当前会话）、`/restart`、`/shutdown`、`/relations`（别名 好感/好感度，列出全服好感度排行，支持数量参数）；非服务模式（无 RuntimeControl）时如实回复「无法重启/关闭」
- **启动器本地安装核心**：`CoreManager.install_local(path)` 支持本地 .zip / 已解压目录，清单校验（version 必填、`launcher_version` 不能比当前新）+ 原子切换 + 失败回滚；核心页新增「本地安装核心…」按钮（`_install_core_local`，QFileDialog 选 zip），`_CoreWorker` 新增 `local` 模式
- **启动器自动更新核心 / 自动重启**：`_on_core_done(check)` 发现新版本且 `auto_update` 开启、服务未运行时自动转 `install`（`_auto_update_pending`）；`_refresh_state` 识别 `RESTART_EXIT_CODE` → `_restart_after_exit` 自动重新拉起服务（`_restarting` 状态「重启中」）
- **测试**：新增 `tests/test_phase3_ops.py`（12 项：/new、/restart /shutdown 权限与触发、非服务模式提示、好感度排行、HH:MM 与时点逻辑、OpsConfig 校验、本地安装核心成功/校验/拒绝、GUI 契约）；全量 **1044 passed**
- **待办**：推送分支并开 PR 到 `develop`；阶段四～八继续

## 上一阶段（阶段二，已合并 develop 3e54ba0）

- 分支 `feat/phase-2-config-ui`，提交 `ac146b0`，PR #3 已 squash 合并进 `develop`（3e54ba0），CI test 通过
- 配置界面收纳框架：可复用配置弹窗 `openConfigModal` + 必填校验 `bindFormGuard`；平台接入页与模型服务页的「可添加」卡片墙收进「+」号弹窗（选类型/选预设 → 配置表单 → 必填校验才可保存），编辑同样走弹窗；`.ed-modal` 样式；`tests/test_phase2_config_modal.py` 5 项；无头浏览器走通全流程，全量 1032 passed

## 补充细节（阶段二）

- **可复用配置弹窗**（`edream/webui/app.js`）：`openConfigModal({title, html, size})` 返回 `{body, setTitle, setHTML, close}`，支持 Esc / 点遮罩 / 关闭按钮，切路由时自动关闭（`route()` 里 `closeModal()`）；`bindFormGuard(root, checks, saveBtn, errorBox)` 统一做保存前必填校验（有错置灰保存、实时更新、点过输入才展示具体错误）
- **平台接入页**：移除页面下方「可添加的平台」卡片墙；已添加面板右上角新增「添加平台」按钮 → 选择平台类型弹窗 → 配置表单弹窗（必填校验：必填文本/密钥、数字类型、实例 id 格式）；编辑也走同一弹窗；新增 `adapterProblems()` 与 `mountAdapterForm()`；`adapterFormHTML` 不再自己带标题、默认值取字段 default
- **模型服务页**：移除「可添加的模型服务」卡片墙；新增「添加模型服务」按钮 → 选择预设弹窗 → 配置表单弹窗（必填校验：接口地址 http/https、模型名、服务 id 格式、已保存密钥掩码不算空）；编辑回填已有值；新增 `providerProblems()`；`providerFormHTML` 去掉内嵌 h4
- **样式**（`style.css`）：新增 `.ed-modal` / `.ed-modal__box` / `.ed-modal__box--lg` / `.ed-modal__body` 与窄屏适配，只用 BA 变量（`--ba-scrim`）
- **验证**：无头浏览器（Chrome + playwright）走通：平台选择弹窗 → 配置弹窗必填拦截 → 保存 → 卡片出现 → 编辑/停用/删除；模型预设弹窗 → 必填拦截 → 保存 → 编辑回填 → Esc 关闭；控制台与网络零错误（脚本 `/workspace/.scratch/phase2_verify.py`，截图在 `/workspace/.scratch/phase2-shots/`）
- **测试**：新增 `tests/test_phase2_config_modal.py`（5 项静态契约）；全量 **1032 passed**
- **待办**：推送分支并开 PR 到 `develop`；阶段三～八继续

## 上一阶段（阶段一，已合并 develop 89d3fcc）

- 分支 `feat/phase-1-stability`，提交 `82018f0` + `8c66b22`，PR #2 已 squash 合并进 `develop`（89d3fcc），CI test 通过
- **工具链防卡死与防泄漏**（`edream/core/decision.py`）：
  - `_call_with_tools` 同一轮的多个工具用 `asyncio.gather` 并行执行并保持 tool 消息顺序，不再串行互相阻塞
  - 单次工具调用超时 `tool_call_timeout`（默认 90s）+ 整轮循环预算 `tool_loop_budget`（默认 180s）；超时回喂「执行超时」文本而不是挂住心跳
  - 同一工具同参数调用超过 `MAX_IDENTICAL_TOOL_CALLS`（3 次）后截断剩余调用，改为不再给工具、让模型以无工具方式收尾
  - 超过 `max_tool_rounds` 或收尾失败时返回固定提示（`（工具调用次数过多，先歇一下。）` 等），不再把模型带工具意图的 `content` 直接发给用户
  - 新增 `strip_tool_markup()`：剥离正文里的 `tool_call` 标签块、JSON 工具调用块（整段 / 代码块 / 单行）、DeepSeek DSML 标记（未闭合截断），最终回复进决策前统一过一遍
- **错误信息脱敏**：`plugins/manager.py`（工具与指令异常）、`agent_tools/toolset.py`、`mcp/manager.py` 只回喂异常类型，原文只进日志；MCP 兼容 SDK 1.30 的 `isError` / `structuredContent` 字段（原来 `is_error` 取不到导致失败结果被当成功），`tests/test_plugin_runtime.py` 坏工具用例改为断言「只回喂类型」
- **内置联网搜索**：
  - 新增 `edream/search.py`（搜索后端与网页抓取）与内置插件 `edream/plugins/web_search.py`（`web_search` / `web_fetch`），在 `cli/start.py` 注册内置
  - `SearchConfig`（`[search]`）：`backend`（off / bocha / tavily / deepseek / custom）、`api_key`、`base_url`、`max_results`、`timeout`、自定义端点映射（`method/path/auth_header/auth_prefix/query_field/count_field/results_path/title_field/url_field/snippet_field/extra_headers`，头值可用 `{api_key}`）、`fetch_enabled`、`fetch_timeout`、`max_fetch_chars`
  - `web_search` 仅在 `backend != off` 时注册；`web_fetch` 跟随 `fetch_enabled`，抓取带 SSRF 防护（抽出 `edream/net_safety.py` 的 `ensure_public_url`，插件下载与网页抓取共用）、逐跳重定向校验、2MB 体积上限与正文长度截断、HTML 正文提取
  - `search.*` 为热更字段：`AgentCore.sync_runtime_config` 检测到 `search.` 变化后重载内置插件 `web_search`，工具表即时跟随开关
  - 模型原生联网：`ProviderConfig` 新增 `native_search`（默认关闭），`OpenAICompatProvider` 按 base_url 识别小米 MiMo / DeepSeek，勾选后附加服务端 `web_search` / `deepseek_web_search` 工具；WebUI 模型服务表单与 `/api/providers` 增删改查均已支持
  - `config_schema.json` 新增「联网搜索」分组与全部字段；WebUI 配置页可管理；`tests/test_config_hot_reload.py` 的 GET 键集合同步加入 `search`
- **默认人设纠正与迁移**（`edream/config/persona_default.py`）：
  - 新默认人设：自然、真诚、简洁的陪伴型人格，明确自己是 AI、像朋友一样说话、查资料先用工具、不编造、不冒充真人（去掉群友玩梗角色卡与「不承认自己是 AI」）
  - `LEGACY_DEFAULT_PERSONA_SHA256` 识别旧出厂人设全文（`tests/fixtures/legacy_persona.txt`）：`PersonaConfig.__post_init__` 与 `AgentCore` 读人格库时自动迁移；旧默认 + 反思进化记录只换基础部分、保留记录；用户自定义或改过的内容不动
  - WebUI 人格分组新增「恢复默认人设」按钮 → `POST /api/persona/reset`（热更 + 落盘 + 同步人格库）
- **测试**：新增 `tests/test_phase1_stability.py`（18 项：搜索后端解析 / 自定义映射 / 错误脱敏 / 抓取提取与 SSRF / 插件注册与热更 / 人设迁移 / 重置接口 / 原生联网），`tests/test_decision.py` 新增 5 项（并行、超时、重复截断、超轮不泄漏、标记剥离）；全量 **1027 passed**
- **待办**：推送分支并开 PR 到 `develop`（需要 PAT）；阶段二～八按路线图继续

## 上一阶段（历史）

**核心 0.5.1（已发布，tag `v0.5.1` → c58ec52，Release id 489613238）：分段回复改由框架按句末标点与换行切条（`split_reply`），删除内置 `send_message` 终止工具，新增 `reply.segment_min_chars`（默认 4）把「？」这类碎片并入相邻消息；启动器 1.0.0.9（tag `launcher-v1.0.0.9`）已发布，本次无需更新，`MIN_LAUNCHER_VERSION` 仍为 `1.0.0`。**

> 历史：1.0.0.8 曾为唯一保留的启动器版本（tag `launcher-v1.0.0.8` → 352fa8d，全量 pytest 995 绿）；旧启动器 Release 与 tag 已删除（1.0.0 / 1.0.0.1 / 1.0.0.2 / 1.0.0.5 / 1.0.0.6 / 1.0.0.7）。

## 已完成补充（核心 0.5.1 分段由框架决定，2026-12-20）

- 用户诉求：Core 升 0.5.1；分段回复不应由模型决定，应由框架决定，修复截图里「？」被单独发成一条、回复支离破碎的问题，可参考 AstrBot
- **分段改造**：`edream/core/segments.py` 重写——删除 `SEND_MESSAGE_TOOL` / `SEGMENT_DIRECTIVE` / `parse_send_message`，新增 `split_reply()`（句末标点 `。！？!?…~～` + 换行切段；半角 `.` 不切，避免切碎小数 / 域名 / 文件名；连写标点等最后一个；含代码块整条不切）与 `_merge_short()`（短片段并入相邻段，首段过短并入下一段）；`DecisionEngine` 不再注入内置工具与指令，回复后按 `max_segments` / `segment_min_chars` 切分，≥2 段才写 `Decision.segments`
- **配置**：`ReplyConfig` 新增 `segment_min_chars`（默认 4，校验 ≥ 1），热更走 `set_reply_options(segmented, max_segments, min_chars)`；WebUI「配置 → 回复出站」新增「分段最短字数」
- **涟漪处理**：`plugins/registry.py` 移除 `send_message` 保留名（插件同名工具照常执行）；`config/persona_default.py` 5 处提示词由「用 send_message 传数组」改为「用句末标点或换行断开，框架会切成几条依次发」
- 测试：重写 `tests/test_reply_segments.py`（`split_reply` 标点 / 换行 / 碎片合并 / 代码块 / 条数上限 + 框架切分端到端 + 热更开关 + 配置默认值与校验）；只关心「一次决策一条消息」的旧用例在测试夹具里显式 `segmented=False`；插件同名工具用例改为「照常执行」；全量 pytest 984 passed / 1 skipped
- 发布核验：CI（tag v0.5.1）与 Launcher Build（构建核心包）均成功；Release 资产 = wheel + sdist + `edream-core-win64.zip` + `.sha256`；zip `unzip -t` 无损坏（1042 文件）、sha256 与清单一致（`5ace419e…f4786`）、包内 `core.json` 为 0.5.1 / launcher_version 1.0.0；wheel METADATA 0.5.1 且含 `split_reply`、不含 `SEND_MESSAGE_TOOL`；失败工作流残留 0
- 待办：无（main 已推、`v0.5.1` 已打 tag、CI 已发核心 Release）

## 已完成补充（启动器 1.0.0.9 图标统一，2026-12-19）

- 用户诉求：启动器图标（桌面 / 托盘 / 任务栏等）全部换为图 2（蓝紫气泡 + 三省略号 + 右上紫粉圆点），修复旧安装图标仍是旧「藏青底三根青色信号条」的不一致，发 1.0.0.9
- 改动：`launcher/assets/app.ico` 由 Pillow 从图 2 重生成 7 尺寸（16/24/32/48/64/128/256，53145 字节）；新增 `launcher/assets/app.png`（512×512 RGBA）；`main_window.py` 新增 `_icon_resource_path()` + `app_icon()`（兼容源码模式与 PyInstaller `_MEIPASS`），`_make_tray_icon()` 改为返回 `app_icon()`，`_run_gui_impl` 里 `app.setWindowIcon(app_icon())`；`launcher.spec` 把 `app.png` 加入 `ba_datas`（`app.ico` 仍不进 datas）；版本号升 `1.0.0.9`（`launcher/__init__.py`、`edream-launcher.iss`、`README.md`、`CHANGELOG.md`、本文件）
- 测试：新增 `test_launcher_icons_are_unified` 契约测试；`tests/test_launcher_gui_api.py` 46 项 + `test_launcher_paths.py` 11 项全绿（本机缺 PySide6 / httpx 等依赖，全量套件无法在本机收集，由 CI 跑全量）
- 推送与发布：main（249ade3）已推送；tag `launcher-v1.0.0.9` 指向 249ade3；CI 与 Launcher Build 全绿；Release（id 488852768）含 `edream-launcher-setup-1.0.0.9.exe`（156,626,736 字节，MZ + Inno Setup 签名正常）与 `edream-launcher-1.0.0.9-win64.zip`（184,848,970 字节，2879 条无损坏，含 `_internal/launcher/assets/app.png` 且 SHA-256 与仓库文件一致、`edream-launcher.exe` 正常）；仓库最新 Release 是 launcher-v1.0.0.9；失败工作流残留 0
- **待用户真机验证**：安装 1.0.0.9 后桌面 / 开始菜单 / 托盘 / 任务栏 / 窗口标题栏图标是否全部为新图标（若 Windows 图标缓存未刷新，重装或重启资源管理器即可）

## 已完成补充（启动器 1.0.0.8 修复启动永久卡死，2026-12-19）

- 用户提交 1.0.0.7 的 `%TEMP%\edream-startup.log`：看门狗五次采样（4.0s / 19.1s / 34.2s / 49.3s / 64.4s / 79.5s）全部停在同一栈：
  `main_window.__init__` → `paths.config_path` → `paths.app_dir` → `paths.is_writable` → `tempfile.NamedTemporaryFile` → `opener` → `_mkstemp_inner`（`os.open` 创建临时文件永不返回）
- 环境：`C:\Program Files\EDream`，用户非提权；读 DLL / 读配置都正常，只有「在受保护目录新建文件」被挂住（>80s 不返回）
- 修复：① `is_writable` 不再创建文件（Windows 用 `CreateFileW` + `GENERIC_WRITE` + `FILE_FLAG_BACKUP_SEMANTICS` 只查目录权限；其它平台 `os.access`；异常按不可写处理）② 探测移入后台线程，主线程最多等 5s（`DATA_DIR_TIMEOUT`），超时 `paths.force_fallback_dir()` 强制回退 `%LOCALAPPDATA%\EDream` 并记日志 ③ `app_dir()` 强制回退优先于缓存，新增 `forced_fallback()`
- 验证：全量 pytest 995 绿；`is_writable` 契约（不得出现 `NamedTemporaryFile(`/`mkstemp(`、探测后目录不多文件）；强制回退优先于缓存；阶段链契约；**实测「探测卡 30 秒」→ run_gui 5.2 秒进入主窗口、返回 0、强制回退生效**；gui_smoke（含看门狗真实验证）与 run_gui 三场景冒烟通过
- 推送与发布：main（352fa8d）已推送；tag `launcher-v1.0.0.8` 指向 352fa8d；CI 与 Launcher Build 全绿；Release（id 488746302）含 `edream-launcher-setup-1.0.0.8.exe`（156,707,830 字节，MZ + `Inno Setup Setup Data (6.7.0)`）与 `edream-launcher-1.0.0.8-win64.zip`（184,763,229 字节，2878 条无损坏）；仓库最新 Release 是 launcher-v1.0.0.8；失败工作流残留 0
- **待用户真机验证**：装上 1.0.0.8 后能否进入主界面；若 Program Files 环境下数据应落在 `%LOCALAPPDATA%\EDream`，首次需重新下载核心
- 清理（用户要求「启动器只留 1.0.0.8」）：删除 Release `launcher-v1.0.0.7`（488737102）/`1.0.0.6`（488726078）/`1.0.0.5`（488706670）/`1.0.0.2`（488667403）/`1.0.0.1`（481609625）/`1.0.0`（481534849），全部 HTTP 204；对应 6 个远端 tag 与本地 tag 一并删除；核对结果：Release 列表里的启动器只剩 `launcher-v1.0.0.8`，启动器 tag 只剩 `launcher-v1.0.0.8`，仓库最新 Release 仍是 `launcher-v1.0.0.8`，核心 Release（v*）未动

## 已完成补充（启动器 1.0.0.7 启动卡点定位，2026-12-19）

- 用户实测（截图 + 追问）：1.0.0.6 仍卡在「正在设置窗口…」且标题栏「未响应」，**一直不恢复**；安装在 `C:\Program Files` 下
- 关键结论：Program Files 对普通用户无写权限，可写性探测会立即失败并回退 `%LOCALAPPDATA%\EDream`，所以卡点不在权限探测的「慢」上；截图只能看到「最后一次成功绘制」的一行——主线程卡在阻塞调用后窗口不重绘，看到的最后一行不一定是真正卡住的那一步
- 定位手段（本版交付）：
  1. 每步写入 `%TEMP%\edream-startup.log`（窗口显示路径），不依赖重绘
  2. 看门狗线程：步骤 >3 秒即把主线程 Python 栈（`sys._current_frames()` + `format_stack`）+ 其余线程栈写盘，同一步骤每 15s 补一份
  3. 磁盘 IO 全移出 GUI 线程（日志由看门狗线程写），日志刻意放临时目录，不依赖 `paths.app_dir()`
  4. 新增打点「正在解析数据目录…」「正在读取核心设置…」
- 验证：全量 pytest 992 绿；`run_gui` 三场景离屏冒烟通过；`gui_smoke` 新增真实看门狗验证（主线程阻塞 5s → 日志必须出现 `[watchdog]` 与主线程栈，实测通过）
- **未解决**：卡住本身尚未修复，等用户复现后提供 `%TEMP%\edream-startup.log`，按栈定位
- 推送与发布：main（eaf63dd）已推送；tag `launcher-v1.0.0.7` 指向 eaf63dd；CI 与 Launcher Build 全绿；Release（id 488737102）含 `edream-launcher-setup-1.0.0.7.exe`（156,701,352 字节，MZ + `Inno Setup Setup Data (6.7.0)`）与 `edream-launcher-1.0.0.7-win64.zip`（184,757,416 字节，2878 条无损坏，含 exe / `_internal` / nav SVG 5 张 / BA 素材 55 项 / QtWebEngineProcess）；仓库最新 Release 是 launcher-v1.0.0.7；失败工作流残留 0

## 已完成补充（启动器 1.0.0.6 全量排查，2026-12-19）

- 用户诉求：连续 5 个版本都没能真正启动 → 「代码全都读一遍，找出来任何可以导致未响应或者无法启动的 bug」，不要再猜一个点修一个
- 排查方式：Explorer 子代理逐文件读 `launcher/main.py`、`launcher/core/*`（13 模块）、`launcher.spec`、`edream-launcher.iss`、`launcher.yml`、GUI 全部文件；每条缺陷逐一核实（区分误报 / 环境放大 / 真缺陷），能实例化的先复现
- 真缺陷（10 类，全部修复）：
  1. 面板页三行收尾掉进 `_ensure_web_view` 的 return 之后 → `_stack` 仅 5 页、索引错位、`_open_panel` 抛「C++ object already deleted」（实测复现）
  2. 关掉启动窗口后进程持单实例锁留后台（`setQuitOnLastWindowClosed(False)` + 无 closeEvent）→ 之后双击全判「已在运行」
  3. `run_gui` 前置代码在 try 外、`main.py` GUI 分支无兜底且未 `_ensure_stdio()` → 启动失败静默退出
  4. 构造期间界面不刷新（`log()` 只在 loopLevel()==0 刷新）→ 新增 `pump()`（ExcludeUserInputEvents + 防重入）+ 分页打点 + 上一步耗时
  5. `_busy` 未整体兜底（`int(port)` / `socket.gaierror`）→ 一次异常按钮永久失效
  6. 退出同步停服务最长 31s → `_ExitWorker` 后台停、隐藏窗口立即返回
  7. 启动自动检查核心更新不可打断（4×8s）→ cancel 透传到 status/install/detect_latest
  8. `wait_ready` 单次探测超时 = 轮询间隔 0.5s → 冷启动每次探测都超时 → `max(2.0, poll)`
  9. `_excepthook` 在 stderr=None 时二次抛 AttributeError 吞掉回溯
  10. spec 空转收集 `subdir="QtWebEngine"` + app.ico 白带 270KB；iss 缺 `runasoriginaluser`（管理员安装首启把核心写进 Program Files）、卸载漏删 `edream.toml(.bak)`
- 验证：全量 pytest **988 项绿**（基线 974，新增 15 项契约测试锁每条修复）；offscreen GUI 冒烟新增页面栈/索引/面板占位断言；`run_gui` 离屏三场景（正常返回 0、构造失败返回 1 且留崩溃日志、关窗立即退出不持锁）全通过；iss BOM 与 spec AST 语法核对通过
- 未验证：Windows 真机行为（Linux 侧各阶段耗时仅 ~300ms，卡顿主要来自 Windows 环境放大：Defender 首次扫描 onedir 数千文件、字体枚举、DLL 延迟加载）
- 推送与发布：main（bbe56f3）已推送；tag `launcher-v1.0.0.6` 指向 bbe56f3；CI（50434955645）与 Launcher Build（50434955646）全绿；Release（id 488726078）含 `edream-launcher-setup-1.0.0.6.exe`（156,695,703 字节，MZ 头 + `Inno Setup Setup Data (6.7.0)` 签名）与 `edream-launcher-1.0.0.6-win64.zip`（184,752,898 字节，2878 条无损坏，含 exe / `_internal` / nav SVG 5 张 / BA 素材 55 项 / QtWebEngineProcess）；仓库最新 Release 是 launcher-v1.0.0.6；失败工作流残留 0

## 已完成补充（启动器 1.0.0.5 修复启动卡死，2026-12-19）

- 用户诉求：用户截图报告 1.0.0.4 仍卡在「正在加载配置并构建主窗口…」且未响应；撤包修复
- 截图关键线索：日志没有 `MainWindow.__init__` 的第一条打点「正在读取配置…」，卡在 `super().__init__()` 附近
- 根因一（Chromium 仍在启动路径）：1.0.0.4 只把 QWebEngineView **实例化**懒加载，但 `from PySide6.QtWebEngineWidgets import QWebEngineView` 还在模块顶部——**导入本身即加载整个 Chromium**，耗时只是从「建控件」挪到了「导模块」
- 根因二（QtWebEngine 硬性要求缺失）：`AA_ShareOpenGLContexts` 必须在 QApplication 创建前设置，否则第一次建窗口时 Chromium 初始化挂起（Windows = 未响应）
- 根因三（嵌套事件循环）：StartupWindow.log() 无条件 `QApplication.processEvents()`；事件循环已起后再调会重入回调——1.0.0.4 日志卡在第三行正是它
- 修复：QtWebEngineWidgets 改为 `_ensure_web_view()` 内导入（顶部只留 TYPE_CHECKING 注解）；run_gui 创建 app 前设 AA_ShareOpenGLContexts；log() 仅在 `loopLevel() == 0` 时 processEvents；补回 `setFont/setPalette/setStyleSheet`（1.0.0.4 重构时漏掉）；MainWindow 打点前移到 super().__init__ 之前
- 验证：全量 pytest 974 项绿（基线 972）；`sys.modules` 断言证明「导入 main_window + 构造主窗口 + 切 6 页」全程不加载 Chromium；run_gui 本体离屏冒烟返回 0；py_compile / node --check
- 推送与发布：main（8af27d9）已推送；launcher-v1.0.0.4 Release（id 488694052）删除成功、远端 tag 已删（查询 Not Found）；tag `launcher-v1.0.0.5` 指向 8af27d9；CI 与 Launcher Build 全绿；Release 含 `edream-launcher-setup-1.0.0.5.exe`（156 MB，MZ/Inno 签名正常）与 `edream-launcher-1.0.0.5-win64.zip`（185 MB，2879 条无损坏、含 exe/_internal/app.ico）；仓库最新 Release 是 launcher-v1.0.0.5；失败记录残留 0
- 教训（三次连续翻车）：① 冒烟没跑 run_gui 本体 → 未定义名漏过；② 只懒加载实例化、没管模块导入 → Chromium 仍在启动路径；③ 未核实 QtWebEngine 的 AA_ShareOpenGLContexts 前提。现在每项都有对应契约测试或 sys.modules 断言

## 已完成补充（启动器 1.0.0.3 撤包修复，2026-12-19）——已发布后再次撤包（见上）

- 用户诉求：报告 1.0.0.2 exe 启动即 NameError: name 'sys' is not defined；撤包修复重新推送
- 根因：1.0.0.2 在 `run_gui` 新增 `sys.excepthook` / `PINNED_CORE_VERSION` / `crashlog` 引用，但三处都未正确导入/改名；冒烟只构造了 `MainWindow(startup=...)`，没真实调用 `run_gui()` 本体，三个盲区全漏
- 修复：顶部 `import sys`；`PINNED_CORE_VERSION` 用原名导入（删别名）；成功路径局部导入 `crashlog`；excepthook 设置移进 try、恢复钩子赋值包兜底
- 防回归：契约测试新增 ① 模块必须导入 sys ② AST 核对 run_gui 体内全局名全部已定义 ③ excepthook 设置与主窗口构造必须在 try 内；离屏真实调用 `run_gui()` 返回 0
- 验证：全量 pytest 971 项绿（基线 968）；`node --check` 通过
- 推送与发布：main（2fc860f + 3db9f95 发布记录）已推送；tag `launcher-v1.0.0.3` 指向 2fc860f；CI 与 Launcher Build 全绿；Release 含 setup exe 与便携 zip。**后续（1.0.0.4）：用户截图报告未响应，1.0.0.3 Release 连资产与 tag 已删除**
- 教训：GUI 冒烟此前只构造了 `MainWindow(startup=...)`，没真实调用 `run_gui()` 本体——三个未定义名全漏。现在离屏真实调用 `run_gui()`（返回 0）+ AST 名字核对契约测试已补上

## 已完成补充（启动器 1.0.0.2，2026-12-19）

- 用户诉求：报告 bug——启动器无法启动，点击后后台运行但无窗口无托盘；建议加启动小窗口显示流程与日志；exe 图标换成忆梦图标；搞完推送 1.0.0.2
- 定位：`run_gui` 链路（单实例锁 → MainWindow 构造含 QtWebEngine → show → app.exec）任何一环抛异常，进程静默退出，与用户现象完全吻合；无任何 try/except 兜底
- 启动流程窗口：`launcher/gui/startup_window.py`（QLabel + QPlainTextEdit，不依赖 BA 自绘与 WebEngine，诊断窗口自己先不会崩）；MainWindow 构造各阶段打点；`run_gui` 重构为「先出窗口再建主窗口」，构造失败落在启动窗内显示原因 + 重试按钮 + 崩溃日志路径，进入局部事件循环保持可交互
- 崩溃日志：`launcher/core/crashlog.py`（纯标准库，GUI 未起也能写；runtime/startup-error.log，带版本/时间/堆栈；成功启动自动清除）；`sys.excepthook` 兜运行期异常
- 图标：`launcher/assets/app.ico`（Qt 多分辨率生成：16→256，藏青圆角底 + 青色信号条）；EXE(icon=...) 嵌入、SetupIconFile、随包携带复用
- 安装器：简体中文（ChineseSimplified.isl + ShowLanguageDialog=no）；desktopicon / startmenuicon 默认勾选（checkedonce）；便携模式仍 unchecked；[UninstallDelete] 清 runtime
- 验证：全量 pytest 968 项绿（基线 964）；QT_QPA_PLATFORM=offscreen 真实构造 StartupWindow + MainWindow(startup=...) + 图标加载冒烟通过；spec/iss 语法检查通过；**exe 图标效果与安装向导未在真机确认**，CI 只能验证编译
- 推送与发布：main（5cf8397 + 84be27c）已推送。首次构建失败——Inno Setup 安装包（含 chocolatey 版）不带简体中文语言文件，`compiler:Languages\ChineseSimplified.isl` 打不开；把 kira-96/Inno-Setup-Chinese-Simplified-Translation 的 `ChineseSimplified.isl` 随仓库携带（launcher/installer/languages/，脚本改相对路径）后 tag 移到 84be27c 重推，构建成功。Release 含 `edream-launcher-setup-1.0.0.2.exe`（156 MB，已核对 MZ/Inno 签名）与 `edream-launcher-1.0.0.2-win64.zip`（185 MB，2879 条无损坏、含 exe/_internal/app.ico）；失败记录残留 0；仓库最新 Release 是 launcher-v1.0.0.2（核心查询会跳过 launcher-v*）1.0.0.1 内容：启动器不再是单 exe（onedir 多文件 + Inno Setup 安装程序 + 便携 zip，安装程序用 `/TASKS="portablemode"` 解压免安装）；关于页可检查启动器更新。0.5.0 内容：启动器与核心独立编号（核心 0.5.0 / 启动器 1.0.0，分 tag 发布）；平台接入从可连接掉成不可连接时给管理员发邮件提醒（发信配置在面板「设置 → 下线提醒」里自己填）。0.4.7（全量代码审查修复）与 0.4.6（平台接入与模型服务添加式重做、微信 / 企业微信 / 抖音 / B站）已发布。下一步：M6 剩余（游戏陪玩 Beta、插件市场）

## 已完成补充（启动器 1.0.0.1，2026-12-14）

- 用户诉求：启动器更新 1.0.0.1；超级拆解，不再是单 exe；新增安装程序（可被解压）；新增可检查启动器更新
- 拆解：PyInstaller onefile → onedir（`edream-launcher.exe` + `_internal/`）；`launcher/installer/edream-launcher.iss`（Inno Setup 6，UTF-8 with BOM）编译出 `edream-launcher-setup-1.0.0.1.exe`；另出便携 zip `edream-launcher-1.0.0.1-win64.zip`；Release 资产从单个 exe 改为这两个文件
- 可解压：`setup.exe /TASKS="portablemode" /VERYSILENT /DIR=...`（或在向导里勾选「便携模式」）只铺文件，不写注册表 / 不建快捷方式 / 不装卸载器：`Uninstallable=not IsTaskSelected('portablemode')`、`CreateUninstallRegKey=...`、图标 `Check: not IsTaskSelected('portablemode')`。这两个是 `[Setup]` 指令（接受脚本布尔表达式），不是 `[Code]` 变量——写成 `X := False` 编译不过（踩过两次）；脚本不含 Pascal 代码段；zip 解压即用
- 启动器自更新检查：`launcher/core/selfupdate.py`（只认 `launcher-v*`，四段式版本按段比较，优先给安装程序直链，取不到退 Release 页面）；关于页「检查启动器更新」+「下载新版本」；开启自动检查时启动后后台查一次（失败不弹窗）；核心提示「请升级启动器」时联动查一次；只能检查不能静默自更新
- 公共查询模块 `launcher/core/releases.py`：按 tag 规则查最新版（API latest → 列表 → 重定向 → Atom，来源之间可取消）、取资产（只认 github.com）；核心引导与自更新共用，探测逻辑不再各写一份
- 验证：全量 pytest 964 项绿（基线 942）；`py_compile`；两个 workflow YAML 可解析。安装程序在 Windows CI 上编译通过（Inno Setup 6.7.1）；本机是 Linux，**安装 / 便携模式的实际运行没有跑过**，需要用户在 Windows 上试一次
- 推送与发布：main（28fe630 / d7abaea / 6d018af / 6efd57d / 2c161d8）已推送。头两次构建的安装程序编译失败（`WizardSilent := True`、`CreateUninstallRegKey := False` 都不是可赋值的脚本变量），修到 main 后用 `workflow_dispatch`（part=launcher，tag=launcher-v1.0.0.1）从 main 6d018af 重跑成功；随后把 tag `launcher-v1.0.0.1` 移到 `2c161d8`（含两次修复与文档，差异只是 PROJECT_STATE.md）并强制推送，由 tag Push 再构建一次并覆盖 Release 资产——**tag 指向与产物源码现已一致**，构建成功。Release 含 `edream-launcher-setup-1.0.0.1.exe`（156 MB）与 `edream-launcher-1.0.0.1-win64.zip`（185 MB），新产物已重新下载核对：安装程序是合法 Inno 安装包，zip 2878 个条目无损坏、含 exe 与 `_internal/`；失败记录残留 0。仓库「最新 Release」现在是 `launcher-v1.0.0.1`：1.0.0 及更新的启动器查核心时会跳过它，0.4.7 及更早的启动器检查更新会报下载失败（已知限制）

## 已完成补充（0.5.0 独立编号 + 下线提醒，2026-12-14）

- 用户诉求：更新 0.5.0；从该版本开始启动器与核心独立、版本号不相同；新增下线提醒——某个平台适配器从可连接转为不可连接时给管理员发邮件（发信配置自己填）
- 版本解耦：核心 `0.5.0`（`edream.MIN_LAUNCHER_VERSION = "1.0.0"` 写进 core.json），启动器 `1.0.0`（`launcher.PINNED_CORE_VERSION = "0.5.0"` 作查不到最新核心时的兜底）；查最新核心时跳过 `launcher-v*` 发布（API latest → API 列表里最近一条正式核心版本 → 重定向 → Atom）
- 发布通道：核心 tag `v*`（wheel / sdist / core zip + sha256），启动器 tag `launcher-v*`（exe）；`launcher.yml` 两个 job 按 tag 触发，`ci.yml` 测试同时跑两种 tag。**发布顺序：先推 `launcher-v1.0.0`，等它的 Release 出来后再推 `v0.5.0`**（GitHub 的「最新 Release」是最后发布的那条：让核心 Release 排在最后，旧启动器会看到「核心需要启动器 1.0.0」而不是找不到包；两个 tag 不能连着推）
- 下线提醒：`[alerts]` 配置 + `edream/core/alerts.py`（smtplib 发信 + 掉线状态机）+ `edream start` 接线 + 面板「设置 → 下线提醒」页签（`GET / PUT /api/alerts`、`POST /api/alerts/test`）
- 判定：只看「可连接 → 不可连接」；启动就没连上、主动停用 / 删除都不算；持续 `grace_seconds`（默认 60）才发；一次掉线一封，恢复后重新武装；发信失败 60 秒后重试；同实例两次提醒间隔 ≥ 30 分钟
- 可连接状态：`BaseAdapter.connected`（只读属性，默认等同 `running`），OneBot / 企微 / 微信 / B站按真实链路覆盖；`/api/status` 的 `connected` 与实例卡片「重连中」同步
- 验证：全量 pytest 941 项绿（基线 902）；`node --check edream/webui/app.js`；改动文件 `py_compile`；两个 workflow YAML 可解析
- 推送与发布：main（724767a）已推送；先 `launcher-v1.0.0`（等 Release 出来）再 `v0.5.0`。两个 tag 的 CI 与 Launcher Build 全绿，无失败记录残留；核心包 sha256 已核对一致，`core.json` 为 `version 0.5.0 / launcher_version 1.0.0`；核心 Release 含 whl / sdist / core zip / sha256，启动器 Release 含 `edream-launcher.exe`；仓库「最新 Release」是 `v0.5.0`（核心排在最后，旧启动器检查更新时看到的是「需要启动器 1.0.0」）

## 已完成补充（0.4.7 全量代码审查与修复，2026-12-14）

- 用户诉求：更新 0.4.7；通读所有代码，深度思考，找出全部逻辑冲突、逻辑缺陷、安全漏洞和 bug
- 做法：5 个只读审查代理并行（适配层 / 核心对话 / 配置+LLM+记忆+MCP / 插件+工具 / AstrBot 兼容层）+ 自己通读启动器、CLI、WebUI 后端 1303 行与 app.js 2336 行；每条结论先读代码核实再改，改完补回归测试
- 修复范围：适配层与 CLI、配置 / LLM / 记忆 / MCP、WebUI 后端、核心对话、插件与 Agent 工具、AstrBot 兼容层、WebUI 前端、启动器（逐条见 CHANGELOG 0.4.7）
- 行为变更：`ctx.data_dir` 需声明 `storage` 权限；AstrBot 指令过滤器不匹配时消息交给模型处理；只标群管理员位的 AstrBot 指令按仅管理员注册
- 主动放弃（权衡后不改）：免打扰时区配置（属功能）、privacy 启发式（单字昵称等）、probe 拦私网 IP（本地 Ollama 是合法用途，只校验协议）、chunked 请求体上限
- 未转译 / 未验证：`register_llm_tool` 的 `FunctionTool` 对象（无法联网核对 AstrBot 的真实接口，未做猜测性实现）
- 验证：全量 pytest 902 项绿（基线 836）；`node --check edream/webui/app.js`；改动文件 `py_compile`
- 推送与发布：main（0724d45）与 tag `v0.4.7` 已推送；CI 与 Launcher Build 全绿，无失败记录残留；Release v0.4.7 含 5 个资产（whl / sdist / win64.zip / .sha256 / launcher.exe），win64 包 sha256 已核对一致

## 已完成补充（0.4.6 平台接入与模型服务重做，2026-12-14）

- 用户诉求：更新 0.4.6；平台接入做成像 AstrBot 一样的添加式，插件也可作为平台接入适配器；新增微信个人号、企业微信、哔哩哔哩、抖音接入（自己上网搜索怎么接入）；重做 LLM 接入系统（添加式，填入数据后一键获得可用模型）；两个功能都要支持热插拔
- 用户拍板：B站 = **只做非官方私信**（默认关闭 / 开启前确认风险 / 限速 / 建议小号 / 回复标明 AI）；微信个人号 = 内置适配器**只做官方 iLink / ClawBot（仅私聊）**，群聊由用户自装插件对接第三方桥接服务，主程序不内置违规客户端
- **调研**：`/workspace/.scratch/046_research.md`（各平台协议细节、LLM 兼容接口表、设计定稿）；实现前逐个复核官方来源（openclaw-weixin 的 `docs/protocol.md` 与源码、企业微信长连接文档与官方 Python SDK、抖音开放平台 Webhooks / 私信收发 / 令牌刷新、bilibili-API-collect 私信接口）
- **平台接入**：`AdapterTypeSpec` / `FieldSpec` / `AdapterRegistry` / `AdapterSupervisor`（按实例指纹对账）；`[[adapters.instances]]` 配置 + 旧 `[adapters.qq_*]` 段迁移；`ParsedInbound.meta` / `ReplyTarget.meta`；`ReplayGuard` / `WebhookServer` 公共部件；四个新适配器 `wechat.py` / `wecom.py` / `douyin.py` / `bilibili.py`；`edream wechat-login`；`edream/bilibili_wbi.py`（与视频投喂共用 WBI 签名）
- **插件**：`ctx.register_adapter`（需 `adapters` 权限）+ 管理器卸载 / 加载失败时 `unregister_plugin`；`docs/PLUGIN-SPEC.md` 第 10 节
- **模型服务**：`ProviderConfig` / `llm.providers` / `llm.active`（旧四字段是当前服务的镜像）；`LLMRouter`（热替换 + 旧 provider 延迟关闭）；`probe.py`（拉模型 / 测试聊天）；`presets.py`（19 个预设）；`openai_compat` 参数兼容降级；`/api/providers*`
- **面板**：底部导航收敛为 5 项 + 「设置」中心（平台接入 / 模型服务 / 预设 / 管理员 / 配置项，旧 hash 兼容）；两个添加式页面（类型卡片 → 字段表表单；预设卡片 → 拉模型 / 测试 / 保存）；配置页隐藏平台实例与模型服务字段
- **启动器**：去掉 10 个平台字段；模型字段写进「当前服务」；保存旧配置不再注入空 `instances`
- 验证：全量 pytest 绿（新增 `tests/test_adapter_wechat.py` / `test_adapter_wecom.py` / `test_adapter_douyin.py` / `test_adapter_bilibili.py` / `test_cli_wechat.py` / `test_llm_router.py` / `test_plugin_adapters.py` / `test_webui_adapters.py` / `test_webui_providers.py`）；`node --check`；浏览器验收（设置中心五页签、六种平台卡片、添加 / 停用 / 删除实例、添加 Mock 与 Ollama 服务并切换、旧 hash 跳转）；验收中发现并修复「离线 Mock 保存时读取不存在的密钥框」的前端错误
- **独立审查后采纳的修正（11 条）**：企业微信启动漏挂出站通道（P0：回复永远送不出去，测试直调适配器内部方法绕过了它）；风控 / 会话过期后没摘出站通道；未启用但填过凭据的旧段在面板首次保存时被抹掉（改为迁成停用的实例）；B 站长回复截断时把 AI 标识切掉；关停后排队中的对账会把实例重新拉起；Webhook 先把整个请求体读进内存再判大小；B 站失败一轮会漏消息；自定义请求头里的密钥明文回显；B 站限速与 AI 标识可被配置绕过；抖音去重键用了未签名的请求头；校验模型服务时泄漏连接
- 待办：推送 main + 打 tag v0.4.6

## 已完成补充（0.4.5 唤醒词、指令与管理员，2026-12-14）

- 用户诉求：新增唤醒词与指令与管理员功能——默认 @ 他或句前 `/` 或触发主动会唤醒他；以内置插件形式新增系统指令，唤醒词 + help 输出指令帮助，部分敏感指令需管理员权限，其他插件也可新增指令；管理面板支持设置管理员（用户 id，如 QQ 号）
- **唤醒门控**：`edream/core/wake.py`（`evaluate` / `leading_wake_word` / `strip_wake_word`）；`AgentCore._absorb_asleep` 在心跳、面板对话、兼容模式三条入站路径上过滤，未唤醒消息只 `conversation_store.append` 并释放出站目标；`MessageEvent.is_at` + OneBot（消息段 / CQ 串，只认 @ 自己）/ 官方（群消息即 @ 事件）解析；配置 `[wake] enabled / words / private_always`
- **指令**：`CommandEntry.admin_only` + `register_command(admin_only=)` + `match_command(allow_bare=)`（点名后可省略斜杠）；管理器 `match_command(event)` 按唤醒方式匹配并在执行前拦管理员；`ctx.commands()` / `ctx.manager` / `ctx.config_path` / `PluginHost.config_path`
- **管理员**：`edream/core/admin.py`（`[admin] users` ∪ `[plugins.astrbot] admins`，console 恒为管理员）；AstrBot 转译层改用同一套名单，`PermissionType.ADMIN` 指令标 `admin_only`
- **系统指令插件**：`edream/plugins/system.py`，`register_builtin(..., yield_commands=True)`：注册表按插件标记「指令名可让位」，用户插件同名时优先（与加载顺序无关，全量加载 / 重载 / 启用一致）
- **面板**：`GET / PUT /api/admins`；「管理员」页（说明 + 文本框 + 去重保存）；底部导航新增第 7 项与 `nav-admins` 图标，窄屏放开最小宽度
- **独立审查后采纳的修正**：让位逻辑原先只覆盖全量加载 → 改为与加载顺序无关；`/reload` 超时改为后台跑完（不留半加载状态）；AstrBot 权限位在加载期安全求值（`ADMIN|MEMBER` 按放行）；OneBot 缺 `self_id` 告警一次；重写一个恒真的假绿测试
- 验证：698/698 全绿（新增 `tests/test_wake.py` 12 / `tests/test_system_plugin.py` 14 / `tests/test_webui_admins.py` 3 / AstrBot 权限位 1）；`node --check`；无头浏览器验收管理员页（渲染、去重保存、刷新回显、配置分组、1440 / 360 / 320 三种宽度导航不溢出、`/help` 与 `/status`）；OneBot 群聊端到端实跑
- 待办：推送 main + 打 tag v0.4.5

## 已完成补充（0.4.4 预设，2026-12-14）

- 用户诉求：新增「预设」供不同用户使用——激进（功能全开、最费词元）/ 均衡（功能与词元平衡）/ 经济（最省词元）
- 用户拍板：全局一个预设；切换时覆盖用户手改过的配置并标注
- **实现**：`edream/config/presets.py`（三种模式共管 23 个字段的表 + `apply_preset` / `preset_status`）；`[preset] mode` 配置节；`GET/POST /api/presets`；配置页改 `preset.mode` 等于切换预设；WebUI「预设」页（三卡 + 字段表 + 对齐按钮）；配置页「预设 / 已自定义」标注；`edream preset list|set`
- **语义**：均衡模式与出厂默认完全一致（测试守住）；切换会覆盖共管字段并如实报告变化项与需重启项；需重启字段同步进内存配置对象（面板与落盘一致，运行行为不变）
- 验证：666/666 全绿（新增 `tests/test_presets.py` 16 项）；`node --check`；无头浏览器验收预设页（三卡、切换覆盖、配置页标注、已自定义标记、字段表列宽）
- 待办：推送 main + 打 tag v0.4.4

## 已完成补充（0.4.2 AstrBot 插件兼容，2026-12-13）

- 用户诉求：兼容 AstrBot 插件生态，插件页分为原生插件与 AstrBot 插件，必要时使用转译层
- **调研**：拉取 AstrBot 源码确认真实 API（`astrbot.api.star` / `api.event` / `api.event.filter` 全部装饰器 / `api.message_components` / `core.star` / `core.platform` / `core.message.message_event_result` / `star_manager` 读 metadata.yaml 的字段）
- **转译层**：`edream/plugins/astrbot/shim.py`（组件与消息链、`AstrMessageEvent`、`Context`、`Star`、`filter` 装饰器、模块安装）+ `loader.py`（metadata.yaml 最小解析、包内导入 main.py、找 Star 子类、处理器分类注册、指令参数解析、工具 schema 解析、结果落地、未转译项收集）
- **接入**：清单 `kind` 字段与 AstrBot 名字规则；管理器按 kind 加载 / `terminate()` / 安装时按 metadata.yaml 定位压缩包根 / 更新地址只用安装直链；注册表新增 `llm_request` 钩子与 `remove_tool`；决策引擎新增 `LLMRequest` 与 `llm_request` 钩子；配置新增 `[plugins.astrbot] admins`（含 WebUI 说明表）
- **界面**：插件页分两栏（原生 / AstrBot），AstrBot 卡片带标记并列出未转译处理器；CLI 列表标注 `[AstrBot]`
- **文档**：`docs/PLUGIN-SPEC.md` 新增第 8 节（识别方式、已转译 API 对照表、未转译项、限制）与 `llm_request` 钩子签名；README 新增「AstrBot 插件兼容（0.4.2）」
- 验证：649/649 全绿（新增 `tests/test_astrbot_compat.py` 14 项）；`node --check`
- 待办：推送 main + 打 tag v0.4.2

## 已完成补充（0.4.1 全仓审计与修复，2026-12-13）

- 用户诉求：更新 0.4.1，全面通读代码找出逻辑冲突、安全漏洞与 bug；可新增 rust（评估后未引入：没有需要 native 性能或内存安全的关键路径，Rust 会给 Windows PyInstaller 构建与 CI 增加复杂度）；资源不限
- **方法**：5 个并行只读审计代理（core / 插件+Agent+MCP / 配置+CLI+LLM+记忆+接入 / 启动器 / WebUI 前后端）+ 工程化自查；逐条复核后才修（代理结论不直接采信），每条修复配回归测试
- **安全**：WebUI 请求守卫（Host 白名单挡 DNS rebinding、写操作同源挡 CSRF、请求体上限）；`GET /api/config` 密钥掩码；token 改成立即生效 + 恒定时间比较；非回环 + 空 token 拒绝启动；插件 `version` 路径穿越（任意目录删除）；`state.json` 原子写入与健壮解析；工作区 `search` 软链越界；`workspace_search` 移除正则（ReDoS）；插件下载流式 + 逐跳拒绝内网地址；预览/安装 TOCTOU（`install_token`）；模块名碰撞；工具名与 `send_message` 保留；xlsx 公式注入；MCP 子进程环境白名单；配置文件 0600
- **逻辑**：/api/chat 跨会话回复泄漏；/api/conversations 过滤失效；QQ 官方签名三处不符（seed / hex / op=13）+ 重放防护 + 监听地址可配；分段回复丢 msg_id；`attach_plugin_manager` 从未调用（指令与钩子在生产失效）；单会话出站异常连带丢整批；脱敏丢弃仍回显原文；打分冷却被并发绕过；tier_spec KeyError；初始分跳变；热更「骗人」字段；配置校验绕过与 TOML 键未加引号；状态页读死列表
- **启动器**：核心下载「下载 → sha256 校验 → 解压 → 清单校验」回退循环（校验值只从 GitHub 官方取，取不到标「未校验」）；镜像只收 https；切换失败回滚 + 启动自愈；优雅停机信号文件；exe 目录不可写回退 `%LOCALAPPDATA%`；单实例；`--selftest` 阻断项返回非 0；`core.json` 版本握手；就绪探测校验 `service == "edream"`；内嵌面板 `#token=`
- **前端**：令牌支持（sessionStorage + 401 登录框 + `#token=` 读取后抹除）；对话页历史真正显示；搜索框不再误标脏；输入法组合期回车不误发；轮询在页面隐藏时暂停；422 可读；ba 素材来源标注
- **工程**：CI 清理失败记录的分页 bug；`websockets>=14`；CHANGELOG 补齐 0.3.x / 0.4.x compare 链接；版本号统一 0.4.1
- 验证：630/630 全绿（新增约 74 项回归测试）；`node --check`；offscreen GUI 冒烟
- 待办：推送 main + 打 tag v0.4.1（CI 发 Release；Launcher Build 产出 `edream-launcher.exe` + `edream-core-win64.zip` + `.sha256`）

## 已完成补充（0.4.0 蔚蓝档案化 + 热重载 + 角色卡，2026-12-13）

- 用户诉求：软件内核心下载不是最新版本；平台接入适配改设置无需重启；人格直接用上传的角色卡（不删减）；参考 Tommhy0/ba-frontend-style 全面重构启动器与 WebUI 的 UI
- **WebUI**：`edream/webui/ba/`（ba.css / ba-variants.css / 背景与贴图 / 导航图标 / 主标题标志生成器 / 未修改的 ba-click-fx 1.3.9）；`index.html` 改 BA 外壳 + 底部图标栏 + 现场绘制主标题标志 + 点击光效；`app.js` 模板类名整体映射到 BA 组件（路由高亮改 `aria-current`）；`style.css` 按 BA 令牌重写
- **启动器**：新增 `launcher/gui/ba.py`（QPainter 自绘斜面按钮 / 标题牌 / 入口卡 / 顶栏 / 底部图标栏 / 背景 / 勾选框 / 主标题标志）；`style.py` 换 BA 色板与 QSS；`widgets.py` 配置页改分类设置外壳；`main_window.py` 改顶栏 + 底栏布局，新增「关于」页（B站 / GitHub）；`launcher.spec` 带入素材与 QtSvg；`gui_smoke.py` 覆盖新部件
- **后端**：`AdapterSupervisor` + `hot_reload` 嵌套路径；启动器 `latest_tag` 多源探测；`persona_default.py` 换成角色卡全文
- **修复**：反思任务旧上限 6000 字会截断角色卡 → 基础人格原样保留，建议只进「反思进化记录」区（上限 2000 字，丢最旧）
- 验证：410/410 全绿；`node --check app.js`；offscreen GUI 冒烟通过并逐页截图核对；无头浏览器（Chromium 134）逐页截图核对 WebUI（1440 与 390 宽）、配置切分组 / 搜索 / 保存、点击光效挂载，控制台无错误
- 待办：推送 main + 打 tag v0.4.0（CI 发 Release；Launcher Build 产出 `edream-launcher.exe` + `edream-core-win64.zip`）

## 已完成补充（0.3.2 分段回复 + 默认人格，2026-12-13）

- 用户拍板：分段用**工具式**（模型自己决定发几条）、段间**按字数停顿**、新人设**改写成适配版**作为默认人格
- **分段回复**：`edream/core/segments.py`（`send_message` schema、参数解析、条数裁剪、停顿计算、逐条投递）；`DecisionEngine` 新增 `segments` / `messages()`、内置工具排在外部工具之后、send_message 为终止工具、参数不合法回喂错误重试；`AgentCore._dispatch_segments` 单条走原路径、多条按字数停顿逐条发；历史与记忆仍按整轮（换行拼接）记录
- **配置**：`[reply]` 新节（`segmented` / `segment_delay` / `segment_delay_max` / `max_segments`），热更可切；WebUI 说明表新增「回复出站」分组；`/api/chat` 响应新增 `messages`
- **默认人格**：`persona.prompt` 出厂值改为「忆梦 · 群友腔」（风格学自耗子药｜贺新春 6474 条本人消息，无个人信息；公告腔=真广告；不承认自己是 AI）
- 测试：385/385（新增 `tests/test_reply_segments.py` 19 项）；契约测试同步更新（`GET /api/config` 增 `reply` 节、`/api/chat` 增 `messages`、情绪指引断言改为精确匹配）

## 已完成补充（0.3.1 设置页重做，2026-12-13）

- 用户诉求：「现在设置压根不是人能看的」，并拍板 WebUI 配置页与启动器配置页**两个都改**
- **WebUI 配置页**：`edream/webui/config_schema.json` 数据驱动（13 分组 / 中文标签与说明 / 控件类型 / 取值范围 / 需重启），`app.js` 配置视图整体重写——分组导航 + 搜索（命中计数）+ 显示字段名开关 + 未保存标记 + 重新载入；`mcp.servers` 专用列表编辑器、`feed.keywords` 列表编辑器、`conversation.groups` 三态、未知数组与 null 走 JSON 编辑器；保存结果区分即时生效 / 需重启并列出需重启项；数字、列表、环境变量在提交前就地校验
- **启动器配置页**：`config_editor.FIELD_SPECS` 统一声明 43 个字段（表单与读写共用一份），`ConfigForm` 全部由字段表生成；新增 `MCPServerCard` / `MCPServersEditor`（增删、传输方式切换命令 / 端点、参数与环境变量按行）；`save_config` 写盘前跑模型校验，不合法不写盘；`main_window` 兜底改用 `default_view()`，`apply_to` 的 ValueError 转状态栏提示
- 验证：366/366 全绿（新增 WebUI 说明表一致性 8 项、启动器字段表与 MCP 往返等 9 项）；`node --check app.js`；offscreen GUI 冒烟扩展为「配置表单填入 → 读回」往返；真浏览器核对配置页渲染、搜索、MCP 卡片与保存后刷新持久化（未写坏配置）

## 已完成补充（0.3.0，2026-12-13）

- 用户拍板四项：Agent = 沙箱工作区读写 + Office（默认关闭）；MCP = 只做客户端（默认关闭）；启动器 = 预打包 core 压缩包；镜像 = 多镜像自动回退 + 可手改
- **插件更新与版本比较**：`edream/plugins/version.py`（SemVer 解析与比较，解析失败退化为字符串比较）；清单新增 `update_url`；`state.json` 记安装来源；`check_update` 只读清单不执行代码；`update` 先备份到 `.backup/<名>/<版本>` 再装；`rollback` 回退；WebUI 三个新动作 + CLI `check-update` / `update` / `rollback`
- **Agent 文档助手**：`edream/agent_tools/`（workspace 沙箱 / documents / toolset）——`workspace_list|read|write|search` + `doc_create|read_docx|xlsx|pdf`；越界（`../`、绝对路径、软链接）一律拒绝；`allow_write=false` 只读；extras `edream[agent]`
- **MCP 客户端**：`edream/mcp/manager.py`——stdio / sse / http，工具以 `mcp_<server>_<tool>` 进工具表，坏 server 隔离；extras `edream[mcp]`；测试用真实 stdio server（`tests/fixtures/mcp_echo_server.py`）
- **工具路由**：`edream/core/tool_router.py` 合并插件 / Agent / MCP 三类来源（同名先到先得、按来源超时、异常隔离）
- **启动器空壳化**：`launcher/core/{settings,downloader,bootstrap}.py`（镜像前缀并发测速 → 流式下载 → 失败回退 → 解压校验 → 原子切换）；`paths` 扩展 runtime/core 约定，bundle 模式改跑 `core/edream.exe start`；就绪探测改用标准库 urllib；GUI 新增「核心」页（下载 / 更新 / 检查更新 / 镜像编辑）；`launcher.spec` 瘦身（不再带 httpx / fastapi / numpy），新增 `launcher/core.spec`（onedir 核心包）；`launcher.yml` 拆 `build-core` + `build-launcher`
- 测试：348/348 全绿（新增 58 项）；offscreen GUI 冒烟通过；Linux 同构核心包 `edream version` / `start`（agent 开启）实跑正常并优雅退出
- 待办：推送 main + 打 tag v0.3.0（CI 发 Release；Launcher Build 产出 `edream-launcher.exe` + `edream-core-win64.zip`）

## 已完成

- 方案定稿：`/workspace/慕寒忆梦项目方案-v0.2.md`；M3 专项设计 `/workspace/慕寒忆梦-对话隔离与关系系统专项设计-v0.5.md`；实施 Spec `docs/SPEC-v0.5.md`（1170 行，D0/B1-B6 裁决全锁）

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
- M5-Launcher（Windows 桌面启动器，对齐 AstrBot 桌面端形态）：**237/237 全绿，QA pass**
  - 用户拍板方向修正：原生启动首页 + WebView 面板套壳（非手搓三页原生界面）；技术选型 PySide6 + QWebEngineView（授权主理人定）
  - core（贝洛奇）：进程托管 / 日志环形缓冲 / 就绪探测 / 配置深合并 / 开机自启 / 双模式入口，29 测试
  - GUI（贾思敏）：控制台首页（启停+状态+日志预览）+「打开管理面板」同窗内嵌 WebUI + 配置/日志页 + 系统托盘，1649 行零 emoji
  - 集成修正：ServiceProcess 公开 `process` 属性、headless/selftest 共用 fd 重绑（Windows console=False 坑，防空转测试经变异验证）
  - 打包：launcher.spec（QtWebEngine 资源+edream/webui 带入，锁 PySide6==6.8.3 / pyinstaller==6.11.1）+ launcher.yml（windows-latest 构建+冒烟+附 Release）

## 进行中

- 0.2.1 三项小缺陷修复已实现并本地验证（296/296），待推送 main 与打 tag v0.2.1

## 已完成补充（0.2.1 插件系统稳定性修复，2026-12-13）

- 用户选择「先修小缺陷」：async handler 校验、工具输出限长与可选脱敏、CI 清理全仓失败记录
- 同步 handler 校验：`PluginContext.require_async()` 在 `register_command` / `register_tool` / `on` / `schedule` 统一拦截非 async handler，插件加载失败并给出明确原因（此前会先阻塞事件循环再抛类型错）
- 工具输出策略：`DecisionEngine` 新增 `set_tool_output_policy()`——回喂模型前按 `core.max_tool_output_chars`（默认 2000）截断；`core.sanitize_tool_output`（默认关闭）开启后走 `privacy.mask_identifiers()` 把疑似 QQ/群号与具体时间替换成占位符
- CI：`cleanup-failed-runs` 去掉「只清本工作流」过滤，改为清全仓（Launcher Build 的失败记录不再堆积）
- 测试：296/296（新增 3 项：四类同步 handler 全被拒、工具输出截断、脱敏开关）
- 待办：推送 main + 打 tag v0.2.1

## 已完成补充（0.2.0 插件系统，2026-12-13）

- 用户拍板：插件系统「像 AstrBot 一样」；安装来源 = 上传 + URL；同进程 + 权限声明；发 tag v0.2.0
- 现状确认：旧「插件系统」只有一个 3 字段基类 + 硬编码 feed_video，agent 无 function calling，WebUI 只读列表
- 运行时：`edream/plugins/` 新增 manifest（目录包 `plugin.toml` / 单文件 `PLUGIN_META`；校验名字、`api_version`、权限、入口）/ context（ctx API + 权限 require）/ registry（指令、工具、钩子、定时，按插件命名空间登记与摘除）/ manager（发现、加载、启停、重载、安装、卸载、`state.json`、超时与异常隔离）
- agent：LLM 层新增 `chat_with_tools` / `ToolCall` / `ChatResult`（默认降级为纯文本，mock 不变）；OpenAI 兼容 provider 解析 `tool_calls`；决策引擎内置工具循环（≤3 轮）；心跳路径接入指令短路 + message/reply 钩子
- 安装与管理：WebUI 插件页升级为管理页（上传 base64 / URL → 预览权限 → 确认安装；启用/停用/重载/卸载）；新增 `/api/plugins/manage`、`/inspect`、`/install`、`/{name}/{action}`；CLI `edream plugin list|install|remove|enable|disable|new`（只做文件与状态操作，不执行插件代码）
- 迁移：`feed_video` 改为内置插件（`/feed` 指令 + 定时投喂），成为新接口的活样本；WebUI「立即投喂」按钮下线
- 文档与版本：`docs/PLUGIN-SPEC.md`；README / CHANGELOG / 版本号（pyproject、edream、launcher、`APP_VERSION`、launcher.yml 默认 tag）统一到 0.2.0
- 测试：292/292（新增 45 项：清单 12 / 管理器 11 / 运行时 9 / WebUI 端点 6 / CLI 7）
- 待办：推送 main + 打 tag v0.2.0（CI 发 Release + Windows exe）

## 已完成补充（管理面板进不去修复 + 撤包重推，2026-12-12 第三轮）

- 用户真实运行 exe：服务状态「运行中」，但管理面板打不开，浏览器报「无法连接到 127.0.0.1:6185」
- 根因（本地完整复现）：**启动器从不启用 WebUI**。`webui.enabled` 默认 `false`，`ConfigView` 无该字段，`save_config` 写出的配置恒为 `false`；README 宣称的「首次运行自动生成 edream.toml」此前并无实现。服务照跑但端口不监听，状态卡却仍显示面板地址
- 修复：`launcher/core/config_editor.py` 新增 `ensure_webui_enabled()`（缺失则自举全默认、已存在只翻开关、其余含未知字段保留、已为 true 不写盘）；`save_config` 恒写 `enabled = true`；`main_window._start_service` 在拉起子进程前调用并提示状态
- 验证：247/247 全绿（新增 5 项：save 启用、自举、翻 false 保留字段、幂等不写盘、启动前调用契约）；offscreen GUI 冒烟 + 真实启动路径端到端（无配置 → 自动生成 → 就绪 200 → 面板 `ready`）；Linux 同构 PyInstaller 包 selftest / headless 服务 / `/api/status` 与 `/webui/` 均 200，且解包确认 `ensure_webui_enabled` 已进产物
- 撤包重推：删除 v0.1.1 旧 exe 资产（id 868173839，205,046,951 bytes）→ HTTP 204；推送 main（提交 9e05255 / eb35f94 / b5d08d7）；手动触发 Launcher Build（ref=main，tag=v0.1.1）
- 结果：Launcher Build run 48960079092 十二步全 success（含 GUI 冒烟门禁与 exe 自检）；CI run 48960028903 全绿并自动清理历史失败记录；新 `edream-launcher.exe`（205,047,874 bytes）已附回 v0.1.1

## 已完成补充（服务子进程 numpy 崩溃修复 + 撤包重推，2026-12-12 第二轮）

- 用户运行 exe：GUI 正常但服务子进程弹 "Failed to execute script 'main'"，`No module named 'numpy._core._exceptions'`
- 根因（本地 Linux 同构包完整复现）：numpy 2.4+ 的 C 扩展 `_multiarray_umath` 初始化时**动态** import `numpy._core._exceptions`（字符串硬编码在 .dll/.so），PyInstaller 静态分析收不到；内置 hook-numpy 清单未跟上
- 修复：spec 加 `collect_submodules("numpy")` 全量收集（提交 92c9931）
- 验证：同构包 headless 服务正常启动（mock provider + 记忆引擎加载）+ SIGTERM 优雅退出；exe 体积 200.4MB → 205.0MB（numpy 全子模块）
- 撤旧 exe，重建附回 v0.1.1（run 48916059671，13 步全绿）
- 复现环境：uv standalone python（Py_ENABLE_SHARED）+ pyinstaller 本地构建同构包——沙箱默认 python 为静态编译无法跑 PyInstaller，此法可复用

## 已完成补充（GUI 启动崩溃修复 + 撤包重推，2026-12-12）

- 用户真实运行 exe 崩溃：`AttributeError: QTextEdit has no attribute setMaximumBlockCount`
- 根因：GUI 代码从未被测试实例化（Linux 沙箱只跑 core，CI 装了 PySide6 但没实例化控件），打包后才暴露。逐个用 offscreen 真实实例化挖出 4 个 bug：
  1. `LogView` 用 `QTextEdit` → 改 `QPlainTextEdit`（只有它有 `setMaximumBlockCount`）
  2. `append()` 在 QPlainTextEdit 不存在 → 改 `appendPlainText()`；`LineWrapMode` 枚举同步换类
  3. QSS 选择器 `QTextEdit#logView` → `QPlainTextEdit#logView`（否则样式失效）
  4. 无系统托盘时 `_build_tray` 提前 return，`_refresh_state` 访问未创建的 `_tray_*` action → `__init__` 预置 None
  5. GUI 冒烟脚本 print 中文在 Windows GBK 控制台 UnicodeEncodeError → 输出改 ASCII
- 防复发：新增 `launcher/gui_smoke.py`（真实实例化 MainWindow + 全部控件，offscreen）+ 5 条源码契约测试（`tests/test_launcher_gui_api.py`）+ launcher.yml 打包前 GUI 冒烟门禁
- 提交 6724e10 / 4e2951c；撤掉旧崩溃 exe，重构建附回 v0.1.1；本地 242/242，Windows 构建 13 步全 success

## 已完成补充（v0.1.1 Windows 构建收尾，2026-12-11）

- tag `v0.1.1` 推送（指向启动器提交 3e06cb6），触发 CI + Launcher Build
- Windows 构建连踩 3 个平台坑并全部修复（提交 7718205 / fe794f3 / 29aa88d / 156242e）：
  1. `test_cli_feed.py` / `test_start_shutdown.py` 用 `tmp_path` 拼 TOML 双引号字符串，Windows 路径 `C:\...` 的 `\U` 被当 Unicode 转义 → 改 `as_posix()`
  2. `test_start_shutdown.py` 信号测试 `os.kill(SIGTERM)` 在 Windows 触发 `TerminateProcess` 杀掉 pytest 自身（无汇总、exit 1）→ 加 `skipif(win32)`
  3. `launcher.spec` 脚本路径相对 spec 目录解析，且 spec namespace 无 `__file__` 只有 `SPECPATH` → 脚本路径改 `os.path.join(SPECPATH, "main.py")`、pathex 指向仓库根
- 最终 `edream-launcher.exe`（200394319 bytes）附到 v0.1.1 Release，与 sdist/wheel 同列；构建全流程 12 步 success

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
- ~~M5-Launcher三条~~（selftest 空转已修+变异验证；依赖已锁版本；真实服务冒烟不采纳——常驻进程易卡 CI，selftest 已够用）

## 约定备忘

- WebUI 与启动器样式：0.4.0 起为蔚蓝档案风格（用户指定，参考 ba-frontend-style）；此前照搬 AstrBot
- GPL-3.0 / CLI 构建 / 不出 debug 产物 / CI 成功发 Release 并自动清理失败 run
- 拿不准必追问；未提及的惯例自行按既定习惯补全
- **起草模式**：高性能模型只出方案不动项目，用户说"开工/开始实施"才切执行模式
- **用户授权"开工我睡觉了"时**：前端确认闸门跳过，autonomous 推进到验收，交付说明注明
- 游戏陪玩：用户 2026-12-11 指示"后续加"，排在 M5
