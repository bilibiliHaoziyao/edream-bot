# 慕寒忆梦 v0.5 实施规格（对话隔离 / 关系系统 / 主动回复）

> 文档类型：架构审定产物，规格即契约（Spec as Contract）
> 状态：已审定，M3 实施唯一依据
> 审定人：高见远（首席架构师）
> 依据蓝图：`/workspace/慕寒忆梦-对话隔离与关系系统专项设计-v0.5.md`
> 本规格不写实现代码；后端按本文逐字实现，前端按本文逐字对接。规格与实现冲突时，先改规格再改代码。

---

## 0. 文档契约

### 0.1 版本锚定（按 `spec-as-contract.md §2` 钉死，按已安装版本核验，不按印象写 API）

| 组件 | 实读版本 | 对签名的影响 |
|---|---|---|
| Python | 3.11.1 | 用 `from __future__ import annotations`；`tomllib` 内建 |
| FastAPI | 0.166.0 | `Query` / `Depends` / `HTTPException` 用法按该版本 |
| Pydantic | 2.14.4 | `BaseModel` 请求体；不混用 v1 validator |
| httpx | 0.29.0 | 测试用 `ASGITransport` |
| numpy | 2.4.6 | 全表批式余弦用 `np.matmul`，不用逐行循环 |
| sqlite3 | Python 3.11 标准库 | JSON 画像仍存 `TEXT`，新增字段走默认值合并 |
| 运行时依赖清单 | `pyproject.toml` | 本轮不新增任何第三方依赖 |

### 0.2 知识库依据（读完必须落地；本表即落地记录）

| 引用（文件名 + 章节） | 本文据此定下的具体条目 |
|---|---|
| `references/ROUTER.md` 一·Phase 1 定方案 | 先读 `spec-as-contract.md` 再写 Spec；一次最多 5 篇，读完要能说出用了哪条；本文 §0.1、§16 端到端验证即其要求 |
| `10-standards/spec-as-contract.md` §2 / §3 / §4 | 点名文件与接口（§1）、显式 out-of-scope（§1.2）、版本锚定（§0.1）、内嵌已知坑（§11）、以端到端验证收尾（§16） |
| `10-standards/generated-code-failure-modes.md` §2 / §3 | **沉默逻辑错误最致命** → 因此不把既有 `LongTermMemory.search` 的语义偷偷改成全局，而是新增 `search_global`（§3.2）；所有签名先读真实源码再写，防幻觉接口 |
| `10-standards/context-engineering.md` §1 / §3 | 上下文是预算 → 决策只注入 `top_k` 条带来源记忆 + 单会话窗口，不注入全库；来源标记留在内部 prompt，不进对外回复（§7.3） |
| `10-standards/runtime-defensive.md` 第二部分 / 第三部分 | 校验只放边界、配置错加载时大声失败（§8.2）；LLM 返回 JSON 必校验（§4.2 / §6.2）；发消息类动作零自动重试（§11-B6 / §12.2）；`stop` 必须等到静止（§5.4） |
| `10-standards/mechanical-gates.md` §二 E06 / E14 / G12 | 禁空 `except` 静默吞错（§12.3）；时间统一 UTC epoch float（§8.2）；能力必须有消费者，孤儿能力直接删（§13） |
| `20-quality/security-baseline.md` §六 日志与隐私 | 日志只记计数与原因，不记原始 reply、昵称、QQ 号、群号（§4.4） |
| `20-quality/performance-budget.md` §一 | 预算写成数字并进 Spec（§12.1）；记录 P95，不记录平均值 |
| `20-quality/reliability.md` §二 / §三 / §四 | 超时逐层递减（§12.2）；只读可重试、发消息零重试（§11-B3 / §11-B6）；每个非核心依赖给降级表现（§12.3） |

### 0.3 契约文本约定

- 所有函数签名、字段、路径用 ASCII 直引号；示例文本中的中文标点只出现在字符串内容里。
- 类型别名 `SessionKey = str`、`RelationTier = Literal["stranger", "familiar", "close", "bestie"]`。
- 时间一律 `time.time()` 返回的 UTC epoch `float`，不存本地时间字符串，不混用 `datetime.now()`。
- 本文所有 `async def` 都是真异步；标注 `sync` 的方法不得包含 `await`。

---

## 1. 目标、范围与点名文件

### 1.1 目标

1. 私聊一人一个独立上下文；群聊可逐群选择是否共享上下文。
2. 长期记忆真全局，但每条带来源身份，内部可分清谁是谁，对外绝不暴露来源。
3. 关系分档驱动"能说到什么程度"和"多久主动一次"，低分不主动。
4. 主动消息复用既有心跳与 `deliver_proactive`，与视频投喂不撞车。

### 1.2 本次不做（out-of-scope，显式列出，禁止镀金）

- 不写任何业务代码实现；本轮只产出本 Spec。
- 不做成员昵称 API 拉取；官方 Bot 群消息 `sender_name` 本期填空串，用 openid 占位（M4）。
- 不做向量索引（IVFFlat/HNSW）、不引入 Milvus/Qdrant；本期 SQLite 全表批式余弦。
- 不做每日主动条数硬上限；靠无回应退避自然收敛。
- 不做每用户时区；免打扰时段本期全局/群全局两档（M4）。
- 不做群"参与成员"过滤；只调上下文条数。
- 不做短期会话窗口持久化；进程重启即清空，MVP 接受。
- 不做 `PUT /api/config` 对运行中 AgentCore 的热更；改配置仍需重启（沿用 M2 行为，M3 不处理）。
- 不改 `pyproject.toml`、不新增依赖、不新增 `scripts/gates/`（门禁脚本由后端在 Phase 3 开工时按 §17 落地并跑首次基线）。

### 1.3 点名文件（新增 / 修改，落错位置即返工）

| 文件 | 动作 | 本文对应章节 |
|---|---|---|
| `edream/core/conversation.py` | 新增 | §2 |
| `edream/core/relation.py` | 新增 | §4 |
| `edream/core/privacy.py` | 新增 | §5 |
| `edream/core/proactive.py` | 新增 | §6 |
| `edream/core/events.py` | 修改：`MessageEvent` 三字段 + `describe()` | §2.2 |
| `edream/core/agent.py` | 修改：会话分片、分组决策、钩子、投递节流 | §2.3 / §6.4 / §7.4 |
| `edream/core/decision.py` | 修改：新增 `decide_batch` 与来源格式化 | §7 |
| `edream/memory/store.py` | 修改：`MemoryHit` 字段、`search_global`、metadata 归一 | §3 |
| `edream/memory/profile.py` | 修改：关系字段与读写方法 | §4.4 |
| `edream/adapters/base.py` | 修改：`ParsedInbound.sender_name`、`discard_targets`、出站目标解析 | §2.4 / §11-B5 |
| `edream/adapters/onebot.py` | 修改：昵称/群名片透传 | §2.5 |
| `edream/adapters/official.py` | 修改：群 openid 占位透传 | §2.5 |
| `edream/config/loader.py` | 修改：三个配置类 + `AppConfig` 装配与校验 | §8 |
| `edream/config/__init__.py` | 修改：导出新配置类 | §8.5 |
| `edream/webui_api.py` | 修改：新端点，既有端点响应键集合不变 | §9 |
| `edream/webui/app.js` | 修改：配置分组标签 + 三个展示区 | §9.4 |
| `tests/` | 新增 + 活改（不许删断言凑绿） | §16 |

---

## 2. 契约 1：会话层

### 2.1 会话键生成（`edream/core/conversation.py`）

```python
SessionKey = str  # "private:{uid}" | "group:{gid}" | "group:{gid}:{uid}" | "legacy:global"
SHARED_PRIVATE_UID = "__shared__"   # private_isolated = false 时的固定 uid
LEGACY_KEY = "legacy:global"        # conversation.enabled = false 兼容模式专用

def build_session_key(
    chat_type: str,              # "private" | "group"
    user_id: str,
    group_id: str = "",
    *,
    isolated: bool | None = None,
    private_isolated: bool = True,
    compat_mode: bool = False,
) -> SessionKey: ...

def session_key_of(event: MessageEvent, config: ConversationConfig) -> SessionKey: ...
```

`build_session_key` 判定顺序（逐级短路，无隐式兜底）：

1. `compat_mode is True` -> `LEGACY_KEY`。
2. `chat_type == "private"`：
   - `private_isolated is True` -> `f"private:{user_id}"`
   - `private_isolated is False` -> `f"private:{SHARED_PRIVATE_UID}"`
3. `chat_type == "group"` 且 `group_id` 非空：
   - `isolated is True` -> `f"group:{group_id}:{user_id}"`
   - `isolated is False` -> `f"group:{group_id}"`
4. 其他（`chat_type` 非私聊非群聊，或群聊缺 `group_id`）-> `ValueError("无法生成会话键: chat_type=..., group_id=...")`，**在边界大声失败，不许静默塞进 legacy**。

`session_key_of`：`isolated` 从 `config.groups.get(event.group_id)` 取，未配置用 `config.default_group_isolated`；`private_isolated` 与 `compat_mode` 从 `config` 取。

