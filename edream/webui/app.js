/* ============================================================
   忆梦 · WebUI 管理面板逻辑
   原生 JS：hash 路由 + 五视图渲染 + fetch（相对路径，同源部署）
   API 契约以后端为准，错误统一 {"detail":"..."}
   ============================================================ */
'use strict';

/* ---------------- 基础工具 ---------------- */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

function esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function icon(id, cls = '') {
  return `<svg class="${cls}" aria-hidden="true"><use href="#${id}"/></svg>`;
}

async function apiFetch(path, opts = {}) {
  let res;
  try {
    res = await fetch(path, opts);
  } catch (e) {
    throw new Error('网络请求失败：无法连接到忆梦后端服务');
  }
  let data = null;
  try { data = await res.json(); } catch (e) { /* 非 JSON 响应 */ }
  if (!res.ok) {
    throw new Error((data && data.detail) || `请求失败（HTTP ${res.status}）`);
  }
  return data;
}

const getJSON = (path) => apiFetch(path);
const sendJSON = (method, path, body) => apiFetch(path, {
  method,
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body || {}),
});

/* ---------------- Toast ---------------- */

function toast(msg, kind = 'success') {
  const host = $('#toast-host');
  const div = document.createElement('div');
  div.className = `toast toast-${kind}`;
  div.setAttribute('role', 'status');
  div.innerHTML = `${icon(kind === 'error' ? 'i-alert' : 'i-check')}<span>${esc(msg)}</span>`;
  host.appendChild(div);
  setTimeout(() => {
    div.classList.add('hide');
    setTimeout(() => div.remove(), 220);
  }, 3000);
}

/* ---------------- 状态块 ---------------- */

function loadingBox(text = '加载中…') {
  return `<div class="state"><div class="spinner" aria-hidden="true"></div><span>${esc(text)}</span></div>`;
}

function errorState(err, retryFn) {
  const retry = retryFn ? `<button class="btn btn-sm" id="retry-btn">重试</button>` : '';
  return `<div class="state state-error">${icon('i-alert')}
    <span>加载失败</span>
    <span class="state-detail">${esc(err && err.message ? err.message : String(err))}</span>
    ${retry}</div>`;
}

function emptyBox(text = '暂无数据') {
  return `<div class="state"><span>${esc(text)}</span></div>`;
}

function bindRetry(root, fn) {
  const btn = $('#retry-btn', root);
  if (btn) btn.addEventListener('click', fn);
}

/* ---------------- 数据格式化 ---------------- */

function fmtUptime(sec) {
  const s = Number(sec) || 0;
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (d > 0) return `${d} 天 ${h} 时 ${m} 分`;
  if (h > 0) return `${h} 时 ${m} 分`;
  return `${m} 分 ${Math.floor(s % 60)} 秒`;
}

