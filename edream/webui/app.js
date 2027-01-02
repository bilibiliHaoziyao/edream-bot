/* ============================================================
   慕寒忆梦 · WebUI 管理面板逻辑
   原生 JS：hash 路由 + 五视图渲染 + fetch（相对路径，同源部署）
   API 契约以后端为准，错误统一 {"detail":"..."}
   视觉层：Microsoft Fluent 2 设计令牌与组件（fluent.css），
   模板使用 .fx-button / .fx-card / .fx-input / .fx-tabs 等 Fluent 类名。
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

/* ---------------- 访问令牌 ---------------- */

const TOKEN_STORAGE_KEY = 'edream-webui-token';

function getToken() {
  try { return sessionStorage.getItem(TOKEN_STORAGE_KEY) || ''; } catch (e) { return ''; }
}

function setToken(value) {
  try {
    if (value) sessionStorage.setItem(TOKEN_STORAGE_KEY, value);
    else sessionStorage.removeItem(TOKEN_STORAGE_KEY);
  } catch (e) { /* 隐私模式下 sessionStorage 不可用：令牌只在本次页面内有效 */ }
}

/* 启动器用 #token=xxx 打开内嵌面板：取出令牌后立刻用 replaceState 抹掉，
   免得留在地址栏、历史记录或截图里；其余 hash 内容（路由等）原样保留。
   令牌只走 hash，不放 query（query 会进服务端访问日志）。 */
function absorbHashToken() {
  const hash = location.hash;
  if (!hash || !hash.includes('token=')) return;
  let token = '';
  const kept = hash.slice(1).split('#').map((segment) => {
    const cut = segment.indexOf('?');
    const params = new URLSearchParams(cut >= 0 ? segment.slice(cut + 1) : segment);
    if (!params.has('token')) return segment;
    token = (params.get('token') || '').trim();
    params.delete('token');
    const rest = params.toString();
    return cut >= 0 ? `${segment.slice(0, cut)}${rest ? `?${rest}` : ''}` : rest;
  }).filter((segment) => segment !== '');
  if (token) setToken(token);
  const next = kept.join('#');
  history.replaceState(null, '', `${location.pathname}${location.search}${next ? `#${next}` : ''}`);
}

let tokenPrompting = null;
/* 用户取消或令牌仍然无效：不再自动弹窗，刷新页面可重新输入 */
let tokenPromptBlocked = false;

function openTokenDialog() {
  return new Promise((resolve) => {
    const host = document.querySelector('.fx-theme') || document.body;
    const wrap = document.createElement('div');
    wrap.className = 'token-modal';
    wrap.innerHTML = `<div class="fx-card panel token-modal__box" role="dialog" aria-modal="true" aria-labelledby="token-modal-title">
      <header class="panel-head">${icon('i-alert', 'panel-icon')}<h3 id="token-modal-title">需要访问令牌</h3></header>
      <div class="panel-body">
        <p class="fx-help">后端已启用访问令牌（配置项 webui.token），输入后继续。</p>
        <input class="fx-input" type="password" id="token-modal-input" autocomplete="off" aria-label="访问令牌">
        <div class="token-modal__actions">
          <button type="button" class="fx-button fx-button--secondary" id="token-modal-cancel">取消</button>
          <button type="button" class="fx-button fx-button--primary" id="token-modal-ok">确定</button>
        </div>
      </div>
    </div>`;
    const input = $('#token-modal-input', wrap);
    const close = (value) => {
      document.removeEventListener('keydown', onKey, true);
      wrap.remove();
      resolve(value);
    };
    const onKey = (e) => {
      if (e.key === 'Escape') { e.preventDefault(); close(''); }
      else if (e.key === 'Enter') { e.preventDefault(); close(input.value); }
    };
    $('#token-modal-ok', wrap).addEventListener('click', () => close(input.value));
    $('#token-modal-cancel', wrap).addEventListener('click', () => close(''));
    document.addEventListener('keydown', onKey, true);
    host.appendChild(wrap);
    input.focus();
  });
}

/* 并发请求同时 401 时只弹一次；取消后不再自动弹 */
function askToken() {
  if (tokenPromptBlocked) return Promise.resolve('');
  if (!tokenPrompting) {
    tokenPrompting = openTokenDialog().then((value) => {
      tokenPrompting = null;
      const token = String(value || '').trim();
      if (!token) tokenPromptBlocked = true;
      return token;
    });
  }
  return tokenPrompting;
}

/* ---------------- 请求 ---------------- */

const API_TIMEOUT_MS = 60000;
/* 对话要走 LLM 与多轮工具调用，比普通接口慢得多：单独放宽，前端不能先放弃 */
const CHAT_TIMEOUT_MS = 300000;

function detailText(data) {
  const detail = data && data.detail;
  if (Array.isArray(detail)) {
    /* FastAPI 422 的 detail 是数组：[{loc:[...], msg:"..."}] */
    return detail.map((d) => {
      if (!d || typeof d !== 'object') return String(d);
      const loc = Array.isArray(d.loc) ? d.loc.join('.') : '';
      return `${loc ? `${loc}：` : ''}${d.msg || JSON.stringify(d)}`;
    }).filter(Boolean).join('；');
  }
  if (detail && typeof detail === 'object') return JSON.stringify(detail);
  return detail == null ? '' : String(detail);
}

async function apiFetch(path, opts = {}) {
  const timeoutMs = opts.timeoutMs || API_TIMEOUT_MS;
  const fetchOpts = Object.assign({}, opts);
  delete fetchOpts.timeoutMs;
  const request = async () => {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    const token = getToken();
    const headers = Object.assign({}, fetchOpts.headers || {});
    if (token) headers.Authorization = `Bearer ${token}`;
    try {
      return await fetch(path, Object.assign({}, fetchOpts, { headers, signal: controller.signal }));
    } catch (e) {
      if (e && e.name === 'AbortError') {
        throw new Error(`请求超时：后端在 ${Math.round(timeoutMs / 1000)} 秒内没有响应`);
      }
      throw new Error('网络请求失败：无法连接到忆梦后端服务');
    } finally {
      clearTimeout(timer);
    }
  };

  let res = await request();
  if (res.status === 401) {
    const token = await askToken();
    if (token) {
      setToken(token);
      res = await request();
      if (res.status === 401) tokenPromptBlocked = true;
    }
  }
  let data = null;
  try { data = await res.json(); } catch (e) { /* 非 JSON 响应 */ }
  if (!res.ok) {
    const message = res.status === 401
      ? `${detailText(data) || '未授权'}（刷新页面可重新输入访问令牌）`
      : detailText(data) || `请求失败（HTTP ${res.status}）`;
    const err = new Error(message);
    err.status = res.status;
    throw err;
  }
  return data;
}

const getJSON = (path) => apiFetch(path);

/* 外链只放行 http(s)：插件注册的平台类型可以把 docs_url 写成 javascript:… */
function safeUrl(url) {
  if (typeof url !== 'string' || !url.trim()) return '';
  try {
    const parsed = new URL(url, window.location.href);
    return (parsed.protocol === 'http:' || parsed.protocol === 'https:') ? url : '';
  } catch (e) {
    return '';
  }
}

const sendJSON = (method, path, body, timeoutMs) => apiFetch(path, {
  method,
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body || {}),
  timeoutMs,
});

/* ---------------- Toast ---------------- */

const MAX_TOASTS = 4;

function toast(msg, kind = 'success') {
  const host = $('#toast-host');
  while (host.children.length >= MAX_TOASTS) host.firstElementChild.remove();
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
  return `<div class="state"><span class="fx-spinner" aria-hidden="true"></span><span>${esc(text)}</span></div>`;
}

function errorState(err, retryFn) {
  const retry = retryFn ? `<button class="fx-button fx-button--secondary fx-button--sm" id="retry-btn">重试</button>` : '';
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

/* ---------------- 配置弹窗（可复用） ---------------- */

let activeModal = null;

function closeModal() {
  if (!activeModal) return;
  const modal = activeModal;
  activeModal = null;
  document.removeEventListener('keydown', modal.onKey, true);
  modal.wrap.remove();
  if (modal.onClose) modal.onClose();
}

/* 打开配置弹窗：标题 + 内容 + 关闭；Esc / 点遮罩 / 关闭按钮都能关。
   返回 { wrap, body, setTitle, setHTML, close }，调用方可复用同一个弹窗切换阶段
   （例如「先选预设 → 再填配置」）。 */
function openConfigModal({ title, html = '', size = 'md', onClose = null }) {
  closeModal();
  const host = document.querySelector('.fx-theme') || document.body;
  const wrap = document.createElement('div');
  wrap.className = 'ed-modal';
  wrap.innerHTML = `<div class="fx-card panel ed-modal__box ed-modal__box--${esc(size)}" role="dialog" aria-modal="true" aria-labelledby="ed-modal-title">
    <header class="panel-head">${icon('i-config', 'panel-icon')}<h3 id="ed-modal-title">${esc(title)}</h3>
      <div class="head-side"><button type="button" class="fx-button fx-button--secondary fx-button--sm" data-modal-close aria-label="关闭弹窗">关闭</button></div>
    </header>
    <div class="panel-body ed-modal__body">${html}</div>
  </div>`;
  const body = $('.ed-modal__body', wrap);
  const titleEl = $('#ed-modal-title', wrap);
  const modal = { wrap, body, setTitle };
  modal.onClose = onClose;
  modal.setHTML = (content) => { body.innerHTML = content; body.scrollTop = 0; };
  modal.onKey = (e) => {
    if (e.key === 'Escape') { e.preventDefault(); closeModal(); }
  };
  function setTitle(next) { titleEl.textContent = next; }
  modal.close = closeModal;
  wrap.addEventListener('mousedown', (e) => {
    if (e.target === wrap) closeModal();
  });
  wrap.addEventListener('click', (e) => {
    if (e.target.closest('[data-modal-close]')) closeModal();
  });
  document.addEventListener('keydown', modal.onKey, true);
  host.appendChild(wrap);
  activeModal = modal;
  return modal;
}

/* 必填校验：checks() 返回错误文本数组；有错误时禁用保存并提示，改过字段后实时更新 */
function bindFormGuard(root, checks, saveBtn, errorBox) {
  let touched = false;
  const render = () => {
    const errors = checks();
    if (errorBox) {
      if (errors.length && !touched) {
        errorBox.innerHTML = '<span class="label-hint">填写必填项后才能保存</span>';
      } else {
        errorBox.innerHTML = errors.length
          ? `<div class="inline-error"><ul>${errors.map((item) => `<li>${esc(item)}</li>`).join('')}</ul></div>`
          : '';
      }
    }
    if (saveBtn) saveBtn.disabled = errors.length > 0;
    return errors;
  };
  const onEdit = () => { touched = true; render(); };
  root.addEventListener('input', onEdit);
  root.addEventListener('change', onEdit);
  render();
  return render;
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
  /* 0 与空值一律视同「没有时间」。后端时间戳单位没有统一约定（秒或毫秒），
     这里保留启发式：小于 1e12 当秒乘 1000，否则当毫秒；
     代价是 2001 年之前的毫秒时间戳会被再乘一次 1000。 */
  if (ts == null || ts === '') return '—';
  const n = Number(ts);
  if (n === 0) return '—';
  const d = Number.isFinite(n)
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
    const text = k === 'ts' || k === 'time' ? esc(fmtTs(v)) : esc(v);
    return `<td class="${cls}">${text}</td>`;
  }).join('')}</tr>`).join('');
  return `<div class="table-wrap"><table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
}

/* ---------------- 路由 ---------------- */

const ROUTES = {
  dashboard: { title: '仪表盘', render: renderDashboard },
  chat:      { title: '对话',   render: renderChat },
  settings:  { title: '设置',   render: renderSettings },
  plugins:   { title: '插件',   render: renderPlugins },
  logs:      { title: '日志',   render: renderLogs },
};

/* 设置中心：平台接入 / 模型服务 / 预设 / 管理员 / 下线提醒 / 配置项 */
const SETTINGS_TABS = [
  { key: 'platforms', label: '平台接入', render: renderPlatforms },
  { key: 'models',    label: '模型服务', render: renderModels },
  { key: 'presets',   label: '预设',     render: renderPresets },
  { key: 'memories',  label: '长期记忆', render: renderMemories },
  { key: 'stickers',  label: '表情包',   render: renderStickers },
  { key: 'admins',    label: '管理员',   render: renderAdmins },
  { key: 'alerts',    label: '下线提醒', render: renderAlerts },
  { key: 'config',    label: '配置项',   render: renderConfig },
];
/* 0.4.5 及更早的独立页面：旧 hash 落到设置中心对应的页签 */
const LEGACY_SETTINGS_HASHES = { config: 'config', presets: 'presets', admins: 'admins' };