### 2.2 `MessageEvent` 扩展（`edream/core/events.py`）

```python
@dataclass(frozen=True)
class MessageEvent:
    platform: str
    user_id: str
    content: str
    timestamp: float = field(default_factory=time.time)
    event_id: str = field(default_factory=new_event_id)
    group_id: str = ""      # 新增；M0-M2 构造点不传即为空
    sender_name: str = ""   # 新增；昵称/群名片，官方 Bot 群消息本期为空
    chat_type: str = ""     # 新增；"private" | "group"，空表示未知

    def describe(self) -> str: ...
```

`describe()` 输出规则（逐字）：

- 无 `sender_name` 且无 `group_id` -> `f"[{self.platform}:{self.user_id}] {self.content}"`（**保 M0-M2 `[qq:u] a` 断言**）。
- `chat_type == "group"` 且 `group_id` 非空 -> `f"[群:{self.group_id}·{self.sender_name or self.user_id}] {self.content}"`。
- 其余 -> `f"[私聊:{self.sender_name or self.user_id}] {self.content}"`。

### 2.3 `ConversationStore`（`edream/core/conversation.py`）

```python
class ConversationStore:
    def __init__(self, default_window: int) -> None: ...   # default_window = core.short_term_window
    def bind_config(self, config: ConversationConfig) -> None: ...
    def window_for(self, key: SessionKey) -> int: ...
    def get_history(self, key: SessionKey) -> list[Message]: ...
    def append(self, key: SessionKey, msg: Message) -> None: ...
    def append_pair(self, key: SessionKey, user_text: str, reply: str) -> None: ...
    def reset(self, key: SessionKey) -> None: ...
    def reset_all(self) -> None: ...
    def keys(self) -> list[SessionKey]: ...
    def active_history(self) -> list[Message]: ...
    def size(self) -> int: ...
```

- 内部每条会话一个 `deque(maxlen=window)`；`window_for` 在**首次写入该 key 时**解析并固定 `maxlen`；配置变更需重启（与 §1.2 不热更一致）。
- 窗口解析函数（显式 resolve 步骤，默认值不藏在 append 里）：

```python
def resolve_session_window(
    config: ConversationConfig,
    core_window: int,
    key: SessionKey,
) -> int: ...
```

  判定：`LEGACY_KEY` / `private:*` -> `core_window`；`group:{gid}` 与 `group:{gid}:{uid}` -> `config.groups[gid].context_window`（有配置）否则 `config.default_group_context_window`。返回前断言 `> 0`，否则 `ValueError("会话窗口必须大于 0")`。

- `append` 接受 `Message = dict[str, str]`，只使用 `{"role","content"}` 两个键；角色取值只允许 `"user"` / `"assistant"` / `"system"`，其他值 `ValueError`。
- `get_history` / `active_history` 返回**副本**，调用方改动不影响存储。
- `active_history()` 返回最近一次写入的 key 的快照；用单调计数器记录写入序，不用字典顺序猜。仅用于兼容属性与 WebUI 调试视图，**决策链路禁止调用**。
- `reset_all()` 清所有会话并重置活跃 key；`reset(key)` 只清一个 key。
- 不落盘。进程重启即空；长期记忆不受影响。

### 2.4 `AgentCore` 兼容接口变更（`edream/core/agent.py`）

```python
@property
def history(self) -> list[Message]: ...          # 等价于 active_history()，兼容视图，非决策输入
def history_for(self, key: SessionKey) -> list[Message]: ...
def reset_memory(self) -> None: ...               # 语义改为 reset_all()，保 M0-M2 断言
def reset_conversation(self, key: SessionKey) -> None: ...
```

`reset_memory()` 的语义变化必须在代码注释里写明："清空全部分片会话，等价于旧版清空单一 `_history`"。禁止把 `history` 改成"所有会话拼接"——那会重新串味。

### 2.5 adapter 身份透传

```python
@dataclass(frozen=True)
class ParsedInbound:
    chat_type: str
    chat_id: str
    sender_id: str
    content: str
    msg_id: str = ""
    sender_name: str = ""   # 新增
```

`parse_onebot_event(data)`（OneBot v11）：`sender_name = sender.card or sender.nickname or ""`，用关键字参数构造 `ParsedInbound(..., sender_name=sender_name)`；不得修改既有位置参数顺序。

`parse_inbound(payload)`（官方 Bot）：群消息 `sender_name = ""`（本期 openid 占位），`chat_id` 即 `group_id`；单聊 `sender_name = ""`。`QQAdapter.ingest` 把 `sender_name` 写入 `MessageEvent`，并按 `chat_type` 写 `group_id`（私聊为空）、`chat_type`。

### 2.6 会话分片与决策批次语义（`AgentCore.run_once`）

```python
async def run_once(self) -> Decision | None: ...
```

步骤（顺序固定）：

1. 若 `conversation.enabled is False`：走**兼容分支**——`queue.drain(limit=batch_size)` 一次，`_recall_legacy` 按首条用户过滤（保持 M2 行为），调 `decision_engine.decide(...)`，一条回复广播给该批所有事件，写入 `LEGACY_KEY`。此分支不调用关系与主动逻辑。
2. 否则：`batch = queue.drain(limit=batch_size)` 一次，仅 drain 一次，禁止按会话反复 drain。
3. 按 `session_key_of(event, config)` 分组，保持首次出现顺序；每组独立执行 recall -> decide -> sanitize -> dispatch 一次。
4. 每组的 `history` 用 `conversation_store.get_history(key)`；写入用 `append_pair(key, ...)`。
5. 分组召回入口（本文 §10 引用的具体签名）：

```python
async def _recall_grouped(self, events: list[MessageEvent]) -> list[MemoryHit]: ...
```

   用该组全部 `event.content` 拼接成 query，调 `memory.search_global(query, top_k=memory.top_k, max_rows=memory.max_recall_rows, window_days=memory.recall_window_days)`；任一异常记日志并返回 `[]`，不阻塞决策。返回的是 `MemoryHit` 而非纯文本，来源信息才能传到 §5 脱敏层。
6. 返回首个非 `silence` 的 `Decision`；全沉默返回 `Decision(action="silence", reason="所有会话本轮沉默")`。空批返回 `None`（保 M0-M2 `run_once` 空队列返回 `None`）。

---

## 3. 契约 2：记忆层

### 3.1 兼容裁决：不改 `search` 语义，新增 `search_global`

**裁决：保留 `LongTermMemory.search(query, user_id, top_k)` 的按用户过滤语义不动；新增 `search_global` 承担 v0.5 全局检索。** 理由：`generated-code-failure-modes.md §2` — 把既有调用点的语义悄悄从"过滤"改成"全局"是典型沉默逻辑错误，测试绿也看不出来；M2 的 `test_user_isolation` 与 `test_search_isolated_user_returns_empty` 是活约束，不是可删的旧账。`AgentCore` 的新召回路径**只**调 `search_global`。两条路径共用同一个批式余弦实现，避免代码分叉。

### 3.2 签名（`edream/memory/store.py`）

```python
MAX_GLOBAL_SCAN_ROWS: int = 50_000
WARN_GLOBAL_SCAN_ROWS: int = 20_000
DEFAULT_RECALL_WINDOW_DAYS: int = 90

@dataclass(frozen=True)
class MemoryHit:
    text: str
    score: float
    metadata: dict = field(default_factory=dict)
    created_at: float = 0.0
    user_id: str = ""        # 既有字段；本轮起 search 与 search_global 都必须填充
    sender_name: str = ""    # 新增

class LongTermMemory:
    async def add(
        self,
        text: str,
        user_id: str,
        metadata: dict | None = None,
    ) -> int: ...

    async def search(
        self,
        query: str,
        user_id: str,
        top_k: int = 3,
    ) -> list[MemoryHit]: ...   # 签名与语义不变

    async def search_global(
        self,
        query: str,
        top_k: int = 3,
        max_rows: int = MAX_GLOBAL_SCAN_ROWS,
        window_days: int | None = None,
    ) -> list[MemoryHit]: ...
```

`add` 的 metadata 契约：

| 字段 | 类型 | 必填条件 | 缺失时行为 |
|---|---|---|---|
| `user_id` | `str` | 归属列始终必填（函数参数） | 空则 `ValueError("user_id 不能为空")` |
| `sender_name` | `str` | `metadata is not None` 时必填 | 缺则 `ValueError("memory.metadata 缺少: sender_name")` |
| `chat_type` | `str`，`"private"` / `"group"` | `metadata is not None` 时必填 | 同上 |
| `group_id` | `str`，私聊为 `""` | `metadata is not None` 时必填 | 同上 |
| `schema_version` | `int` | 由 store 写入，调用方不得传 | `metadata=None` 写 0；否则写 1 |

- `metadata is None`（M0-M2 直调）-> 归一为 `{"sender_name": "", "chat_type": "private", "group_id": "", "schema_version": 0}`，保持 `test_add_and_search_hit` 等用例可跑。
- `metadata is not None` -> 四个键必须齐且为 `str`；任一不满足即 `ValueError`，指名字段名。这是**入站边界校验**，不在内部函数重复校验。
- `agent._remember_long_term` 与 `deliver_proactive` 必须调用 `build_memory_metadata(event)` 生成完整 metadata；禁止手写字典拼装。