function fmtTs(ts) {
  if (ts == null || ts === '') return '—';
  const n = Number(ts);
  const d = Number.isFinite(n) && String(ts).trim() !== ''
    ? new Date(n < 1e12 ? n * 1000 : n)
    : new Date(ts);
  if (Number.isNaN(d.getTime())) return String(ts);
  const p = (x) => String(x).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

/* ---------------- M3 共用展示工具 ---------------- */

/* 关系档位徽标：同一蓝色主色的四级深浅，不使用紫粉渐变 */
const TIER_LABELS = { stranger: '陌生', familiar: '熟悉', close: '亲近', bestie: '挚友' };

function tierBadge(tier, customLabel) {
  const t = TIER_LABELS[tier] ? tier : 'stranger';
  const label = customLabel || TIER_LABELS[t] || '陌生';
  return `<span class="badge tier-${t}">${esc(label)}</span>`;
}

function numOrDash(v, digits = 1) {
  const n = Number(v);
  return Number.isFinite(n) ? n.toFixed(digits) : '—';
}

function fmtElapsed(ms) {
  const s = Math.max(0, Math.floor(Number(ms) / 1000));
  if (!Number.isFinite(s) || s <= 0) return '—';
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  if (h > 0) return `${h} 时 ${m} 分`;
  if (m > 0) return `${m} 分 ${sec} 秒`;
  return `${sec} 秒`;
}

/* 对象数组 -> 动态表格（未知字段形状的兜底渲染） */
const COL_LABELS = {
  ts: '时间', time: '时间', source: '来源', from: '来源', user_id: '用户',
  content: '内容', message: '内容', text: '内容', priority: '优先级',
  score: '得分', emotion: '情绪', intensity: '强度', reason: '触发原因',
  level: '级别', msg: '消息', name: '名称', kind: '类型',
};

function kvTable(items) {
  if (!Array.isArray(items) || items.length === 0) return emptyBox();
  const rows = items.filter((it) => it && typeof it === 'object');
  if (rows.length === 0) {
    return `<div class="card-body">${items.map((it) => `<div>${esc(it)}</div>`).join('')}</div>`;
  }
  const keys = [];
  rows.forEach((r) => Object.keys(r).forEach((k) => { if (!keys.includes(k)) keys.push(k); }));
  const head = keys.map((k) => `<th>${esc(COL_LABELS[k] || k)}</th>`).join('');
  const body = rows.map((r) => `<tr>${keys.map((k) => {
    const v = r[k];
    const cls = k === 'ts' || k === 'time' ? 'mono' : 'wrap';
    const text = k === 'ts' || k === 'time' ? fmtTs(v) : esc(v);
    return `<td class="${cls}">${text}</td>`;
  }).join('')}</tr>`).join('');
  return `<div class="table-wrap"><table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
}

/* ---------------- 路由 ---------------- */

const ROUTES = {
  dashboard: { title: '仪表盘', render: renderDashboard },
  chat:      { title: '对话',   render: renderChat },
  config:    { title: '配置',   render: renderConfig },
  plugins:   { title: '插件',   render: renderPlugins },
  logs:      { title: '日志',   render: renderLogs },
};

let activeTimers = [];
function clearTimers() {
  activeTimers.forEach((t) => clearInterval(t));
  activeTimers = [];
}

function route() {
  clearTimers();
  const name = (location.hash.replace(/^#\/?/, '') || 'dashboard').split('?')[0];
  const r = ROUTES[name] || ROUTES.dashboard;
  $$('#nav a').forEach((a) => a.classList.toggle('active', a.dataset.route === name));
  $('#view-title').textContent = r.title;
  const view = $('#view');
  view.innerHTML = loadingBox();
  Promise.resolve(r.render(view)).catch((e) => {
    view.innerHTML = errorState(e, () => route());
    bindRetry(view, () => route());
  });
}

/* ---------------- 视图 1：仪表盘 ---------------- */

async function renderDashboard(view) {
  const load = async () => {
    /* 既有两端点仍为必需；M3 两端点单独兜底，失败不影响主体面板 */
    const [statusR, dashR, relR, proR] = await Promise.allSettled([
      getJSON('/api/status'),
      getJSON('/api/dashboard'),
      getJSON('/api/relations?limit=20'),
      getJSON('/api/proactive?limit=100'),
    ]);
    if (statusR.status === 'rejected') throw statusR.reason;
    if (dashR.status === 'rejected') throw dashR.reason;
    const status = statusR.value || {};
    const dash = dashR.value || {};
    const relations = relR.status === 'fulfilled' ? (relR.value || {}) : { __error: relR.reason };
    const proactive = proR.status === 'fulfilled' ? (proR.value || {}) : { __error: proR.reason };
    view.innerHTML = dashboardHTML(status, dash, relations, proactive);
  };
  try {
    await load();
  } catch (e) {
    view.innerHTML = errorState(e, load);
    bindRetry(view, load);
    throw e; /* 上层不再重复渲染，直接返回 */
  }
  const timer = setInterval(async () => {
    try { await load(); } catch (e) { /* 轮询失败静默，保留上次数据 */ }
  }, 10000);
  activeTimers.push(timer);
}

/* 关系分数卡：好感 / 信任双维度 + 综合分 + 档位 */
function relationCardHTML(r) {
  const bar = (label, value) => {
    const n = Number(value);
    const pct = Number.isFinite(n) ? Math.max(0, Math.min(100, n)) : 0;
    return `<div class="metric-row">
      <span class="metric-label">${esc(label)}</span>
      <span class="bar" role="img" aria-label="${esc(label)} ${numOrDash(value)}"><i style="width:${pct}%"></i></span>
      <b class="metric-value">${numOrDash(value)}</b>
    </div>`;
  };
  return `<div class="card relation-card">
    <div class="relation-top">
      <span class="relation-user">${esc(r.user_id || '未知用户')}</span>
      ${tierBadge(r.tier, r.tier_label)}
    </div>
    <div class="relation-composite"><span>综合分</span><b>${numOrDash(r.score)}</b></div>
    ${bar('好感', r.affinity)}
    ${bar('信任', r.trust)}
  </div>`;
}

function relationsSectionHTML(data) {
  let body;
  if (data && data.__error) {
    body = `<div class="error-banner">${icon('i-alert')}<span>关系数据加载失败：${esc(data.__error.message || data.__error)}</span></div>`;
  } else {
    const items = (Array.isArray(data && data.items) ? data.items : [])
      .filter((it) => it && typeof it === 'object');
    body = items.length
      ? `<div class="grid-plugins">${items.map(relationCardHTML).join('')}</div>`
      : emptyBox('暂无关系数据');
  }
  return `<div class="card" style="margin-top:16px">
    <div class="card-head">${icon('i-user', 'card-icon')}<h2>关系分数</h2>
      <div class="head-side"><span class="badge badge-blue">好感 / 信任 / 综合</span></div>
    </div>
    <div class="card-body">${body}</div>
  </div>`;
}

/* 主动状态：会话键 / 档位 / 静默时长 / 下次主动倒计时 / 无回应 / 免打扰 */
function proactiveSectionHTML(data) {
  const failed = !!(data && data.__error);
  let body;
  if (failed) {
    body = `<div class="error-banner">${icon('i-alert')}<span>主动状态加载失败：${esc(data.__error.message || data.__error)}</span></div>`;
  } else {
    const sessions = (Array.isArray(data && data.sessions) ? data.sessions : [])
      .filter((s) => s && typeof s === 'object');
    if (!sessions.length) {
      body = emptyBox(data && data.enabled === false ? '主动回复当前未启用' : '暂无主动状态数据');
    } else {
      const now = Date.now();
      const rows = sessions.map((s) => {
        const due = Number(s.next_due_at);
        const countdown = Number.isFinite(due) && due > 0
          ? (due * 1000 <= now ? '已到期' : fmtElapsed(due * 1000 - now))
          : '—';
        const last = Number(s.last_interaction_at);
        const silent = Number.isFinite(last) && last > 0 ? fmtElapsed(now - last * 1000) : '—';
        const paused = !!s.paused;
        return `<tr>
          <td class="wrap" data-label="会话键">${esc(s.session_key || '—')}</td>
          <td data-label="档位">${tierBadge(s.tier)}</td>
          <td data-label="静默时长">${esc(silent)}</td>
          <td data-label="下次主动">${esc(countdown)}</td>
          <td data-label="无回应">${esc(s.unanswered_proactive != null ? s.unanswered_proactive : '—')}</td>
          <td data-label="免打扰">${paused ? '<span class="badge badge-warn">已拦截</span>' : '<span class="badge badge-off">否</span>'}</td>
        </tr>`;
      }).join('');
      body = `<div class="table-wrap"><table class="proactive-table">
        <thead><tr><th>会话键</th><th>档位</th><th>静默时长</th><th>下次主动</th><th>无回应</th><th>免打扰</th></tr></thead>
        <tbody>${rows}</tbody></table></div>`;
    }
  }
  const enabledBadge = !failed && typeof data.enabled === 'boolean'
    ? `<span class="badge ${data.enabled ? 'badge-on' : 'badge-off'}">${data.enabled ? '已启用' : '未启用'}</span>` : '';
  return `<div class="card">
    <div class="card-head">${icon('i-zap', 'card-icon')}<h2>主动状态</h2>
      <div class="head-side">${enabledBadge}</div>
    </div>
    <div class="${failed ? 'card-body' : 'card-body flush'}">${body}</div>
  </div>`;
}

function dashboardHTML(status, dash, relations, proactive) {
  const adapters = Array.isArray(status.adapters) ? status.adapters : [];
  const queue = Array.isArray(dash.attention_queue) ? dash.attention_queue : [];
  const emotions = Array.isArray(dash.recent_emotions) ? dash.recent_emotions : [];
  const mem = dash.memory || {};

  const adapterRows = adapters.length
    ? `<div class="table-wrap"><table><thead><tr><th>适配器</th><th>启用</th><th>连接</th></tr></thead><tbody>${
        adapters.map((a) => `<tr>
          <td class="wrap">${esc(a.name)}</td>
          <td><span class="badge ${a.enabled ? 'badge-on' : 'badge-off'}">${a.enabled ? '启用' : '停用'}</span></td>
          <td><span class="dot ${a.connected ? 'dot-ok' : 'dot-bad'}"></span>${a.connected ? '已连接' : '未连接'}</td>
        </tr>`).join('')}</tbody></table></div>`
    : emptyBox('暂无适配器');

  const emotionList = emotions.length
    ? `<div class="card-body flush"><div class="table-wrap"><table><thead><tr><th>时间</th><th>情绪</th><th>详情</th></tr></thead><tbody>${
        emotions.map((e0) => {
          const rest = Object.entries(e0 || {})
            .filter(([k]) => !['ts', 'time', 'emotion'].includes(k))
            .map(([k, v]) => `${esc(COL_LABELS[k] || k)}: ${esc(v)}`)
            .join('　');
          return `<tr>
            <td class="mono">${esc(fmtTs(e0.ts != null ? e0.ts : e0.time))}</td>
            <td><span class="badge badge-blue">${esc(e0.label || e0.emotion || '未知')}</span></td>
            <td class="wrap">${rest || '—'}</td>
          </tr>`;
        }).join('')}</tbody></table></div></div>`
    : emptyBox('暂无情绪记录');

  return `
  <div class="grid-stats">
    <div class="card stat-card"><div class="stat-label">版本</div><div class="stat-value">${esc(status.version || '—')}</div></div>
    <div class="card stat-card"><div class="stat-label">运行时长</div><div class="stat-value">${esc(fmtUptime(status.uptime_s))}</div></div>
    <div class="card stat-card"><div class="stat-label">心跳间隔</div><div class="stat-value">${esc(status.heartbeat_interval != null ? `${status.heartbeat_interval}s` : '—')}</div></div>
    <div class="card stat-card"><div class="stat-label">队列长度</div><div class="stat-value">${esc(status.queue_len != null ? status.queue_len : '—')}</div></div>
    <div class="card stat-card"><div class="stat-label">当前人格</div><div class="stat-value">${esc(status.persona_name || '—')}</div></div>
  </div>

  <div class="grid-two" style="margin-top:16px">
    <div class="stack">
      <div class="card">
        <div class="card-head">${icon('i-activity', 'card-icon')}<h2>注意力队列</h2>
          <div class="head-side"><span class="badge badge-blue">每 10 秒自动刷新</span></div>
        </div>
        <div class="card-body flush">${kvTable(queue)}</div>
      </div>
      <div class="card">
        <div class="card-head">${icon('i-dashboard', 'card-icon')}<h2>适配器状态</h2></div>
        ${adapterRows}
      </div>
    </div>
    <div class="stack">
      <div class="card">
        <div class="card-head">${icon('i-activity', 'card-icon')}<h2>情绪记录</h2></div>
        ${emotionList}
      </div>
      <div class="card">
        <div class="card-head">${icon('i-database', 'card-icon')}<h2>记忆统计</h2></div>
        <div class="card-body">
          <div class="mem-stats">
            <div class="mem-item"><div class="stat-value">${esc(mem.total_count != null ? mem.total_count : '—')}</div><div class="stat-label">记忆总数</div></div>
            <div class="mem-item"><div class="stat-value">${esc(mem.recent_count != null ? mem.recent_count : '—')}</div><div class="stat-label">近期记忆</div></div>
          </div>
        </div>
      </div>
      <div class="card">
        <div class="card-head">${icon('i-user', 'card-icon')}<h2>人格设定</h2></div>
        <div class="card-body"><p class="persona-text">${esc(dash.persona_prompt || '暂无人格设定')}</p></div>
      </div>
    </div>
  </div>
  ${relationsSectionHTML(relations)}
  ${proactiveSectionHTML(proactive)}`;
}

/* ---------------- 视图 2：对话 ---------------- */

let chatUserId = 'user_001';

async function renderChat(view) {
  view.innerHTML = `
  <div class="card">
    <div class="chat-toolbar">
      <label class="label" for="chat-user">对话用户</label>
      <input type="text" id="chat-user" value="${esc(chatUserId)}" placeholder="输入 user_id">
      <button class="btn btn-sm" id="chat-history-btn">${icon('i-refresh')}加载历史</button>
    </div>
    <div class="chat-relation" id="chat-relation"><span class="hint">当前关系：加载中…</span></div>
    <div class="chat-box" id="chat-box"></div>
    <div class="chat-inputbar">
      <input type="text" id="chat-input" placeholder="给忆梦发一条消息…" autocomplete="off">
      <button class="btn btn-primary" id="chat-send-btn">${icon('i-send')}发送</button>
    </div>
  </div>`;

  const box = $('#chat-box', view);
  const input = $('#chat-input', view);
  const userField = $('#chat-user', view);
  const relStrip = $('#chat-relation', view);

  /* 当前 user_id 的关系档位与分数；单独兜底，不影响对话本身 */
  async function loadRelation(uid) {
    try {
      const data = await getJSON('/api/relations?limit=100');
      const items = Array.isArray(data && data.items) ? data.items : [];
      const hit = items.find((it) => it && String(it.user_id) === String(uid));
      if (!hit) {
        relStrip.innerHTML = `<span class="hint">当前关系：暂无数据（新用户）</span>`;
        return;
      }
      relStrip.innerHTML = `<span class="hint">当前关系</span>
        ${tierBadge(hit.tier, hit.tier_label)}
        <span class="relation-inline">综合分 <b>${numOrDash(hit.score)}</b></span>
        <span class="relation-inline">好感 <b>${numOrDash(hit.affinity)}</b></span>
        <span class="relation-inline">信任 <b>${numOrDash(hit.trust)}</b></span>`;
    } catch (e) {
      relStrip.innerHTML = `<span class="hint hint-error">${icon('i-alert')}关系数据加载失败：${esc(e.message)}</span>`;
    }
  }

  const bubble = (role, content, ts) => `
    <div class="msg-row ${role === 'user' ? 'user' : 'bot'}">
      <div class="msg">${esc(content)}
        ${ts ? `<span class="msg-meta">${esc(fmtTs(ts))}</span>` : ''}
      </div>
    </div>`;

  const showEmpty = () => {
    box.innerHTML = emptyBox('暂无会话记录，发送一条消息开始对话');
  };

  /* 历史记录形状兜底：条目可能是 {role,content} 或 {message,reply} 成对记录 */
  function normalizeHistory(data) {
    let items = Array.isArray(data) ? data
      : Array.isArray(data && data.messages) ? data.messages
      : Array.isArray(data && data.conversations) ? data.conversations
      : Array.isArray(data && data.items) ? data.items : [];
    const out = [];
    for (const it of items) {
      if (!it || typeof it !== 'object') continue;
      const ts = it.ts || it.time || null;
      if (it.reply != null && it.message != null) {
        out.push({ role: 'user', content: it.message, ts });
        out.push({ role: 'bot', content: it.reply, ts: it.reply_ts || ts });
      } else {
        const role = it.role || it.sender || 'user';
        const isBot = role === 'assistant' || role === 'bot' || role === 'edream' || role === '忆梦';
        const content = it.content || it.text || it.message || '';
        if (content) out.push({ role: isBot ? 'bot' : 'user', content, ts });
      }
    }
    return out;
  }

  async function loadHistory() {
    chatUserId = userField.value.trim() || 'user_001';
    loadRelation(chatUserId);
    box.innerHTML = loadingBox('正在加载会话历史…');
    try {
      const data = await getJSON(`/api/conversations?user_id=${encodeURIComponent(chatUserId)}&limit=50`);
      const msgs = normalizeHistory(data);
      box.innerHTML = msgs.length
        ? msgs.map((m) => bubble(m.role, m.content, m.ts)).join('')
        : emptyBox('暂无会话记录，发送一条消息开始对话');
    } catch (e) {
      box.innerHTML = `<div class="error-banner">${icon('i-alert')}<span>${esc(e.message)}</span></div>${emptyBox('暂无会话记录')}`;
    }
  }

  async function send() {
    const text = input.value.trim();
    if (!text) return;
    chatUserId = userField.value.trim() || 'user_001';
    input.value = '';
    if (box.querySelector('.state')) box.innerHTML = '';
    box.insertAdjacentHTML('beforeend', bubble('user', text));
    const sendingWrap = document.createElement('div');
    sendingWrap.innerHTML = bubble('bot', '忆梦思考中…');
    const sendingEl = sendingWrap.firstElementChild;
    box.appendChild(sendingEl);
    box.scrollTop = box.scrollHeight;
    const sendBtn = $('#chat-send-btn', view);
    sendBtn.disabled = true;
    try {
      const resp = await sendJSON('POST', '/api/chat', { user_id: chatUserId, message: text });
      const reply = resp && resp.reply != null ? resp.reply : '(后端未返回回复内容)';
      sendingEl.outerHTML = bubble('bot', reply);
      loadRelation(chatUserId);
    } catch (e) {
      sendingEl.outerHTML = `<div class="error-banner">${icon('i-alert')}<span>${esc(e.message)}</span></div>`;
    } finally {
      sendBtn.disabled = false;
      box.scrollTop = box.scrollHeight;
      input.focus();
    }
  }

  $('#chat-history-btn', view).addEventListener('click', loadHistory);
  $('#chat-send-btn', view).addEventListener('click', send);
  input.addEventListener('keydown', (e0) => { if (e0.key === 'Enter') send(); });

  await loadHistory();
}

/* ---------------- 视图 3：配置 ---------------- */

const GROUP_LABELS = {
  llm: 'LLM', core: '核心', persona: '人格', memory: '记忆',
  emotion: '情绪', adapters: '适配器', webui: 'WebUI',
  conversation: '对话隔离', relation: '关系', proactive: '主动回复',
  groups: '逐群配置', tier_boundaries: '关系档位边界', tiers: '主动间隔档位',
};
const FIELD_LABELS = {
  provider: '提供商', base_url: 'API 地址', api_key: 'API Key', model: '模型',
  temperature: '温度', max_tokens: '最大 Token', timeout: '超时（秒）',
  heartbeat_interval: '心跳间隔（秒）', attention_queue_maxsize: '注意力队列上限',
  decision_batch_size: '决策批大小', short_term_window: '短期对话窗口',
  name: '名称', prompt: '人格提示词', enabled: '启用', top_k: '检索条数',
  db_path: '数据库路径', embedder: '向量方案', llm_fallback: 'LLM 兜底精判',
  threshold: '强度阈值', app_id: 'App ID', secret: 'Secret', token: 'Token',
  webhook_port: 'Webhook 端口', webhook_path: 'Webhook 路径',
  ws_url: 'WS 地址', access_token: 'AccessToken', reconnect_interval: '重连间隔（秒）',

  /* 对话隔离 */
  private_isolated: '私聊独立会话', default_group_isolated: '群聊默认隔离',
  default_group_context_window: '群聊默认上下文窗口',
  isolated: '本群独立会话', context_window: '上下文窗口',
  /* 关系 */
  affinity_weight: '好感权重', trust_weight: '信任权重', initial_score: '初始分数',
  llm_scoring: 'LLM 打分', disclose_private_memory: '允许披露他人记忆',
  delta_limit: '单次分数变动上限', scoring_cooldown_seconds: '打分冷却（秒）',
  scoring_timeout_seconds: '打分超时（秒）',
  stranger: '陌生', familiar: '熟悉', close: '亲近', bestie: '挚友',
  /* 主动回复 */
  check_interval_seconds: '检查间隔（秒）',
  quiet_hours_start: '私聊免打扰开始（时）', quiet_hours_end: '私聊免打扰结束（时）',
  unanswered_pause_after: '私聊无回应暂停阈值',
  group_interval_multiplier: '群聊间隔倍率',
  group_quiet_hours_start: '群聊免打扰开始（时）', group_quiet_hours_end: '群聊免打扰结束（时）',
  group_unanswered_pause_after: '群聊无回应暂停阈值',
  min_score_to_activate: '主动触发最低分',
  min_gap_seconds: '最小投递间隔（秒）',
  compose_timeout_seconds: '主动内容生成超时（秒）',
  allow_official_group_push: '允许官方群推送',
  /* 记忆增补 */
  max_recall_rows: '全局检索行数上限', recall_window_days: '全局检索预筛窗口（天）',
};
const FIELD_HINTS = {
  provider: 'mock = 离线测试，openai_compat = OpenAI 兼容 API',
  api_key: '仅本地保存，随配置提交到后端',
  threshold: '0 ~ 1，规则命中强度超过该值时触发兜底精判',
  temperature: '0 ~ 2',
  llm_fallback: '开启后强情绪消息会再交给 LLM 精判一次',
  min_score_to_activate: '低于此分不主动，与关系档位共用边界',
  tiers: '单位秒，0 表示不主动',
  affinity_weight: '0 ~ 1，与信任权重之和须为 1',
  trust_weight: '0 ~ 1，与好感权重之和须为 1',
  context_window: '大于 0 且不超过 500',
  quiet_hours_start: '0 ~ 23，与结束值相等表示不设免打扰',
};

function fieldInput(path, value) {
  const type = typeof value;
  /* 逐群 isolated 可为 null（跟随默认），用三态下拉避免把 null 存成字符串 */
  if (value === null && /(^|\.)groups\.\d+\.isolated$/.test(path)) {
    return `<select data-path="${esc(path)}" data-vtype="nullbool" aria-label="${esc(path)}">
      <option value="" selected>跟随默认</option>
      <option value="true">本群独立会话</option>
      <option value="false">本群不独立</option>
    </select>`;
  }
  if (type === 'boolean') {
    return `<span class="switch">
      <input type="checkbox" data-path="${esc(path)}" data-vtype="bool" ${value ? 'checked' : ''} aria-label="${esc(path)}">
      <span class="switch-track"></span><span class="switch-knob"></span>
    </span>`;
  }
  if (type === 'number') {
    return `<input type="number" step="any" data-path="${esc(path)}" data-vtype="num"
      value="${esc(value)}" aria-label="${esc(path)}">`;
  }
  const isLong = String(value).length > 60 || path.endsWith('prompt');
  if (isLong) {
    return `<textarea data-path="${esc(path)}" data-vtype="str" class="prompt" aria-label="${esc(path)}">${esc(value)}</textarea>`;
  }
  const isSecret = /key|secret|token/i.test(path);
  return `<input type="${isSecret ? 'password' : 'text'}" data-path="${esc(path)}" data-vtype="str"
    value="${esc(value)}" aria-label="${esc(path)}" ${isSecret ? 'placeholder="留空保持不变则原样提交"' : ''}>`;
}

function configGroupHTML(obj, basePath, depth) {
  return Object.entries(obj || {}).map(([key, value]) => {
    const path = basePath ? `${basePath}.${key}` : key;
    if (value && typeof value === 'object' && !Array.isArray(value)) {
      /* groups 子对象的键是群号，直接显示出来便于核对 */
      const title = (/(^|\.)groups$/.test(basePath) && /^\d+$/.test(key))
        ? `群 ${key}`
        : (GROUP_LABELS[key] || key);
      const groupHint = FIELD_HINTS[key];
      return `<div class="subgroup">
        <div class="subgroup-title">${esc(title)}${groupHint ? `<span class="label-hint">${esc(groupHint)}</span>` : ''}</div>
        ${configGroupHTML(value, path, depth + 1)}
      </div>`;
    }
    const hint = FIELD_HINTS[key];
    return `<div class="field">
      <label class="field-label" for="f-${esc(path.replace(/\./g, '-'))}">
        ${esc(FIELD_LABELS[key] || key)}
        <code>${esc(path)}</code>
        ${hint ? `<span class="label-hint">${esc(hint)}</span>` : ''}
      </label>
      <div>${fieldInput(path, value)}</div>
    </div>`;
  }).join('');
}

async function renderConfig(view) {
  const load = async () => {
    const config = await getJSON('/api/config');
    if (!config || typeof config !== 'object') throw new Error('配置数据格式异常');
    view.innerHTML = `
      <div class="card">
        <div class="card-head">${icon('i-config', 'card-icon')}<h2>忆梦配置</h2>
          <div class="head-side">
            <button class="btn btn-primary" id="config-save-btn">${icon('i-save')}保存配置</button>
          </div>
        </div>
        <div class="card-body">${configGroupHTML(config, '', 0)}</div>
        <div id="config-error"></div>
      </div>`;

    $('#config-save-btn', view).addEventListener('click', async (e0) => {
      const btn = e0.currentTarget;
      btn.disabled = true;
      $('#config-error', view).innerHTML = '';
      /* 按字段声明类型回填到原对象结构 */
      const out = JSON.parse(JSON.stringify(config));
      let changed = 0;
      $$('[data-path]', view).forEach((input) => {
        const path = input.dataset.path.split('.');
        let node = out;
        for (let i = 0; i < path.length - 1; i++) node = node[path[i]];
        const key = path[path.length - 1];
        let val;
        if (input.dataset.vtype === 'bool') val = input.checked;
        else if (input.dataset.vtype === 'num') val = Number(input.value);
        else if (input.dataset.vtype === 'nullbool') val = input.value === '' ? null : input.value === 'true';
        else val = input.value;
        if (node && key in node) {
          node[key] = val;
          changed++;
        }
      });
      try {
        await sendJSON('PUT', '/api/config', out);
        toast(`配置已保存（${changed} 项）`);
      } catch (err) {
        $('#config-error', view).innerHTML = `<div class="inline-error">${esc(err.message)}</div>`;
        toast(`保存失败：${err.message}`, 'error');
      } finally {
        btn.disabled = false;
      }
    });
  };
  try {
    await load();
  } catch (e) {
    view.innerHTML = errorState(e, load);
    bindRetry(view, load);
    throw e;
  }
}

/* ---------------- 视图 4：插件（0.2.0 管理页） ---------------- */

const PLUGIN_ACTIONS = { enable: '已启用', disable: '已停用', reload: '已重载', uninstall: '已卸载' };
const PLUGIN_ACTION_LABELS = { enable: '启用', disable: '停用', reload: '重载', uninstall: '卸载' };

function pluginCardHTML(p) {
  const counts = p.counts || {};
  const perms = (p.permissions || []).length
    ? p.permissions.map((x) => `<span class="badge badge-off">${esc(x)}</span>`).join(' ')
    : '<span class="hint">未声明权限</span>';
  const state = p.loaded ? '已加载' : (p.enabled ? '未加载' : '已停用');
  const error = p.error
    ? `<div class="plugin-error">${icon('i-alert')}<span>${esc(p.error)}</span></div>` : '';
  const actionBtn = (act, label, danger) => (
    `<button class="btn btn-sm${danger ? ' btn-danger' : ''}" data-act="${act}" data-name="${esc(p.name)}">${label}</button>`
  );
  // 更新类按钮只在「有更新地址」或「有备份」时出现，避免点了才报错
  const hasSource = Boolean(p.update_url || p.source_url);
  const updateButtons = [
    hasSource ? actionBtn('check-update', '检查更新') : '',
    hasSource ? actionBtn('update', '更新') : '',
    (p.backups || []).length ? actionBtn('rollback', '回滚') : '',
  ].join('');
  const updateHint = (!p.builtin && !hasSource)
    ? '<span class="hint">未配置更新地址（plugin.toml 的 update_url 或从 URL 安装）</span>' : '';
  const actions = p.builtin
    ? '<span class="hint">内置插件，随服务启动</span>'
    : `${Object.keys(PLUGIN_ACTIONS).map((act) => actionBtn(act, PLUGIN_ACTION_LABELS[act], act === 'uninstall')).join('')}${updateButtons}${updateHint}`;
  return `<div class="card plugin-card">
    <div class="plugin-top">
      ${icon('i-plugin', 'card-icon')}
      <span class="plugin-name">${esc(p.name || '未命名插件')}</span>
      <span class="plugin-version">v${esc(p.version || '—')}</span>
      <span class="badge ${p.loaded ? 'badge-on' : 'badge-off'}">${state}</span>
    </div>
    <div class="plugin-desc">${esc(p.description || '暂无描述')}</div>
    <div class="plugin-perms">${perms}</div>
    <div class="plugin-counts">指令 ${counts.commands || 0} · 工具 ${counts.tools || 0} · 钩子 ${counts.hooks || 0} · 定时 ${counts.schedules || 0}</div>
    ${error}
    <div class="plugin-foot">${actions}</div>
  </div>`;
}

function readFileAsBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const result = String(reader.result || '');
      const comma = result.indexOf(',');
      resolve(comma >= 0 ? result.slice(comma + 1) : result);
    };
    reader.onerror = () => reject(new Error('读取文件失败'));
    reader.readAsDataURL(file);
  });
}

async function renderPlugins(view) {
  const load = async () => {
    const items = await getJSON('/api/plugins/manage');
    const list = Array.isArray(items) ? items : [];
    view.innerHTML = `
      <div class="card">
        <div class="card-body">
          <div class="plugin-install-title">安装插件</div>
          <div class="plugin-install-row">
            <label class="btn btn-sm">选择文件（.zip / .py）
              <input type="file" id="plugin-file" accept=".zip,.py" hidden>
            </label>
            <input class="plugin-url-input" id="plugin-url" placeholder="或填插件直链 URL（.zip / .py）">
            <button class="btn btn-primary btn-sm" id="plugin-inspect">预览权限</button>
          </div>
          <div class="hint">插件与主服务同进程运行，装上即拥有它声明的能力，请确认来源可信。</div>
          <div id="plugin-preview"></div>
        </div>
      </div>
      ${list.length === 0
        ? `<div class="card"><div class="card-body">${emptyBox('还没有安装任何插件')}</div></div>`
        : `<div class="grid-plugins">${list.map(pluginCardHTML).join('')}</div>`}`;

    const fileInput = $('#plugin-file', view);
    const urlInput = $('#plugin-url', view);
    const preview = $('#plugin-preview', view);

    const currentPayload = async () => {
      const url = urlInput.value.trim();
      if (url) return { url };
      const file = fileInput.files && fileInput.files[0];
      if (!file) throw new Error('先选文件或填 URL');
      return { filename: file.name, content_b64: await readFileAsBase64(file) };
    };

    const showPreview = (manifest, payload) => {
      const perms = (manifest.permissions || []).length
        ? manifest.permissions.map((x) => `<span class="badge badge-off">${esc(x)}</span>`).join(' ')
        : '<span class="hint">未声明权限</span>';
      preview.innerHTML = `<div class="plugin-preview">
        <div class="plugin-preview-title">${esc(manifest.name)} v${esc(manifest.version || '—')}</div>
        <div class="plugin-desc">${esc(manifest.description || '暂无描述')}</div>
        <div class="plugin-perms">${perms}</div>
        <div class="plugin-foot">
          <button class="btn btn-primary btn-sm" id="plugin-confirm">确认安装</button>
          <button class="btn btn-sm" id="plugin-cancel">取消</button>
        </div>
      </div>`;
      $('#plugin-confirm', preview).addEventListener('click', async () => {
        try {
          await sendJSON('POST', '/api/plugins/install', Object.assign({}, payload, { confirm: true }));
          toast(`已安装 ${manifest.name}`);
          await load();
        } catch (e) {
          toast(`安装失败：${e.message}`, 'error');
        }
      });
      $('#plugin-cancel', preview).addEventListener('click', () => { preview.innerHTML = ''; });
    };

    $('#plugin-inspect', view).addEventListener('click', async () => {
      try {
        const payload = await currentPayload();
        const resp = await sendJSON('POST', '/api/plugins/inspect', payload);
        showPreview(resp.manifest, payload);
      } catch (e) {
        toast(e.message, 'error');
      }
    });

    $$('[data-act]', view).forEach((btn) => {
      btn.addEventListener('click', async () => {
        const name = btn.dataset.name;
        const act = btn.dataset.act;
        btn.disabled = true;
        try {
          const resp = await sendJSON('POST', `/api/plugins/${encodeURIComponent(name)}/${act}`);
          if (act === 'check-update') {
            const info = resp.update || {};
            toast(info.has_update
              ? `${name}：发现新版本 v${info.latest}（当前 v${info.current}）`
              : `${name}：已是最新（v${info.current}）`);
          } else if (act === 'update') {
            toast(`${name}：已更新 ${resp.previous} → ${resp.plugin.version}`);
          } else if (act === 'rollback') {
            toast(`${name}：已回滚到 v${resp.restored}`);
          } else {
            toast(`${name}：${PLUGIN_ACTIONS[act]}`);
          }
          await load();
        } catch (e) {
          toast(e.message, 'error');
          btn.disabled = false;
        }
      });
    });
  };
  try {
    await load();
  } catch (e) {
    view.innerHTML = errorState(e, load);
    bindRetry(view, load);
    throw e;
  }
}

/* ---------------- 视图 5：日志 ---------------- */

const LOG_LEVEL_CLASS = {
  error: 'badge-danger', critical: 'badge-danger',
  warning: 'badge-warn', warn: 'badge-warn',
  info: 'badge-blue', debug: 'badge-off',
};

async function renderLogs(view) {
  view.innerHTML = `
  <div class="card">
    <div class="log-tools">
      <button class="btn btn-sm" id="log-refresh-btn">${icon('i-refresh')}刷新</button>
      <label class="auto-toggle">
        <span class="switch">
          <input type="checkbox" id="log-auto"><span class="switch-track"></span><span class="switch-knob"></span>
        </span>
        自动刷新（10 秒）
      </label>
      <span class="spacer"></span>
      <span class="topbar-hint" id="log-count"></span>
    </div>
    <div id="log-body">${loadingBox('正在加载日志…')}</div>
  </div>`;

  const body = $('#log-body', view);

  async function load() {
    try {
      const logs = await getJSON('/api/logs?tail=200');
      const list = Array.isArray(logs) ? logs : [];
      $('#log-count', view).textContent = `共 ${list.length} 条`;
      if (list.length === 0) {
        body.innerHTML = emptyBox('暂无日志');
        return;
      }
      body.innerHTML = `<div class="table-wrap"><table>
        <thead><tr><th>时间</th><th>级别</th><th>消息</th></tr></thead>
        <tbody>${list.map((l) => `<tr>
          <td class="mono">${esc(fmtTs(l.ts))}</td>
          <td><span class="badge ${LOG_LEVEL_CLASS[String(l.level || '').toLowerCase()] || 'badge-off'}">${esc(l.level || '—')}</span></td>
          <td class="wrap">${esc(l.msg)}</td>
        </tr>`).join('')}</tbody></table></div>`;
    } catch (e) {
      body.innerHTML = `<div class="error-banner">${icon('i-alert')}<span>${esc(e.message)}</span></div>${emptyBox('暂无日志')}`;
    }
  }

  $('#log-refresh-btn', view).addEventListener('click', load);
  const autoBox = $('#log-auto', view);
  autoBox.addEventListener('change', () => {
    clearTimers();
    if (autoBox.checked) activeTimers.push(setInterval(load, 10000));
  });

  await load();
}

/* ---------------- 启动 ---------------- */

async function initConnStatus() {
  const dot = $('#conn-dot');
  const text = $('#conn-text');
  try {
    await getJSON('/api/status');
    dot.className = 'conn-dot conn-online';
    text.textContent = '后端已连接';
  } catch (e) {
    dot.className = 'conn-dot conn-offline';
    text.textContent = '后端离线';
  }
}

window.addEventListener('hashchange', route);
route();
initConnStatus();
setInterval(initConnStatus, 15000);
