/* ============================================================
   慕寒忆梦 · WebUI 管理面板逻辑
   原生 JS：hash 路由 + 五视图渲染 + fetch（相对路径，同源部署）
   API 契约以后端为准，错误统一 {"detail":"..."}
   视觉层：蔚蓝档案风格组件（ba/ba.css + ba/ba-variants.css），
   模板直接用 .ba-button / .ba-panel / .ba-input / .ba-options 等类名。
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
  div.innerHTML = `${icon(kind === 'success' ? 'i-check' : 'i-alert')}<span>${esc(msg)}</span>`;
  host.appendChild(div);
  setTimeout(() => {
    div.classList.add('hide');
    setTimeout(() => div.remove(), 220);
  }, 3000);
}

/* ---------------- 状态块 ---------------- */

function loadingBox(text = '加载中…') {
  return `<div class="state"><span class="ba-spinner" aria-hidden="true"></span><span>${esc(text)}</span></div>`;
}

function errorState(err, retryFn) {
  const retry = retryFn ? `<button class="ba-button ba-button--secondary ba-button--sm" id="retry-btn">重试</button>` : '';
  return `<div class="state state-error">${icon('i-alert', 'state-icon')}
    <span>加载失败</span>
    <span class="state-detail">${esc(err && err.message ? err.message : String(err))}</span>
    ${retry}</div>`;
}

function emptyBox(text = '暂无数据') {
  return `<div class="state state-empty"><span>${esc(text)}</span></div>`;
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
    return `<div class="panel-body">${items.map((it) => `<div>${esc(it)}</div>`).join('')}</div>`;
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
  const current = ROUTES[name] ? name : 'dashboard';
  $$('#nav a').forEach((a) => {
    if (a.dataset.route === current) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  });
  $('#view-title').textContent = r.title;
  const view = $('#view');
  view.innerHTML = loadingBox();
  window.scrollTo(0, 0);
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
  return `<article class="ba-panel relation-card">
    <div class="relation-top">
      <span class="relation-user">${esc(r.user_id || '未知用户')}</span>
      ${tierBadge(r.tier, r.tier_label)}
    </div>
    <div class="relation-composite"><span>综合分</span><b>${numOrDash(r.score)}</b></div>
    ${bar('好感', r.affinity)}
    ${bar('信任', r.trust)}
  </article>`;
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
  return `<section class="ba-panel panel">
    <header class="panel-head">${icon('i-user', 'panel-icon')}<h3>关系分数</h3>
      <div class="head-side"><span class="badge badge-blue">好感 / 信任 / 综合</span></div>
    </header>
    <div class="panel-body">${body}</div>
  </section>`;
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
  return `<section class="ba-panel panel">
    <header class="panel-head">${icon('i-zap', 'panel-icon')}<h3>主动状态</h3>
      <div class="head-side">${enabledBadge}</div>
    </header>
    <div class="${failed ? 'panel-body' : 'panel-body flush'}">${body}</div>
  </section>`;
}