function parseHash() {
  const parts = (location.hash.replace(/^#\/?/, '') || 'dashboard').split('?')[0].split('/');
  const name = parts[0] || 'dashboard';
  if (LEGACY_SETTINGS_HASHES[name]) return { name: 'settings', tab: LEGACY_SETTINGS_HASHES[name], legacy: true };
  if (name === 'settings') {
    const tab = SETTINGS_TABS.some((item) => item.key === parts[1]) ? parts[1] : SETTINGS_TABS[0].key;
    return { name, tab, legacy: false };
  }
  return { name: ROUTES[name] ? name : 'dashboard', tab: '', legacy: false };
}

let activeTimers = [];
function clearTimers() {
  activeTimers.forEach((stop) => stop());
  activeTimers = [];
}

/* 在途保护：同一任务未返回时不重复发起，避免慢后端下乱序响应互相覆盖 */
function once(fn) {
  let pending = null;
  return (...args) => {
    if (pending) return pending;
    pending = Promise.resolve().then(() => fn(...args)).finally(() => { pending = null; });
    return pending;
  };
}

/* 轮询：页面隐藏时暂停，恢复可见时立即补一次；返回停止函数 */
function startPolling(fn, intervalMs) {
  const tick = () => {
    if (document.hidden) return;
    Promise.resolve().then(fn).catch(() => { /* 轮询失败静默，保留上次数据 */ });
  };
  const timer = setInterval(tick, intervalMs);
  const onVisible = () => { if (!document.hidden) tick(); };
  document.addEventListener('visibilitychange', onVisible);
  return () => { clearInterval(timer); document.removeEventListener('visibilitychange', onVisible); };
}

/* 路由代次：慢响应回来时页面可能已切换，旧渲染不能覆盖新渲染 */
let routeSeq = 0;
let activeRoute = '';
let activeSettingsTab = '';
let configDirty = false;

function route() {
  const { name, tab, legacy } = parseHash();
  const r = ROUTES[name];
  if (legacy) history.replaceState(null, '', `#/settings/${tab}`);
  const leavingConfig = activeRoute === 'settings' && activeSettingsTab === 'config'
    && !(name === 'settings' && tab === 'config');
  if (configDirty && leavingConfig) {
    if (!window.confirm('配置页有未保存的修改，切换页面会丢弃它们。确定继续吗？')) {
      history.replaceState(null, '', `#/${activeRoute}/${activeSettingsTab}`);
      return;
    }
    configDirty = false;
  }
  clearTimers();
  closeModal();
  routeSeq += 1;
  activeRoute = name;
  activeSettingsTab = name === 'settings' ? tab : '';
  $$('#nav a').forEach((a) => {
    if (a.dataset.route === name) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  });
  $('#view-title').textContent = r.title;
  const view = $('#view');
  view.innerHTML = loadingBox();
  window.scrollTo(0, 0);
  Promise.resolve(r.render(view, tab)).catch((e) => {
    if (view.querySelector('.state-error')) return; /* 内层已渲染错误态与重试按钮，外层不再覆盖 */
    view.innerHTML = errorState(e, () => route());
    bindRetry(view, () => route());
  });
}

/* ---------------- 设置中心 ---------------- */

async function renderSettings(view, tabKey) {
  const tab = SETTINGS_TABS.find((item) => item.key === tabKey) || SETTINGS_TABS[0];
  view.innerHTML = `
    <nav class="settings-tabs" aria-label="设置分组">
      ${SETTINGS_TABS.map((item) => `<a class="settings-tab${item.key === tab.key ? ' is-active' : ''}"
        href="#/settings/${item.key}"${item.key === tab.key ? ' aria-current="page"' : ''}>${esc(item.label)}</a>`).join('')}
    </nav>
    <div id="settings-body" class="settings-body"></div>`;
  const body = $('#settings-body', view);
  try {
    await tab.render(body);
  } catch (e) {
    if (body.querySelector('.state-error')) return; /* 内层已渲染错误态与重试按钮 */
    body.innerHTML = errorState(e, () => route());
    bindRetry(body, () => route());
  }
}

/* ---------------- 视图 1：仪表盘 ---------------- */

async function renderDashboard(view) {
  const seq = routeSeq;
  const load = once(async () => {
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
    if (seq !== routeSeq) return; /* 慢响应回来时已切到别的页面：不要覆盖新渲染 */
    view.innerHTML = dashboardHTML(status, dash, relations, proactive);
  });
  try {
    await load();
  } catch (e) {
    if (seq !== routeSeq) return;
    view.innerHTML = errorState(e, load);
    bindRetry(view, load);
    throw e; /* 交给 route() 的兜底捕获；外层见已有错误态就不再覆盖 */
  }
  if (seq !== routeSeq) return; /* 加载期间已切页：旧页面的轮询不能带到新页面上 */
  activeTimers.push(startPolling(load, 10000));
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
  return `<article class="fx-card relation-card">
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
  return `<section class="fx-card panel">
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
  return `<section class="fx-card panel">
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
  <section class="fx-card hero-card">
    <div class="hero-card__content">
      <h3>忆梦正在运行</h3>
      <p>当前人格「${esc(persona)}」 · 已陪伴 ${esc(fmtUptime(status.uptime_s))} · 版本 ${esc(version)}</p>
    </div>
    <a class="fx-button fx-button--primary" href="#/chat">去对话</a>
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
      <section class="fx-card panel">
        <header class="panel-head">${icon('i-activity', 'panel-icon')}<h3>注意力队列</h3>
          <div class="head-side"><span class="badge badge-blue">每 10 秒自动刷新</span></div>
        </header>
        <div class="panel-body flush">${kvTable(queue)}</div>
      </section>
      <section class="fx-card panel">
        <header class="panel-head">${icon('i-dashboard', 'panel-icon')}<h3>适配器状态</h3></header>
        ${adapterRows}
      </section>
    </div>
    <div class="stack">
      <section class="fx-card panel">
        <header class="panel-head">${icon('i-activity', 'panel-icon')}<h3>情绪记录</h3></header>
        ${emotionList}
      </section>
      <section class="fx-card panel">
        <header class="panel-head">${icon('i-database', 'panel-icon')}<h3>记忆统计</h3></header>
        <div class="panel-body">
          <div class="mem-stats">
            <div class="mem-item"><div class="stat-value">${esc(mem.total_count != null ? mem.total_count : '—')}</div><div class="stat-label">记忆总数</div></div>
            <div class="mem-item"><div class="stat-value">${esc(mem.recent_count != null ? mem.recent_count : '—')}</div><div class="stat-label">近期记忆</div></div>
          </div>
        </div>
      </section>
      <section class="fx-card panel">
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
  <section class="fx-card panel chat-panel">
    <div class="chat-toolbar">
      <label class="chat-user" for="chat-user"><span>对话用户</span>
        <input class="fx-input" type="text" id="chat-user" value="${esc(chatUserId)}" placeholder="输入 user_id">
      </label>
      <button class="fx-button fx-button--secondary fx-button--sm" id="chat-history-btn">${icon('i-refresh')}加载历史</button>
    </div>
    <div class="chat-relation" id="chat-relation"><span class="hint">当前关系：加载中…</span></div>
    <div class="chat-box" id="chat-box"></div>
    <div class="chat-inputbar">
      <input class="fx-input" type="text" id="chat-input" placeholder="给忆梦发一条消息…" autocomplete="off">
      <button class="fx-button fx-button--primary" id="chat-send-btn">${icon('i-send')}发送</button>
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

  const bubble = (role, content, ts, tag) => `
    <div class="msg-row ${role === 'user' ? 'user' : 'bot'}">
      <div class="msg">${esc(content)}
        ${ts || tag ? `<span class="msg-meta">${tag ? esc(tag) : ''}${tag && ts ? ' · ' : ''}${ts ? esc(fmtTs(ts)) : ''}</span>` : ''}
      </div>
    </div>`;

  const showEmpty = () => {
    box.innerHTML = emptyBox('暂无会话记录，发送一条消息开始对话');
  };

  /* 历史记录形状兜底：短期会话是 {role,content}，长期记忆是 {text,type,ts} */
  function normalizeHistory(data) {
    const arr = (v) => (Array.isArray(v) ? v : []);
    const short = Array.isArray(data) ? data
      : arr(data && data.short_term).length ? data.short_term
      : arr(data && data.messages).length ? data.messages
      : arr(data && data.conversations).length ? data.conversations
      : arr(data && data.items);
    const long = Array.isArray(data) ? [] : arr(data && data.long_term);
    const toMsg = (it, tag) => {
      if (!it || typeof it !== 'object') return null;
      const role = it.role || it.sender || 'user';
      const isBot = role === 'assistant' || role === 'bot' || role === 'edream' || role === '忆梦';
      const content = it.content || it.text || it.message || '';
      if (!content) return null;
      return { role: tag || isBot ? 'bot' : 'user', content, ts: it.ts || it.time || null, tag };
    };
    return short.map((it) => toMsg(it, ''))
      .concat(long.map((it) => toMsg(it, '长期记忆')))
      .filter(Boolean);
  }

  async function loadHistory() {
    chatUserId = userField.value.trim() || 'user_001';
    loadRelation(chatUserId);
    box.innerHTML = loadingBox('正在加载会话历史…');
    try {
      const data = await getJSON(`/api/conversations?user_id=${encodeURIComponent(chatUserId)}&limit=50`);
      const msgs = normalizeHistory(data);
      box.innerHTML = msgs.length
        ? msgs.map((m) => bubble(m.role, m.content, m.ts, m.tag)).join('')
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
    const historyBtn = $('#chat-history-btn', view);
    sendBtn.disabled = true;
    /* 发送期间重绘 chat-box 会让回复气泡脱离文档，回复静默丢失 */
    historyBtn.disabled = true;
    try {
      const resp = await sendJSON('POST', '/api/chat', { user_id: chatUserId, message: text }, CHAT_TIMEOUT_MS);
      const parts = resp && Array.isArray(resp.messages) && resp.messages.length
        ? resp.messages
        : [resp && resp.reply != null ? resp.reply : '(后端未返回回复内容)'];
      sendingEl.outerHTML = parts.map((part) => bubble('bot', part)).join('');
      loadRelation(chatUserId);
    } catch (e) {
      sendingEl.outerHTML = `<div class="error-banner">${icon('i-alert')}<span>${esc(e.message)}</span></div>`;
    } finally {
      sendBtn.disabled = false;
      historyBtn.disabled = false;
      box.scrollTop = box.scrollHeight;
      input.focus();
    }
  }

  $('#chat-history-btn', view).addEventListener('click', loadHistory);
  $('#chat-send-btn', view).addEventListener('click', send);
  /* 中文输入法组合期按回车只是上屏候选，不发送 */
  input.addEventListener('keydown', (e0) => {
    if (e0.key === 'Enter' && !e0.isComposing && e0.keyCode !== 229) send();
  });

  await loadHistory();
}

/* ---------------- 视图 3：配置 ---------------- */

/* 配置说明来自 config_schema.json：分组顺序、中文标签、控件类型、取值范围、
   是否需重启都在那里声明；这里只负责渲染与回填，字段没登记时退化为原始字段名。 */
const CONFIG_SCHEMA_URL = 'config_schema.json';
const configState = { section: '', query: '', showKeys: false, notice: null };
/* 后端对 type:"secret" 字段只回掩码：原样提交即保留原值，清空即清除 */
const SECRET_MASK = '********';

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
    <input class="fx-input" type="text" data-list-item value="${esc(value == null ? '' : value)}" aria-label="列表项">
    <button type="button" class="fx-button fx-button--secondary fx-button--sm btn-danger" data-list-remove>删除</button>
  </div>`;
}

function strListHTML(path, items) {
  const rows = (Array.isArray(items) ? items : []).map(strListRowHTML).join('');
  return `<div class="list-editor" data-list="${esc(path)}">${rows}
    <button type="button" class="fx-button fx-button--secondary fx-button--sm" data-list-add>添加一项</button>
  </div>`;
}

function jsonEditorHTML(path, value) {
  return `<textarea class="fx-input json" data-json="${esc(path)}" spellcheck="false">${esc(JSON.stringify(value === undefined ? null : value, null, 2))}</textarea>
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
      <label class="fx-switch"><input type="checkbox" data-sfield="enabled" ${server.enabled !== false ? 'checked' : ''}><span>${label('enabled')}</span></label>
      <button type="button" class="fx-button fx-button--secondary fx-button--sm btn-danger" data-server-remove>删除</button>
    </div>
    <div class="server-grid">
      <label class="server-field"><span class="server-label">${label('name')}${hint('name')}</span>
        <input class="fx-input" type="text" data-sfield="name" value="${esc(server.name || '')}"></label>
      <label class="server-field"><span class="server-label">${label('transport')}</span>
        <select class="fx-input" data-sfield="transport">${options}</select></label>
      <label class="server-field"><span class="server-label">${label('timeout')}</span>
        <input class="fx-input" type="number" step="any" min="0" data-sfield="timeout" value="${esc(server.timeout == null ? 30 : server.timeout)}"></label>
      <label class="server-field" data-stdio-only${stdioHidden}><span class="server-label">${label('command')}${hint('command')}</span>
        <input class="fx-input" type="text" data-sfield="command" value="${esc(server.command || '')}"></label>
      <label class="server-field" data-stdio-only${stdioHidden}><span class="server-label">${label('args')}${hint('args')}</span>
        <textarea class="fx-input" data-sfield="args" rows="3">${esc(args)}</textarea></label>
      <label class="server-field" data-stdio-only${stdioHidden}><span class="server-label">${label('env')}${hint('env')}</span>
        <textarea class="fx-input" data-sfield="env" rows="3">${esc(env)}</textarea></label>
      <label class="server-field" data-remote-only${remoteHidden}><span class="server-label">${label('url')}${hint('url')}</span>
        <input class="fx-input" type="text" data-sfield="url" value="${esc(server.url || '')}"></label>
    </div>
  </div>`;
}

function serversHTML(schema, path, servers) {
  const rows = (Array.isArray(servers) ? servers : []).map((s) => serverCardHTML(schema, s || {})).join('');
  return `<div class="servers" data-servers="${esc(path)}">${rows}
    <button type="button" class="fx-button fx-button--secondary fx-button--sm" data-server-add>添加 MCP 服务器</button>
  </div>`;
}

function groupMapHTML(schema, path, groups) {
  const entries = Object.entries(groups || {});
  if (!entries.length) {
    return `<p class="fx-help">暂无逐群配置。如需单独设置某个群，可在配置文件的 [conversation.groups."群号"] 中添加。</p>`;
  }
  return entries.map(([gid, group]) => {
    const cfg = group && typeof group === 'object' ? group : {};
    const base = `${path}.${gid}`;
    return `<div class="subgroup">
      <div class="subgroup-title">群 ${esc(gid)}</div>
      ${fieldRowHTML(schema, `${base}.isolated`, cfg.isolated == null ? null : cfg.isolated, 'nullbool')}
      ${fieldRowHTML(schema, `${base}.context_window`, cfg.context_window, 'int')}
      ${fieldRowHTML(schema, `${base}.observe_enabled`, !!cfg.observe_enabled, 'bool')}
      ${fieldRowHTML(schema, `${base}.observe_retention_hours`, cfg.observe_retention_hours, 'int')}
      ${fieldRowHTML(schema, `${base}.observe_max_buffer`, cfg.observe_max_buffer, 'int')}
      ${fieldRowHTML(schema, `${base}.observe_policy`, cfg.observe_policy || {}, 'json')}
    </div>`;
  }).join('');
}

function controlHTML(schema, path, value, type, id) {
  const spec = schema.fields[path] || {};
  const common = `data-path="${esc(path)}"`;
  if (type === 'bool') {
    return { hasId: true, html: `<span class="fx-switch">
      <input type="checkbox" id="${esc(id)}" ${common} data-vtype="bool" ${value ? 'checked' : ''}>
    </span>` };
  }
  if (type === 'nullbool') {
    return { hasId: true, html: `<select class="fx-input" id="${esc(id)}" ${common} data-vtype="nullbool">
      <option value="" ${value == null ? 'selected' : ''}>跟随默认</option>
      <option value="true" ${value === true ? 'selected' : ''}>本群独立会话</option>
      <option value="false" ${value === false ? 'selected' : ''}>本群不独立</option>
    </select>` };
  }
  if (type === 'int' || type === 'float') {
    const attrs = [`step="${type === 'int' ? '1' : 'any'}"`];
    if (typeof spec.min === 'number') attrs.push(`min="${spec.min}"`);
    if (typeof spec.max === 'number') attrs.push(`max="${spec.max}"`);
    return { hasId: true, html: `<input class="fx-input" type="number" id="${esc(id)}" ${common}
      data-vtype="num" data-ntype="${type}" ${attrs.join(' ')} value="${esc(value == null ? '' : value)}">` };
  }
  if (type === 'select') {
    const options = Array.isArray(spec.options) ? spec.options : [];
    const known = options.some((o) => o.value === value);
    const extra = known ? '' : `<option value="${esc(value)}" selected>${esc(value)}（当前值）</option>`;
    const body = options.map((o) => `<option value="${esc(o.value)}" ${o.value === value ? 'selected' : ''}>${esc(o.label || o.value)}</option>`).join('');
    return { hasId: true, html: `<select class="fx-input" id="${esc(id)}" ${common} data-vtype="str">${extra}${body}</select>` };
  }
  if (type === 'text') {
    return { hasId: true, html: `<textarea class="fx-input${path.endsWith('prompt') ? ' prompt' : ''}" id="${esc(id)}" ${common} data-vtype="str">${esc(value)}</textarea>` };
  }
  if (type === 'secret') {
    /* 已保存的密钥只回掩码：显示成占位符而不是真实值；没动过就原样提交掩码 */
    const masked = value === SECRET_MASK;
    return { hasId: true, html: `<input class="fx-input" type="password" id="${esc(id)}" ${common} data-vtype="str" data-secret="1"${masked ? ' data-masked="1"' : ''} autocomplete="off" value="${esc(masked ? '' : value)}"${masked ? ` placeholder="${SECRET_MASK}"` : ''}>` };
  }
  if (type === 'strlist') return { hasId: false, html: strListHTML(path, value) };
  if (type === 'servers') return { hasId: false, html: serversHTML(schema, path, value) };
  if (type === 'group_map') return { hasId: false, html: groupMapHTML(schema, path, value) };
  if (type === 'json') return { hasId: false, html: jsonEditorHTML(path, value) };
  return { hasId: true, html: `<input class="fx-input" type="text" id="${esc(id)}" ${common} data-vtype="str" value="${esc(value)}">` };
}

/* 预设共管字段的标注：path -> { label, matched, preset_value }，由 /api/presets 提供 */
let presetGoverned = {};

function presetBadgeHTML(path) {
  const info = presetGoverned[path];
  if (!info) return '';
  const presetValue = typeof info.preset_value === 'object' && info.preset_value !== null
    ? JSON.stringify(info.preset_value) : String(info.preset_value);
  return info.matched
    ? `<span class="badge badge-off" title="由当前预设（${esc(info.label)}）接管">预设：${esc(info.label)}</span>`
    : `<span class="badge badge-warn" title="已自定义；当前预设（${esc(info.label)}）的值为 ${esc(presetValue)}">已自定义</span>`;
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
      ${presetBadgeHTML(path)}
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
    if (spec.hidden) return '';  // 由专门页面管理的字段（平台实例 / 模型服务），这里不展示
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
  const resetBtn = section.key === 'persona'
    ? `<div class="panel-body"><button type="button" class="fx-button fx-button--secondary fx-button--sm" id="persona-reset-btn">恢复默认人设</button>
       <button type="button" class="fx-button fx-button--secondary fx-button--sm" id="persona-tune-btn">人设微调</button>
       <span class="label-hint">「恢复默认人设」把「人格设定」恢复为出厂默认文本；「人设微调」按 5–10 条示例生成人设补充</span></div>`
    : section.key === 'tts'
      ? `<div class="panel-body"><button type="button" class="fx-button fx-button--secondary fx-button--sm" id="tts-preview-btn">试听语音</button>
       <span class="label-hint">用当前配置合成一句测试语音，播放确认音色与接口是否可用</span>
       <div id="tts-preview-result"></div></div>`
      : '';
  return `<section class="fx-panel config-section" data-section="${esc(section.key)}" role="tabpanel" hidden>
    <div class="fx-group">
      <h3 class="fx-group-title">${esc(section.label)}</h3>
      ${section.desc ? `<p class="fx-help section-desc">${esc(section.desc)}</p>` : ''}
      ${resetBtn}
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
  configDirty = dirty;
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
    if (input.dataset.secret) {
      /* 没动过的掩码框原样提交掩码（后端保留原值）；改过就提交真实输入，清空即清除 */
      setPath(path, input.dataset.masked === '1' ? SECRET_MASK : input.value);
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

/* 试听 TTS：用当前保存的 tts 配置合成一句测试语音并播放 */
async function previewTts(btn) {
  const box = $('#tts-preview-result');
  if (!box) return;
  btn.disabled = true;
  box.innerHTML = loadingBox('正在合成试听语音…');
  try {
    const resp = await sendJSON('POST', '/api/tts/preview', {}, 120000);
    if (!resp || !resp.audio_b64) {
      box.innerHTML = '<div class="inline-error">没有拿到音频数据</div>';
      return;
    }
    box.innerHTML = `<audio controls src="data:${esc(resp.mime || 'audio/wav')};base64,${esc(resp.audio_b64)}"></audio>
      <span class="label-hint">已合成 ${esc(resp.format || '')}，${esc(resp.bytes || 0)} 字节</span>`;
  } catch (e) {
    box.innerHTML = `<div class="inline-error">${esc(e.message)}</div>`;
  } finally {
    btn.disabled = false;
  }
}

/* 人设微调弹窗：填 5–10 条他人消息 + 期望输出，生成人设补充并追加进「人格设定」 */
function personaTuneFormHTML() {
  const rows = Array.from({ length: 5 }, (_, index) => `<div class="list-row">
    <input class="fx-input" type="text" data-tune-msg aria-label="他人消息第 ${index + 1} 条">
    <button type="button" class="fx-button fx-button--secondary fx-button--sm btn-danger" data-tune-remove>删除</button>
  </div>`).join('');
  return `<form class="adapter-form" id="persona-tune-form" onsubmit="return false">
    <p class="fx-help">填写 5–10 条他人说过的话，再写一句期望忆梦怎么回的（语气 / 用词 / 态度），模型会总结一段人设补充，追加到「人格设定」里。</p>
    <div class="list-editor" data-tune-messages>${rows}
      <button type="button" class="fx-button fx-button--secondary fx-button--sm" data-tune-add>添加一条消息</button>
    </div>
    <label class="field field-wide"><span class="field-label"><span class="label-text">期望输出</span>
      <span class="label-hint">描述你希望忆梦在这类对话里的做法或回复风格</span></span>
      <span class="field-control"><textarea class="fx-input" id="persona-tune-expected" rows="3" placeholder="例如：先接住对方的情绪，再用轻松的语气回应，不要长篇大论"></textarea></span></label>
    <div class="form-row">
      <button type="button" class="fx-button fx-button--secondary" id="persona-tune-cancel">取消</button>
      <button type="button" class="fx-button fx-button--primary" id="persona-tune-save">生成并应用</button>
    </div>
    <div id="persona-tune-error"></div>
  </form>`;
}

function openPersonaTune(onDone) {
  const modal = openConfigModal({ title: '人设微调', size: 'md', html: personaTuneFormHTML() });
  const form = $('#persona-tune-form', modal.body);
  const errorBox = $('#persona-tune-error', form);
  const saveBtn = $('#persona-tune-save', form);
  const collectMessages = () => $$('[data-tune-msg]', form)
    .map((input) => input.value.trim()).filter(Boolean);
  const problems = () => {
    const messages = collectMessages();
    const list = [];
    if (messages.length < 5) list.push(`至少填写 5 条他人消息（当前 ${messages.length} 条）`);
    if (messages.length > 10) list.push(`最多填写 10 条他人消息（当前 ${messages.length} 条）`);
    if (!$('#persona-tune-expected', form).value.trim()) list.push('「期望输出」不能为空');
    return list;
  };
  const guard = bindFormGuard(form, problems, saveBtn, errorBox);
  form.addEventListener('click', async (event) => {
    const btn = event.target.closest('button');
    if (!btn) return;
    if (btn.id === 'persona-tune-cancel') { modal.close(); return; }
    if (btn.hasAttribute('data-tune-add')) {
      if ($$('[data-tune-msg]', form).length >= 10) {
        errorBox.innerHTML = '<div class="inline-error">最多填写 10 条他人消息</div>';
        return;
      }
      btn.insertAdjacentHTML('beforebegin', `<div class="list-row">
        <input class="fx-input" type="text" data-tune-msg aria-label="他人消息">
        <button type="button" class="fx-button fx-button--secondary fx-button--sm btn-danger" data-tune-remove>删除</button>
      </div>`);
      guard();
      return;
    }
    if (btn.hasAttribute('data-tune-remove')) {
      const row = btn.closest('.list-row');
      const list = $('[data-tune-messages]', form);
      if (row && list && $$('.list-row', list).length > 5) {
        row.remove();
      } else {
        const input = row ? $('[data-tune-msg]', row) : null;
        if (input) input.value = '';
      }
      guard();
      return;
    }
    if (btn.id === 'persona-tune-save') {
      const errors = problems();
      if (errors.length) {
        errorBox.innerHTML = `<div class="inline-error"><ul>${errors.map((e) => `<li>${esc(e)}</li>`).join('')}</ul></div>`;
        return;
      }
      btn.disabled = true;
      errorBox.innerHTML = '';
      try {
        const resp = await sendJSON('POST', '/api/persona/tune', {
          messages: collectMessages(),
          expected: $('#persona-tune-expected', form).value.trim(),
        }, 180000);
        if (!resp || !resp.suggestion) {
          errorBox.innerHTML = '<div class="inline-error">模型没有给出可用的人设补充，请换个说法再试</div>';
          btn.disabled = false;
          return;
        }
        if (resp.applied) {
          toast(resp.saved === false ? '已应用人设微调，但写入配置文件失败' : '人设微调已应用');
          modal.close();
          if (onDone) await onDone();
        } else {
          errorBox.innerHTML = `<div class="notice notice-warn">${icon('i-alert')}<span>生成的建议未能应用</span></div>`;
          btn.disabled = false;
        }
      } catch (e) {
        errorBox.innerHTML = `<div class="inline-error">${esc(e.message)}</div>`;
        btn.disabled = false;
      }
    }
  });
}

async function renderConfig(view) {
  const load = async () => {
    const [config, schema, presets] = await Promise.all([
      getJSON('/api/config'),
      loadConfigSchema().catch(() => null),
      getJSON('/api/presets').catch(() => null),
    ]);
    // 预设共管字段的标注：哪些字段由当前预设接管、哪些被手动改过
    presetGoverned = {};
    if (presets && presets.current) {
      Object.entries(presets.current).forEach(([path, item]) => {
        presetGoverned[path] = {
          label: presets.active_label,
          matched: Boolean(item.matched),
          preset_value: item.preset_value,
        };
      });
    }
    if (!config || typeof config !== 'object') throw new Error('配置数据格式异常');
    const schemaOk = schema !== null;
    const schemaData = schema || emptyConfigSchema();

    const declared = schemaData.sections.filter((s) => s && config[s.key] && !s.hidden);
    const declaredKeys = new Set(schemaData.sections.filter((s) => s && config[s.key]).map((s) => s.key));
    const sections = declared.concat(
      Object.keys(config).filter((key) => !declaredKeys.has(key))
        .map((key) => ({ key, label: key, desc: '' })),
    );
    if (!sections.some((s) => s.key === configState.section)) {
      configState.section = sections.length ? sections[0].key : '';
    }

    view.innerHTML = `
      <div class="config-root${configState.showKeys ? ' show-keys' : ''}" id="config-root">
        <section class="fx-card panel config-toolbar">
          <header class="panel-head">${icon('i-config', 'panel-icon')}<h3>忆梦配置</h3>
            <div class="head-side">
              <span class="badge badge-warn" id="config-dirty" hidden>有未保存的修改</span>
              <label class="fx-switch"><input type="checkbox" id="config-show-keys" ${configState.showKeys ? 'checked' : ''}><span>显示字段名</span></label>
              <button class="fx-button fx-button--secondary" id="config-reload-btn">${icon('i-refresh')}重新载入</button>
              <button class="fx-button fx-button--primary" id="config-save-btn">${icon('i-save')}保存配置</button>
            </div>
          </header>
          <div class="panel-body config-search">
            <input class="fx-input" type="search" id="config-search" placeholder="搜索设置项，例如：端口、记忆、免打扰" aria-label="搜索设置项" value="${esc(configState.query)}">
            <span class="hint" id="config-search-count"></span>
          </div>
          ${schemaOk ? '' : '<div class="panel-body"><div class="error-banner">配置说明加载失败，暂时显示原始字段名。</div></div>'}
          ${configNoticeHTML()}
        </section>
        <div class="fx-split config-options">
          <nav class="fx-tabs config-nav" id="config-nav" aria-label="配置分组">
            <div class="config-nav-inner" role="tablist" aria-label="配置分组">
              ${sections.map((s) => `<button type="button" role="tab" class="fx-tab config-nav-item" data-target="${esc(s.key)}" aria-selected="false">${esc(s.label)}</button>`).join('')}
            </div>
          </nav>
          <div class="fx-pane config-panes">
            ${sections.map((s) => configSectionHTML(schemaData, s, config[s.key])).join('')}
          </div>
        </div>
        <div id="config-error"></div>
      </div>`;

    const root = $('#config-root', view);
    renumberServers(root);
    showConfigSection(root, configState.section);
    applyConfigFilter(root);
    setConfigDirty(root, false);

    const tablist = $('.config-nav-inner', root);
    if (tablist) {
      /* tablist 的方向键导航：左右键在分组页签之间循环切换 */
      tablist.addEventListener('keydown', (event) => {
        if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
        const tabs = $$('[role="tab"]', tablist);
        const index = tabs.indexOf(document.activeElement);
        if (!tabs.length || index < 0) return;
        event.preventDefault();
        const step = event.key === 'ArrowRight' ? 1 : -1;
        const next = tabs[(index + step + tabs.length) % tabs.length];
        next.focus();
        showConfigSection(root, next.dataset.target);
      });
    }

    const save = async () => {
      const errorBox = $('#config-error', root);
      const { out, errors } = collectConfig(root, schemaData, config);
      if (errors.length) {
        errorBox.innerHTML = `<div class="inline-error"><ul>${errors.map((e) => `<li>${esc(e)}</li>`).join('')}</ul></div>`;
        toast(`有 ${errors.length} 项设置需要修正`, 'error');
        return;
      }
      errorBox.innerHTML = '';
      /* 保存期间禁用整张表单：成功后要全量重渲染，期间的新编辑会被丢弃 */
      const enabled = $$('input, select, textarea, button', root).filter((el) => !el.disabled);
      enabled.forEach((el) => { el.disabled = true; });
      let resp;
      try {
        resp = await sendJSON('PUT', '/api/config', out);
      } catch (err) {
        enabled.forEach((el) => { el.disabled = false; });
        errorBox.innerHTML = `<div class="inline-error">${esc(err.message)}</div>`;
        toast(`保存失败：${err.message}`, 'error');
        return;
      }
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
        enabled.forEach((el) => { el.disabled = false; });
        toast(`配置已保存，但刷新页面失败：${err.message}`, 'warn');
      }
    };

    root.addEventListener('click', (event) => {
      const target = event.target.closest('button');
      if (!target || !root.contains(target)) return;
      if (target.id === 'config-save-btn') { save(); return; }
      if (target.id === 'persona-reset-btn') {
        if (!window.confirm('确定把人格设定恢复为出厂默认文本吗？当前自定义内容会被覆盖。')) return;
        target.disabled = true;
        sendJSON('POST', '/api/persona/reset', {})
          .then((resp) => {
            toast(resp && resp.saved === false ? '已恢复默认人设，但写入配置文件失败' : '已恢复默认人设');
            return load();
          })
          .catch((err) => { target.disabled = false; toast(`恢复默认人设失败：${err.message}`, 'error'); });
        return;
      }
      if (target.id === 'persona-tune-btn') { openPersonaTune(load); return; }
      if (target.id === 'tts-preview-btn') { previewTts(target); return; }
      if (target.id === 'config-reload-btn') {
        if (configDirty && !window.confirm('有未保存的修改，重新载入会丢弃它们。确定继续吗？')) return;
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
      /* 动过掩码框就按真实输入提交（清空即清除），不再原样回传掩码 */
      if (event.target.dataset && event.target.dataset.secret) event.target.dataset.masked = '0';
      setConfigDirty(root, true);
    });

    root.addEventListener('change', (event) => {
      if (event.target.id === 'config-show-keys') {
        configState.showKeys = event.target.checked;
        root.classList.toggle('show-keys', configState.showKeys);
        return;
      }
      if (event.target.id === 'config-search') return; /* 搜索框失焦 / 回车不算修改 */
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

/* ---------------- 设置 · 平台接入（0.4.6 添加式） ---------------- */

function riskNoticeHTML(risk) {
  return risk ? `<div class="notice notice-warn">${icon('i-alert')}<span>${esc(risk)}</span></div>` : '';
}

function adapterStatusBadge(inst) {
  if (!inst.type_available) return '<span class="badge badge-danger">类型不可用</span>';
  if (!inst.enabled) return '<span class="badge badge-off">已停用</span>';
  if (inst.error) return '<span class="badge badge-danger">启动失败</span>';
  if (inst.running && inst.connected === false) return '<span class="badge badge-warn">重连中</span>';
  return inst.running ? '<span class="badge badge-on">运行中</span>' : '<span class="badge badge-warn">未连接</span>';
}

function adapterCardHTML(inst) {
  const callback = inst.callback && inst.callback.url
    ? `<div class="adapter-callback"><span class="label-hint">回调地址 <code>${esc(inst.callback.url)}</code>${inst.callback.note ? `，${esc(inst.callback.note)}` : ''}</span></div>`
    : '';
  return `<article class="fx-card plugin-card">
    <div class="plugin-top">
      ${icon('i-activity', 'panel-icon')}
      <span class="plugin-name">${esc(inst.name)}</span>
      ${adapterStatusBadge(inst)}
    </div>
    <div class="plugin-counts">${esc(inst.type_label)} · 实例 id <code>${esc(inst.id)}</code></div>
    ${inst.detail ? `<div class="hint">${esc(inst.detail)}</div>` : ''}
    ${inst.error ? `<div class="plugin-error">${icon('i-alert')}<span>${esc(inst.error)}</span></div>` : ''}
    ${riskNoticeHTML(inst.risk)}
    ${callback}
    <div class="plugin-foot">
      <button class="fx-button fx-button--secondary fx-button--sm" data-adapter-act="edit" data-id="${esc(inst.id)}"${inst.type_available ? '' : ' disabled'}>编辑</button>
      <button class="fx-button fx-button--secondary fx-button--sm" data-adapter-act="toggle" data-id="${esc(inst.id)}">${inst.enabled ? '停用' : '启用'}</button>
      <button class="fx-button fx-button--secondary fx-button--sm" data-adapter-act="restart" data-id="${esc(inst.id)}">重启</button>
      <button class="fx-button fx-button--secondary fx-button--sm btn-danger" data-adapter-act="delete" data-id="${esc(inst.id)}">删除</button>
    </div>
  </article>`;
}

function adapterTypeCardHTML(type) {
  const docsUrl = safeUrl(type.docs_url);
  return `<article class="fx-card plugin-card">
    <div class="plugin-top">
      ${icon('i-plugin', 'panel-icon')}
      <span class="plugin-name">${esc(type.label)}</span>
      ${type.builtin ? '' : `<span class="badge badge-off">插件：${esc(type.plugin)}</span>`}
    </div>
    <p class="plugin-desc">${esc(type.description || '')}</p>
    ${riskNoticeHTML(type.risk)}
    <div class="plugin-foot">
      <button class="fx-button fx-button--primary fx-button--sm" data-adapter-add="${esc(type.type)}">添加</button>
      ${docsUrl ? `<a class="fx-button fx-button--secondary fx-button--sm" href="${esc(docsUrl)}" target="_blank" rel="noopener noreferrer">接入文档</a>` : ''}
    </div>
  </article>`;
}

/* 按平台类型的字段表生成一个配置控件；已保存的密钥只回掩码，留空不动即保留 */
function adapterFieldHTML(field, value, masked) {
  const id = `af-${field.name}`;
  const hint = field.hint ? `<span class="label-hint">${esc(field.hint)}</span>` : '';
  const required = field.required ? '<span class="badge badge-warn">必填</span>' : '';
  const common = `id="${id}" data-afield="${esc(field.name)}" data-ftype="${esc(field.type)}"`;
  let control;
  if (field.type === 'bool') {
    control = `<span class="fx-switch"><input type="checkbox" ${common}${value ? ' checked' : ''}><span>开启</span></span>`;
  } else if (field.type === 'select') {
    const options = (field.options || []).map((option) => `<option value="${esc(option.value)}"${String(option.value) === String(value) ? ' selected' : ''}>${esc(option.label || option.value)}</option>`).join('');
    control = `<select class="fx-input" ${common}>${options}</select>`;
  } else if (field.type === 'int' || field.type === 'float') {
    control = `<input class="fx-input" type="number" step="${field.type === 'int' ? '1' : 'any'}" ${common} value="${esc(value == null ? '' : value)}">`;
  } else if (field.type === 'text' || field.type === 'strlist') {
    const text = Array.isArray(value) ? value.join('\n') : (value == null ? '' : String(value));
    control = `<textarea class="fx-input" rows="3" ${common}${field.type === 'strlist' ? ' placeholder="每行一个"' : ''}>${esc(text)}</textarea>`;
  } else if (field.type === 'secret') {
    control = `<div class="form-row"><input class="fx-input" type="password" autocomplete="off" ${common} data-masked="${masked ? '1' : '0'}" placeholder="${masked ? '已保存，留空保持不变' : ''}">
      ${masked ? `<button type="button" class="fx-button fx-button--secondary fx-button--sm btn-danger" data-clear-secret="${esc(field.name)}">清除</button>` : ''}</div>`;
  } else {
    control = `<input class="fx-input" type="text" ${common} value="${esc(value == null ? '' : value)}">`;
  }
  return `<div class="field">
    <div class="field-label"><span class="label-text">${esc(field.label)}</span>${required}${hint}</div>
    <div class="field-control">${control}</div>
  </div>`;
}

function adapterFormHTML(type, inst) {
  const config = inst ? (inst.config || {}) : {};
  const fields = (type.fields || []).map((field) => adapterFieldHTML(
    field, config[field.name] == null && field.default != null ? field.default : config[field.name],
    field.type === 'secret' && config[field.name] === SECRET_MASK,
  )).join('');
  return `<div class="adapter-form" id="adapter-form" data-type="${esc(type.type)}"${inst ? ` data-id="${esc(inst.id)}"` : ''}>
    ${type.description ? `<p class="fx-help">${esc(type.description)}</p>` : ''}
    ${riskNoticeHTML(type.risk)}
    ${fields}
    <div class="field">
      <label class="field-label" for="af-name"><span class="label-text">显示名称</span><span class="label-hint">选填；留空用平台类型名</span></label>
      <div class="field-control"><input class="fx-input" type="text" id="af-name" value="${esc(inst ? inst.name : '')}"></div>
    </div>
    ${inst ? '' : `<div class="field">
      <label class="field-label" for="af-id"><span class="label-text">实例 id</span><span class="label-hint">选填；小写字母、数字、下划线、连字符。留空自动生成。它是消息的路由键，添加后不能改</span></label>
      <div class="field-control"><input class="fx-input" type="text" id="af-id" placeholder="${esc(type.type)}"></div>
    </div>`}
    <div class="field">
      <div class="field-label"><span class="label-text">启用</span><span class="label-hint">关闭后保留配置但不启动</span></div>
      <div class="field-control"><span class="fx-switch"><input type="checkbox" id="af-enabled"${!inst || inst.enabled ? ' checked' : ''}><span>保存后立即启动</span></span></div>
    </div>
    <div id="adapter-form-error"></div>
    <div class="plugin-foot">
      <button type="button" class="fx-button fx-button--primary" id="adapter-save">${icon('i-save')}保存</button>
      <button type="button" class="fx-button fx-button--secondary" id="adapter-cancel">取消</button>
    </div>
  </div>`;
}

function readAdapterForm(root, type) {
  const config = {};
  (type.fields || []).forEach((field) => {
    const el = $(`[data-afield="${field.name}"]`, root);
    if (!el) return;
    const raw = el.value;
    if (field.type === 'bool') { config[field.name] = el.checked; return; }
    if (field.type === 'int' || field.type === 'float') {
      const num = Number(raw);
      if (raw.trim() === '') {
        if (field.required) throw new Error(`「${field.label}」不能为空`);
        return; /* 选填数字留空：用平台默认值 */
      }
      if (!Number.isFinite(num) || (field.type === 'int' && !Number.isInteger(num))) {
        throw new Error(`「${field.label}」需要填写${field.type === 'int' ? '整数' : '数字'}`);
      }
      config[field.name] = num;
      return;
    }
    if (field.type === 'strlist') { config[field.name] = raw.split('\n').map((s) => s.trim()).filter(Boolean); return; }
    if (field.type === 'secret') { config[field.name] = el.dataset.masked === '1' ? SECRET_MASK : raw; return; }
    config[field.name] = raw;
  });
  return config;
}

/* 必填校验：空文本 / 未选的必填项 / 非法数字 / 非法实例 id 都拦在保存前 */
function adapterProblems(root, type, inst) {
  const problems = [];
  (type.fields || []).forEach((field) => {
    const el = $(`[data-afield="${field.name}"]`, root);
    if (!el) return;
    if (field.type === 'bool' || field.type === 'select') return;
    const raw = String(el.value == null ? '' : el.value).trim();
    const masked = field.type === 'secret' && el.dataset.masked === '1';
    if (field.type === 'int' || field.type === 'float') {
      if (raw === '') {
        if (field.required) problems.push(`「${field.label}」不能为空`);
        return;
      }
      const num = Number(raw);
      if (!Number.isFinite(num) || (field.type === 'int' && !Number.isInteger(num))) {
        problems.push(`「${field.label}」需要填写${field.type === 'int' ? '整数' : '数字'}`);
      }
      return;
    }
    if (field.required && !masked && raw === '') problems.push(`「${field.label}」不能为空`);
  });
  if (!inst) {
    const id = $('#af-id', root).value.trim();
    if (id && !/^[a-z0-9][a-z0-9_-]{0,31}$/.test(id)) {
      problems.push('实例 id 只能包含小写字母、数字、下划线、连字符，以字母或数字开头，最长 32 位');
    }
  }
  return problems;
}

/* 在当前位置渲染平台配置表单（弹窗里用）：绑定必填校验与保存；返回 { form, modal } */
function mountAdapterForm(type, inst, modal, onSaved) {
  const form = $('#adapter-form', modal.body);
  const errorBox = $('#adapter-form-error', form);
  const saveBtn = $('#adapter-save', form);
  bindFormGuard(form, () => adapterProblems(form, type, inst), saveBtn, errorBox);
  form.addEventListener('input', (event) => {
    const el = event.target;
    if (el.dataset && el.dataset.ftype === 'secret') el.dataset.masked = '0';
  });
  form.addEventListener('click', async (event) => {
    const btn = event.target.closest('button');
    if (!btn) return;
    if (btn.id === 'adapter-cancel') { modal.close(); return; }
    if (btn.dataset.clearSecret) {
      const input = $(`[data-afield="${btn.dataset.clearSecret}"]`, form);
      input.dataset.masked = '0';
      input.value = '';
      input.placeholder = '保存后清空';
      btn.remove();
      return;
    }
    if (btn.id !== 'adapter-save') return;
    const problems = adapterProblems(form, type, inst);
    if (problems.length) {
      errorBox.innerHTML = `<div class="inline-error"><ul>${problems.map((item) => `<li>${esc(item)}</li>`).join('')}</ul></div>`;
      return;
    }
    const payload = {
      type: type.type,
      name: $('#af-name', form).value.trim(),
      enabled: $('#af-enabled', form).checked,
      config: readAdapterForm(form, type),
    };
    if (!inst) {
      const id = $('#af-id', form).value.trim();
      if (id) payload.id = id;
    }
    btn.disabled = true;
    try {
      await sendJSON(inst ? 'PUT' : 'POST', inst ? `/api/adapters/${encodeURIComponent(inst.id)}` : '/api/adapters', payload);
      toast(inst ? `已更新「${payload.name || inst.name}」` : `平台「${payload.name || type.label}」已添加`);
      modal.close();
      await onSaved();
    } catch (e) {
      errorBox.innerHTML = `<div class="inline-error">${esc(e.message)}</div>`;
      btn.disabled = false;
    }
  });
  return form;
}

async function renderPlatforms(view) {
  let data = { types: [], instances: [] };
  const typeOf = (type) => (data.types || []).find((item) => item.type === type);
  const instanceOf = (id) => (data.instances || []).find((item) => item.id === id);
  const showError = (e) => toast(e.message, 'error');

  const load = async () => {
    data = await getJSON('/api/adapters');
    const instances = Array.isArray(data.instances) ? data.instances : [];
    const types = Array.isArray(data.types) ? data.types : [];
    view.innerHTML = `
      <section class="fx-card panel">
        <header class="panel-head">${icon('i-activity', 'panel-icon')}<h3>已添加的平台</h3>
          <div class="head-side">
            <button class="fx-button fx-button--primary fx-button--sm" id="adapters-add-btn">${icon('i-plugin')}添加平台</button>
            <button class="fx-button fx-button--secondary fx-button--sm" id="adapters-refresh">${icon('i-refresh')}刷新</button>
          </div>
        </header>
        <div class="panel-body">
          <p class="fx-help">添加、修改、停用、删除都即时生效，不用重启服务；同一种平台可以添加多个实例。</p>
          ${instances.length ? `<div class="grid-plugins">${instances.map(adapterCardHTML).join('')}</div>` : emptyBox('还没有添加任何平台接入，点右上角「添加平台」开始')}
        </div>
      </section>`;
  };
  const openForm = (type, inst) => {
    if (!type) { toast('该平台类型不可用（插件未加载或已卸载）', 'error'); return; }
    const modal = openConfigModal({
      title: inst ? `编辑「${inst.name}」` : `添加平台「${type.label}」`,
      size: 'md',
      html: adapterFormHTML(type, inst),
    });
    mountAdapterForm(type, inst, modal, load);
  };

  /* 选择平台类型弹窗：列出全部可用类型，选一个进入配置；已有实例的页面也可从这里继续加 */
  const openPicker = () => {
    const types = Array.isArray(data.types) ? data.types : [];
    const modal = openConfigModal({
      title: '选择要添加的平台',
      size: 'lg',
      html: types.length
        ? `<p class="fx-help">选一种平台，接着填写它的配置；填好必填项才能保存。</p>
           <div class="grid-plugins">${types.map(adapterTypeCardHTML).join('')}</div>`
        : emptyBox('没有可添加的平台类型（插件未加载或已卸载）'),
    });
    modal.body.addEventListener('click', (event) => {
      const btn = event.target.closest('[data-adapter-add]');
      if (!btn) return;
      const type = typeOf(btn.dataset.adapterAdd);
      if (!type) return;
      /* 先关掉选择弹窗，再开配置弹窗 */
      modal.close();
      openForm(type, null);
    });
  };

  view.addEventListener('click', async (event) => {
    const btn = event.target.closest('button');
    if (!btn || !view.contains(btn)) return;
    if (btn.id === 'adapters-refresh') { load().catch(showError); return; }
    if (btn.id === 'adapters-add-btn') { openPicker(); return; }
    if (btn.id === 'adapter-cancel') { closeModal(); return; }
    if (btn.id === 'adapter-save') { return; /* 表单在弹窗里，由弹窗自己的监听处理 */ }
    if (btn.dataset.clearSecret) {
      const input = $(`[data-afield="${btn.dataset.clearSecret}"]`, view);
      if (!input) return;
      input.dataset.masked = '0';
      input.value = '';
      input.placeholder = '保存后清空';
      btn.remove();
      return;
    }
    const act = btn.dataset.adapterAct;
    if (!act) return;
    const inst = instanceOf(btn.dataset.id);
    if (!inst) return;
    if (act === 'edit') { openForm(typeOf(inst.type), inst); return; }
    if (act === 'delete' && !window.confirm(`确定删除平台「${inst.name}」？它的配置会一并删除。`)) return;
    btn.disabled = true;
    try {
      const path = `/api/adapters/${encodeURIComponent(inst.id)}`;
      if (act === 'toggle') {
        await sendJSON('PUT', path, { type: inst.type, name: inst.name, enabled: !inst.enabled, config: inst.config });
        toast(inst.enabled ? `已停用「${inst.name}」` : `已启用「${inst.name}」`);
      } else if (act === 'restart') {
        await sendJSON('POST', `${path}/restart`);
        toast(`已重启「${inst.name}」`);
      } else if (act === 'delete') {
        await sendJSON('DELETE', path);
        toast(`已删除「${inst.name}」`);
      }
      await load();
    } catch (e) {
      showError(e);
      btn.disabled = false;
    }
  });

  try {
    await load();
  } catch (e) {
    view.innerHTML = errorState(e, load);
    bindRetry(view, load);
    throw e;
  }
}

/* ---------------- 设置 · 模型服务（0.4.6 添加式） ---------------- */

function providerCardHTML(provider) {
  const isMock = provider.type === 'mock';
  const effort = provider.thinking_effort
    ? `<span class="badge badge-blue">思考：${esc(THINKING_EFFORT_LABELS[provider.thinking_effort] || provider.thinking_effort)}</span>`
    : '';
  return `<article class="fx-card plugin-card${provider.active ? ' preset-card--active' : ''}">
    <div class="plugin-top">
      ${icon('i-database', 'panel-icon')}
      <span class="plugin-name">${esc(provider.name)}</span>
      ${provider.active ? '<span class="badge badge-on">当前服务</span>' : ''}
      ${effort}
    </div>
    <div class="plugin-counts">${isMock ? '离线 Mock' : esc(provider.base_url)} · 模型 <code>${esc(provider.model || '未选')}</code></div>
    <div class="plugin-foot">
      ${provider.active ? '' : `<button class="fx-button fx-button--primary fx-button--sm" data-provider-act="activate" data-id="${esc(provider.id)}">设为当前</button>`}
      <button class="fx-button fx-button--secondary fx-button--sm" data-provider-act="edit" data-id="${esc(provider.id)}">编辑</button>
      ${provider.active ? '' : `<button class="fx-button fx-button--secondary fx-button--sm btn-danger" data-provider-act="delete" data-id="${esc(provider.id)}">删除</button>`}
    </div>
  </article>`;
}

/* DeepSeek 状态卡：当前是高峰还是空闲时段 + 账户余额 */
function deepseekStatusHTML(ds) {
  const badge = ds.peak
    ? '<span class="badge badge-warn">高峰时段</span>'
    : '<span class="badge badge-on">空闲时段</span>';
  const balance = ds.balance
    ? (ds.balance.balances || []).map((b) => `<span class="relation-inline">${esc(b.currency)} 余额 <b>${esc(b.total)}</b>（赠金 ${esc(b.granted)} / 充值 ${esc(b.topped_up)}）</span>`).join(' ')
    : `<span class="hint">${esc(ds.error || '未配置密钥，无法查询余额')}</span>`;
  return `<section class="fx-card panel">
    <header class="panel-head">${icon('i-activity', 'panel-icon')}<h3>DeepSeek 服务状态</h3>
      <div class="head-side">${badge}</div>
    </header>
    <div class="panel-body">
      <p class="fx-help">${esc(ds.window || '')}（周末全天空闲；空闲时段价格为高峰的一半）</p>
      ${balance}
    </div>
  </section>`;
}

const THINKING_EFFORT_LABELS = {
  default: '默认（不发送）',
  off: '关闭',
  low: '低',
  medium: '中',
  high: '高',
  xhigh: '极致',
  custom: '自定义',
};

function thinkingEffortOptionsHTML(current) {
  const options = [['', '跟随全局配置']].concat(Object.entries(THINKING_EFFORT_LABELS));
  return options.map(([value, label]) => `<option value="${esc(value)}" ${value === current ? 'selected' : ''}>${esc(label)}</option>`).join('');
}

function providerPresetCardHTML(preset) {
  const keyUrl = safeUrl(preset.key_url);
  return `<article class="fx-card plugin-card">
    <div class="plugin-top">
      ${icon('i-zap', 'panel-icon')}
      <span class="plugin-name">${esc(preset.label)}</span>
      ${preset.local ? '<span class="badge badge-off">本地</span>' : ''}
      ${preset.models_api ? '' : '<span class="badge badge-warn">模型名手填</span>'}
    </div>
    <p class="plugin-desc">${esc(preset.note || preset.base_url || '选这个预设后只需要填 API Key')}</p>
    <div class="plugin-foot">
      <button class="fx-button fx-button--primary fx-button--sm" data-provider-add="${esc(preset.key)}">添加</button>
      ${keyUrl ? `<a class="fx-button fx-button--secondary fx-button--sm" href="${esc(keyUrl)}" target="_blank" rel="noopener noreferrer">获取密钥</a>` : ''}
    </div>
  </article>`;
}

function providerFormHTML(data, presetKey, provider) {
  const isEdit = !!provider;
  const preset = (data.presets || []).find((item) => item.key === presetKey) || null;
  const type = isEdit ? provider.type : (preset ? preset.type : 'openai_compat');
  const isMock = type === 'mock';
  const masked = isEdit && provider.api_key === SECRET_MASK;
  const models = isEdit ? (provider.models || []) : [];
  const connection = isMock
    ? '<p class="fx-help">离线 Mock：不联网，按固定规则回话，用于演示与自检。</p>'
    : `<div class="field">
      <label class="field-label" for="pf-base-url"><span class="label-text">接口地址</span><span class="badge badge-warn">必填</span><span class="label-hint">OpenAI 兼容接口的根地址，通常以 /v1 结尾</span></label>
      <div class="field-control"><input class="fx-input" type="text" id="pf-base-url" value="${esc(isEdit ? provider.base_url : (preset ? preset.base_url : ''))}" placeholder="https://api.example.com/v1"></div>
    </div>
    <div class="field">
      <label class="field-label" for="pf-api-key"><span class="label-text">API 密钥</span><span class="label-hint">${preset && preset.local ? '本地推理一般留空即可' : '只保存在本机配置文件'}</span></label>
      <div class="field-control"><div class="form-row">
        <input class="fx-input" type="password" id="pf-api-key" autocomplete="off" data-masked="${masked ? '1' : '0'}" placeholder="${masked ? '已保存，留空保持不变' : ''}">
        ${masked ? '<button type="button" class="fx-button fx-button--secondary fx-button--sm btn-danger" id="pf-clear-key">清除</button>' : ''}
      </div></div>
    </div>
    <div class="field">
      <label class="field-label" for="pf-model"><span class="label-text">模型</span><span class="badge badge-warn">必填</span><span class="label-hint">${preset && !preset.models_api ? esc(preset.note || '该服务没有模型列表接口，请手动填写模型名') : '可以先「获取模型列表」，再从下拉里选'}</span></label>
      <div class="field-control"><div class="form-row">
        <input class="fx-input" type="text" id="pf-model" list="pf-models" value="${esc(isEdit ? provider.model : '')}" placeholder="例如 gpt-4o-mini">
        <button type="button" class="fx-button fx-button--secondary fx-button--sm" id="pf-fetch">获取模型列表</button>
      </div><datalist id="pf-models">${models.map((model) => `<option value="${esc(model)}"></option>`).join('')}</datalist></div>
    </div>`;
  return `<div class="adapter-form" id="provider-form" data-preset="${esc(isEdit ? '' : presetKey)}"${isEdit ? ` data-id="${esc(provider.id)}"` : ''}>
    ${preset && preset.note ? `<p class="fx-help">${esc(preset.note)}</p>` : ''}
    ${connection}
    <div class="field">
      <label class="field-label" for="pf-name"><span class="label-text">显示名称</span><span class="label-hint">选填；留空用服务 id</span></label>
      <div class="field-control"><input class="fx-input" type="text" id="pf-name" value="${esc(isEdit ? provider.name : '')}"></div>
    </div>
    ${isEdit ? '' : `<div class="field">
      <label class="field-label" for="pf-id"><span class="label-text">服务 id</span><span class="label-hint">选填；小写字母、数字、下划线、连字符。留空用预设名，添加后不能改</span></label>
      <div class="field-control"><input class="fx-input" type="text" id="pf-id" placeholder="${esc(presetKey || 'llm')}"></div>
    </div>`}
    <div class="field">
      <label class="field-label" for="pf-thinking-effort"><span class="label-text">思考强度</span><span class="label-hint">单独控制本服务的推理强度；「跟随全局配置」用「配置 → 语言模型 → 思考强度」</span></label>
      <div class="field-control"><select class="fx-input" id="pf-thinking-effort">${thinkingEffortOptionsHTML(isEdit ? (provider.thinking_effort || '') : '')}</select></div>
    </div>
    <div class="field">
      <div class="field-label"><span class="label-text">原生联网搜索</span><span class="label-hint">仅支持的服务需要（小米 MiMo / DeepSeek）：由服务端工具直接联网搜索，本地工具不再提供 web_search</span></div>
      <div class="field-control"><span class="fx-switch"><input type="checkbox" id="pf-native-search"${isEdit && provider.native_search ? ' checked' : ''}><span>启用服务端联网搜索</span></span></div>
    </div>
    <div class="field">
      <div class="field-label"><span class="label-text">设为当前服务</span><span class="label-hint">${isEdit ? '当前服务不能在这里取消；先在卡片上切换到其它服务' : '保存后立即生效，不用重启'}</span></div>
      <div class="field-control"><span class="fx-switch"><input type="checkbox" id="pf-activate"${isEdit ? ' disabled' : ' checked'}><span>${isEdit ? '当前服务' : '保存后立即使用'}</span></span></div>
    </div>
    <div id="pf-result"></div>
    <div id="pf-error"></div>
    <div class="plugin-foot">
      ${isMock ? '' : '<button type="button" class="fx-button fx-button--secondary" id="pf-test">测试连接</button>'}
      <button type="button" class="fx-button fx-button--primary" id="pf-save">${icon('i-save')}保存</button>
      <button type="button" class="fx-button fx-button--secondary" id="pf-cancel">取消</button>
    </div>
  </div>`;
}

async function renderModels(view) {
  let data = { presets: [], providers: [] };
  let fetchedModels = [];
  const providerOf = (id) => (data.providers || []).find((item) => item.id === id);
  const presetOf = (key) => (data.presets || []).find((item) => item.key === key);
  const showError = (e) => toast(e.message, 'error');

  const load = async () => {
    data = await getJSON('/api/providers');
    let ds = null;
    if ((data.providers || []).some((p) => p.active && /deepseek/i.test(p.base_url || ''))) {
      ds = await getJSON('/api/providers/deepseek-status').catch(() => null);
    }
    const providers = Array.isArray(data.providers) ? data.providers : [];
    view.innerHTML = `
      ${data.legacy ? `<div class="notice notice-warn">${icon('i-alert')}<span>当前仍在使用旧配置（llm.provider / base_url / api_key / model）。在下面添加第一个模型服务后，它会自动成为当前服务，旧字段跟着当前服务走。</span></div>` : ''}
      ${ds && ds.is_deepseek ? deepseekStatusHTML(ds) : ''}
      <section class="fx-card panel">
        <header class="panel-head">${icon('i-database', 'panel-icon')}<h3>已添加的模型服务</h3>
          <div class="head-side">
            <button class="fx-button fx-button--primary fx-button--sm" id="providers-add-btn">${icon('i-zap')}添加模型服务</button>
            <button class="fx-button fx-button--secondary fx-button--sm" id="providers-refresh">${icon('i-refresh')}刷新</button>
          </div>
        </header>
        <div class="panel-body">
          <p class="fx-help">切换当前服务即时生效，不用重启；决策、情绪、关系、反思等所有组件一起跟着换。</p>
          ${providers.length ? `<div class="grid-plugins">${providers.map(providerCardHTML).join('')}</div>` : emptyBox('还没有添加模型服务，点右上角「添加模型服务」开始')}
        </div>
      </section>`;
  };

  /* 表单当前值；已保存的密钥没动过时仍提交掩码（后端按 id 换回原值） */
  const formValues = (modal) => {
    const form = $('#provider-form', modal.body);
    const isEdit = !!form.dataset.id;
    const preset = presetOf(form.dataset.preset);
    const provider = isEdit ? providerOf(form.dataset.id) : null;
    const type = isEdit ? provider.type : (preset ? preset.type : 'openai_compat');
    const isMock = type === 'mock';
    const keyInput = $('#pf-api-key', form);  // 离线 Mock 没有密钥框
    const masked = !!keyInput && keyInput.dataset.masked === '1';
    return {
      form,
      isEdit,
      provider,
      preset,
      payload: {
        preset: isEdit ? '' : form.dataset.preset,
        type,
        name: $('#pf-name', form).value.trim(),
        base_url: isMock ? '' : $('#pf-base-url', form).value.trim(),
        api_key: isMock || !keyInput ? '' : (masked ? SECRET_MASK : keyInput.value),
        model: isMock ? '' : $('#pf-model', form).value.trim(),
        models: fetchedModels,
        headers: isEdit ? (provider.headers || {}) : (preset ? (preset.headers || {}) : {}),
        native_search: !!($('#pf-native-search', form) || {}).checked,
        thinking_effort: ($('#pf-thinking-effort', form) || {}).value || '',
        activate: isEdit ? false : $('#pf-activate', form).checked,
      },
    };
  };

  const probeBody = (values) => ({
    id: values.isEdit ? values.provider.id : '',
    base_url: values.payload.base_url,
    api_key: values.payload.api_key,
    headers: values.payload.headers,
  });

  /* 必填校验：接口地址 / 模型 / 新服务的 id 规则；已保存的密钥用掩码不算空 */
  const providerProblems = (modal) => {
    const { form, isEdit, preset, payload } = formValues(modal);
    const problems = [];
    if (payload.type !== 'mock') {
      if (!payload.base_url) problems.push('「接口地址」不能为空');
      else if (!/^https?:\/\//i.test(payload.base_url)) problems.push('「接口地址」必须以 http:// 或 https:// 开头');
      if (!payload.model) problems.push('「模型」不能为空');
    }
    if (!isEdit) {
      const id = $('#pf-id', form).value.trim();
      const baseId = id || (payload.preset || '').trim();
      if (baseId && !/^[a-z0-9][a-z0-9_-]{0,31}$/.test(baseId)) {
        problems.push('服务 id 只能包含小写字母、数字、下划线、连字符，以字母或数字开头，最长 32 位');
      }
    }
    return problems;
  };

  const fetchModels = async (btn, modal) => {
    const values = formValues(modal);
    const result = $('#pf-result', values.form);
    if (!values.payload.base_url) { result.innerHTML = '<div class="inline-error">请先填写接口地址</div>'; return; }
    btn.disabled = true;
    try {
      const resp = await sendJSON('POST', '/api/providers/probe', probeBody(values));
      fetchedModels = Array.isArray(resp.models) ? resp.models : [];
      $('#pf-models', values.form).innerHTML = fetchedModels.map((model) => `<option value="${esc(model)}"></option>`).join('');
      result.innerHTML = `<div class="notice notice-success">${icon('i-check')}<span>已获取 ${fetchedModels.length} 个模型${fetchedModels.length ? '，在「模型」下拉里选择' : ''}</span></div>`;
    } catch (e) {
      result.innerHTML = `<div class="inline-error">${esc(e.message)}</div>`;
    }
    btn.disabled = false;
  };

  const test = async (btn, modal) => {
    const values = formValues(modal);
    const result = $('#pf-result', values.form);
    if (!values.payload.base_url || !values.payload.model) { result.innerHTML = '<div class="inline-error">接口地址与模型名都要填</div>'; return; }
    btn.disabled = true;
    result.innerHTML = loadingBox('正在测试连接…');
    try {
      const resp = await sendJSON('POST', '/api/providers/test', Object.assign(probeBody(values), { model: values.payload.model }));
      result.innerHTML = resp.ok
        ? `<div class="notice notice-success">${icon('i-check')}<span>连接成功（${esc(resp.latency_ms)} ms）${resp.reply ? `，模型回复：${esc(resp.reply)}` : ''}</span></div>`
        : `<div class="inline-error">连接失败：${esc(resp.error || '未知错误')}</div>`;
    } catch (e) {
      result.innerHTML = `<div class="inline-error">${esc(e.message)}</div>`;
    }
    btn.disabled = false;
  };

  const save = async (btn, modal) => {
    const values = formValues(modal);
    const errorBox = $('#pf-error', values.form);
    const problems = providerProblems(modal);
    if (problems.length) {
      errorBox.innerHTML = `<div class="inline-error"><ul>${problems.map((item) => `<li>${esc(item)}</li>`).join('')}</ul></div>`;
      return;
    }
    if (!values.isEdit) {
      const typedId = $('#pf-id', values.form).value.trim();
      if (typedId) values.payload.id = typedId;
    }
    btn.disabled = true;
    try {
      const path = values.isEdit ? `/api/providers/${encodeURIComponent(values.provider.id)}` : '/api/providers';
      await sendJSON(values.isEdit ? 'PUT' : 'POST', path, values.payload);
      toast(values.isEdit ? `已更新「${values.payload.name || values.provider.name}」` : '模型服务已添加');
      modal.close();
      await load();
    } catch (e) {
      errorBox.innerHTML = `<div class="inline-error">${esc(e.message)}</div>`;
      btn.disabled = false;
    }
  };

  const openForm = (presetKey, provider) => {
    fetchedModels = provider ? (provider.models || []) : [];
    const modal = openConfigModal({
      title: provider ? `编辑「${provider.name}」` : '添加模型服务',
      size: 'md',
      html: providerFormHTML(data, presetKey, provider),
    });
    const form = $('#provider-form', modal.body);
    const errorBox = $('#pf-error', form);
    const guard = bindFormGuard(form, () => providerProblems(modal), $('#pf-save', form), errorBox);
    form.addEventListener('input', (event) => {
      if (event.target.id === 'pf-api-key') event.target.dataset.masked = '0';
    });
    form.addEventListener('click', async (event) => {
      const btn = event.target.closest('button');
      if (!btn) return;
      if (btn.id === 'pf-cancel') { modal.close(); return; }
      if (btn.id === 'pf-clear-key') {
        const input = $('#pf-api-key', form);
        input.dataset.masked = '0';
        input.value = '';
        input.placeholder = '保存后清空';
        btn.remove();
        guard();
        return;
      }
      if (btn.id === 'pf-fetch') { fetchModels(btn, modal); return; }
      if (btn.id === 'pf-test') { test(btn, modal); return; }
      if (btn.id === 'pf-save') { save(btn, modal); return; }
    });
    guard();
  };

  /* 选择预设弹窗（步骤一）：选好后进入配置表单（步骤二） */
  const openPicker = () => {
    const presets = Array.isArray(data.presets) ? data.presets : [];
    const modal = openConfigModal({
      title: '选择模型服务预设',
      size: 'lg',
      html: presets.length
        ? `<p class="fx-help">选一个预设，接口地址会自动填好，你只需要补密钥与模型名。</p>
           <div class="grid-plugins">${presets.map(providerPresetCardHTML).join('')}</div>`
        : emptyBox('没有可用的模型服务预设'),
    });
    modal.body.addEventListener('click', (event) => {
      const btn = event.target.closest('[data-provider-add]');
      if (!btn) return;
      /* 预设卡片里的「获取密钥」是外链，不是 button，不会走到这里 */
      modal.close();
      openForm(btn.dataset.providerAdd, null);
    });
  };

  view.addEventListener('click', async (event) => {
    const btn = event.target.closest('button');
    if (!btn || !view.contains(btn)) return;
    if (btn.id === 'providers-refresh') { load().catch(showError); return; }
    if (btn.id === 'providers-add-btn') { openPicker(); return; }
    const act = btn.dataset.providerAct;
    if (!act) return;
    const provider = providerOf(btn.dataset.id);
    if (!provider) return;
    if (act === 'edit') { openForm('', provider); return; }
    if (act === 'delete' && !window.confirm(`确定删除模型服务「${provider.name}」？`)) return;
    btn.disabled = true;
    try {
      if (act === 'activate') {
        await sendJSON('POST', '/api/providers/active', { id: provider.id });
        toast(`当前服务已切换为「${provider.name}」`);
      } else if (act === 'delete') {
        await sendJSON('DELETE', `/api/providers/${encodeURIComponent(provider.id)}`);
        toast(`已删除「${provider.name}」`);
      }
      await load();
    } catch (e) {
      showError(e);
      btn.disabled = false;
    }
  });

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
  const isAstrBot = p.kind === 'astrbot';
  const perms = (p.permissions || []).length
    ? p.permissions.map((x) => `<span class="badge badge-off">${esc(x)}</span>`).join(' ')
    : '<span class="hint">未声明权限</span>';
  const state = p.loaded ? '已加载' : (p.enabled ? '未加载' : '已停用');
  const error = p.error
    ? `<div class="plugin-error">${icon('i-alert')}<span>${esc(p.error)}</span></div>` : '';
  // 转译层没接的 AstrBot 处理器：如实列出来，别让用户以为它们在跑
  const unsupported = (p.unsupported || []).length
    ? `<div class="plugin-error">${icon('i-alert')}<span>未转译的处理器：${esc(p.unsupported.join('、'))}</span></div>` : '';
  const actionBtn = (act, label, danger) => (
    `<button class="fx-button fx-button--sm ${danger ? 'fx-button--secondary btn-danger' : 'fx-button--secondary'}" data-act="${act}" data-name="${esc(p.name)}">${label}</button>`
  );
  // 更新类按钮只在「有更新地址」或「有备份」时出现，避免点了才报错；
  // AstrBot 插件的 repo 是仓库主页而不是发布清单，在线更新一定失败，所以不显示
  const hasSource = !isAstrBot && Boolean(p.update_url || p.source_url);
  const rollbackButton = (p.backups || []).length ? actionBtn('rollback', '回滚') : '';
  const updateButtons = [
    hasSource ? actionBtn('check-update', '检查更新') : '',
    hasSource ? actionBtn('update', '更新') : '',
    rollbackButton,
  ].join('');
  const updateHint = (!p.builtin && !hasSource)
    ? (isAstrBot
      ? '<span class="hint">AstrBot 插件暂不支持在线更新，重新安装即可</span>'
      : '<span class="hint">未配置更新地址（plugin.toml 的 update_url 或从 URL 安装）</span>')
    : '';
  const actions = p.builtin
    ? '<span class="hint">内置插件，随服务启动</span>'
    : `${Object.keys(PLUGIN_ACTIONS).map((act) => actionBtn(act, PLUGIN_ACTION_LABELS[act], act === 'uninstall')).join('')}${updateButtons}${updateHint}`;
  const configFields = (p.config && Array.isArray(p.config.fields)) ? p.config.fields : [];
  const configBtn = configFields.length
    ? `<button class="fx-button fx-button--secondary fx-button--sm" data-plugin-config="${esc(p.name)}">配置（${configFields.length} 项）</button>`
    : '';
  return `<article class="fx-card plugin-card">
    <div class="plugin-top">
      ${icon('i-plugin', 'panel-icon')}
      <span class="plugin-name">${esc(p.name || '未命名插件')}</span>
      <span class="plugin-version">v${esc(p.version || '—')}</span>
      ${isAstrBot ? '<span class="badge badge-off">AstrBot</span>' : ''}
      <span class="badge ${p.loaded ? 'badge-on' : 'badge-off'}">${state}</span>
    </div>
    <p class="plugin-desc">${esc(p.description || '暂无描述')}</p>
    <div class="plugin-perms">${perms}</div>
    <div class="plugin-counts">指令 ${esc(counts.commands || 0)} · 工具 ${esc(counts.tools || 0)} · 钩子 ${esc(counts.hooks || 0)} · 定时 ${esc(counts.schedules || 0)}</div>
    ${error}
    ${unsupported}
    <div class="plugin-foot">${configBtn}${actions}</div>
  </article>`;
}

/* ---------------- 插件配置弹窗（声明式 schema） ---------------- */

function pluginConfigControlHTML(field, value) {
  const key = esc(field.key || '');
  const id = `pcfg-${key}`;
  if (field.type === 'bool') {
    return `<span class="fx-switch"><input type="checkbox" id="${id}" data-pcfg="${key}" ${value ? 'checked' : ''}><span>${esc(field.label || key)}</span></span>`;
  }
  if (field.type === 'select') {
    const options = (field.options || []).map((o) => `<option value="${esc(o.value)}" ${String(o.value) === String(value) ? 'selected' : ''}>${esc(o.label || o.value)}</option>`).join('');
    return `<select class="fx-input" id="${id}" data-pcfg="${key}">${options}</select>`;
  }
  if (field.type === 'text') {
    return `<textarea class="fx-input" id="${id}" data-pcfg="${key}" rows="3">${esc(value == null ? '' : value)}</textarea>`;
  }
  if (field.type === 'int' || field.type === 'float') {
    return `<input class="fx-input" type="number" step="${field.type === 'int' ? '1' : 'any'}" id="${id}" data-pcfg="${key}" value="${esc(value == null ? 0 : value)}">`;
  }
  if (field.type === 'strlist') {
    const text = Array.isArray(value) ? value.join('\n') : String(value == null ? '' : value);
    return `<textarea class="fx-input" id="${id}" data-pcfg="${key}" data-pcfg-type="strlist" rows="3" placeholder="每行一项">${esc(text)}</textarea>`;
  }
  return `<input class="fx-input" type="text" id="${id}" data-pcfg="${key}" value="${esc(value == null ? '' : value)}">`;
}

async function openPluginConfig(name, onDone) {
  let data;
  try {
    data = await getJSON(`/api/plugins/${encodeURIComponent(name)}/config`);
  } catch (e) {
    toast(`读取插件配置失败：${e.message}`, 'error');
    return;
  }
  const fields = Array.isArray(data.fields) ? data.fields : [];
  if (!fields.length) {
    toast('该插件没有声明配置项', 'warn');
    return;
  }
  const values = data.values || {};
  const html = `<form class="adapter-form" id="plugin-config-form" onsubmit="return false">
    <p class="fx-help">插件「${esc(name)}」的配置保存在插件目录的 <code>.data/${esc(name)}/config.json</code>，保存后会自动重载插件。</p>
    ${fields.map((field) => `<div class="field">
      <label class="field-label" for="pcfg-${esc(field.key)}"><span class="label-text">${esc(field.label || field.key)}</span>
        ${field.hint ? `<span class="label-hint">${esc(field.hint)}</span>` : ''}</label>
      <div class="field-control">${pluginConfigControlHTML(field, values[field.key] != null ? values[field.key] : field.default)}</div>
    </div>`).join('')}
    <div id="pcfg-error"></div>
    <div class="plugin-foot">
      <button type="button" class="fx-button fx-button--primary" id="pcfg-save">${icon('i-save')}保存</button>
      <button type="button" class="fx-button fx-button--secondary" id="pcfg-cancel">取消</button>
    </div>
  </form>`;
  const modal = openConfigModal({ title: `配置插件「${name}」`, size: 'md', html });
  const form = $('#plugin-config-form', modal.body);
  const errorBox = $('#pcfg-error', form);
  form.addEventListener('click', async (event) => {
    const btn = event.target.closest('button');
    if (!btn) return;
    if (btn.id === 'pcfg-cancel') { modal.close(); return; }
    if (btn.id !== 'pcfg-save') return;
    const out = {};
    const controls = Array.from(form.querySelectorAll('[data-pcfg]'));
    fields.forEach((field) => {
      const el = controls.find((node) => node.dataset.pcfg === field.key);
      if (!el) return;
      if (field.type === 'bool') out[field.key] = !!el.checked;
      else if (field.type === 'int') out[field.key] = Number.parseInt(el.value || '0', 10) || 0;
      else if (field.type === 'float') out[field.key] = Number.parseFloat(el.value || '0') || 0;
      else if (field.type === 'strlist') out[field.key] = el.value.split('\n').map((x) => x.trim()).filter(Boolean);
      else out[field.key] = el.value;
    });
    btn.disabled = true;
    try {
      await sendJSON('PUT', `/api/plugins/${encodeURIComponent(name)}/config`, { values: out });
      toast(`插件「${name}」配置已保存并重载`);
      modal.close();
      if (onDone) await onDone();
    } catch (e) {
      errorBox.innerHTML = `<div class="inline-error">${esc(e.message)}</div>`;
      btn.disabled = false;
    }
  });
}

const MAX_UPLOAD_BYTES = 32 * 1024 * 1024;

function readFileAsBase64(file) {
  /* 超过后端请求体上限的文件直接拒绝，不必先读进内存再等 413 */
  if (file.size > MAX_UPLOAD_BYTES) {
    return Promise.reject(new Error(`文件超过 32MB 上限（当前 ${(file.size / 1048576).toFixed(1)}MB），请换一个小一点的文件`));
  }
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
    const nativeList = list.filter((item) => item.kind !== 'astrbot');
    const astrbotList = list.filter((item) => item.kind === 'astrbot');
    const pluginSection = (title, hint, group, emptyText) => `
      <section class="fx-card panel">
        <header class="panel-head">${icon('i-plugin', 'panel-icon')}<h3>${title}</h3></header>
        <div class="panel-body">
          <p class="fx-help">${hint}</p>
          ${group.length === 0
            ? emptyBox(emptyText)
            : `<div class="grid-plugins">${group.map(pluginCardHTML).join('')}</div>`}
        </div>
      </section>`;
    view.innerHTML = `
      <section class="fx-card panel">
        <header class="panel-head">${icon('i-plugin', 'panel-icon')}<h3>安装插件</h3></header>
        <div class="panel-body">
          <div class="plugin-install-row">
            <label class="fx-button fx-button--secondary fx-button--sm">选择文件（.zip / .py）
              <input type="file" id="plugin-file" accept=".zip,.py" hidden>
            </label>
            <input class="fx-input plugin-url-input" id="plugin-url" placeholder="或填插件直链 URL（.zip / .py）">
            <button class="fx-button fx-button--primary fx-button--sm" id="plugin-inspect">预览权限</button>
          </div>
          <p class="fx-help">插件与主服务同进程运行，装上即拥有它声明的能力，请确认来源可信。原生包用 plugin.toml 清单；AstrBot 插件用 metadata.yaml，后端会自动识别并经转译层加载。</p>
          <div id="plugin-preview"></div>
        </div>
      </section>
      ${pluginSection('原生插件', '忆梦原生插件：plugin.toml 清单 + setup(ctx) 入口', nativeList, '还没有安装原生插件')}
      ${pluginSection('AstrBot 插件', 'AstrBot 生态插件（metadata.yaml + main.py + Star 子类），经转译层加载；图片 / 语音等富媒体会转成占位符，未转译的处理器会列在卡片上', astrbotList, '还没有安装 AstrBot 插件')}`;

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

    let previewToken = '';
    const clearPreview = () => {
      previewToken = '';
      preview.innerHTML = '';
    };
    fileInput.addEventListener('change', clearPreview);
    urlInput.addEventListener('input', clearPreview);

    const showPreview = (manifest, payload) => {
      const perms = (manifest.permissions || []).length
        ? manifest.permissions.map((x) => `<span class="badge badge-off">${esc(x)}</span>`).join(' ')
        : '<span class="hint">未声明权限</span>';
      preview.innerHTML = `<div class="plugin-preview">
        <div class="plugin-preview-title">${esc(manifest.name)} v${esc(manifest.version || '—')}</div>
        <p class="plugin-desc">${esc(manifest.description || '暂无描述')}</p>
        <div class="plugin-perms">${perms}</div>
        <div class="plugin-foot">
          <button class="fx-button fx-button--primary fx-button--sm" id="plugin-confirm">确认安装</button>
          <button class="fx-button fx-button--secondary fx-button--sm" id="plugin-cancel">取消</button>
        </div>
      </div>`;
      const confirmBtn = $('#plugin-confirm', preview);
      confirmBtn.addEventListener('click', async () => {
        if (confirmBtn.disabled) return; /* 连点只装一次 */
        confirmBtn.disabled = true;
        try {
          /* install_token：确认时复用预览那份字节，避免远端在两次请求之间换包 */
          const confirmPayload = Object.assign({}, payload, { confirm: true });
          if (previewToken) confirmPayload.install_token = previewToken;
          const resp = await sendJSON('POST', '/api/plugins/install', confirmPayload);
          if (resp.status === 'confirm_required') {
            /* 预览令牌过期 / 被挤出缓存，或远端换了包：必须让用户重新确认这份新的权限声明，
               不能当成「已安装」 */
            previewToken = resp.install_token || '';
            showPreview(resp.manifest, payload);
            toast('插件包与刚才预览的不一致，请重新确认权限后再安装', 'error');
            return;
          }
          toast(`已安装 ${manifest.name}`);
          await load();
        } catch (e) {
          toast(`安装失败：${e.message}`, 'error');
          confirmBtn.disabled = false;
        }
      });
      $('#plugin-cancel', preview).addEventListener('click', clearPreview);
    };

    $('#plugin-inspect', view).addEventListener('click', async () => {
      try {
        const payload = await currentPayload();
        const resp = await sendJSON('POST', '/api/plugins/inspect', payload);
        previewToken = resp.install_token || '';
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

    $$('[data-plugin-config]', view).forEach((btn) => {
      btn.addEventListener('click', () => openPluginConfig(btn.dataset.pluginConfig, load));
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

/* ---------------- 视图 5：预设 ---------------- */

const PRESET_TOKEN_TEXT = { high: '词元消耗：高', medium: '词元消耗：中', low: '词元消耗：低' };

function presetValueText(value) {
  if (value === true) return '开';
  if (value === false) return '关';
  if (value === null || value === undefined) return '—';
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}

async function renderPresets(view) {
  const data = await getJSON('/api/presets');
  const modes = Array.isArray(data.modes) ? data.modes : [];
  const current = data.current || {};
  const paths = Object.keys(current);

  const diffCount = (mode) => paths.filter((path) => {
    const item = current[path];
    return !item || JSON.stringify(item.value) !== JSON.stringify(mode.fields[path]);
  }).length;

  const cards = modes.map((mode) => {
    const active = mode.key === data.active;
    const diffs = diffCount(mode);
    const tokenText = PRESET_TOKEN_TEXT[mode.token_level] || '';
    const button = active
      ? `<button class="fx-button fx-button--secondary fx-button--sm" data-preset="${esc(mode.key)}" data-label="${esc(mode.label)}" data-diffs="${diffs}">${diffs ? `对齐到本预设（${diffs} 项不同）` : '重新应用本预设'}</button>`
      : `<button class="fx-button fx-button--primary fx-button--sm" data-preset="${esc(mode.key)}" data-label="${esc(mode.label)}" data-diffs="${diffs}">切换到此预设（会改 ${diffs} 项）</button>`;
    return `<article class="fx-card plugin-card${active ? ' preset-card--active' : ''}">
      <div class="plugin-top">
        ${icon('i-zap', 'panel-icon')}
        <span class="plugin-name">${esc(mode.label)}</span>
        <span class="badge ${active ? 'badge-on' : 'badge-off'}">${active ? '当前预设' : '可切换'}</span>
        <span class="badge badge-blue">${esc(tokenText)}</span>
      </div>
      <p class="plugin-desc">${esc(mode.desc)}</p>
      <ul class="preset-highlights">${(mode.highlights || []).map((line) => `<li>${esc(line)}</li>`).join('')}</ul>
      <div class="plugin-foot">${button}</div>
    </article>`;
  }).join('');

  const rows = paths.map((path) => {
    const item = current[path];
    return `<tr>
      <td><code class="field-key">${esc(path)}</code></td>
      <td>${esc(presetValueText(item.value))}</td>
      <td>${esc(presetValueText(item.preset_value))}</td>
      <td>${item.matched ? '<span class="badge badge-on">与预设一致</span>' : '<span class="badge badge-warn">已自定义</span>'}</td>
    </tr>`;
  }).join('');

  view.innerHTML = `
    <section class="fx-card panel">
      <header class="panel-head">${icon('i-zap', 'panel-icon')}<h3>预设</h3></header>
      <div class="panel-body">
        <p class="fx-help">预设把「功能开多少」打包成三种模式。切换会<strong>覆盖</strong>该模式对应的 ${paths.length} 个配置字段，之后仍可在「配置」页单独微调；被预设接管的字段在配置页带「预设」标记，手动改过的标「已自定义」。</p>
        <p class="fx-help">当前预设：<strong>${esc(data.active_label)}</strong>${data.customized ? `，有 ${esc(data.customized)} 项与预设不一致` : '，全部字段与预设一致'}。</p>
      </div>
    </section>
    <div class="grid-plugins">${cards}</div>
    <section class="fx-card panel">
      <header class="panel-head">${icon('i-config', 'panel-icon')}<h3>当前预设接管的字段</h3></header>
      <div class="panel-body flush"><div class="table-wrap"><table class="preset-table">
        <thead><tr><th>字段</th><th>当前值</th><th>预设值</th><th>状态</th></tr></thead>
        <tbody>${rows}</tbody>
      </table></div></div>
    </section>`;

  view.querySelectorAll('[data-preset]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      if (btn.disabled) return;
      const mode = btn.dataset.preset;
      const label = btn.dataset.label || mode;
      const diffs = Number(btn.dataset.diffs || 0);
      if (mode !== data.active
        && !window.confirm(`切换到「${label}」会覆盖 ${diffs} 个配置字段，之后可在配置页继续微调。确定切换？`)) return;
      btn.disabled = true;
      try {
        const resp = await sendJSON('POST', '/api/presets', { mode });
        const changed = Array.isArray(resp.changed) ? resp.changed.length : 0;
        const needRestart = Array.isArray(resp.restart_required) ? resp.restart_required.length : 0;
        let msg = `已切换到「${label}」，${changed} 项发生变化`;
        if (needRestart) msg += `；${needRestart} 项需要重启服务才生效`;
        if (resp.saved === false) msg += '；配置落盘失败';
        toast(msg, resp.saved === false ? 'error' : undefined);
        await renderPresets(view);
      } catch (e) {
        toast(`切换失败：${e.message}`, 'error');
        btn.disabled = false;
      }
    });
  });
}

/* ---------------- 设置 · 表情包（阶段七） ---------------- */

async function renderStickers(view) {
  const load = async () => {
    const data = await getJSON('/api/stickers');
    const items = Array.isArray(data.items) ? data.items : [];
    view.innerHTML = `
      <section class="fx-card panel">
        <header class="panel-head">${icon('i-plugin', 'panel-icon')}<h3>表情包</h3>
          <div class="head-side"><span class="badge ${data.enabled ? 'badge-on' : 'badge-off'}">${data.enabled ? '已启用' : '未启用'}</span></div>
        </header>
        <div class="panel-body">
          <p class="fx-help">表情包目录：<code>${esc(data.dir || '')}</code>。文件名即表情名，可用 <code>_</code> / <code>-</code> / 空格分隔触发词（例如 <code>开心_偷笑.png</code>）。模型回复可写 <code>[表情:名字]</code> 点名附带；启用开关与随机概率在「配置项 → 表情包」里改。</p>
          <div class="plugin-install-row">
            <label class="fx-button fx-button--secondary fx-button--sm">上传表情图片
              <input type="file" id="sticker-file" accept=".png,.jpg,.jpeg,.gif,.webp" hidden>
            </label>
            <span class="hint" id="sticker-status"></span>
          </div>
          ${items.length
            ? `<div class="sticker-grid">${items.map((item) => `<article class="sticker-card">
                <div class="sticker-name">${esc(item.name)}</div>
                <div class="sticker-meta">${esc(item.file)} · ${Math.max(1, Math.round((item.size || 0) / 1024))} KB</div>
                <div class="sticker-keywords">${(item.keywords || []).length ? (item.keywords || []).map((k) => `<span class="badge badge-blue">${esc(k)}</span>`).join(' ') : '<span class="hint">无关键词</span>'}</div>
                <div class="plugin-foot"><button type="button" class="fx-button fx-button--secondary fx-button--sm btn-danger" data-sticker-delete="${esc(item.file)}">删除</button></div>
              </article>`).join('')}</div>`
            : emptyBox('还没有表情图片，点上方「上传表情图片」添加')}
        </div>
      </section>`;

    const fileInput = $('#sticker-file', view);
    const status = $('#sticker-status', view);
    fileInput.addEventListener('change', async () => {
      const file = fileInput.files && fileInput.files[0];
      if (!file) return;
      status.textContent = '上传中…';
      try {
        const b64 = await readFileAsBase64(file);
        await sendJSON('POST', '/api/stickers', { filename: file.name, content_b64: b64 });
        toast(`已上传表情「${file.name}」`);
        await load();
      } catch (e) {
        status.textContent = '';
        toast(`上传失败：${e.message}`, 'error');
      }
    });
    view.querySelectorAll('[data-sticker-delete]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const file = btn.dataset.stickerDelete;
        if (!window.confirm(`确定删除表情「${file}」吗？`)) return;
        btn.disabled = true;
        try {
          await sendJSON('DELETE', '/api/stickers', { file });
          toast('表情已删除');
          await load();
        } catch (e) {
          toast(`删除失败：${e.message}`, 'error');
          btn.disabled = false;
        }
      });
    });
  };
  await load();
}

/* ---------------- 设置 · 长期记忆（阶段五） ---------------- */

function memoryItemHTML(item) {
  const chat = item.chat_type === 'group' ? `群 ${esc(item.group_id || '—')}` : '私聊';
  const who = item.sender_name ? `${esc(item.sender_name)}（${esc(item.user_id)}）` : esc(item.user_id || '—');
  return `<tr data-memory-id="${esc(item.id)}">
    <td data-label="id">${esc(item.id)}</td>
    <td class="wrap" data-label="内容">${esc(item.text)}</td>
    <td data-label="归属">${who}</td>
    <td data-label="会话">${chat}</td>
    <td data-label="时间">${esc(fmtTs(item.ts))}</td>
    <td data-label="操作">
      <button type="button" class="fx-button fx-button--secondary fx-button--sm" data-memory-act="edit">编辑</button>
      <button type="button" class="fx-button fx-button--secondary fx-button--sm btn-danger" data-memory-act="delete">删除</button>
    </td>
  </tr>`;
}

function insightsHTML(insights) {
  const items = Array.isArray(insights) ? insights : [];
  if (!items.length) return emptyBox('还没有反思要点：点「立即反思」或等反思任务跑一轮');
  return `<ul class="insight-list">${items.map((text) => `<li>
    <span class="insight-text">${esc(text)}</span>
    <button type="button" class="fx-button fx-button--secondary fx-button--sm btn-danger" data-insight-delete="${esc(text)}">删除</button>
  </li>`).join('')}</ul>`;
}

async function renderMemories(view) {
  const state = { userId: '', q: '', semantic: false, offset: 0, limit: 50 };

  async function load() {
    const params = new URLSearchParams({ limit: String(state.limit), offset: String(state.offset) });
    if (state.userId.trim()) params.set('user_id', state.userId.trim());
    if (state.q.trim()) { params.set('q', state.q.trim()); if (state.semantic) params.set('search', 'true'); }
    let data;
    try {
      data = await getJSON(`/api/memories?${params.toString()}`);
    } catch (e) {
      data = { __error: e };
    }
    const failed = !!(data && data.__error);
    const items = failed ? [] : (Array.isArray(data.items) ? data.items : []);
    state.items = items;
    const total = failed ? 0 : Number(data.total || 0);
    const insights = failed ? [] : (Array.isArray(data.insights) ? data.insights : []);
    const version = failed ? 0 : Number(data.version || 0);
    const from = items.length ? state.offset + 1 : 0;
    const to = state.offset + items.length;
    const pager = `<div class="plugin-foot memory-pager">
      <button type="button" class="fx-button fx-button--secondary fx-button--sm" id="memory-prev" ${state.offset <= 0 ? 'disabled' : ''}>上一页</button>
      <span class="hint">第 ${from}–${to} 条 / 共 ${total} 条</span>
      <button type="button" class="fx-button fx-button--secondary fx-button--sm" id="memory-next" ${to >= total ? 'disabled' : ''}>下一页</button>
    </div>`;
    const body = failed
      ? `<div class="error-banner">${icon('i-alert')}<span>长期记忆加载失败：${esc(data.__error.message || data.__error)}</span></div>`
      : items.length
        ? `<div class="table-wrap memory-table-wrap"><table class="memory-table">
            <thead><tr><th>id</th><th>内容</th><th>归属</th><th>会话</th><th>时间</th><th>操作</th></tr></thead>
            <tbody>${items.map(memoryItemHTML).join('')}</tbody>
          </table></div>${pager}`
        : `${emptyBox(state.q.trim() ? '没有匹配的记忆' : '记忆库还是空的')}${pager}`;

    view.innerHTML = `
      <section class="fx-card panel">
        <header class="panel-head">${icon('i-database', 'panel-icon')}<h3>长期记忆</h3>
          <div class="head-side"><span class="badge badge-blue">记忆库版本 v${esc(version)}</span></div>
        </header>
        <div class="panel-body memory-toolbar">
          <label class="memory-field"><span class="label-text">用户过滤</span>
            <input class="fx-input" type="text" id="memory-user" placeholder="user_id，留空看全部" value="${esc(state.userId)}"></label>
          <label class="memory-field memory-field--grow"><span class="label-text">搜索</span>
            <input class="fx-input" type="text" id="memory-q" placeholder="关键词或语义查询" value="${esc(state.q)}"></label>
          <label class="fx-switch"><input type="checkbox" id="memory-semantic" ${state.semantic ? 'checked' : ''}><span>向量搜索</span></label>
          <button type="button" class="fx-button fx-button--primary" id="memory-search-btn">${icon('i-refresh')}查询</button>
          <button type="button" class="fx-button fx-button--secondary" id="memory-add-btn">新增记忆</button>
          <button type="button" class="fx-button fx-button--secondary" id="memory-reflect-btn">立即反思</button>
        </div>
        <div class="panel-body flush" id="memory-list">${body}</div>
      </section>
      <details class="fx-card panel" id="social-panel">
        <summary class="panel-head">用户关系与共同经历</summary>
        <div class="panel-body">
          <label>群空间 <select id="social-space" disabled></select></label>
          <p class="hint">每类最多显示 100 条有效记录。撤销不会删除原始证据。</p>
          <div id="social-rows" aria-live="polite" style="overflow-wrap:anywhere"></div>
        </div>
      </details>
      <section class="fx-card panel">
        <header class="panel-head">${icon('i-activity', 'panel-icon')}<h3>反思要点（常驻注入）</h3>
          <div class="head-side"><span class="hint">这些要点会随记忆库版本变化重新注入 system prompt</span></div>
        </header>
        <div class="panel-body">${insightsHTML(insights)}</div>
      </section>`;

    bind();
  }

  function bind() {
    const panel = $('#social-panel', view);
    const select = $('#social-space', panel);
    const rows = $('#social-rows', panel);
    async function refreshSocial() {
      select.disabled = true;
      rows.textContent = '正在加载记录…';
      try {
        if (!select.options.length) {
          const { spaces } = await getJSON('/api/social');
          for (const s of spaces) {
            select.add(new Option(`${s.adapter_instance_id} · ${s.external_space_id}`, s.space_id));
          }
        }
        if (!select.value) {
          rows.textContent = '暂无已确认的关系或经历。';
          return;
        }
        const space = select.value;
        const data = await getJSON(`/api/social?space_id=${encodeURIComponent(space)}`);
        rows.textContent = '';
        for (const item of [...data.relations, ...data.experiences]) {
          const id = item.relation_id || item.experience_id;
          const line = document.createElement('p');
          line.textContent = item.relation_id
            ? `${item.source_principal_id} → ${item.target_principal_id} · ${item.relation_type} · 证据 ${item.evidence_id} `
            : `${new Date(item.occurred_at * 1000).toLocaleDateString()} · ${item.title} · ${Object.entries(item.participant_evidence).map(([p, e]) => `${p}（证据 ${e}）`).join('、')} `;
          const button = document.createElement('button');
          button.className = 'fx-button fx-button--secondary fx-button--sm';
          button.type = 'button';
          button.textContent = '撤销';
          button.onclick = async () => {
            if (!window.confirm('撤销这条记录？撤销后无法恢复。')) return;
            button.disabled = true;
            try {
              await sendJSON('DELETE', `/api/social/${encodeURIComponent(space)}/${encodeURIComponent(id)}`);
              await refreshSocial();
            } catch (e) {
              button.disabled = false;
              window.alert(e.message);
            }
          };
          line.append(button);
          rows.append(line);
        }
        if (!rows.childElementCount) rows.textContent = '该空间暂无有效记录。';
      } catch (e) {
        rows.textContent = `加载失败：${e.message}`;
      } finally {
        select.disabled = !select.options.length;
      }
    }
    panel.ontoggle = () => { if (panel.open) refreshSocial(); };
    select.onchange = refreshSocial;
    const userInput = $('#memory-user', view);
    const qInput = $('#memory-q', view);
    const search = () => {
      state.userId = userInput ? userInput.value : '';
      state.q = qInput ? qInput.value : '';
      const box = $('#memory-semantic', view);
      state.semantic = !!(box && box.checked);
      state.offset = 0;
      load().catch((e) => toast(`查询失败：${e.message}`, 'error'));
    };
    const searchBtn = $('#memory-search-btn', view);
    if (searchBtn) searchBtn.addEventListener('click', search);
    [userInput, qInput].forEach((el) => {
      if (el) el.addEventListener('keydown', (e) => { if (e.key === 'Enter') search(); });
    });
    const prev = $('#memory-prev', view);
    if (prev) prev.addEventListener('click', () => { state.offset = Math.max(0, state.offset - state.limit); load().catch(showError); });
    const next = $('#memory-next', view);
    if (next) next.addEventListener('click', () => { state.offset += state.limit; load().catch(showError); });
    const addBtn = $('#memory-add-btn', view);
    if (addBtn) addBtn.addEventListener('click', () => openMemoryForm(null, load));
    const reflectBtn = $('#memory-reflect-btn', view);
    if (reflectBtn) {
      reflectBtn.addEventListener('click', async () => {
        reflectBtn.disabled = true;
        try {
          const resp = await sendJSON('POST', '/api/memories/reflect', {}, 180000);
          const count = Array.isArray(resp.insights) ? resp.insights.length : 0;
          toast(count ? `反思完成，新增 ${count} 条要点` : '反思完成，本次没有新要点');
          await load();
        } catch (e) {
          toast(`反思失败：${e.message}`, 'error');
          reflectBtn.disabled = false;
        }
      });
    }
    view.querySelectorAll('[data-memory-act]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const row = btn.closest('[data-memory-id]');
        if (!row) return;
        const id = Number(row.dataset.memoryId);
        const item = state.items.find((it) => it.id === id);
        const act = btn.dataset.memoryAct;
        if (act === 'edit') {
          openMemoryForm(item || { id, text: '' }, load);
          return;
        }
        if (act === 'delete') {
          if (!window.confirm(`确定删除这条记忆吗？\n${item ? item.text : id}`)) return;
          btn.disabled = true;
          try {
            await sendJSON('DELETE', `/api/memories/${id}`);
            toast('记忆已删除');
            await load();
          } catch (e) {
            toast(`删除失败：${e.message}`, 'error');
            btn.disabled = false;
          }
        }
      });
    });
    view.querySelectorAll('[data-insight-delete]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const text = btn.dataset.insightDelete;
        if (!window.confirm(`确定删除这条反思要点吗？\n${text}`)) return;
        btn.disabled = true;
        try {
          await sendJSON('DELETE', '/api/memories/insights', { text });
          toast('要点已删除');
          await load();
        } catch (e) {
          toast(`删除失败：${e.message}`, 'error');
          btn.disabled = false;
        }
      });
    });
  }

  /* 当前列表缓存在 state.items，编辑时按 id 回填 */
  await load();
}

/* 新增 / 编辑记忆弹窗 */
function openMemoryForm(item, onDone) {
  const isEdit = !!(item && item.id);
  const modal = openConfigModal({
    title: isEdit ? `编辑记忆 #${item.id}` : '新增记忆',
    size: 'md',
    html: `<form class="adapter-form" id="memory-form" onsubmit="return false">
      ${isEdit ? '' : `<label class="field field-wide"><span class="field-label"><span class="label-text">归属 user_id</span>
        <span class="label-hint">OneBot 填 QQ 号；记忆按 user_id 归属</span></span>
        <span class="field-control"><input class="fx-input" type="text" id="memory-form-user"></span></label>
        <label class="field field-wide"><span class="field-label"><span class="label-text">昵称（可选）</span></span>
        <span class="field-control"><input class="fx-input" type="text" id="memory-form-name"></span></label>
        <label class="field field-wide"><span class="field-label"><span class="label-text">会话类型</span></span>
        <span class="field-control"><select class="fx-input" id="memory-form-chat">
          <option value="private">私聊</option><option value="group">群聊</option>
        </select></span></label>
        <label class="field field-wide"><span class="field-label"><span class="label-text">群号（群聊时填）</span></span>
        <span class="field-control"><input class="fx-input" type="text" id="memory-form-group"></span></label>`}
      <label class="field field-wide"><span class="field-label"><span class="label-text">记忆内容</span>
        <span class="label-hint">修改后会重新计算向量，检索按新内容生效</span></span>
        <span class="field-control"><textarea class="fx-input" id="memory-form-text" rows="4">${esc(item ? item.text : '')}</textarea></span></label>
      <div class="form-row">
        <button type="button" class="fx-button fx-button--secondary" id="memory-form-cancel">取消</button>
        <button type="button" class="fx-button fx-button--primary" id="memory-form-save">保存</button>
      </div>
      <div id="memory-form-error"></div>
    </form>`,
  });
  const form = $('#memory-form', modal.body);
  const errorBox = $('#memory-form-error', form);
  const saveBtn = $('#memory-form-save', form);
  const problems = () => {
    const list = [];
    if (!$('#memory-form-text', form).value.trim()) list.push('「记忆内容」不能为空');
    if (!isEdit && !$('#memory-form-user', form).value.trim()) list.push('「归属 user_id」不能为空');
    return list;
  };
  const guard = bindFormGuard(form, problems, saveBtn, errorBox);
  form.addEventListener('click', async (event) => {
    const btn = event.target.closest('button');
    if (!btn) return;
    if (btn.id === 'memory-form-cancel') { modal.close(); return; }
    if (btn.id === 'memory-form-save') {
      const errors = problems();
      if (errors.length) {
        errorBox.innerHTML = `<div class="inline-error"><ul>${errors.map((e) => `<li>${esc(e)}</li>`).join('')}</ul></div>`;
        return;
      }
      btn.disabled = true;
      errorBox.innerHTML = '';
      try {
        if (isEdit) {
          await sendJSON('PUT', `/api/memories/${item.id}`, { text: $('#memory-form-text', form).value.trim() });
          toast('记忆已更新并重新嵌入');
        } else {
          await sendJSON('POST', '/api/memories', {
            text: $('#memory-form-text', form).value.trim(),
            user_id: $('#memory-form-user', form).value.trim(),
            sender_name: $('#memory-form-name', form).value.trim(),
            chat_type: $('#memory-form-chat', form).value,
            group_id: $('#memory-form-group', form).value.trim(),
          });
          toast('记忆已新增');
        }
        modal.close();
        if (onDone) await onDone();
      } catch (e) {
        errorBox.innerHTML = `<div class="inline-error">${esc(e.message)}</div>`;
        btn.disabled = false;
      }
    }
  });
  guard();
}