```python
def build_memory_metadata(event: MessageEvent) -> dict:
    # 返回 {"user_id": event.user_id, "sender_name": event.sender_name,
    #       "chat_type": event.chat_type or "private",
    #       "group_id": event.group_id, "type": "..."}
```

`search_global` 行为：

1. `query.strip()` 为空或 `top_k <= 0` -> `[]`。
2. `max_rows <= 0` -> `ValueError("max_rows 必须大于 0")`。
3. `window_days` 非 None 且 `<= 0` -> `ValueError("window_days 必须大于 0")`。
4. 扫描行数超 `max_rows`：先按 `window_days`（默认 `DEFAULT_RECALL_WINDOW_DAYS`）用 `created_at >= now - window*86400` 预筛；预筛后仍超 -> 取 `ORDER BY created_at DESC LIMIT max_rows`。每小时最多记一条 warning，格式为计数，不含记忆正文：`global recall truncated: scanned=%d, kept=%d`。**不许静默截断**。
5. 批式余弦：一次性取 `vector` 列拼成 `(N, dim)` 的 `float32` 矩阵，一次 `np.matmul` 出全部相似度；禁止循环内逐条 embed 或逐条点积。
6. 返回按 `score` 降序的 `hits[:top_k]`；`MemoryHit.user_id` 与 `sender_name` 均从存储列/metadata 填充（`search` 路径同样填充，修掉现有"余弦路径 user_id 为空"的沉默缺陷）。

### 3.3 全局检索的双层使用约束

- 内部 prompt：`MemoryHit` 携带来源，由 `format_memory_context` 标注。
- 对外 reply：来源标记绝不出现在回复文本；由 §5 脱敏层兜底。
- 不写回"谁向谁爆料了什么"：脱敏后的内容仍按**原作者的 `user_id`** 写入记忆，metadata 的 `type` 只能取 `user_message` / `assistant_reply` / `proactive`，禁止新增 `disclosure` 之类类型。

---

## 4. 契约 3：关系层

### 4.1 设计文档冲突消解（D0，必须按此实现）

v0.5 设计 §6.2 的关系档位是 `<30 / 30-60 / 60-85 / >=85`，§7.3 的主动间隔表写的是 `<40 不主动 / 40-60 / 60-85 / >=85`，两处对 30-40 分区间冲突。**裁决**：档位边界只有一个真源 `RelationConfig.tier_boundaries`（30 / 60 / 85），`RelationEngine.tier_of` 是唯一分档函数；主动层额外用 `ProactiveConfig.min_score_to_activate = 40.0` 做激活闸门。于是 30-40 分：关系档为 `familiar`，但不触发主动；>=40 才按档位间隔触发。两处配置不再各写一套阈值。

### 4.2 类型与签名（`edream/core/relation.py`）

```python
RelationTier = Literal["stranger", "familiar", "close", "bestie"]

@dataclass(frozen=True)
class RelationState:
    user_id: str
    affinity: float
    trust: float
    score: float
    tier: RelationTier
    last_scored_at: float
    last_delta_at: float

@dataclass(frozen=True)
class ScoreDelta:
    affinity_delta: float
    trust_delta: float
    reason: str
    source: Literal["llm", "rule"]

@dataclass(frozen=True)
class ScoreTurn:
    user_id: str
    user_text: str
    reply_text: str
    emotion_label: str
    interaction_count: int
    history_turn_count: int

@dataclass(frozen=True)
class TierSpec:
    tier: RelationTier
    label: str                 # "陌生" / "熟悉" / "亲近" / "挚友"
    min_score: float
    directive: str             # 注入 system prompt 的梯度指令段
    proactive_interval_s: int  # 0 = 不主动

class RelationEngine:
    def __init__(
        self,
        config: RelationConfig,
        profiles: UserProfileStore,
        proactive_tiers: dict[RelationTier, int],
    ) -> None: ...
    def get(self, user_id: str) -> RelationState: ...
    def composite(self, affinity: float, trust: float) -> float: ...
    @staticmethod
    def tier_of(score: float, boundaries: dict[RelationTier, float]) -> RelationTier: ...
    def tier_spec(self, user_id: str) -> TierSpec: ...
    def directive(self, user_id: str) -> str: ...
    def apply(self, user_id: str, delta: ScoreDelta, scored_at: float) -> RelationState: ...

class RelationScorer:
    def __init__(self, llm: LLMProvider, config: RelationConfig, engine: RelationEngine) -> None: ...
    async def score(self, turn: ScoreTurn) -> ScoreDelta: ...
    @staticmethod
    def parse_llm_reply(text: str) -> ScoreDelta | None: ...
    @staticmethod
    def rule_fallback(turn: ScoreTurn) -> ScoreDelta: ...
```

- `RelationEngine.__init__` 的 `proactive_tiers` 由 `AgentCore` 传 `config.proactive.tiers`，让 `TierSpec.proactive_interval_s` 与主动层同源；`RelationConfig` 本身不含间隔字段，避免两处阈值分家。
- `composite = affinity * affinity_weight + trust * trust_weight`，权重由配置归一；校验 `abs(w_aff + w_trust - 1.0) < 1e-6`，否则配置加载失败。
- `tier_of` 判定从高到低短路：`score >= boundaries["bestie"]` -> `bestie`；`>= boundaries["close"]` -> `close`；`>= boundaries["familiar"]` -> `familiar`；否则 `stranger`。边界值归高档。
- `TierSpec.directive` 是代码常量，不进配置，避免配置文本被当作 prompt 注入源：
  - `stranger`："只聊当下。不提他人的经历；被问到时用我不太清楚婉拒。"
  - `familiar`："仅在被直接问起时，给高度脱敏的模糊片段，例如有人提过类似的事。"
  - `close`："可自然带出脱敏后的他人片段作为话题，例如之前听说有人..."
  - `bestie`："可较具体地主动分享脱敏后的他人经历，颗粒度最细。"
- `apply` 把 `affinity`/`trust` clamp 到 `[0,100]`，`score` 重算，`tier` 重算，写回画像；返回新状态。分数下降时档位随之回退，指令段自动收紧。

### 4.3 LLM 增量与规则兜底

- LLM 输出必须是单个 JSON：`{"affinity_delta": 0.0, "trust_delta": 0.0, "reason": "..."}`。`parse_llm_reply` 用正则截首个 `{...}` 后 `json.loads`；校验两个 delta 是有限数值且在 `[-config.delta_limit, +config.delta_limit]`（默认 5.0），`reason` 是 `str` 且长度 <= 200；任一不满足返回 `None`。`NaN`/`Inf` 一律拒绝。
- `score` 调 same `LLMProvider` 实例（`self._engine` 与主 chat 共用 provider 与连接池），`temperature=0.0, max_tokens=128`，外层 `asyncio.wait_for` 超时 `config.scoring_timeout_seconds`（默认 8.0）。失败/超时/解析失败/冷却期内 -> `rule_fallback`。**不重试**（LLM 打分属成本动作，见 `reliability.md §三`）。
- 冷却：`score` 在调用 LLM 前读 `profiles.get_relation(user_id)["last_scored_at"]`；`now - last_scored_at < config.scoring_cooldown_seconds`（默认 300）时直接走规则兜底，不产生 LLM 调用。
- `rule_fallback` 保守增量：情绪正面 `+1.0`  affinity，负面 `-1.0` affinity；`interaction_count >= 10` 再 `+0.5` trust；`history_turn_count >= 20` 再 `+0.5` trust；命中负面词（投诉/讨厌/别烦） `-1.0` trust；总增量 clamp 到 `±delta_limit`，`source="rule"`。
- 初始 50.0 中性；初次 `get()` 返回 tier `familiar`（50 ≥ 30）。注意 50 ≥ 默认激活线 40：新用户静默满 8 小时后**会**按 familiar 档触发主动——这是设计意图（陪伴型产品对 neutral 用户也低频问候），并非缺陷；`min_score_to_activate=40` 仅拦截 tier 边界 30–40 区间的低分用户。若产品要"新用户prior打分前绝不主动"，需将 `min_score_to_activate` 调至 50 以上或引入独立的"零互动"闸门（本期不做，登记为可选配置）。

### 4.4 画像字段结构（`edream/memory/profile.py`）

```python
DEFAULT_PROFILE: dict = {
    "nickname": "",
    "preferences": [],
    "interactions": 0,
    "relation": "",
    "affinity": 50.0,
    "trust": 50.0,
    "score": 50.0,
    "tier": "familiar",
    "last_scored_at": 0.0,
    "last_delta_at": 0.0,
}

class UserProfileStore:
    def get(self, user_id: str) -> dict: ...                    # 既有；新增字段由 DEFAULT_PROFILE 合并补出
    def get_relation(self, user_id: str) -> dict: ...           # 新增；只返回九个关系字段
    def apply_relation_delta(
        self,
        user_id: str,
        affinity: float,
        trust: float,
        score: float,
        tier: str,
        scored_at: float,
    ) -> dict: ...                                              # 新增；一个事务写完六个字段
```