function dashboardHTML(status, dash, relations, proactive) {
  const adapters = Array.isArray(status.adapters) ? status.adapters : [];
  const queue = Array.isArray(dash.attention_queue) ? dash.attention_queue : [];
  const emotions = Array.isArray(dash.recent_emotions) ? dash.recent_emotions : [];
  const mem = dash.memory || {};
  const version = status.version || '—';
  const persona = status.persona_name || '—';

  const adapterRows = adapters.length
    ? `<div class="table-wrap"><table><thead><tr><th>适配器</th><th>启用</th><th>连接</th></tr></thead><tbody>${
        adapters.map((a) => `<tr>
          <td class="wrap">${esc(a.name)}</td>
          <td><span class="badge ${a.enabled ? 'badge-on' : 'badge-off'}">${a.enabled ? '启用' : '停用'}</span></td>
          <td><span class="dot ${a.connected ? 'dot-ok' : 'dot-bad'}"></span>${a.connected ? '已连接' : '未连接'}</td>
        </tr>`).join('')}</tbody></table></div>`
    : emptyBox('暂无适配器');

  const emotionList = emotions.length
    ? `<div class="panel-body flush"><div class="table-wrap"><table><thead><tr><th>时间</th><th>情绪</th><th>详情</th></tr></thead><tbody>${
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
  <section class="ba-card hero-card">
    <div class="ba-card__content">
      <h3>忆梦正在运行</h3>
      <p>当前人格「${esc(persona)}」 · 已陪伴 ${esc(fmtUptime(status.uptime_s))} · 版本 ${esc(version)}</p>
    </div>
    <a class="ba-button ba-button--card" href="#/chat">去对话</a>
  </section>

  <div class="grid-stats">
    <div class="stat-tile"><span class="stat-label">版本</span><b class="stat-value">${esc(version)}</b></div>
    <div class="stat-tile"><span class="stat-label">运行时长</span><b class="stat-value">${esc(fmtUptime(status.uptime_s))}</b></div>
    <div class="stat-tile"><span class="stat-label">心跳间隔</span><b class="stat-value">${esc(status.heartbeat_interval != null ? `${status.heartbeat_interval}s` : '—')}</b></div>
    <div class="stat-tile"><span class="stat-label">队列长度</span><b class="stat-value">${esc(status.queue_len != null ? status.queue_len : '—')}</b></div>
    <div class="stat-tile"><span class="stat-label">当前人格</span><b class="stat-value">${esc(persona)}</b></div>
  </div>

  <div class="grid-two">
    <div class="stack">
      <section class="ba-panel panel">
        <header class="panel-head">${icon('i-activity', 'panel-icon')}<h3>注意力队列</h3>
          <div class="head-side"><span class="badge badge-blue">每 10 秒自动刷新</span></div>
        </header>
        <div class="panel-body flush">${kvTable(queue)}</div>
      </section>
      <section class="ba-panel panel">
        <header class="panel-head">${icon('i-dashboard', 'panel-icon')}<h3>适配器状态</h3></header>
        ${adapterRows}
      </section>
    </div>
    <div class="stack">
      <section class="ba-panel panel">
        <header class="panel-head">${icon('i-activity', 'panel-icon')}<h3>情绪记录</h3></header>
        ${emotionList}
      </section>
      <section class="ba-panel panel">
        <header class="panel-head">${icon('i-database', 'panel-icon')}<h3>记忆统计</h3></header>
        <div class="panel-body">
          <div class="mem-stats">
            <div class="mem-item"><div class="stat-value">${esc(mem.total_count != null ? mem.total_count : '—')}</div><div class="stat-label">记忆总数</div></div>
            <div class="mem-item"><div class="stat-value">${esc(mem.recent_count != null ? mem.recent_count : '—')}</div><div class="stat-label">近期记忆</div></div>
          </div>
        </div>
      </section>
      <section class="ba-panel panel">
        <header class="panel-head">${icon('i-user', 'panel-icon')}<h3>人格设定</h3></header>
        <div class="panel-body"><p class="persona-text">${esc(dash.persona_prompt || '暂无人格设定')}</p></div>
      </section>
    </div>
  </div>
  ${relationsSectionHTML(relations)}
  ${proactiveSectionHTML(proactive)}`;
}

/* ---------------- 视图 2：对话 ---------------- */

let chatUserId = 'user_001';