/* ---------------- 视图 6：管理员 ---------------- */

/* 文本框内容 -> 用户 id 列表：按行 / 逗号 / 空格切分，去空去重 */
function parseAdminIds(text) {
  const seen = new Set();
  return String(text || '')
    .split(/[\s,，、;；]+/)
    .map((item) => item.trim())
    .filter((item) => item && !seen.has(item) && seen.add(item));
}

async function renderAdmins(view) {
  const data = await getJSON('/api/admins');
  const users = Array.isArray(data.users) ? data.users : [];
  const commands = Array.isArray(data.commands) ? data.commands : [];

  view.innerHTML = `
    <section class="fx-card panel">
      <header class="panel-head">${icon('i-user', 'panel-icon')}<h3>管理员</h3></header>
      <div class="panel-body">
        <p class="fx-help admin-help">管理员可以执行带 🔒 的敏感指令：${commands.map((name) => `<code>/${esc(name)}</code>`).join(' ')}。面板「对话」页与命令行始终是管理员，不用在这里填写。</p>
        <p class="fx-help">用户 id 怎么找：OneBot 接入填 <strong>QQ 号</strong>，QQ 官方机器人填 <strong>openid</strong>。让对方给忆梦发一句 <code>/status</code>，回复里会带上他自己的用户 id。</p>
        <label class="field-label" for="admins-input">
          <span class="label-text">管理员用户 id</span>
          <code class="field-key">admin.users</code>
          <span class="label-hint">每行一个；留空表示没有平台管理员</span>
        </label>
        <textarea class="fx-input" id="admins-input" spellcheck="false" autocomplete="off" placeholder="例如：&#10;10001&#10;10002">${esc(users.join('\n'))}</textarea>
        <div class="plugin-foot admin-foot">
          <button class="fx-button fx-button--primary" id="admins-save-btn">${icon('i-save')}保存</button>
          <button class="fx-button fx-button--secondary" id="admins-reload-btn">${icon('i-refresh')}重新载入</button>
          <span class="topbar-hint" id="admins-count"></span>
        </div>
      </div>
    </section>`;

  const input = $('#admins-input');
  const saveBtn = $('#admins-save-btn');
  const reloadBtn = $('#admins-reload-btn');
  const refreshCount = () => {
    const total = parseAdminIds(input.value).length;
    $('#admins-count').textContent = total ? `当前 ${total} 个管理员` : '当前没有平台管理员';
  };
  refreshCount();
  input.addEventListener('input', refreshCount);

  reloadBtn.addEventListener('click', () => route());

  saveBtn.addEventListener('click', async () => {
    if (saveBtn.disabled) return;
    const next = parseAdminIds(input.value);
    saveBtn.disabled = true;
    try {
      const resp = await sendJSON('PUT', '/api/admins', { users: next });
      if (resp.saved === false) {
        toast('管理员名单已生效，但配置文件落盘失败，重启后会丢失', 'error');
      } else {
        toast(next.length ? `已保存，共 ${next.length} 个管理员` : '已清空管理员名单');
      }
      input.value = (Array.isArray(resp.users) ? resp.users : next).join('\n');
      refreshCount();
    } catch (e) {
      toast(`保存失败：${e.message}`, 'error');
    } finally {
      saveBtn.disabled = false;
    }
  });
}