- `get()` 的 `DEFAULT_PROFILE` 合并逻辑保持不变：旧库里没有新字段的行自动补出默认值，`test_default_profile_for_new_user` 的相等断言仍成立（它比对同一个常量）。
- `apply_relation_delta` 一次写 `affinity` / `trust` / `score` / `tier` / `last_scored_at` / `last_delta_at` 六字段，为一个写边界。
- 并发边界：`increment_interaction` 与 `apply_relation_delta` 都必须"读-改-写"之间**无 `await`**；当前单 asyncio 循环内同步函数不可交错，故原子。若未来引入多进程，必须改成 `BEGIN IMMEDIATE` 事务（登记 M4，不在本期实现）。

---

## 5. 契约 4：脱敏层

### 5.1 签名（`edream/core/privacy.py`）

```python
@dataclass(frozen=True)
class RecipientRef:
    user_id: str
    sender_name: str = ""

@dataclass(frozen=True)
class SourceMemoryRef:
    recipient: RecipientRef
    hits: tuple[MemoryHit, ...]
    tier: RelationTier
    disclose_private_memory: bool = True

class PrivacySanitizer:
    def __init__(self, llm: LLMProvider, timeout_s: float = 8.0) -> None: ...
    async def sanitize(
        self,
        reply: str,
        source_memory: SourceMemoryRef | None,
    ) -> str | None: ...
```

**关于 `async` 的裁决**：用户约定写作 `sanitize(reply, source_memory) -> str | None`，本文保留参数名、参数顺序与返回语义逐字不变，但签名加 `async`。理由：设计 §6.5 要求 LLM 改写，LLM 是 I/O；同步函数无法在不阻塞心跳的前提下完成改写。返回 `None` 的语义逐字保持"整条丢弃"。

### 5.2 两层边界（B2 的落地规则）

| 层 | 谁看得到 | 数据形态 |
|---|---|---|
| 内部 prompt | 只有模型 | `format_memory_context` 输出的 `- [来源：小明(10001)] ...`，`MemoryHit.sender_name/user_id` 原值 |
| 对外 reply | 用户 | 经 `sanitize` 后文本，不含任何来源标识 |

**防误伤规则（硬约束）**：

1. `source_memory` 为 `None` -> **原样返回 `reply`**，不调 LLM、不跑正则、不改写。用户聊自己的记忆绝不进脱敏层：`AgentCore` 只把 `hit.user_id != recipient.user_id` 的命中塞进 `SourceMemoryRef.hits`；自己的记忆不进 `hits`，因此不会触发脱敏。
2. 按 `\n` 切段；**不含任何第三方身份 token 的段原样保留**，不做 LLM 改写。
3. 含第三方 token 的段才做 LLM 改写；改写后跑硬规则二次扫描；有残留 -> **丢该段**。
4. 全部段被丢，或 `reply.strip()` 为空 -> 返回 `None`（整条丢弃）。
5. `disclose_private_memory is False` -> 所有含第三方 token 的段直接丢；其余段原样保留；无剩余 -> `None`。
6. 若段内同时出现接收者自己的 token 与第三方 token（例如"你和我说过小明的猫"），只泛化第三方，保留第一人称与接收者称呼；判定依据是 token 归属集合，而不是关键词黑名单。

### 5.3 身份 token 与硬规则

第三方 token 从 `SourceMemoryRef.hits` 收集：`sender_name`（去空白后长度 >= 2 才纳入，避免单字泛化误伤）、`user_id`、命中文本里的 `group_id`。正则二次扫描：

- QQ 号：`(?<!\d)\d{5,11}(?!\d)`
- 群号：`(?<!\d)\d{5,12}(?!\d)`（与 QQ 号共用数值规则，命中即视为身份残留）
- 显式时间：`\d{4}年\d{1,2}月\d{1,2}日`、`\d{1,2}[:：]\d{2}`
- token 原文：`re.escape(token)` 精确匹配

LLM 改写指令要点：只泛化第三人称来源，改成"有朋友"/"之前听说"；保留第一人称、当前对话对象、情绪与语气；不得新增事实。改写输出为空或调用失败/超时 -> 只对含 token 段执行丢弃（fail-closed）。

### 5.4 日志约束（`security-baseline.md §六`）

只记 `segments_total` / `segments_dropped` / `reason`（如 `llm_timeout` / `residual_token`），禁止记原始 reply、昵称、QQ 号、群号、记忆正文。异常对象只进 `logger.warning/exception`，不进 LLM 上下文。

---

## 6. 契约 5：主动层

### 6.1 签名（`edream/core/proactive.py`）

```python
@dataclass(frozen=True)
class ProactiveSession:
    session_key: SessionKey
    platform: str
    chat_type: str          # "private" | "group"
    chat_id: str
    user_id: str

@dataclass(frozen=True)
class ProactiveSessionState:
    session_key: SessionKey
    platform: str
    chat_type: str
    chat_id: str
    user_id: str
    tier: RelationTier
    score: float
    last_interaction_at: float
    last_proactive_at: float
    last_proactive_attempt_at: float
    unanswered_proactive: int
    paused: bool
    next_due_at: float      # 0 = 不主动

class ProactiveEngine:
    def __init__(
        self,
        config: ProactiveConfig,
        agent: AgentCore,
        relation: RelationEngine,
        memory: LongTermMemory | None,
    ) -> None: ...
    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    def register_session(self, session: ProactiveSession) -> None: ...
    def note_inbound(self, session_key: str, ts: float) -> None: ...
    def try_acquire(self, session_key: str) -> bool: ...   # sync，检查+占位之间无 await
    def release(self, session_key: str) -> None: ...        # sync
    def mark_attempt(self, session_key: str, ts: float) -> bool: ...  # sync，节流闸门
    def note_delivery(self, session_key: str, ts: float) -> None: ...  # sync
    def state(self, session_key: str) -> ProactiveSessionState | None: ...
    def all_states(self, limit: int = 100) -> list[ProactiveSessionState]: ...
    async def _compose(self, session: ProactiveSession) -> str | None: ...
    def _gates_pass(self, session: ProactiveSession, now: float) -> bool: ...
    async def _check_once(self) -> None: ...
```

### 6.2 静默追踪与挂载点

- `AgentCore.submit(event)` 是**唯一入站收口**：先 `note_inbound(event)`（同步），再 `queue.submit(event)`。adapter 与 `/api/chat` 都经它，不需要在 adapter 里另加通知，避免漏挂。
- `note_inbound` 用 `session_key_of` 解析 key，`register_session` 后把 `last_interaction_at` 刷新为 `max(old, ts)`（**只增不减**），并清 `unanswered_proactive=0`、`paused=False`。
- `deliver_proactive` 是**唯一出站收口**：视频投喂与主动回复都经它；成功投递后 `note_delivery` 刷新 `last_proactive_at` 与 `last_interaction_at`，并 `unanswered_proactive += 1`；到 `K` 则 `paused=True`。
- `AgentCore.start()`：心跳 task 之后 `await proactive.start()`；`AgentCore.stop()`：**先** `await proactive.stop()`，再取消心跳，再收后台任务（与 `runtime-defensive.md §4` 的"先摘监听再等待静止"一致）。
- 装配条件：`config.proactive.enabled is True` 且 `profiles is not None` 且 `relation_engine is not None`；否则 `proactive = None`，所有钩子为 no-op。

### 6.3 三道闸门（按顺序，任一不过即本轮跳过）

1. **免打扰时段**：私聊用 `quiet_hours_start/end`，群聊用 `group_quiet_hours_start/end`；跨午夜判定 `hour >= start or hour < end`；`start == end` 表示不设免打扰。
2. **无回应退避**：私聊阈值 `unanswered_pause_after`（默认 3），群聊 `group_unanswered_pause_after`（默认 2）；`paused is True` 时跳过，只有入站消息能解除。
3. **群聊更保守**：群会话间隔 `base_interval * group_interval_multiplier`（默认 2.0），且走更严的免打扰时段与更小 K。

激活条件（三闸门之前先判）：`score >= min_score_to_activate`（默认 40.0）且 `now - last_interaction_at >= interval`，`interval = config.tiers[relation.tier_of(score)]`（`0` 表示永不主动）。

### 6.4 内容生成与节流

- `AgentCore.deliver_proactive` 扩展签名（前三个位置参数逐字不变）：

```python
async def deliver_proactive(
    self,
    platform: str,
    user_id: str,
    content: str,
    *,
    chat_type: str = "private",
    group_id: str = "",
    sender_name: str = "",
    session_key: SessionKey | None = None,
) -> bool: ...
```