async function renderChat(view) {
  view.innerHTML = `
  <section class="ba-panel panel chat-panel">
    <div class="chat-toolbar">
      <label class="chat-user" for="chat-user"><span>对话用户</span>
        <input class="ba-input" type="text" id="chat-user" value="${esc(chatUserId)}" placeholder="输入 user_id">
      </label>
      <button class="ba-button ba-button--secondary ba-button--sm" id="chat-history-btn">${icon('i-refresh')}加载历史</button>
    </div>
    <div class="chat-relation" id="chat-relation"><span class="hint">当前关系：加载中…</span></div>
    <div class="chat-box" id="chat-box"></div>
    <div class="chat-inputbar">
      <input class="ba-input" type="text" id="chat-input" placeholder="给忆梦发一条消息…" autocomplete="off">
      <button class="ba-button" id="chat-send-btn">${icon('i-send')}发送</button>
    </div>
  </section>`;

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
      const parts = resp && Array.isArray(resp.messages) && resp.messages.length
        ? resp.messages
        : [resp && resp.reply != null ? resp.reply : '(后端未返回回复内容)'];
      sendingEl.outerHTML = parts.map((part) => bubble('bot', part)).join('');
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

/* 配置说明来自 config_schema.json：分组顺序、中文标签、控件类型、取值范围、
   是否需重启都在那里声明；这里只负责渲染与回填，字段没登记时退化为原始字段名。 */
const CONFIG_SCHEMA_URL = 'config_schema.json';
const configState = { section: '', query: '', showKeys: false, notice: null };

function emptyConfigSchema() {
  return { sections: [], groups: {}, fields: {}, serverFields: {}, keyLabels: {} };
}

async function loadConfigSchema() {
  const data = await getJSON(CONFIG_SCHEMA_URL);
  return {
    sections: Array.isArray(data && data.sections) ? data.sections : [],
    groups: (data && data.groups) || {},
    fields: (data && data.fields) || {},
    serverFields: (data && data.server_fields) || {},
    keyLabels: (data && data.key_labels) || {},
  };
}

function fieldMeta(schema, path) {
  const spec = schema.fields[path] || {};
  const key = path.split('.').pop();
  return {
    spec,
    key,
    type: spec.type || '',
    label: spec.label || schema.keyLabels[key] || key,
    hint: spec.hint || '',
  };
}

function inferFieldType(value) {
  if (typeof value === 'boolean') return 'bool';
  if (typeof value === 'number') return Number.isInteger(value) ? 'int' : 'float';
  if (typeof value === 'string') return value.length > 80 ? 'text' : 'str';
  return 'json';
}

function strListRowHTML(value) {
  return `<div class="list-row">
    <input class="ba-input" type="text" data-list-item value="${esc(value == null ? '' : value)}" aria-label="列表项">
    <button type="button" class="ba-button ba-button--white ba-button--sm btn-danger" data-list-remove>删除</button>
  </div>`;
}

function strListHTML(path, items) {
  const rows = (Array.isArray(items) ? items : []).map(strListRowHTML).join('');
  return `<div class="list-editor" data-list="${esc(path)}">${rows}
    <button type="button" class="ba-button ba-button--secondary ba-button--sm" data-list-add>添加一项</button>
  </div>`;
}

function jsonEditorHTML(path, value) {
  return `<textarea class="ba-input json" data-json="${esc(path)}" spellcheck="false">${esc(JSON.stringify(value === undefined ? null : value, null, 2))}</textarea>
    <span class="label-hint">JSON 格式，修改需谨慎</span>`;
}

function serverCardHTML(schema, server) {
  const meta = schema.serverFields || {};
  const label = (field) => esc((meta[field] && meta[field].label) || field);
  const hint = (field) => ((meta[field] && meta[field].hint)
    ? `<span class="label-hint">${esc(meta[field].hint)}</span>` : '');
  const transport = server.transport || 'stdio';
  const options = ((meta.transport && meta.transport.options) || [])
    .map((o) => `<option value="${esc(o.value)}" ${o.value === transport ? 'selected' : ''}>${esc(o.label || o.value)}</option>`)
    .join('');
  const stdioHidden = transport === 'stdio' ? '' : ' hidden';
  const remoteHidden = transport === 'stdio' ? ' hidden' : '';
  const args = Array.isArray(server.args) ? server.args.join('\n') : '';
  const env = Object.entries(server.env || {}).map(([k, v]) => `${k}=${v}`).join('\n');
  return `<div class="server-card" data-server-row>
    <div class="server-head">
      <span class="server-title">服务器 <b data-server-index></b></span>
      <label class="ba-switch"><input type="checkbox" data-sfield="enabled" ${server.enabled !== false ? 'checked' : ''}><span>${label('enabled')}</span></label>
      <button type="button" class="ba-button ba-button--white ba-button--sm btn-danger" data-server-remove>删除</button>
    </div>
    <div class="server-grid">
      <label class="server-field"><span class="server-label">${label('name')}${hint('name')}</span>
        <input class="ba-input" type="text" data-sfield="name" value="${esc(server.name || '')}"></label>
      <label class="server-field"><span class="server-label">${label('transport')}</span>
        <select class="ba-input" data-sfield="transport">${options}</select></label>
      <label class="server-field"><span class="server-label">${label('timeout')}</span>
        <input class="ba-input" type="number" step="any" min="0" data-sfield="timeout" value="${esc(server.timeout == null ? 30 : server.timeout)}"></label>
      <label class="server-field" data-stdio-only${stdioHidden}><span class="server-label">${label('command')}${hint('command')}</span>
        <input class="ba-input" type="text" data-sfield="command" value="${esc(server.command || '')}"></label>
      <label class="server-field" data-stdio-only${stdioHidden}><span class="server-label">${label('args')}${hint('args')}</span>
        <textarea class="ba-input" data-sfield="args" rows="3">${esc(args)}</textarea></label>
      <label class="server-field" data-stdio-only${stdioHidden}><span class="server-label">${label('env')}${hint('env')}</span>
        <textarea class="ba-input" data-sfield="env" rows="3">${esc(env)}</textarea></label>
      <label class="server-field" data-remote-only${remoteHidden}><span class="server-label">${label('url')}${hint('url')}</span>
        <input class="ba-input" type="text" data-sfield="url" value="${esc(server.url || '')}"></label>
    </div>
  </div>`;
}

function serversHTML(schema, path, servers) {
  const rows = (Array.isArray(servers) ? servers : []).map((s) => serverCardHTML(schema, s || {})).join('');
  return `<div class="servers" data-servers="${esc(path)}">${rows}
    <button type="button" class="ba-button ba-button--secondary ba-button--sm" data-server-add>添加 MCP 服务器</button>
  </div>`;
}

function groupMapHTML(schema, path, groups) {
  const entries = Object.entries(groups || {});
  if (!entries.length) {
    return `<p class="ba-help">暂无逐群配置。如需单独设置某个群，可在配置文件的 [conversation.groups."群号"] 中添加。</p>`;
  }
  return entries.map(([gid, group]) => {
    const cfg = group && typeof group === 'object' ? group : {};
    const base = `${path}.${gid}`;
    return `<div class="subgroup">
      <div class="subgroup-title">群 ${esc(gid)}</div>
      ${fieldRowHTML(schema, `${base}.isolated`, cfg.isolated == null ? null : cfg.isolated, 'nullbool')}
      ${fieldRowHTML(schema, `${base}.context_window`, cfg.context_window, 'int')}
    </div>`;
  }).join('');
}

function controlHTML(schema, path, value, type, id) {
  const spec = schema.fields[path] || {};
  const common = `data-path="${esc(path)}"`;
  if (type === 'bool') {
    return { hasId: true, html: `<span class="ba-switch">
      <input type="checkbox" id="${esc(id)}" ${common} data-vtype="bool" ${value ? 'checked' : ''}>
    </span>` };
  }
  if (type === 'nullbool') {
    return { hasId: true, html: `<select class="ba-input" id="${esc(id)}" ${common} data-vtype="nullbool">
      <option value="" ${value == null ? 'selected' : ''}>跟随默认</option>
      <option value="true" ${value === true ? 'selected' : ''}>本群独立会话</option>
      <option value="false" ${value === false ? 'selected' : ''}>本群不独立</option>
    </select>` };
  }
  if (type === 'int' || type === 'float') {
    const attrs = [`step="${type === 'int' ? '1' : 'any'}"`];
    if (typeof spec.min === 'number') attrs.push(`min="${spec.min}"`);
    if (typeof spec.max === 'number') attrs.push(`max="${spec.max}"`);
    return { hasId: true, html: `<input class="ba-input" type="number" id="${esc(id)}" ${common}
      data-vtype="num" data-ntype="${type}" ${attrs.join(' ')} value="${esc(value == null ? '' : value)}">` };
  }
  if (type === 'select') {
    const options = Array.isArray(spec.options) ? spec.options : [];
    const known = options.some((o) => o.value === value);
    const extra = known ? '' : `<option value="${esc(value)}" selected>${esc(value)}（当前值）</option>`;
    const body = options.map((o) => `<option value="${esc(o.value)}" ${o.value === value ? 'selected' : ''}>${esc(o.label || o.value)}</option>`).join('');
    return { hasId: true, html: `<select class="ba-input" id="${esc(id)}" ${common} data-vtype="str">${extra}${body}</select>` };
  }
  if (type === 'text') {
    return { hasId: true, html: `<textarea class="ba-input${path.endsWith('prompt') ? ' prompt' : ''}" id="${esc(id)}" ${common} data-vtype="str">${esc(value)}</textarea>` };
  }
  if (type === 'secret') {
    return { hasId: true, html: `<input class="ba-input" type="password" id="${esc(id)}" ${common} data-vtype="str" autocomplete="off" value="${esc(value)}">` };
  }
  if (type === 'strlist') return { hasId: false, html: strListHTML(path, value) };
  if (type === 'servers') return { hasId: false, html: serversHTML(schema, path, value) };
  if (type === 'group_map') return { hasId: false, html: groupMapHTML(schema, path, value) };
  if (type === 'json') return { hasId: false, html: jsonEditorHTML(path, value) };
  return { hasId: true, html: `<input class="ba-input" type="text" id="${esc(id)}" ${common} data-vtype="str" value="${esc(value)}">` };
}

function fieldRowHTML(schema, path, value, overrideType) {
  const meta = fieldMeta(schema, path);
  const type = overrideType || meta.type || inferFieldType(value);
  const id = `f-${path.replace(/[^\w]+/g, '-')}`;
  const control = controlHTML(schema, path, value, type, id);
  const wide = ['strlist', 'servers', 'group_map', 'json'].includes(type);
  const tag = control.hasId ? 'label' : 'div';
  const forAttr = control.hasId ? ` for="${esc(id)}"` : '';
  const search = `${meta.label} ${meta.hint} ${path}`.toLowerCase();
  return `<div class="field${wide ? ' field-wide' : ''}" data-field="${esc(path)}" data-search="${esc(search)}">
    <${tag} class="field-label"${forAttr}>
      <span class="label-text">${esc(meta.label)}</span>
      ${meta.spec.restart ? '<span class="badge badge-warn" title="修改后需要重启服务才会生效">需重启</span>' : ''}
      <code class="field-key">${esc(path)}</code>
      ${meta.hint ? `<span class="label-hint">${esc(meta.hint)}</span>` : ''}
    </${tag}>
    <div class="field-control">${control.html}</div>
  </div>`;
}

function configEntriesHTML(schema, basePath, obj) {
  return Object.entries(obj || {}).map(([key, value]) => {
    const path = basePath ? `${basePath}.${key}` : key;
    const spec = schema.fields[path] || {};
    if (Array.isArray(value)) return fieldRowHTML(schema, path, value, spec.type || 'json');
    if (value && typeof value === 'object') {
      if (spec.type === 'group_map') return fieldRowHTML(schema, path, value, 'group_map');
      const group = schema.groups[path] || {};
      return `<div class="subgroup">
        <div class="subgroup-title">${esc(group.label || key)}${group.desc ? `<span class="label-hint">${esc(group.desc)}</span>` : ''}</div>
        ${configEntriesHTML(schema, path, value)}
      </div>`;
    }
    return fieldRowHTML(schema, path, value);
  }).join('');
}

function configSectionHTML(schema, section, obj) {
  return `<section class="ba-options-panel config-section" data-section="${esc(section.key)}" role="tabpanel" hidden>
    <div class="ba-option-group">
      <h3 class="ba-option-title">${esc(section.label)}</h3>
      ${section.desc ? `<p class="ba-help section-desc">${esc(section.desc)}</p>` : ''}
      ${configEntriesHTML(schema, section.key, obj)}
    </div>
  </section>`;
}

function renumberServers(root) {
  $$('[data-servers]', root).forEach((box) => {
    $$('[data-server-index]', box).forEach((tag, index) => { tag.textContent = String(index + 1); });
  });
}

function showConfigSection(root, key) {
  configState.section = key;
  $$('.config-nav-item', root).forEach((btn) => {
    btn.setAttribute('aria-selected', btn.dataset.target === key ? 'true' : 'false');
  });
  if (configState.query.trim()) return;
  $$('.config-section', root).forEach((pane) => { pane.hidden = pane.dataset.section !== key; });
}

function applyConfigFilter(root) {
  const query = configState.query.trim().toLowerCase();
  const searching = query !== '';
  let count = 0;
  $$('.config-section', root).forEach((pane) => {
    let visible = 0;
    $$('.field', pane).forEach((field) => {
      const hit = !searching || (field.dataset.search || '').includes(query);
      field.hidden = !hit;
      if (hit) visible += 1;
    });
    $$('.subgroup', pane).forEach((group) => {
      group.hidden = !$$('.field', group).some((field) => !field.hidden);
    });
    pane.hidden = searching ? visible === 0 : pane.dataset.section !== configState.section;
    count += visible;
  });
  const nav = $('#config-nav', root);
  if (nav) nav.hidden = searching;
  const shell = $('.config-options', root);
  if (shell) shell.classList.toggle('is-searching', searching);
  const counter = $('#config-search-count', root);
  if (counter) counter.textContent = searching ? `找到 ${count} 项设置` : '';
}

function setConfigDirty(root, dirty) {
  const badge = $('#config-dirty', root);
  if (badge) badge.hidden = !dirty;
  if (dirty) {
    configState.notice = null;
    const notice = $('#config-notice', root);
    if (notice) notice.innerHTML = '';
  }
}

function toggleServerTransport(row) {
  const select = $('[data-sfield="transport"]', row);
  if (!select) return;
  const stdio = select.value === 'stdio';
  $$('[data-stdio-only]', row).forEach((el) => { el.hidden = !stdio; });
  $$('[data-remote-only]', row).forEach((el) => { el.hidden = stdio; });
}

function readServerRows(box, errors) {
  const servers = [];
  const names = new Set();
  $$('[data-server-row]', box).forEach((row, index) => {
    const order = index + 1;
    const get = (field) => $(`[data-sfield="${field}"]`, row);
    const name = get('name').value.trim();
    if (!name) { errors.push(`第 ${order} 个 MCP 服务器没有填写名称`); return; }
    if (!/^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$/.test(name)) {
      errors.push(`第 ${order} 个 MCP 服务器的名称「${name}」不合法：只能包含字母、数字、下划线、连字符`);
      return;
    }
    if (names.has(name)) { errors.push(`MCP 服务器名称「${name}」重复`); return; }
    names.add(name);

    const rawTimeout = String(get('timeout').value).trim();
    const timeout = Number(rawTimeout);
    if (rawTimeout === '' || !Number.isFinite(timeout)) {
      errors.push(`MCP 服务器「${name}」的超时需要填写数字`);
      return;
    }
    const env = {};
    get('env').value.split('\n').forEach((line) => {
      const text = line.trim();
      if (!text) return;
      const eq = text.indexOf('=');
      if (eq <= 0) {
        errors.push(`MCP 服务器「${name}」的环境变量「${text}」格式应为 KEY=VALUE`);
        return;
      }
      env[text.slice(0, eq).trim()] = text.slice(eq + 1);
    });
    servers.push({
      name,
      enabled: get('enabled').checked,
      transport: get('transport').value,
      command: get('command').value.trim(),
      args: get('args').value.split('\n').map((s) => s.trim()).filter((s) => s !== ''),
      env,
      url: get('url').value.trim(),
      timeout,
    });
  });
  return servers;
}

function collectConfig(root, schema, base) {
  const out = JSON.parse(JSON.stringify(base));
  const errors = [];
  const setPath = (path, value) => {
    const parts = path.split('.');
    let node = out;
    for (let i = 0; i < parts.length - 1; i += 1) node = node ? node[parts[i]] : undefined;
    const key = parts[parts.length - 1];
    if (node && typeof node === 'object' && key in node) node[key] = value;
  };

  $$('[data-path]', root).forEach((input) => {
    const path = input.dataset.path;
    const label = fieldMeta(schema, path).label;
    const vtype = input.dataset.vtype;
    if (vtype === 'bool') { setPath(path, input.checked); return; }
    if (vtype === 'nullbool') { setPath(path, input.value === '' ? null : input.value === 'true'); return; }
    if (vtype === 'num') {
      const raw = String(input.value).trim();
      const num = Number(raw);
      if (raw === '' || !Number.isFinite(num)) { errors.push(`「${label}」需要填写数字`); return; }
      if (input.dataset.ntype === 'int' && !Number.isInteger(num)) { errors.push(`「${label}」必须是整数`); return; }
      setPath(path, num);
      return;
    }
    setPath(path, input.value);
  });

  $$('[data-list]', root).forEach((box) => {
    const path = box.dataset.list;
    const items = $$('[data-list-item]', box).map((el) => el.value.trim());
    if (items.some((item) => item === '')) {
      errors.push(`「${fieldMeta(schema, path).label}」里有空项，请填写或删除`);
      return;
    }
    setPath(path, items);
  });

  $$('[data-json]', root).forEach((box) => {
    const path = box.dataset.json;
    try {
      setPath(path, JSON.parse(box.value));
    } catch (e) {
      errors.push(`「${fieldMeta(schema, path).label}」不是合法的 JSON`);
    }
  });

  $$('[data-servers]', root).forEach((box) => {
    setPath(box.dataset.servers, readServerRows(box, errors));
  });

  return { out, errors };
}

function configNoticeHTML() {
  const notice = configState.notice;
  const body = notice
    ? `<div class="notice notice-${notice.kind}">${icon(notice.kind === 'success' ? 'i-check' : 'i-alert')}
    <span>${esc(notice.text)}</span></div>`
    : '';
  return `<div id="config-notice" class="config-notice">${body}</div>`;
}

function restartNotice(schema, paths) {
  const labels = paths.map((path) => fieldMeta(schema, path).label);
  const head = labels.slice(0, 12).join('、');
  const tail = labels.length > 12 ? ` 等 ${labels.length} 项` : '';
  return { kind: 'warn', text: `已保存，以下设置重启服务后生效：${head}${tail}` };
}

async function renderConfig(view) {
  const load = async () => {
    const [config, schema] = await Promise.all([
      getJSON('/api/config'),
      loadConfigSchema().catch(() => null),
    ]);
    if (!config || typeof config !== 'object') throw new Error('配置数据格式异常');
    const schemaOk = schema !== null;
    const schemaData = schema || emptyConfigSchema();

    const declared = schemaData.sections.filter((s) => s && config[s.key]);
    const declaredKeys = new Set(declared.map((s) => s.key));
    const sections = declared.concat(
      Object.keys(config).filter((key) => !declaredKeys.has(key))
        .map((key) => ({ key, label: key, desc: '' })),
    );
    if (!sections.some((s) => s.key === configState.section)) {
      configState.section = sections.length ? sections[0].key : '';
    }

    view.innerHTML = `
      <div class="config-root${configState.showKeys ? ' show-keys' : ''}" id="config-root">
        <section class="ba-panel panel config-toolbar">
          <header class="panel-head">${icon('i-config', 'panel-icon')}<h3>忆梦配置</h3>
            <div class="head-side">
              <span class="badge badge-warn" id="config-dirty" hidden>有未保存的修改</span>
              <label class="ba-switch"><input type="checkbox" id="config-show-keys" ${configState.showKeys ? 'checked' : ''}><span>显示字段名</span></label>
              <button class="ba-button ba-button--secondary" id="config-reload-btn">${icon('i-refresh')}重新载入</button>
              <button class="ba-button" id="config-save-btn">${icon('i-save')}保存配置</button>
            </div>
          </header>
          <div class="panel-body config-search">
            <input class="ba-input" type="search" id="config-search" placeholder="搜索设置项，例如：端口、记忆、免打扰" aria-label="搜索设置项" value="${esc(configState.query)}">
            <span class="hint" id="config-search-count"></span>
          </div>
          ${schemaOk ? '' : '<div class="panel-body"><div class="error-banner">配置说明加载失败，暂时显示原始字段名。</div></div>'}
          ${configNoticeHTML()}
        </section>
        <div class="ba-options config-options">
          <nav class="ba-options-nav config-nav" id="config-nav" aria-label="配置分组">
            <div class="config-nav-inner" role="tablist" aria-label="配置分组">
              ${sections.map((s) => `<button type="button" role="tab" class="ba-options-tab config-nav-item" data-target="${esc(s.key)}" aria-selected="false">${esc(s.label)}</button>`).join('')}
            </div>
            <svg class="ba-motifs" aria-hidden="true"><use href="ba/icons/navigation.svg#motifs"/></svg>
          </nav>
          <div class="ba-options-pane config-panes">
            ${sections.map((s) => configSectionHTML(schemaData, s, config[s.key])).join('')}
          </div>
        </div>
        <div id="config-error"></div>
      </div>`;

    const root = $('#config-root', view);
    renumberServers(root);
    showConfigSection(root, configState.section);
    applyConfigFilter(root);

    const save = async () => {
      const errorBox = $('#config-error', root);
      const { out, errors } = collectConfig(root, schemaData, config);
      if (errors.length) {
        errorBox.innerHTML = `<div class="inline-error"><ul>${errors.map((e) => `<li>${esc(e)}</li>`).join('')}</ul></div>`;
        toast(`有 ${errors.length} 项设置需要修正`, 'error');
        return;
      }
      errorBox.innerHTML = '';
      const btn = $('#config-save-btn', root);
      btn.disabled = true;
      let resp;
      try {
        resp = await sendJSON('PUT', '/api/config', out);
      } catch (err) {
        errorBox.innerHTML = `<div class="inline-error">${esc(err.message)}</div>`;
        toast(`保存失败：${err.message}`, 'error');
        btn.disabled = false;
        return;
      }
      btn.disabled = false;
      const reloaded = (resp && resp.reloaded) || [];
      const restart = (resp && resp.restart_required) || [];
      setConfigDirty(root, false);
      if (resp && resp.saved === false) {
        configState.notice = { kind: 'error', text: '配置已生效，但写入配置文件失败，请检查磁盘权限后重试。' };
        toast('配置已生效，但写入配置文件失败', 'error');
      } else if (restart.length) {
        configState.notice = restartNotice(schemaData, restart);
        toast(`配置已保存：${reloaded.length} 项即时生效，${restart.length} 项需重启服务`, 'warn');
      } else {
        configState.notice = null;
        toast(`配置已保存，${reloaded.length} 项已即时生效`);
      }
      try {
        await load();
      } catch (err) {
        toast(`配置已保存，但刷新页面失败：${err.message}`, 'warn');
      }
    };

    root.addEventListener('click', (event) => {
      const target = event.target.closest('button');
      if (!target || !root.contains(target)) return;
      if (target.id === 'config-save-btn') { save(); return; }
      if (target.id === 'config-reload-btn') {
        load().catch((err) => toast(`重新载入失败：${err.message}`, 'error'));
        return;
      }
      if (target.dataset.target) { showConfigSection(root, target.dataset.target); return; }
      if (target.hasAttribute('data-list-add')) {
        target.insertAdjacentHTML('beforebegin', strListRowHTML(''));
      } else if (target.hasAttribute('data-list-remove')) {
        target.closest('.list-row').remove();
      } else if (target.hasAttribute('data-server-add')) {
        target.insertAdjacentHTML('beforebegin', serverCardHTML(schemaData, { transport: 'stdio', timeout: 30 }));
        renumberServers(root);
      } else if (target.hasAttribute('data-server-remove')) {
        target.closest('[data-server-row]').remove();
        renumberServers(root);
      } else {
        return;
      }
      setConfigDirty(root, true);
    });

    root.addEventListener('input', (event) => {
      if (event.target.id === 'config-search') {
        configState.query = event.target.value;
        applyConfigFilter(root);
        return;
      }
      setConfigDirty(root, true);
    });

    root.addEventListener('change', (event) => {
      if (event.target.id === 'config-show-keys') {
        configState.showKeys = event.target.checked;
        root.classList.toggle('show-keys', configState.showKeys);
        return;
      }
      if (event.target.dataset && event.target.dataset.sfield === 'transport') {
        toggleServerTransport(event.target.closest('[data-server-row]'));
      }
      setConfigDirty(root, true);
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
    `<button class="ba-button ba-button--sm ${danger ? 'ba-button--white btn-danger' : 'ba-button--secondary'}" data-act="${act}" data-name="${esc(p.name)}">${label}</button>`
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
  return `<article class="ba-panel plugin-card">
    <div class="plugin-top">
      ${icon('i-plugin', 'panel-icon')}
      <span class="plugin-name">${esc(p.name || '未命名插件')}</span>
      <span class="plugin-version">v${esc(p.version || '—')}</span>
      <span class="badge ${p.loaded ? 'badge-on' : 'badge-off'}">${state}</span>
    </div>
    <p class="plugin-desc">${esc(p.description || '暂无描述')}</p>
    <div class="plugin-perms">${perms}</div>
    <div class="plugin-counts">指令 ${counts.commands || 0} · 工具 ${counts.tools || 0} · 钩子 ${counts.hooks || 0} · 定时 ${counts.schedules || 0}</div>
    ${error}
    <div class="plugin-foot">${actions}</div>
  </article>`;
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
      <section class="ba-panel panel">
        <header class="panel-head">${icon('i-plugin', 'panel-icon')}<h3>安装插件</h3></header>
        <div class="panel-body">
          <div class="plugin-install-row">
            <label class="ba-button ba-button--secondary ba-button--sm">选择文件（.zip / .py）
              <input type="file" id="plugin-file" accept=".zip,.py" hidden>
            </label>
            <input class="ba-input plugin-url-input" id="plugin-url" placeholder="或填插件直链 URL（.zip / .py）">
            <button class="ba-button ba-button--sm" id="plugin-inspect">预览权限</button>
          </div>
          <p class="ba-help">插件与主服务同进程运行，装上即拥有它声明的能力，请确认来源可信。</p>
          <div id="plugin-preview"></div>
        </div>
      </section>
      ${list.length === 0
        ? emptyBox('还没有安装任何插件')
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
        <p class="plugin-desc">${esc(manifest.description || '暂无描述')}</p>
        <div class="plugin-perms">${perms}</div>
        <div class="plugin-foot">
          <button class="ba-button ba-button--sm" id="plugin-confirm">确认安装</button>
          <button class="ba-button ba-button--secondary ba-button--sm" id="plugin-cancel">取消</button>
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
  <section class="ba-panel panel">
    <div class="log-tools">
      <button class="ba-button ba-button--secondary ba-button--sm" id="log-refresh-btn">${icon('i-refresh')}刷新</button>
      <label class="ba-switch">
        <input type="checkbox" id="log-auto"><span>自动刷新（10 秒）</span>
      </label>
      <span class="spacer"></span>
      <span class="topbar-hint" id="log-count"></span>
    </div>
    <div id="log-body">${loadingBox('正在加载日志…')}</div>
  </section>`;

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