/* ---------------- 设置 · 下线提醒（0.5.0） ---------------- */

const ALERT_SECURITY_OPTIONS = [
  { value: 'ssl', label: 'SSL 直连（465）' },
  { value: 'starttls', label: 'STARTTLS（587）' },
  { value: 'none', label: '明文（不加密）' },
];

function alertFieldHTML(id, label, key, hint, control) {
  return `<div class="field">
    <label class="field-label" for="${id}"><span class="label-text">${esc(label)}</span><code class="field-key">${esc(key)}</code><span class="label-hint">${esc(hint)}</span></label>
    <div class="field-control">${control}</div>
  </div>`;
}

async function renderAlerts(view) {
  const data = await getJSON('/api/alerts');
  const masked = data.smtp_password === SECRET_MASK;
  const securityOptions = ALERT_SECURITY_OPTIONS.map((option) =>
    `<option value="${esc(option.value)}"${String(data.security) === option.value ? ' selected' : ''}>${esc(option.label)}</option>`).join('');

  view.innerHTML = `
    <section class="fx-card panel">
      <header class="panel-head">${icon('i-alert', 'panel-icon')}<h3>下线提醒</h3></header>
      <div class="panel-body">
        <p class="fx-help">某个平台接入从「可连接」掉成「不可连接」并持续「掉线确认时长」后，会给下面填的管理员邮箱发一封提醒邮件。启动时就没连上的不算掉线；一次掉线只发一封，恢复连接后才会再提醒。保存后立即生效，不用重启。</p>
        <div class="field">
          <div class="field-label"><span class="label-text">启用</span><span class="label-hint">关闭时保留配置，但不发送任何邮件</span></div>
          <div class="field-control"><span class="fx-switch"><input type="checkbox" id="al-enabled"${data.enabled ? ' checked' : ''}><span>平台掉线时邮件通知管理员</span></span></div>
        </div>
        ${alertFieldHTML('al-emails', '管理员邮箱', 'alerts.emails', '收件人，每行一个', `<textarea class="fx-input" id="al-emails" rows="3" spellcheck="false" autocomplete="off" placeholder="例如：&#10;admin@example.com">${esc((data.emails || []).join('\n'))}</textarea>`)}
        ${alertFieldHTML('al-host', '发信服务器', 'alerts.smtp_host', 'SMTP 主机名或 IP', `<input class="fx-input" type="text" id="al-host" autocomplete="off" placeholder="smtp.qq.com" value="${esc(data.smtp_host || '')}">`)}
        ${alertFieldHTML('al-port', '发信端口', 'alerts.smtp_port', 'SSL 一般填 465，STARTTLS 一般填 587', `<input class="fx-input" type="number" step="1" id="al-port" value="${esc(data.smtp_port)}">`)}
        ${alertFieldHTML('al-security', '加密方式', 'alerts.security', '与发信服务器一致；明文只用于本机中继', `<select class="fx-input" id="al-security">${securityOptions}</select>`)}
        ${alertFieldHTML('al-user', '登录用户名', 'alerts.smtp_user', '留空表示发信服务器不需要登录', `<input class="fx-input" type="text" id="al-user" autocomplete="off" value="${esc(data.smtp_user || '')}">`)}
        ${alertFieldHTML('al-password', '登录密码', 'alerts.smtp_password', '邮箱密码或授权码；已保存时留空保持不变，改动后清空即清除', `<input class="fx-input" type="password" id="al-password" autocomplete="off" data-masked="${masked ? '1' : '0'}" placeholder="${masked ? '已保存，留空保持不变' : ''}">`)}
        ${alertFieldHTML('al-from', '发件人地址', 'alerts.from_addr', '留空则用登录用户名作为发件人', `<input class="fx-input" type="text" id="al-from" autocomplete="off" value="${esc(data.from_addr || '')}">`)}
        ${alertFieldHTML('al-timeout', '发信超时（秒）', 'alerts.timeout', '1 ~ 120', `<input class="fx-input" type="number" step="any" id="al-timeout" value="${esc(data.timeout)}">`)}
        ${alertFieldHTML('al-grace', '掉线确认时长（秒）', 'alerts.grace_seconds', '掉线持续这么久才发，防止网络抖动时刷屏', `<input class="fx-input" type="number" step="any" id="al-grace" value="${esc(data.grace_seconds)}">`)}
        <div class="plugin-foot admin-foot">
          <button class="fx-button fx-button--primary" id="al-save-btn">${icon('i-save')}保存</button>
          <button class="fx-button fx-button--secondary" id="al-test-btn">${icon('i-activity')}发送测试邮件</button>
          <button class="fx-button fx-button--secondary" id="al-reload-btn">${icon('i-refresh')}重新载入</button>
          <span class="topbar-hint">测试邮件按已保存的配置发送</span>
        </div>
      </div>
    </section>`;

  const saveBtn = $('#al-save-btn', view);
  const testBtn = $('#al-test-btn', view);
  const password = $('#al-password', view);

  const readNumber = (id, label, integer) => {
    const raw = $(id, view).value.trim();
    const num = Number(raw);
    if (raw === '' || !Number.isFinite(num) || (integer && !Number.isInteger(num))) {
      throw new Error(`「${label}」需要填写${integer ? '整数' : '数字'}`);
    }
    return num;
  };

  const readForm = () => ({
    enabled: $('#al-enabled', view).checked,
    emails: $('#al-emails', view).value.split('\n').map((s) => s.trim()).filter(Boolean),
    smtp_host: $('#al-host', view).value.trim(),
    smtp_port: readNumber('#al-port', '发信端口', true),
    security: $('#al-security', view).value,
    smtp_user: $('#al-user', view).value.trim(),
    /* 掩码没动过就原样回传（保留原密码）；动过之后按真实输入提交，清空即清除 */
    smtp_password: password.dataset.masked === '1' ? SECRET_MASK : password.value,
    from_addr: $('#al-from', view).value.trim(),
    timeout: readNumber('#al-timeout', '发信超时', false),
    grace_seconds: readNumber('#al-grace', '掉线确认时长', false),
  });

  password.addEventListener('input', () => { password.dataset.masked = '0'; });
  $('#al-reload-btn', view).addEventListener('click', () => route());

  saveBtn.addEventListener('click', async () => {
    if (saveBtn.disabled) return;
    let payload;
    try {
      payload = readForm();
    } catch (e) {
      toast(e.message, 'error');
      return;
    }
    saveBtn.disabled = true;
    try {
      const resp = await sendJSON('PUT', '/api/alerts', payload);
      if (resp.saved === false) {
        toast('配置已生效，但配置文件落盘失败，重启后会丢失', 'error');
      } else {
        toast(payload.enabled ? `已保存，掉线时将通知 ${payload.emails.length} 个邮箱` : '已保存（当前未启用）');
      }
      const saved = resp.alerts || {};
      $('#al-emails', view).value = (saved.emails || payload.emails).join('\n');
      const stillMasked = saved.smtp_password === SECRET_MASK;
      password.dataset.masked = stillMasked ? '1' : '0';
      password.value = '';
      password.placeholder = stillMasked ? '已保存，留空保持不变' : '';
    } catch (e) {
      toast(`保存失败：${e.message}`, 'error');
    } finally {
      saveBtn.disabled = false;
    }
  });

  testBtn.addEventListener('click', async () => {
    if (testBtn.disabled) return;
    testBtn.disabled = true;
    try {
      const resp = await sendJSON('POST', '/api/alerts/test', {}, 120000);
      toast(resp.ok ? resp.detail : `发送失败：${resp.detail}`, resp.ok ? 'success' : 'error');
    } catch (e) {
      toast(`发送失败：${e.message}`, 'error');
    } finally {
      testBtn.disabled = false;
    }
  });
}