- 调用顺序：解析 key -> `mark_attempt(key, now)` 返回 `False` 则**直接返回 False 不发送** -> `_dispatch_reply` -> 成功才 `note_delivery(key, now)` + 写该会话历史 + 写长期记忆 -> 返回 `True`。
- `mark_attempt` 的节流：`now - last_proactive_attempt_at < min_gap_seconds`（默认 60）即返回 `False`；**失败也保留 attempt 时间戳**（防抖优先），只有成功才刷新静默时间戳。这是 B3 竞态的核心：两个并发投递者不可能都通过同一 session 的 60s 闸门，且 `mark_attempt` 是同步方法、检查与写入之间无 `await`，在单 asyncio 循环内原子。
- `try_acquire` / `release` 包住 `ProactiveEngine._compose` 到投递结束的整段，防同一 session 两轮检查并发生成；`release` 放 `finally`，异常也释放。
- `_compose`：取该会话近期上下文 + `search_global` 命中（带来源）+ persona prompt + 当前档位 directive；LLM `temperature=0.9, max_tokens=256`，`asyncio.wait_for` 超时 `config.compose_timeout_seconds`（默认 8.0）；若使用第三方记忆，生成后过 `PrivacySanitizer.sanitize`；失败/超时/`sanitize` 返回 `None` -> 本轮跳过，不发送半成品。System 指令强调"像朋友惦记，不像客服跟进""不重复最近说过的话"。
- 群主动出站：官方 Bot 主动群消息无 `msg_id`，可能需白名单；`deliver_proactive` 在 `chat_type="group"` 且平台为 `qq_official` 时，若 `config.proactive.allow_official_group_push is False`（默认 False）则直接返回 `False` 并记一条 warning（不重试）。

---

## 7. 契约 6：决策层

### 7.1 签名（`edream/core/decision.py`）

```python
@dataclass(frozen=True)
class SessionDecisionInput:
    session_key: SessionKey
    events: tuple[MessageEvent, ...]
    history: tuple[Message, ...]
    memory_hits: tuple[MemoryHit, ...] | None
    relation_directive: str

class DecisionEngine:
    async def decide(
        self,
        queue: AttentionQueue,
        history: list[Message],
        batch_size: int,
        memory_context: list[str] | None = None,
    ) -> tuple[Decision, list[MessageEvent]]: ...     # 既有签名/语义不动，兼容 M0-M2

    async def decide_batch(self, inp: SessionDecisionInput) -> Decision: ...  # 新增，分组路径专用

    @staticmethod
    def format_memory_context(
        hits: Sequence[MemoryHit],
        recipient_user_id: str,
    ) -> list[str]: ...

    @staticmethod
    def _history_window(history: list[Message], limit: int = 20) -> int: ...
```

- `decide` 内部先 `queue.drain(limit=batch_size)`，再组装 `SessionDecisionInput(session_key="legacy:global", ...)` 调 `decide_batch`，最后返回 `(decision, events)`；`memory_context` 是 `list[str]`，原样进 system 段，不走 `format_memory_context`。**旧测试断言的"记忆文本真进 system"继续成立**。
- `decide_batch` 不碰队列；只做 system 组装 + 一次 LLM 调用；LLM 失败/空回复 -> `Decision(action="silence", reason=...)`，异常文本不进 system prompt（`test_emotion_failure_not_leaked_into_system_prompt` 的同类约束）。

### 7.2 身份标注注入格式（逐字）

`format_memory_context` 每条命中输出一行：

- 他人命中：`f"- [来源：{hit.sender_name or hit.user_id}({hit.user_id})] {hit.text}"`
- 本人命中（`hit.user_id == recipient_user_id`）：`f"- {hit.text}"`（**不加来源标记**，也不进脱敏层）

system 段固定追加（当且仅当 `memory_hits` 非空）：

```
以下是与当前话题相关的长期记忆，可自然引用。注意区分你正在对话的人与其他人；引用他人经历时必须如实说明是谁，不得冒充，也不得向外暴露来源标识：
{lines}
```

关系档位指令段由 `relation_directive` 追加在记忆段之后、情绪段之前；情绪段沿用既有 `directive_for`。`user` 段由每条事件的 `describe()` 逐行拼接，前缀 `（新消息）`。

### 7.3 上下文预算（`context-engineering.md §1`）

- 每次决策最多注入 `memory.top_k` 条记忆（默认 3，硬上限 10）；不得把 `search_global` 的全量结果塞进 prompt。
- 每次决策只注入当前会话窗口（`conversation_store.window_for(key)`），不得注入其他会话的 history。
- `decide_batch` 的 `history` 由调用方传入，函数内不再跨会话取数。

### 7.4 run_once 中的脱敏挂点

```
decide_batch -> (若 action == "reply" 且存在他人命中) sanitize(reply, SourceMemoryRef(...)) -> (None 则本组不发送) -> dispatch 一次
```

---

## 8. 契约 7：配置层

### 8.1 `ConversationConfig`（`edream/config/loader.py`）

```python
@dataclass
class GroupConversationConfig:
    isolated: bool | None = None      # None = 用 default_group_isolated
    context_window: int = 20

@dataclass
class ConversationConfig:
    enabled: bool = True
    private_isolated: bool = True
    default_group_isolated: bool = True
    default_group_context_window: int = 20
    groups: dict[str, GroupConversationConfig] = field(default_factory=dict)

    def validate(self) -> None: ...
```

| 字段 | 类型 | 默认 | 校验规则 |
|---|---|---|---|
| `enabled` | bool | `True` | 必须是 bool；`False` 进兼容模式 |
| `private_isolated` | bool | `True` | 必须是 bool |
| `default_group_isolated` | bool | `True` | 必须是 bool |
| `default_group_context_window` | int | 20 | `> 0`，且 `<= 500` |
| `groups` | dict[str, GroupConversationConfig] | `{}` | 键必须是纯数字字符串（群号）；值必须是对象 |
| `groups.*.isolated` | bool / None | `None` | 只能是 bool 或 None |
| `groups.*.context_window` | int | 20 | `> 0`，且 `<= 500` |

失败信息指名字段，例如 `conversation.groups.123456789.context_window 必须大于 0，实际 0`。

### 8.2 `RelationConfig`

```python
@dataclass
class RelationConfig:
    enabled: bool = True
    affinity_weight: float = 0.5
    trust_weight: float = 0.5
    initial_score: float = 50.0
    llm_scoring: bool = True
    disclose_private_memory: bool = True
    delta_limit: float = 5.0
    scoring_cooldown_seconds: float = 300.0
    scoring_timeout_seconds: float = 8.0
    tier_boundaries: dict[str, float] = field(
        default_factory=lambda: {"familiar": 30.0, "close": 60.0, "bestie": 85.0}
    )
    def validate(self) -> None: ...
```

| 字段 | 默认 | 校验 |
|---|---|---|
| `enabled` | `True` | bool |
| `affinity_weight` / `trust_weight` | 0.5 / 0.5 | `[0,1]`，两者和误差 `< 1e-6` |
| `initial_score` | 50.0 | `[0,100]` |
| `llm_scoring` | `True` | bool；`False` 纯规则 |
| `disclose_private_memory` | `True` | bool；`False` 时脱敏层丢全部他人片段 |
| `delta_limit` | 5.0 | `(0, 20]` |
| `scoring_cooldown_seconds` | 300.0 | `>= 0`；`0` 表示每轮都调 LLM |
| `scoring_timeout_seconds` | 8.0 | `(0, 30]` |
| `tier_boundaries` | 30/60/85 | 三个键齐全；严格递增；都在 `(0,100)` 内 |

时间字段全部为 UTC epoch 秒数或秒间隔，符合 `mechanical-gates.md E14`。

### 8.3 `ProactiveConfig`

```python
@dataclass
class ProactiveConfig:
    enabled: bool = True
    check_interval_seconds: float = 300.0
    quiet_hours_start: int = 23
    quiet_hours_end: int = 8
    unanswered_pause_after: int = 3
    group_interval_multiplier: float = 2.0
    group_quiet_hours_start: int = 22
    group_quiet_hours_end: int = 9
    group_unanswered_pause_after: int = 2
    min_score_to_activate: float = 40.0
    min_gap_seconds: float = 60.0
    compose_timeout_seconds: float = 8.0
    allow_official_group_push: bool = False
    tiers: dict[str, int] = field(default_factory=lambda: {
        "stranger": 0, "familiar": 28800, "close": 10800, "bestie": 3600,
    })
    def validate(self) -> None: ...
```

| 字段 | 默认 | 校验 |
|---|---|---|
| `enabled` | `True` | bool |
| `check_interval_seconds` | 300.0 | `>= 60` |
| `quiet_hours_start/end` | 23 / 8 | 整点 `[0,23]`；相等表示不设免打扰 |
| `group_quiet_hours_start/end` | 22 / 9 | 同上 |
| `unanswered_pause_after` | 3 | `>= 1` |
| `group_unanswered_pause_after` | 2 | `>= 1` |
| `group_interval_multiplier` | 2.0 | `>= 1.0` |
| `min_score_to_activate` | 40.0 | `[0,100]`；须 `>= tier_boundaries["familiar"]`（30） |
| `min_gap_seconds` | 60.0 | `>= 0`；`0` 表示不节流（不推荐） |
| `compose_timeout_seconds` | 8.0 | `(0,30]` |
| `allow_official_group_push` | `False` | bool |
| `tiers` | 0 / 28800 / 10800 / 3600 | 四个键 `stranger/familiar/close/bestie` 齐全；值 `>= 0`；`stranger` 必须为 0 |

### 8.4 `MemoryConfig` 增补（为 B1 服务，向后兼容）

```python
max_recall_rows: int = 50_000       # > 0
recall_window_days: int = 90        # > 0，全局检索超限时的预筛窗口
```

`AppConfig.from_dict` 用 `MemoryConfig(**data["memory"])`，新字段有默认值，旧 TOML 不受影响；WebUI 配置页自动展示。

### 8.5 `AppConfig` 装配与校验

```python
@dataclass
class AppConfig:
    ...
    conversation: ConversationConfig = field(default_factory=ConversationConfig)
    relation: RelationConfig = field(default_factory=RelationConfig)
    proactive: ProactiveConfig = field(default_factory=ProactiveConfig)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AppConfig": ...
    def validate(self) -> None: ...
```

`from_dict` 对三个新段分别构造：

```python
if "conversation" in data:
    raw = data["conversation"]
    groups = {
        gid: GroupConversationConfig(**(gv if isinstance(gv, dict) else {}))
        for gid, gv in (raw.get("groups") or {}).items()
    }
    cfg.conversation = ConversationConfig(
        **{k: v for k, v in raw.items() if k != "groups"}, groups=groups
    )
```

`relation` / `proactive` 用 `RelationConfig(**data["relation"])` / `ProactiveConfig(**data["proactive"])`。`validate()` 依次调三者 `validate()`，并额外校验 `proactive.min_score_to_activate >= relation.tier_boundaries["familiar"]`。任何配置错误在 `AppConfig.load()` / `PUT /api/config` / `AgentCore.__init__` 时抛 `ValueError`，**不许运行到第一次请求才炸**（`runtime-defensive.md` 第二部分铁律）。

`edream/config/__init__.py` 的 `__all__` 追加：`ConversationConfig`、`GroupConversationConfig`、`RelationConfig`、`ProactiveConfig`。

### 8.6 TOML 形制（WebUI 与配置文件同一形状）

```toml
[conversation]
enabled = true
private_isolated = true
default_group_isolated = true
default_group_context_window = 20

[conversation.groups."123456789"]
isolated = false
context_window = 50

[relation]
enabled = true
affinity_weight = 0.5
trust_weight = 0.5
initial_score = 50.0
llm_scoring = true
disclose_private_memory = true

[relation.tier_boundaries]
familiar = 30.0
close = 60.0
bestie = 85.0

[proactive]
enabled = true
check_interval_seconds = 300.0
min_score_to_activate = 40.0

[proactive.tiers]
stranger = 0
familiar = 28800
close = 10800
bestie = 3600

[memory]
max_recall_rows = 50000
recall_window_days = 90
```

### 8.7 WebUI 配置映射

`GET /api/config` 直接返回 `dataclasses.asdict(config)`，三个新段自动出现。`edream/webui/app.js`：

- `GROUP_LABELS` 追加 `conversation: '对话隔离'`、`relation: '关系'`、`proactive: '主动回复'`，并给 `groups` 子对象显示群号。
- `FIELD_LABELS` 追加全部新字段的中文标签；`FIELD_HINTS` 给 `min_score_to_activate` 标注"低于此分不主动，与关系档位共用边界"、给 `tiers` 标注"单位秒，0 表示不主动"。
- 保存路径不变：`PUT /api/config` 整包回传。前端不得自行裁剪未知字段。

---

## 9. 契约 8：WebUI API

### 9.1 既有端点：响应键集合不得变化（M2 精确断言）

| 端点 | 处理 |
|---|---|
| `GET /api/status` | 键集合保持 `{version, uptime_s, heartbeat_interval, queue_len, persona_name, adapters}`，**不新增字段** |
| `GET /api/dashboard` | 键集合保持 `{attention_queue, recent_emotions, memory, persona_prompt}`，**不新增字段** |
| `GET/PUT /api/config` | 响应形状随 `dataclasses.asdict` 自然增加三段；这是配置页的数据源，属于复用 |
| `GET /api/conversations` | 键集合保持 `{short_term, long_term}`；`short_term` 来源改为 `agent.history`（最近活跃会话快照）；`user_id` 查询参数仍只作用于长记忆过滤 |
| `POST /api/chat` | 请求/响应不变；内部改走分组决策 |
| `/api/logs`、`/api/plugins*`、`/api/plugins/feed_video/trigger` | 不变 |

### 9.2 新增端点（全部走既有 `Depends(auth)`；分页默认 20、上限 100）

```
GET /api/relations?limit=20
  200 -> {
    "items": [
      {"user_id": str, "affinity": float, "trust": float, "score": float,
       "tier": "stranger|familiar|close|bestie", "tier_label": str,
       "last_scored_at": float}
    ]
  }
  400 -> {"detail": "..."}  # limit 越界

GET /api/proactive?limit=100
  200 -> {
    "enabled": bool,
    "check_interval_seconds": float,
    "sessions": [
      {"session_key": str, "platform": str, "chat_type": str, "chat_id": str,
       "user_id": str, "tier": str, "score": float,
       "last_interaction_at": float, "last_proactive_at": float,
       "unanswered_proactive": int, "paused": bool, "next_due_at": float}
    ]
  }

GET /api/conversations/session?key={SessionKey}&limit=50
  200 -> {"key": str, "window": int, "short_term": [{"role": str, "content": str}]}
  400 -> {"detail": "会话键不存在或 limit 越界"}
  说明：key 用查询参数传递，不拼进路径，避免冒号与转义问题。

POST /api/relations/adjust
  请求 -> {"user_id": str, "affinity_delta": float, "trust_delta": float, "reason": str}
  200 -> {"user_id": str, "affinity": float, "trust": float, "score": float, "tier": str}
  403 -> {"detail": "调试写入需要配置 webui.token"}   # config.webui.token 为空时强制 403
  400 -> {"detail": "..."}  # delta 超限 / reason 为空 / user_id 为空
  用途：设计 §6.6 的"手动微调用于调试，带权限"。
```

### 9.3 安全约束

- 四个新端点都挂同一个 `Depends(auth)`；`POST /api/relations/adjust` 额外要求 `config.webui.token` 非空，否则 403（前端隐藏按钮不算权限）。
- `user_id` 从请求体/查询取，仅用于展示与调试，不用于跨用户数据查询（本项目为单机单管理员形态；不引入多租户 token 越权模型）。
- 不返回 `MemoryHit` 原文与来源标记；`/api/relations` 只返回分数与档位。

### 9.4 前端展示位

- 仪表盘：关系分数卡（好感/信任/综合分/档位），主动状态（下次主动时间/当前档位/无回应计数）。
- 对话页：当前会话键与窗口；"历史"区改读 `/api/conversations/session`。
- 配置页：按 §8.7 增加三组标签与提示。

---

## 10. 能力缝闭合表（G12：没有消费者的能力直接删或标注不做）

| 能力 | 定义 | 实现 | 消费者 | 默认值 | 失败语义 |
|---|---|---|---|---|---|
| 会话分片 | `ConversationStore` / `build_session_key` | `edream/core/conversation.py` | `AgentCore.run_once` / `history` / WebUI 会话端点 | 每私聊独立；群默认隔离 | 无法生成 key -> `ValueError`，不静默落 legacy |
| 全局记忆检索 | `search_global` | `LongTermMemory` | `AgentCore._recall_grouped` / `ProactiveEngine._compose` | `top_k=3`；50k 行阈值 | 超阈值按时间窗预筛并记计数 warning，不静默截断 |
| 关系打分 | `RelationScorer` / `RelationEngine` | `edream/core/relation.py` | `AgentCore` 决策注入 + 主动间隔 | 50/50 权重，初始 50，冷却 300s | LLM 失败/超时 -> 规则兜底；不重试 |
| 对外脱敏 | `PrivacySanitizer.sanitize` | `edream/core/privacy.py` | `AgentCore.run_once`（仅他人命中时） | 无他人命中 -> 原样返回 | 残留身份 -> 丢段；全丢 -> `None` 整条不发 |
| 主动触发 | `ProactiveEngine` | `edream/core/proactive.py` | `AgentCore.start/stop` + WebUI 主动状态 | 5 分钟检查；<40 分不主动 | 三闸门不过 -> 跳过；LLM 失败 -> 不发半成品 |
| 静默刷新 | `note_inbound` / `mark_attempt` / `note_delivery` | `AgentCore` + `ProactiveEngine` | `submit` / `deliver_proactive` | 60s 最小投递间隔 | 失败投递保留 attempt 时间戳，不刷新静默 |

未出现在本表的能力（例如"参与成员过滤""个人时区""每日主动上限""向量索引"）本期不实现，也不是预留接口。

---

## 11. 边界裁决（逐项结论，不许回避）

### B1 全局检索性能

**结论：本期接受全表，但设双阈值与显式降级；阈值写进配置。**