/* ---------------- 视图 7：日志 ---------------- */

const LOG_LEVEL_CLASS = {
  error: 'badge-danger', critical: 'badge-danger',
  warning: 'badge-warn', warn: 'badge-warn',
  info: 'badge-blue', debug: 'badge-off',
};

async function renderLogs(view) {
  view.innerHTML = `
  <section class="fx-card panel">
    <div class="log-tools">
      <button class="fx-button fx-button--secondary fx-button--sm" id="log-refresh-btn">${icon('i-refresh')}刷新</button>
      <label class="fx-switch">
        <input type="checkbox" id="log-auto"><span>自动刷新（10 秒）</span>
      </label>
      <span class="spacer"></span>
      <span class="topbar-hint" id="log-count"></span>
    </div>
    <div id="log-body">${loadingBox('正在加载日志…')}</div>
  </section>`;

  const body = $('#log-body', view);

  const load = once(async () => {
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
  });

  $('#log-refresh-btn', view).addEventListener('click', load);
  const autoBox = $('#log-auto', view);
  autoBox.addEventListener('change', () => {
    clearTimers();
    if (autoBox.checked) activeTimers.push(startPolling(load, 10000));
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
    /* 401 是令牌问题，不是后端离线 */
    text.textContent = e && e.status === 401 ? '未授权：需要访问令牌' : '后端离线';
  }
}

window.addEventListener('beforeunload', (e) => {
  if (!configDirty) return;
  e.preventDefault();
  e.returnValue = '';
});

window.addEventListener('hashchange', route);
absorbHashToken();
route();
const pollConn = once(initConnStatus);
pollConn();
startPolling(pollConn, 15000);