- 扫描 <= `WARN_GLOBAL_SCAN_ROWS`（20,000）行：正常批式余弦，无告警。
- 20,000 < 行数 <= `MAX_GLOBAL_SCAN_ROWS`（50,000，即 `memory.max_recall_rows`）：正常批式余弦，每小时一条 info 记录行数。
- 行数 > 50,000：先用 `recall_window_days`（默认 90 天）按 `created_at` 预筛；预筛后仍超 50,000，取最近 50,000 条；每小时一条 warning 带计数（不含正文）。**禁止静默截断**。
- 实现必须是**一次矩阵乘**，不是逐行点积；`embedding` 维度 256（`HashingEmbedder`），50k×256 float32 约 51MB，一次 matmul 在 P95 预算内。
- 预算：召回 P95 <= 150ms（20k 行）/ <= 300ms（50k 行）；超出即触发下一轮优化（时间窗预筛或索引），不在本期加索引。
- 若数据增长突破阈值且 P95 连续超预算，登记 M4 做 IVFFlat/HNSW；本期不预先引入组件。

### B2 来源标注 vs 脱敏的两层边界

**结论：两层的输入集合不同，靠"只有他人命中才进脱敏"从源头防误伤；fail-closed 按段执行。**

- 内部 prompt：`format_memory_context` 对 `hit.user_id != recipient.user_id` 的命中加 `[来源：昵称(QQ号)]`；本人命中不加标记。
- 对外：`AgentCore` 只把他人命中装进 `SourceMemoryRef.hits`；`source_memory is None` 时 `sanitize` 原样返回，一次 LLM 都不调。因此"用户聊自己的记忆"永远不会进改写与正则扫描。
- 段级 fail-closed：按 `\n` 分段，含身份 token 的段改写后残留即丢；全丢返回 `None`（整条丢弃）。这样既满足"整条丢弃"的返回契约，也满足设计 §6.5"只丢他人片段"。
- 日志只记计数，不记来源与正文。

### B3 主动撞车（deliver_proactive 并发竞态）

**结论：单收口 + 同步原子闸门 + 只增不减时间戳 + 失败也占attempt。**

- `deliver_proactive` 是所有主动消息（视频投喂、主动回复）的唯一发送入口；任何调用方不得直接调 adapter `send`。
- `mark_attempt` 是同步方法，检查 `last_proactive_attempt_at` 与写入之间无 `await`，单 asyncio 循环内不可交错；60s 内同会话第二个投递者必然被拒。
- `note_delivery` 用 `max(old, ts)` 刷新 `last_interaction_at` 与 `last_proactive_at`，时间戳只增不减，晚到的旧事件不能把静默时间往回拨。
- 投递失败**不刷新** `last_proactive_at`，但保留 `last_proactive_attempt_at` 防抖；`try_acquire/release` 用 `set` 包住生成到投递，异常在 `finally` 释放。

### B4 向后兼容（AgentCore.history / reset_memory / M0-M2 构造点）

**结论：老签名与老语义一律不动，新能力走新入口；`history` 是兼容视图，不是决策输入。**

| 老构造点 | 处理 |
|---|---|
| `MessageEvent(platform, user_id, content)` | 三个新字段全部带默认值；`describe()` 在无身份字段时输出 `[qq:u] a`，断言不变 |
| `LongTermMemory.add(text, user_id)` | `metadata=None` 归一为 legacy 版本；`add` 签名不变 |
| `LongTermMemory.search(q, user_id, top_k)` | 过滤语义完全不变；全局检索另开 `search_global` |
| `DecisionEngine.decide(queue, history, batch_size, memory_context)` | 签名与返回二元组不变；内部委托 `decide_batch` |
| `AttentionQueue.drain(limit)` | 不变；`run_once` 每轮只 drain 一次 |
| `agent.history` | 返回最近活跃会话快照；单会话场景下等于旧的 `list(self._history)` |
| `agent.reset_memory()` | 清全部分片；断言 `agent.history == []` 继续成立 |
| `deliver_proactive(platform, user_id, content)` | 前三位置参数不变，新增参数全为 keyword-only |
| `UserProfileStore.get()` 相等断言 | `DEFAULT_PROFILE` 扩容但断言比对同一常量，成立 |
| WebUI `/api/status`、`/api/dashboard` | 响应键集合精确不变 |
| `conversation.enabled = false` | 所有事件落 `legacy:global`，走旧广播路径，等价于 M0-M2 |

新增 `history_for(key)` / `reset_conversation(key)` 供新代码使用；QA 必须活改旧测试（改成"全局可检索 + 来源正确 + 隔离归属仍成立"），不许删断言。

### B5 群共享会话的出站目标

**结论：一组一锚点，锚点取最早事件；其余 target 必须清除；去重不跨会话键。**

- 对 `group:{gid}` 共享会话：该组多条消息合并为一条回复。锚点 = `min(events, key=(timestamp, event_id))`，确定性且与队列顺序无关。用锚点的 `ReplyTarget`（含 `msg_id`）发送一次。
- `AgentCore` 在 dispatch 前后调用 `QQAdapter.discard_targets([e.event_id for e in group if e is not anchor])`，清掉其余目标，防泄漏与重复发。
- `chat_type == "group"` 且 `isolated == True` 时，每个 `group:{gid}:{uid}` 会话各自发一条到同一群——这是"群内各自独立"的预期行为，**不跨会话键去重**；否则隔离失效。
- 官方 Bot 群消息靠锚点 `msg_id` 做被动回复；没有 `msg_id` 时按 §6.4 的 `allow_official_group_push` 闸门处理，默认不发。
- 私聊与隔离群会话是一会话一事件，天然 1:1。
- 出站解析优先级：adapter `_targets[event_id]` > 事件自带 `chat_type/group_id` 构造的 `ReplyTarget` > 兜底私聊 `ReplyTarget("private", event.user_id)`。

### B6 打分时机与成本

**结论：复用主 LLM provider，分发后异步打分，三道成本闸门，失败静默降级。**

- `run_once` 每组 dispatch 成功后 `asyncio.create_task(relation_scoring(...))`；任务句柄放进 `AgentCore._bg_tasks: set[asyncio.Task]`，`stop()` 里 `await asyncio.gather(..., return_exceptions=True)` 等其静止（`runtime-defensive.md §4`）。
- **共用**同一个 `LLMProvider` 实例与连接池，不新建 provider；调用参数 `temperature=0.0, max_tokens=128`，外层 `wait_for` 8s。
- 三道闸门：① `relation.llm_scoring` 总开关；② 每用户 300s 冷却（超冷却才调 LLM），理论上限 12 次/用户/小时；③ 8s 超时且零重试。任何一道挡下或失败 -> `rule_fallback`，**不阻塞回复心跳**。
- 成本量级：一轮回复 = 1 次主 chat + 最多 1 次打分 LLM（每 5 分钟一次）+ 记忆写入时 embedder 调用（hashing 本地，零成本）。启用了 `openai` embedder 时才会有额外 embedding 费用，按既有配置路径不变。
- 若 provider 不可用：打分走规则，回复链路完全不受影响；WebUI 显示 `source` 为 rule 的最近分数（通过 `/api/relations`，不新增字段到 dashboard）。

---

## 12. 性能 / 可靠性 / 数据演进约束

### 12.1 性能预算（数字，按 `performance-budget.md §一`）

| 指标 | 目标 | 测量 |
|---|---|---|
| 全局召回 P95（20k 行） | <= 150ms | 埋点，报 P95 不报平均 |
| 全局召回 P95（50k 行） | <= 300ms | 同上 |
| WebUI 读 API P95 | <= 300ms | httpx 打点 |
| WebUI 写 API P95 | <= 800ms | 同上 |
| WebUI TTFB | <= 500ms | 服务端埋点 |
| 首屏 JS（gzip） | <= 200KB | 构建产物；新增配置字段不得显著增长 |
| LCP / INP / CLS | <= 2.5s / <= 200ms / <= 0.1 | Lighthouse，沿用现有前端基线 |

### 12.2 超时预算表（外层 > 内层，`reliability.md §二`）

| 层 | 超时 |
|---|---|
| `run_once` 单组总预算 | 90s |
| 主决策 LLM | `min(config.llm.timeout, 60s)`（既有默认 60s，本期不改） |
| 主动生成 LLM / 脱敏改写 LLM / 关系打分 LLM | 8s（各自 config 可调） |
| embedder（openai） | 5s |
| SQLite 查询 | 3s（慢查询记日志） |
| OneBot 出站 | 10s（`_API_TIMEOUT`，既有） |
| 官方 Bot 出站 | 30s（httpx client，既有） |

自动重试策略：只读查询可指数退避 <=3 次；LLM 打分/改写/主动生成**零重试**；发消息**零自动重试**（`reliability.md §三`）。

### 12.3 降级清单（每个非核心依赖都要有答案）

| 依赖挂了 | 降级表现 |
|---|---|
| 长期记忆检索 | 不注入记忆，照常回复（既有行为） |
| 全局检索超阈值 | 时间窗预筛 + 计数 warning，不静默截断 |
| 关系 LLM | 规则兜底分数，日志记 `source=rule` |
| 脱敏 LLM | 只跑硬规则；含 token 段直接丢（fail-closed） |
| 主动生成 LLM | 本轮跳过，不发送半成品 |
| 平台出站 | 返回 `False`，不写记忆、不刷新静默时间戳 |
| 画像写入 | 记日志，主回复链路不中断 |

### 12.4 数据演进与备份

- Schema 变更：`memories` 表不加列（新字段进 `metadata` JSON），用 `schema_version` 区分；`user_profiles` 不加列（新字段进 `profile` JSON），靠 `DEFAULT_PROFILE` 合并。**不加列 = 不需要破坏性迁移**；禁止删字段、改类型。
- 不足 100 行的数据演进：旧行 `schema_version=0` / 无关系字段，读时补默认值，不拒绝读取。
- RPO / RTO：本项目为单机本地 SQLite（长期记忆 + 画像 + 投喂状态），本期无自动备份脚本。建议 RPO <= 24h、RTO <= 1h，**该数值未经业务方确认，本轮不擅自拍板**；请主理人向用户确认是否纳入 M4 备份与恢复演练。未确认前，Spec 只登记风险，不宣称已满足。

---

## 13. 能力缝四纪律（写进 Spec，防实现时走样）

1. **三角闭合**：§10 表内每个能力都有定义、实现、消费者；没有消费者的能力本期不实现。任何"预留接口"若找不到消费者，实现时必须删掉。
2. **默认值显式 resolve**：会话窗口走 `resolve_session_window`；关系初始值走 `DEFAULT_PROFILE` + `RelationConfig.initial_score`；主动间隔走 `ProactiveConfig.tiers`；禁止在执行函数里用 `?? 'default'` 藏默认值。
3. **配置错误大声失败**：`AppConfig.validate()` 在加载/PUT/构造时抛 `ValueError`，错误信息指名 `字段 / 期望 / 实际`；禁止缺字段静默兜底、端口占用自动换端口。
4. **校验只放九个边界**：入站 adapter 解析、配置加载、LLM/工具返回 JSON、SQLite 读取、队列消息、WebUI 请求体、HTTP 响应、环境变量、文件路径。同进程内类型已保证的调用（如 `ConversationStore.append` 收到 `Message`）不重复做运行时防御性校验；`append` 的角色枚举校验属于入站边界的第一道，不向下传递。

---

## 14. 术语（人话 / 决定 / 代价）

```
[术语] 会话分片
[人话] 跟每个人说话都像单独开一个聊天窗口，不会把 A 的话带进 B 的对话。
[决定] 会话键 private:{uid} / group:{gid} / group:{gid}:{uid}，窗口内存不落盘。
[代价] 中：后补要改 run_once 全链路与所有测试；短期上下文重启即丢。

[术语] 全局长期记忆
[人话] 忆梦把所有人的共同经历记在一个本子里，谁问都能想起来，但会说明是谁说的。
[决定] search_global 全表检索 + 来源 metadata；保留 search 过滤语义兼容老代码。
[代价] 高：数据量大时检索变慢，5 万行后必须降级；且存在被套话风险，靠脱敏兜底。

[术语] 关系分档
[人话] 忆梦心里给每个人一个亲疏刻度，决定能跟你说多深、多久来找你一次。
[决定] 双维度 0-100，单一分档函数 tier_of，边界 30/60/85，主动激活额外卡 40。
[代价] 中：分数一旦写错很难回溯，所以增量限幅 ±5、冷却、规则兜底、WebUI 可校正。

[术语] 脱敏 fail-closed
[人话] 只要还认得出是谁的事，就不说；宁可少说一句，也不泄露。
[决定] 按段处理，残留身份 token 丢段，全丢返回 None；用户自己的记忆不进脱敏。
[代价] 中：会损失部分话题丰富度，这是既定取舍。

[术语] 静默退避
[人话] 找你几次你都不理，忆梦就先不打扰，等你主动开口再恢复。
[决定] 每会话 unanswered_proactive 计数，私聊 K=3 / 群 K=2，只有入站消息清零。
[代价] 低：误判时用户发一条消息即可恢复。

[术语] 主动撞车
[人话] 投喂视频和忆梦主动搭话不能挤在一起连发两条。
[决定] deliver_proactive 单收口 + 同会话 60s 最小间隔 + 时间戳只增不减。
[代价] 低：60s 内的第二条主动消息会被丢弃，不再补发。
```

---

## 15. 验收标准（EARS 句式，逐条可测）

- [ ] 当私聊用户 A 与 B 各发一句，且 `conversation.enabled=true`，`run_once` 必须产生两次独立决策，`history_for("private:A")` 不含 B 的消息。（证据：`conversation_store.get_history`）
- [ ] 当群 `123` 配置 `isolated=false`，该群三条消息必须只产生一条回复，且只调用一次 reply handler。（证据：`discard_targets` 与锚点选择）
- [ ] 当群 `456` 配置 `isolated=true`，两人消息的会话键必须分别为 `group:456:u1` / `group:456:u2`。（证据：`session_key_of`）
- [ ] 当全局记忆里有他人的经历，`search_global` 必须能命中，且 `MemoryHit.user_id` / `sender_name` 非空。（证据：`memory/store.py`）
- [ ] 当检索命中属于接收者本人，`format_memory_context` 不得输出 `[来源：` 前缀，`sanitize` 必须原样返回 reply。（证据：`source_memory is None` 分支）
- [ ] 当脱敏改写后仍含 5-11 位数字或已知昵称，该段必须被丢弃；全部丢弃时 `sanitize` 返回 `None`。（证据：变异测试）
- [ ] 当关系分为 35，档位必须是 `familiar`，主动不得触发；到 40 后按 8h 间隔触发。（证据：`min_score_to_activate` 与 `tier_of`）
- [ ] 当 LLM 打分返回非法 JSON 或超时，必须回退规则增量且回复链路不阻塞。（证据：`parse_llm_reply` 与 `wait_for`）
- [ ] 当 23:00-08:00 之间触发检查，主动必须跳过；群聊 22:00-09:00 同样跳过。（证据：`_gates_pass`）
- [ ] 当连续 3 次主动无回应，会话必须 `paused=True`；用户发一条消息后归零。（证据：`note_inbound`）
- [ ] 当视频投喂刚送达，主动引擎在 60s 内不得再投递同会话。（证据：`mark_attempt`）
- [ ] 当 `webui.token` 为空时，`POST /api/relations/adjust` 必须返回 403。（证据：端点鉴权）
- [ ] 当既有 M0-M2 测试全集运行，142 项原断言必须通过，不许 `skip` / 删断言 / 改期望凑绿。（证据：G10 测试反作弊门禁）

---

## 16. 端到端验证步骤（规格收尾即验收）

```bash
cd /workspace/edream && .venv/bin/python -m pytest -q
```

必须新增并由 QA 跑通的最小场景（名称可定，断言按 §15）：

```
tests/test_conversation_store.py   :: key 生成 / 窗口解析 / reset 语义
tests/test_memory_global.py        :: search_global 命中与来源 / search 过滤语义保留 / 超限降级计数
tests/test_relation.py             :: 分档边界 / 权重校验 / LLM 非法 JSON 回退
tests/test_privacy.py              :: 自己记忆不脱敏 / 残留 token 丢段 / 全丢返回 None
tests/test_proactive.py            :: 三闸门 / 退避与清零 / 60s 节流 / 群间隔翻倍
tests/test_agent_m3.py             :: 按会话分组决策 / 群共享一条回复 / 出站锚点去重
tests/test_webui_m3.py             :: 四个新端点 / 既有端点键集合不变 / adjust 鉴权
```

关键错误流也必须覆盖（不许只测 happy path）：`build_session_key` 非法 `chat_type`、`add` 缺 metadata 字段、`RelationConfig` 权重不为 1、`ProactiveConfig.tiers` 缺键、LLM 超时、残留 token、投递失败不刷新时间戳。

Phase 3 开工前后端必须把门禁脚本落进项目并跑首次基线（本轮按 §1.2 不创建）：

```bash
mkdir -p /workspace/edream/scripts/gates
cp -r /root/.codebuddy/local_plugins/experts/plugins/mvp-dev-expert-team/templates/gates/* /workspace/edream/scripts/gates/
cd /workspace/edream && python3 scripts/gates/verify.py --phase 3
```

本轮新增代码重点适用：G10 测试反作弊、G12 孤儿文件、E06 静默吞异常、E11 外部调用无超时、E14 时间未带时区、E16 日志泄敏。

---

## 17. 活规格维护与交接

- 实现中发现本 Spec 与现实冲突：先改本文件，再改代码；改动留痕在 §11 边界裁决或 §8 配置表。
- 后端如要改契约字段，必须回到本文修订，不许在实现里"顺手兼容"出第二套字段；`API` 契约部分由架构师签发。
- 本 Spec 的验收方是主理人；前端与后端有权拒绝"没有约束与降级方案"的接口。
- 本轮禁止 `git commit`；提交由主理人统一执行。
