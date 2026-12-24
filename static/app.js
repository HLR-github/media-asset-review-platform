'use strict';

/* ---------------------------------------------------------------------------
 * 融媒工坊 · 前端交互
 * 原生 JS + fetch + EventSource；所有用户内容都经过 esc() 后再进入 HTML。
 * ------------------------------------------------------------------------- */
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (ch) => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
}[ch]));
const bodyData = document.body.dataset || {};
const PAGE = bodyData.page || '';
const ROLE = bodyData.role || '';
const USER_ID = bodyData.userId ? Number(bodyData.userId) : null;
const PAGE_ID = bodyData.id ? Number(bodyData.id) : null;
const CSRF = (document.querySelector('meta[name="csrf-token"]') || {}).content || '';

const STATUS_LABELS = {
  DRAFT: '草稿', SUBMITTED: '待审核', APPROVED: '已通过', REJECTED: '已退回',
  PUBLISHED: '已发布', ARCHIVED: '已归档', RETURNED: '已退回',
  TODO: '待办', DOING: '进行中', DONE: '已完成',
  OPEN: '待处理', ACCEPTED: '已采纳', WITHDRAWN: '已撤回',
  PENDING: '待处理', RUNNING: '运行中', SUCCESS: '成功', FAILED: '失败',
  CLOSED: '已关闭'
};
const ROLE_LABELS = {
  director: '总导演', editor: '编辑', photographer: '摄影/摄像',
  contributor: '记者/通讯员', viewer: '审阅'
};
const DOC_TYPE_LABELS = { NEWS: '新闻稿', PUSH: '推送稿' };
const DECISION_LABELS = { APPROVED: '通过', REJECTED: '退回' };
const CR_LABELS = { OPEN: '待处理', ACCEPTED: '已采纳', REJECTED: '已驳回', WITHDRAWN: '已撤回' };
const BACKUP_LABELS = { PENDING: '待处理', RUNNING: '运行中', SUCCESS: '成功', FAILED: '失败' };

function statusLabel(s) { return STATUS_LABELS[s] || s || '—'; }
function statusBadge(s) {
  const v = (s || '').toLowerCase();
  return `<span class="badge badge-${esc(v)}">${esc(statusLabel(s))}</span>`;
}
function roleLabel(role) { return ROLE_LABELS[role] || role || '—'; }
function docTypeLabel(t) { return DOC_TYPE_LABELS[t] || t || '—'; }
function fmtDT(v, short) {
  if (!v) return '—';
  const d = new Date(v);
  if (Number.isNaN(d.getTime())) return String(v);
  const opts = short
    ? { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false }
    : { year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false };
  return d.toLocaleString('zh-CN', opts);
}
function bytesLabel(n) {
  if (n === null || n === undefined) return '—';
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 * 1024 * 1024) return `${(n / 1024 / 1024).toFixed(1)} MB`;
  return `${(n / 1024 / 1024 / 1024).toFixed(2)} GB`;
}
function debounce(fn, ms = 250) {
  let t = null;
  return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
}
function toIsoFromLocal(value) {
  if (!value) return null;
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? null : d.toISOString();
}
function localInputValue(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}
function emptyBox(text) {
  return `<div class="empty small"><div class="empty-icon">◇</div><p class="muted">${esc(text)}</p></div>`;
}
function mediaKind(mime, name = '') {
  const m = String(mime || '').toLowerCase();
  const n = String(name || '').toLowerCase();
  if (m.startsWith('image/') || /\.(png|jpe?g|gif|webp|svg)$/.test(n)) return 'image';
  if (m.startsWith('video/') || /\.(mp4|mov|webm|mkv)$/.test(n)) return 'video';
  if (m.startsWith('audio/') || /\.(mp3|wav|aac|m4a|flac|ogg)$/.test(n)) return 'audio';
  return 'document';
}
function mediaGlyph(mime, name = '') {
  return { image: '图', video: '视', audio: '音', document: '文' }[mediaKind(mime, name)] || '文';
}
function choiceList(value) {
  if (Array.isArray(value)) return value.map((x) => String(x)).filter(Boolean);
  return String(value || '').split(/[,，]/).map((s) => s.trim()).filter(Boolean);
}

/* ------------------------------------------------------------------- API --- */
class ApiError extends Error {
  constructor(message, status = 0, code = 'ERROR', details = {}) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.details = details || {};
  }
}

async function api(url, options = {}) {
  const method = (options.method || 'GET').toUpperCase();
  const headers = Object.assign({ Accept: 'application/json' }, options.headers || {});
  const init = { method, headers, credentials: 'same-origin' };
  if (options.json !== undefined) {
    headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(options.json);
  } else if (options.form) {
    init.body = options.form;
  }
  if (method !== 'GET' && method !== 'HEAD' && CSRF) headers['X-CSRF-Token'] = CSRF;
  let res;
  try { res = await fetch(url, init); }
  catch (err) { throw new ApiError('网络连接失败，请检查服务是否在线后重试。', 0, 'NETWORK_ERROR'); }

  if (res.status === 401 && PAGE !== 'login') {
    const next = encodeURIComponent(location.pathname + location.search);
    location.href = `/login?next=${next}`;
    throw new ApiError('登录已过期，请重新登录。', 401, 'UNAUTHENTICATED');
  }
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch (_) { data = null; }
  if (!res.ok) {
    const eo = (data && data.error) || {};
    const details = Object.assign({}, data || {}, eo.details || {});
    const msg = eo.message || (data && data.message) || `请求失败（${res.status}）`;
    const err = new ApiError(msg, res.status, eo.code || 'HTTP_ERROR', details);
    if (res.status >= 500) err.message += '（服务端错误，请稍后再试）';
    throw err;
  }
  return data;
}

/* --------------------------------------------------------------- feedback --- */
function toast(message, type = 'ok', ms = 3800) {
  const root = $('#toast-root');
  if (!root) return;
  const node = document.createElement('div');
  node.className = `toast ${type}`;
  node.setAttribute('role', type === 'err' ? 'alert' : 'status');
  node.innerHTML = `<span>${esc(message)}</span>`;
  root.appendChild(node);
  setTimeout(() => { node.classList.add('leaving'); setTimeout(() => node.remove(), 220); }, ms);
}

let currentModal = null;
function hideModal(result) {
  const root = $('#modal-root');
  if (!root) return;
  const prev = currentModal;
  currentModal = null;
  root.hidden = true;
  root.innerHTML = '';
  root.onclick = null;
  document.body.classList.remove('modal-open');
  if (prev && typeof prev.onClose === 'function') prev.onClose(result);
}

function modalOpen(opts) {
  const root = $('#modal-root');
  if (!root) return null;
  if (currentModal) hideModal(undefined);
  root.innerHTML = `<div class="modal ${opts.className || ''}" role="dialog" aria-modal="true" aria-label="${esc(opts.title || '对话')}">
    <div class="modal-head"><h2>${esc(opts.title || '')}</h2><button class="icon-btn" type="button" data-modal-close aria-label="关闭">✕</button></div>
    <div class="modal-body">${opts.body || ''}</div>
    ${opts.foot ? `<div class="modal-foot">${opts.foot}</div>` : ''}
  </div>`;
  root.hidden = false;
  document.body.classList.add('modal-open');
  currentModal = { onClose: opts.onClose };
  root.onclick = (ev) => {
    if (ev.target === root || ev.target.closest('[data-modal-close]')) hideModal(undefined);
  };
  if (typeof opts.onReady === 'function') opts.onReady(root.firstElementChild, (result) => hideModal(result));
  const focusable = root.querySelector('input:not([type=hidden]),textarea,select,button');
  if (focusable) setTimeout(() => { try { focusable.focus(); } catch (_) {} }, 30);
  return root;
}

document.addEventListener('keydown', (ev) => {
  if (ev.key === 'Escape' && currentModal) hideModal(undefined);
});

function promptText({ title, label = '', value = '', placeholder = '', required = false, ok = '确认', help = '' }) {
  return new Promise((resolve) => {
    const body = `<form id="prompt-text-form">
      <label class="field"><span>${esc(label)}</span>
      <textarea name="value" rows="4" placeholder="${esc(placeholder)}" ${required ? 'required' : ''}>${esc(value)}</textarea></label>
      ${help ? `<p class="form-hint">${esc(help)}</p>` : ''}
      <div class="form-error" hidden></div>
    </form>`;
    const foot = `<button class="btn btn-ghost" type="button" data-prompt-cancel>取消</button><button class="btn btn-primary" type="submit" form="prompt-text-form">${esc(ok)}</button>`;
    const root = modalOpen({
      title, body, foot,
      onReady(el, close) {
        const form = el.querySelector('#prompt-text-form');
        const err = el.querySelector('.form-error');
        const cancel = el.querySelector('[data-prompt-cancel]');
        cancel.addEventListener('click', () => close(null));
        form.addEventListener('submit', (ev) => {
          ev.preventDefault();
          const v = (form.elements.value.value || '').trim();
          if (required && !v) { err.hidden = false; err.textContent = '此项为必填。'; return; }
          close(v);
        });
      },
      onClose: (v) => resolve(v === undefined ? null : v)
    });
    if (!root) resolve(null);
  });
}

function confirmBox(message, ok = '确认') {
  return new Promise((resolve) => {
    const root = modalOpen({
      title: '请确认',
      body: `<p>${esc(message)}</p>`,
      foot: `<button class="btn btn-ghost" type="button" data-confirm-no>取消</button><button class="btn btn-primary" type="button" data-confirm-yes>${esc(ok)}</button>`,
      onReady(el, close) {
        el.querySelector('[data-confirm-no]').addEventListener('click', () => close(false));
        el.querySelector('[data-confirm-yes]').addEventListener('click', () => close(true));
      },
      onClose: (v) => resolve(v === true)
    });
    if (!root) resolve(window.confirm(message));
  });
}

function showFormError(form, err) {
  const box = form && form.querySelector('.form-error');
  if (box) { box.hidden = false; box.textContent = err.message || String(err); }
  else toast(err.message || String(err), 'err');
}
function setBtnBusy(btn, busy, text) {
  if (!btn) return;
  if (busy) { btn.dataset.originalText = btn.textContent; btn.disabled = true; btn.textContent = text || '请稍候…'; }
  else { btn.disabled = false; if (btn.dataset.originalText) btn.textContent = btn.dataset.originalText; }
}

function onLive(fn, delay = 300) {
  let timer = null;
  const go = () => { clearTimeout(timer); timer = setTimeout(() => { try { fn(); } catch (_) {} }, delay); };
  window.addEventListener('app:event', go);
  window.addEventListener('app:poll', go);
}

/* ------------------------------------------------------------------ XHR --- */
function uploadXhr(url, formData, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', url);
    xhr.withCredentials = true;
    xhr.setRequestHeader('Accept', 'application/json');
    if (CSRF) xhr.setRequestHeader('X-CSRF-Token', CSRF);
    let key = '';
    try { key = (crypto && crypto.randomUUID) ? crypto.randomUUID() : `u-${Date.now()}-${Math.random().toString(16).slice(2)}`; } catch (_) { key = `u-${Date.now()}`; }
    xhr.setRequestHeader('Idempotency-Key', key);
    xhr.upload.onprogress = (ev) => { if (ev.lengthComputable && onProgress) onProgress(Math.round(ev.loaded / ev.total * 100)); };
    xhr.onerror = () => reject(new ApiError('上传失败：网络连接中断。', 0, 'NETWORK_ERROR'));
    xhr.onabort = () => reject(new ApiError('上传已取消。', 0, 'ABORTED'));
    xhr.onload = () => {
      let data = null;
      try { data = xhr.responseText ? JSON.parse(xhr.responseText) : null; } catch (_) {}
      if (xhr.status >= 200 && xhr.status < 300) { resolve(data); return; }
      if (xhr.status === 401) { location.href = `/login?next=${encodeURIComponent(location.pathname + location.search)}`; }
      const eo = (data && data.error) || {};
      reject(new ApiError(eo.message || `上传失败（${xhr.status}）`, xhr.status, eo.code || 'HTTP_ERROR',
        Object.assign({}, data || {}, eo.details || {})));
    };
    xhr.send(formData);
  });
}

/* ------------------------------------------------------------------ shell --- */
function installShell() {
  if (PAGE === 'login') return;
  const navToggle = $('#nav-toggle'), scrim = $('#nav-scrim');
  if (navToggle) navToggle.addEventListener('click', () => document.body.classList.toggle('nav-open'));
  if (scrim) scrim.addEventListener('click', () => document.body.classList.remove('nav-open'));

  const menuToggle = $('#user-menu-toggle'), menuPanel = $('#user-menu-panel');
  if (menuToggle && menuPanel) {
    menuToggle.addEventListener('click', (ev) => {
      ev.stopPropagation();
      menuPanel.hidden = !menuPanel.hidden;
      menuToggle.setAttribute('aria-expanded', String(!menuPanel.hidden));
    });
    document.addEventListener('click', (ev) => {
      if (!menuPanel.hidden && !ev.target.closest('#user-menu-panel') && !ev.target.closest('#user-menu-toggle')) menuPanel.hidden = true;
    });
  }

  const logout = $('#logout-btn');
  if (logout) logout.addEventListener('click', async () => {
    try { await api('/api/auth/logout', { method: 'POST', json: {} }); } catch (_) {}
    location.href = '/login';
  });

  const cp = $('#change-password-btn');
  if (cp) cp.addEventListener('click', () => {
    if (menuPanel) menuPanel.hidden = true;
    modalOpen({
      title: '修改密码',
      body: `<form id="change-password-form" class="form-grid">
        <label class="field full"><span>当前密码</span><input name="current_password" type="password" required autocomplete="current-password"></label>
        <label class="field full"><span>新密码（至少 8 位）</span><input name="new_password" type="password" required minlength="8" autocomplete="new-password"></label>
        <label class="field full"><span>确认新密码</span><input name="confirm_password" type="password" required minlength="8" autocomplete="new-password"></label>
        <div class="form-error full" hidden></div>
      </form>`,
      foot: `<button class="btn btn-ghost" type="button" data-modal-close>取消</button><button class="btn btn-primary" type="submit" form="change-password-form">保存新密码</button>`,
      onReady(el, close) {
        const form = el.querySelector('#change-password-form');
        form.addEventListener('submit', async (ev) => {
          ev.preventDefault();
          const f = form.elements;
          if (f.new_password.value !== f.confirm_password.value) { showFormError(form, { message: '两次输入的新密码不一致。' }); return; }
          try {
            await api('/api/auth/change-password', { method: 'POST', json: { current_password: f.current_password.value, new_password: f.new_password.value } });
            close(); toast('密码已修改。');
          } catch (err) { showFormError(form, err); }
        });
      }
    });
  });

  /* 全局搜索 */
  const search = $('#global-search'), searchResults = $('#search-results');
  if (search && searchResults) {
    let seq = 0;
    const run = debounce(async () => {
      const q = search.value.trim();
      if (!q) { searchResults.hidden = true; searchResults.innerHTML = ''; return; }
      const mine = ++seq;
      try {
        const data = await api('/api/search?q=' + encodeURIComponent(q));
        if (mine !== seq) return;
        const rows = [];
        for (const a of (data.activities || [])) rows.push(`<a class="search-result" href="/activities/${a.id}"><span class="search-result-type">活动</span><span>${esc(a.title)}</span></a>`);
        for (const a of (data.assets || [])) rows.push(`<a class="search-result" href="/assets/${a.id}"><span class="search-result-type">素材</span><span>${esc(a.title)} ${statusBadge(a.status)}</span></a>`);
        for (const d of (data.documents || [])) rows.push(`<a class="search-result" href="/documents/${d.id}"><span class="search-result-type">文稿</span><span>${esc(d.title)} ${statusBadge(d.status)}</span></a>`);
        searchResults.innerHTML = rows.length ? rows.join('') : '<div class="empty small">没有找到相关内容。</div>';
        searchResults.hidden = false;
      } catch (err) { if (mine === seq) { searchResults.innerHTML = `<div class="empty small">${esc(err.message)}</div>`; searchResults.hidden = false; } }
    }, 220);
    search.addEventListener('input', run);
    search.addEventListener('focus', () => { if (searchResults.innerHTML) searchResults.hidden = false; });
    document.addEventListener('click', (ev) => { if (!ev.target.closest('#search-results') && ev.target !== search) searchResults.hidden = true; });
    search.addEventListener('keydown', (ev) => { if (ev.key === 'Escape') searchResults.hidden = true; });
  }

  /* 通知 */
  const notifToggle = $('#notif-toggle'), notifPanel = $('#notif-panel'), notifDot = $('#notif-dot'), notifList = $('#notif-list');
  let notifItems = [];
  async function loadNotifications() {
    if (!notifPanel || !notifList) return;
    try {
      const data = await api('/api/notifications?limit=40');
      notifItems = data.items || [];
      if (notifDot) notifDot.hidden = !(data.unread > 0);
      if (!notifItems.length) { notifList.innerHTML = '<div class="empty small">暂无通知。</div>'; return; }
      notifList.innerHTML = notifItems.map((it) => {
        const d = it.data || {};
        const link = notificationLink(it);
        return `<div class="notif-item ${it.read ? '' : 'unread'}">
          <a href="${esc(link)}"><strong>${esc(notificationTitle(it.type))}</strong>
          <p class="muted small">${esc(d.message || d.title || d.document_title || d.asset_title || d.activity_title || `对象 #${it.entity_id ?? ''}`)}</p>
          <time class="muted small">${esc(fmtDT(it.occurred_at, true))}</time></a></div>`;
      }).join('');
    } catch (err) {
      notifList.innerHTML = `<div class="empty small">${esc(err.message)}</div>`;
    }
  }
  if (notifToggle && notifPanel) {
    notifToggle.addEventListener('click', (ev) => {
      ev.stopPropagation();
      notifPanel.hidden = !notifPanel.hidden;
      notifToggle.setAttribute('aria-expanded', String(!notifPanel.hidden));
      if (!notifPanel.hidden) loadNotifications();
    });
    document.addEventListener('click', (ev) => {
      if (!notifPanel.hidden && !ev.target.closest('#notif-panel') && !ev.target.closest('#notif-toggle')) notifPanel.hidden = true;
    });
  }
  const markRead = $('#notif-mark-read');
  if (markRead) markRead.addEventListener('click', async () => {
    try {
      const latest = notifItems.length ? notifItems[0].event_id : '';
      await api('/api/notifications/read', { method: 'POST', json: { last_event_id: latest } });
      if (notifDot) notifDot.hidden = true;
      await loadNotifications();
      toast('已全部标为已读。');
    } catch (err) { toast(err.message, 'err'); }
  });

  /* SSE + 5 秒轮询兜底 */
  let esOpen = false;
  if (window.EventSource) {
    try {
      const es = new EventSource('/api/events/stream');
      es.onopen = () => { esOpen = true; };
      es.onerror = () => { esOpen = false; };
      es.onmessage = (ev) => {
        let payload = null;
        try { payload = JSON.parse(ev.data); } catch (_) { return; }
        window.dispatchEvent(new CustomEvent('app:event', { detail: payload }));
        loadNotifications();
        scheduleInboxBadge();
      };
    } catch (_) { esOpen = false; }
  }
  setInterval(() => { if (!esOpen) window.dispatchEvent(new CustomEvent('app:poll')); }, 5000);
  setInterval(loadNotifications, 30000);

  let inboxTimer = null;
  function scheduleInboxBadge() {
    clearTimeout(inboxTimer);
    inboxTimer = setTimeout(refreshInboxBadge, 250);
  }
  async function refreshInboxBadge() {
    const el = $('#inbox-nav-count');
    if (!el) return;
    try { const d = await api('/api/review-inbox'); el.textContent = d.total ? String(d.total) : ''; } catch (_) {}
  }
  loadNotifications();
  refreshInboxBadge();
  window.addEventListener('app:event', () => { loadNotifications(); scheduleInboxBadge(); });
}

function notificationTitle(type) {
  const map = {
    'asset.uploaded': '新素材已上传', 'asset.version_created': '素材有新版本', 'asset.submitted': '素材待审核',
    'review.approved': '审核通过', 'review.rejected': '审核退回', 'asset.published': '素材已发布',
    'asset.archived': '素材已归档', 'asset.backup_succeeded': '素材备份成功', 'asset.backup_failed': '素材备份失败',
    'document.version_created': '文稿新版本', 'document.submitted': '文稿待审核', 'document.returned': '文稿被退回',
    'document.approved': '文稿通过审核', 'document.published': '文稿已发布', 'document.archived': '文稿已归档',
    'push.change_requested': '新的变更请求', 'push.change_request_resolved': '变更请求已处理',
    'activity.created': '新活动', 'activity.updated': '活动已更新', 'task.assigned': '新任务', 'task.updated': '任务更新'
  };
  return map[type] || (type || '通知').replace(/\./g, ' · ');
}
function notificationLink(it) {
  const d = it.data || {};
  const t = it.type || '';
  if (t.startsWith('document.') || t.startsWith('push.')) return `/documents/${d.document_id || it.entity_id}`;
  if (t.startsWith('asset.') || t.startsWith('review.') || t.startsWith('backup.')) return `/assets/${d.asset_id || it.entity_id}`;
  if (t.startsWith('activity.')) return `/activities/${d.activity_id || it.entity_id}`;
  if (t.startsWith('task.')) return '/tasks';
  return '/';
}

/* --------------------------------------------------------------- login --- */
function initLogin() {
  const form = $('#login-form');
  if (!form) return;
  const err = $('#login-error'), submit = $('#login-submit');
  $$('.demo-account').forEach((btn) => btn.addEventListener('click', () => {
    $('#login-email').value = btn.dataset.email || '';
    $('#login-password').value = 'Demo@12345';
  }));
  form.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    err.hidden = true;
    const email = form.elements.email.value.trim();
    const password = form.elements.password.value;
    if (!email || !password) { err.hidden = false; err.textContent = '请输入邮箱和密码。'; return; }
    setBtnBusy(submit, true, '正在登录…');
    try {
      await api('/api/auth/login', { method: 'POST', json: { email, password } });
      let next = bodyData.next || '';
      if (!next.startsWith('/') || next.startsWith('//')) next = '/';
      location.href = next;
    } catch (e) {
      err.hidden = false;
      const retry = e.details && (e.details.retry_after || e.details.retry_after_seconds);
      err.textContent = e.message + (retry ? `（约 ${retry} 秒后重试）` : '');
      setBtnBusy(submit, false);
    }
  });
}

/* ------------------------------------------------------------ dashboard --- */
function initDashboard() {
  const label = (id, v) => { const el = $('#' + id); if (el) el.textContent = v ?? '—'; };
  function renderStatusBar(containerId, obj) {
    const el = $('#' + containerId);
    if (!el) return { total: 0 };
    const entries = Object.entries(obj || {}).filter(([, n]) => Number(n) > 0);
    const total = entries.reduce((a, [, n]) => a + Number(n), 0);
    if (!total) { el.innerHTML = '<span class="muted small">暂无数据</span>'; return { total }; }
    const order = Object.keys(obj || {});
    const palette = ['#2f6f69', '#b6863a', '#3e6292', '#bc5c57', '#6a5a91', '#718257', '#93745c'];
    const segs = order.filter((s) => obj[s]).map((s, i) => `<div class="stack-seg" style="width:${(Number(obj[s]) / total * 100).toFixed(2)}%;background:${palette[i % palette.length]}" title="${esc(statusLabel(s))}: ${obj[s]}"></div>`).join('');
    const legend = order.filter((s) => obj[s]).map((s, i) => `<span class="legend-item"><i style="background:${palette[i % palette.length]}"></i>${esc(statusLabel(s))} ${obj[s]}</span>`).join('');
    el.innerHTML = `${segs}<div class="stack-legend">${legend}</div>`;
    return { total };
  }
  const fileIcons = {
    asset: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="3"/><circle cx="8.5" cy="9.5" r="1.5"/><path d="m21 15-5-5L5 20"/></svg>',
    document: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 3h9l4 4v14H6a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2Z"/><path d="M14 3v5h5M8 12h8M8 16h6"/></svg>',
    activity: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3.5 7.2A2.2 2.2 0 0 1 5.7 5h4l2 2.2h6.6a2.2 2.2 0 0 1 2.2 2.2v7.4a2.2 2.2 0 0 1-2.2 2.2H5.7a2.2 2.2 0 0 1-2.2-2.2Z"/></svg>'
  };
  const filesEl = $('#dash-recent-files');
  const filterButtons = $$('.drive-filter-tabs [data-drive-filter]');
  let recentFiles = [];
  let recentFilter = 'all';
  function drawRecentFiles() {
    if (!filesEl) return;
    const visible = recentFiles.filter((f) => recentFilter === 'all' || f.kind === recentFilter);
    if (!visible.length) {
      const msg = recentFilter === 'all' ? '还没有可显示的最近内容。' : `还没有符合条件的${recentFilter === 'asset' ? '素材' : recentFilter === 'document' ? '文稿' : '活动'}。`;
      filesEl.innerHTML = emptyBox(msg);
      return;
    }
    filesEl.innerHTML = visible.map((f) => `<a class="drive-file-row" href="${f.href}" data-kind="${f.kind}">
      <span class="drive-file-name"><span class="drive-file-icon is-${f.kind}">${fileIcons[f.kind]}</span><span class="drive-file-copy"><strong>${esc(f.title)}</strong><small>${esc(f.meta)}</small></span></span>
      <span class="drive-file-source">${esc(f.source)}</span>
      <span class="drive-file-status">${statusBadge(f.status)}</span>
      <span class="drive-file-time">${fmtDT(f.updated_at, true)}</span>
    </a>`).join('');
  }
  filterButtons.forEach((btn) => btn.addEventListener('click', () => {
    recentFilter = btn.dataset.driveFilter || 'all';
    filterButtons.forEach((b) => b.classList.toggle('is-active', b === btn));
    drawRecentFiles();
  }));
  async function load() {
    try {
      const d = await api('/api/dashboard/summary');
      const c = d.counts || {};
      label('stat-activities', c.activities); label('stat-assets', c.assets); label('stat-documents', c.documents);
      label('stat-pending', c.pending_review); label('stat-my-tasks', c.my_tasks); label('stat-my-tasks-open', c.my_tasks_open);
      label('stat-backup-failed', c.backup_failed);
      const ab = renderStatusBar('dash-asset-status', d.asset_status || {});
      const db = renderStatusBar('dash-doc-status', d.document_status || {});
      label('asset-status-total', `共 ${ab.total} 条素材`); label('doc-status-total', `共 ${db.total} 篇文稿`);

      recentFiles = [];
      (d.recent_assets || []).forEach((a) => recentFiles.push({
        kind: 'asset', href: `/assets/${a.id}`, title: a.title,
        meta: `素材 · 版本 v${a.current_version}`, source: a.activity_title || '未归属活动',
        status: a.status, updated_at: a.updated_at
      }));
      (d.recent_documents || []).forEach((x) => recentFiles.push({
        kind: 'document', href: `/documents/${x.id}`, title: x.title,
        meta: `${docTypeLabel(x.doc_type)} · 版本 v${x.current_version_no}`, source: x.activity_title || '未归属活动',
        status: x.status, updated_at: x.updated_at
      }));
      (d.recent_activities || []).forEach((a) => recentFiles.push({
        kind: 'activity', href: `/activities/${a.id}`, title: a.title,
        meta: '活动', source: a.category || '未分类', status: a.status, updated_at: a.updated_at || a.created_at
      }));
      recentFiles.sort((a, b) => String(b.updated_at || '').localeCompare(String(a.updated_at || '')));
      drawRecentFiles();

      const tasks = $('#dash-my-tasks');
      if (tasks) tasks.innerHTML = (d.my_tasks || []).length
        ? d.my_tasks.map((t) => `<a class="drive-task-row" href="/tasks"><span class="drive-task-dot"></span><span class="drive-task-copy"><strong>${esc(t.title)}</strong><small>${esc(t.activity_title || '')}${t.due_at ? ` · 截止 ${fmtDT(t.due_at, true)}` : ''}</small></span>${statusBadge(t.status)}</a>`).join('')
        : emptyBox('暂无指派给你的任务。');
    } catch (err) { toast(err.message, 'err'); }
  }
  load();
  onLive(load, 500);
}

/* ------------------------------------------------------------- activities --- */
function openActivityForm(activity = null) {
  const editing = !!activity;
  const deadline = activity && activity.deadline_at ? localInputValue(activity.deadline_at) : '';
  modalOpen({
    title: editing ? '编辑活动' : '新建活动',
    body: `<form id="activity-form" class="form-grid">
      <label class="field full"><span>活动标题</span><input name="title" maxlength="200" required value="${esc(activity ? activity.title : '')}"></label>
      <label class="field full"><span>描述</span><textarea name="description" rows="3" maxlength="5000">${esc(activity ? (activity.description || '') : '')}</textarea></label>
      <label class="field"><span>分类</span><input name="category" maxlength="80" placeholder="例如：时政 / 民生" value="${esc(activity ? (activity.category || '') : '')}"></label>
      <label class="field"><span>周期 / 期次</span><input name="term" maxlength="80" placeholder="例如：2026 年度" value="${esc(activity ? (activity.term || '') : '')}"></label>
      <label class="field"><span>截止时间</span><input name="deadline_at" type="datetime-local" value="${esc(deadline)}"></label>
      ${editing ? `<label class="field"><span>活动状态</span><select name="status"><option value="OPEN" ${activity.status === 'OPEN' ? 'selected' : ''}>进行中</option><option value="CLOSED" ${activity.status === 'CLOSED' ? 'selected' : ''}>已关闭</option></select></label>` : ''}
      <div class="form-error full" hidden></div>
    </form>`,
    foot: `<button class="btn btn-ghost" type="button" data-modal-close>取消</button><button class="btn btn-primary" type="submit" form="activity-form">${editing ? '保存活动' : '创建活动'}</button>`,
    onReady(el, close) {
      const form = el.querySelector('#activity-form');
      form.addEventListener('submit', async (ev) => {
        ev.preventDefault();
        const f = form.elements;
        const payload = {
          title: f.title.value.trim(), description: f.description.value.trim(),
          category: f.category.value.trim(), term: f.term.value.trim(),
          deadline_at: toIsoFromLocal(f.deadline_at.value)
        };
        if (editing) payload.status = f.status.value;
        const btn = el.querySelector('[form="activity-form"]');
        setBtnBusy(btn, true);
        try {
          if (editing) { await api(`/api/activities/${activity.id}`, { method: 'PATCH', json: payload }); close(); toast('活动已更新。'); location.reload(); }
          else { const res = await api('/api/activities', { method: 'POST', json: payload }); close(); toast('活动已创建。'); location.href = `/activities/${res.activity.id}`; }
        } catch (err) { showFormError(form, err); setBtnBusy(btn, false); }
      });
    }
  });
}

function initActivities() {
  const grid = $('#activity-grid'), search = $('#activity-search'), status = $('#activity-status-filter'), count = $('#activity-count');
  function applyFilter() {
    if (!grid) return;
    const q = (search ? search.value : '').trim().toLowerCase();
    const st = status ? status.value : '';
    let shown = 0;
    $$('.activity-card', grid).forEach((card) => {
      const hay = (card.dataset.search || card.textContent || '').toLowerCase();
      const ok = (!q || hay.includes(q)) && (!st || card.dataset.status === st);
      card.hidden = !ok; if (ok) shown++;
    });
    if (count) count.textContent = `${shown} 个活动`;
    const empty = $('#activity-empty'); if (empty) empty.hidden = shown > 0;
  }
  if (search) search.addEventListener('input', debounce(applyFilter, 120));
  if (status) status.addEventListener('change', applyFilter);
  const btn = $('#new-activity-btn');
  if (btn) btn.addEventListener('click', () => openActivityForm(null));
  onLive(() => location.reload(), 600);
}

/* ---------------------------------------------------------- activity detail --- */
function openTaskModal(activityId, onSaved) {
  return (async () => {
    let acts = [];
    try { acts = (await api('/api/activities?per_page=100')).items || []; } catch (_) {}
    let users = [];
    try { users = (await api('/api/users?role=photographer&per_page=200')).items || []; } catch (_) {}
    const actOptions = acts.filter((a) => a.status !== 'CLOSED').map((a) => `<option value="${a.id}" ${a.id === activityId ? 'selected' : ''}>${esc(a.title)}</option>`).join('');
    const fixed = !!activityId;
    modalOpen({
      title: '新建任务',
      body: `<form id="task-form" class="form-grid">
        ${fixed ? `<input type="hidden" name="activity_id" value="${activityId}">` : `<label class="field"><span>所属活动</span><select name="activity_id" required><option value="">请选择活动</option>${actOptions}</select></label>`}
        <label class="field ${fixed ? 'full' : ''}"><span>任务标题</span><input name="title" maxlength="200" required></label>
        <label class="field"><span>指派给摄影师（可选）</span><select name="assignee_id"><option value="">暂不指派</option>${users.map((u) => `<option value="${u.id}">${esc(u.name)}（${esc(u.email)}）</option>`).join('')}</select></label>
        <label class="field"><span>截止时间（可选）</span><input name="due_at" type="datetime-local"></label>
        <label class="field full"><span>任务说明</span><textarea name="description" rows="3" maxlength="5000"></textarea></label>
        <div class="form-error full" hidden></div>
      </form>`,
      foot: `<button class="btn btn-ghost" type="button" data-modal-close>取消</button><button class="btn btn-primary" type="submit" form="task-form">创建任务</button>`,
      onReady(el, close) {
        const form = el.querySelector('#task-form');
        form.addEventListener('submit', async (ev) => {
          ev.preventDefault();
          const f = form.elements;
          const act = fixed ? activityId : Number(f.activity_id.value || 0);
          if (!act) { showFormError(form, { message: '请选择所属活动。' }); return; }
          const payload = {
            activity_id: act, title: f.title.value.trim(), description: f.description.value.trim(),
            due_at: toIsoFromLocal(f.due_at.value), assignee_id: f.assignee_id.value ? Number(f.assignee_id.value) : null
          };
          const btn = el.querySelector('[form="task-form"]'); setBtnBusy(btn, true);
          try { await api('/api/tasks', { method: 'POST', json: payload }); close(); toast('任务已创建。'); if (onSaved) onSaved(); }
          catch (err) { showFormError(form, err); setBtnBusy(btn, false); }
        });
      }
    });
  })();
}

function initActivityDetail() {
  const id = PAGE_ID;
  if (!id) return;
  $$('.tabs [data-tab-target]').forEach((btn) => {
    btn.addEventListener('click', () => {
      $$('.tabs [data-tab-target]').forEach((b) => b.classList.toggle('active', b === btn));
      $$('.tab-pane').forEach((p) => p.classList.toggle('active', p.id === btn.dataset.tabTarget));
      $$('.tab-pane').forEach((p) => { if (p.id === btn.dataset.tabTarget) p.hidden = false; else p.hidden = true; });
    });
  });
  function compactAsset(a) {
    return `<a class="compact-item" href="/assets/${a.id}">
      <span class="asset-glyph">${mediaGlyph(a.mime)}</span>
      <span class="compact-title">${esc(a.title)}</span>
      <span class="muted small">v${a.current_version} · ${esc(a.uploader_name || '—')} · 备份 ${esc(BACKUP_LABELS[a.backup_status] || a.backup_status || '—')}</span>
      ${statusBadge(a.status)}</a>`;
  }
  function compactDoc(d) {
    return `<a class="compact-item" href="/documents/${d.id}">
      <span class="chip">${esc(docTypeLabel(d.doc_type))}</span>
      <span class="compact-title">${esc(d.title)}</span>
      <span class="muted small">v${d.current_version_no} · ${esc(d.owner_name || '—')}</span>
      ${statusBadge(d.status)}</a>`;
  }
  function compactTask(t) {
    return `<div class="compact-item"><span class="compact-title">${esc(t.title)}</span>
      <span class="muted small">${esc(t.assignee_name || '未指派')} ${t.due_at ? '· 截止 ' + fmtDT(t.due_at, true) : ''}</span>
      ${statusBadge(t.status)}</div>`;
  }
  async function load() {
    try {
      const [actRes, analytics] = await Promise.all([
        api(`/api/activities/${id}`), api(`/api/activities/${id}/analytics`)
      ]);
      const a = actRes.activity;
      $('#activity-title').textContent = a.title;
      $('#activity-description').textContent = a.description || '暂无描述';
      $('#activity-status').outerHTML = `<span class="badge badge-${esc(String(a.status).toLowerCase())}" id="activity-status">${esc(statusLabel(a.status))}</span>`;
      const stats = actRes.stats || {};
      const el = (sel, v) => { const n = $(sel); if (n) n.textContent = v ?? '—'; };
      el('#act-stat-assets', stats.assets); el('#act-stat-documents', stats.documents); el('#act-stat-tasks', stats.tasks);
      el('#act-stat-rate', `${analytics.tasks ? analytics.tasks.completion_rate : 0}%`);
      const [assets, docs, tasks] = await Promise.all([
        api(`/api/assets?activity_id=${id}&per_page=100`),
        api(`/api/documents?activity_id=${id}&per_page=100`),
        api(`/api/tasks?activity_id=${id}&per_page=100`)
      ]);
      const ae = $('#tab-act-assets'); if (ae) ae.innerHTML = (assets.items || []).length ? assets.items.map(compactAsset).join('') : emptyBox('该活动下还没有素材。');
      const de = $('#tab-act-documents'); if (de) de.innerHTML = (docs.items || []).length ? docs.items.map(compactDoc).join('') : emptyBox('该活动下还没有文稿。');
      const te = $('#act-task-list'); if (te) te.innerHTML = (tasks.items || []).length ? tasks.items.map(compactTask).join('') : emptyBox('该活动下还没有任务。');
      const prog = $('#activity-progress');
      if (prog) {
        const rate = Number(analytics.asset_approval_rate || 0), dRate = Number(analytics.document_publish_rate || 0);
        const bar = (label, val) => `<div class="progress-row"><div class="progress-head"><span>${label}</span><strong>${val}%</strong></div><div class="bar-track"><span style="width:${Math.max(0, Math.min(100, val))}%"></span></div></div>`;
        prog.innerHTML = `${bar('素材审核通过率', rate)}${bar('文稿发布率', dRate)}<div class="muted small">素材：通过 / 已送审及以上；文稿：已发布 / 已送审及以上</div>`;
      }
      const dt = $('time[data-dt]'); if (dt) dt.textContent = fmtDT(dt.dataset.dt, true);
    } catch (err) { toast(err.message, 'err'); }
  }
  const docBtn = $('#new-doc-btn');
  if (docBtn) docBtn.addEventListener('click', () => openDocumentCreateModal(id));
  const taskBtn = $('#new-task-btn');
  if (taskBtn) taskBtn.addEventListener('click', () => openTaskModal(id, load));
  const editBtn = $('#edit-activity-btn');
  if (editBtn) editBtn.addEventListener('click', async () => {
    try { const res = await api(`/api/activities/${id}`); openActivityForm(res.activity); } catch (err) { toast(err.message, 'err'); }
  });
  load(); onLive(load, 400);
}

/* ------------------------------------------------------------------ tasks --- */
function initTasks() {
  const state = { filter: 'all', activity: '' };
  const tbody = $('#task-tbody');
  function statusSelect(t) {
    const can = ROLE === 'director' || (ROLE === 'photographer' && t.assignee_id === USER_ID);
    const opts = ['TODO', 'DOING', 'DONE'].map((s) => `<option value="${s}" ${t.status === s ? 'selected' : ''}>${statusLabel(s)}</option>`).join('');
    if (!can) return statusBadge(t.status);
    return `<select class="task-status-select" data-task-id="${t.id}" aria-label="更新任务状态">${opts}</select>`;
  }
  async function load() {
    if (!tbody) return;
    const p = new URLSearchParams({ per_page: '100' });
    if (state.filter === 'mine') p.set('mine', '1');
    else if (state.filter !== 'all') p.set('status', state.filter);
    if (state.activity) p.set('activity_id', state.activity);
    try {
      const d = await api('/api/tasks?' + p.toString());
      const items = d.items || [];
      tbody.innerHTML = items.length ? items.map((t) => `<tr data-task-id="${t.id}">
        <td><strong>${esc(t.title)}</strong>${t.description ? `<div class="muted small">${esc(t.description)}</div>` : ''}</td>
        <td><a href="/activities/${t.activity_id}">${esc(t.activity_title || '—')}</a></td>
        <td>${esc(t.assignee_name || '未指派')}</td>
        <td class="small">${t.due_at ? fmtDT(t.due_at, true) : '—'}</td>
        <td>${statusSelect(t)}</td></tr>`).join('')
        : `<tr><td colspan="5">${emptyBox('没有符合条件的任务。')}</td></tr>`;
    } catch (err) { tbody.innerHTML = `<tr><td colspan="5">${emptyBox(err.message)}</td></tr>`; }
  }
  $$('#task-filter [data-task-filter]').forEach((btn) => btn.addEventListener('click', () => {
    state.filter = btn.dataset.taskFilter;
    $$('#task-filter [data-task-filter]').forEach((b) => b.classList.toggle('active', b === btn));
    load();
  }));
  const af = $('#task-activity-filter'); if (af) af.addEventListener('change', () => { state.activity = af.value; load(); });
  if (tbody) tbody.addEventListener('change', async (ev) => {
    const sel = ev.target.closest('select[data-task-id]'); if (!sel) return;
    sel.disabled = true;
    try { await api(`/api/tasks/${sel.dataset.taskId}`, { method: 'PATCH', json: { status: sel.value } }); toast('任务状态已更新。'); }
    catch (err) { toast(err.message, 'err'); }
    await load();
  });
  const nb = $('#new-task-btn'); if (nb) nb.addEventListener('click', () => openTaskModal(null, load));
  load(); onLive(load, 500);
}

/* ----------------------------------------------------------------- assets --- */
function initAssets() {
  const grid = $('#asset-grid'), loadMore = $('#asset-load-more'), count = $('#asset-count');
  if (!grid) return;
  const state = { page: 1, pages: 1, seq: 0 };
  const params = new URLSearchParams(location.search);
  const qs = { q: $('#asset-search'), status: $('#asset-status-filter'), activity: $('#asset-activity-filter') };
  if (params.get('activity_id') && qs.activity) qs.activity.value = params.get('activity_id');
  function query() {
    const p = new URLSearchParams();
    if (qs.q && qs.q.value.trim()) p.set('q', qs.q.value.trim());
    if (qs.status && qs.status.value) p.set('status', qs.status.value);
    if (qs.activity && qs.activity.value) p.set('activity_id', qs.activity.value);
    return p;
  }
  function card(a) {
    return `<a class="asset-card card" href="/assets/${a.id}">
      <div class="asset-thumb asset-tone-${mediaKind(a.mime)}"><span>${mediaGlyph(a.mime)}</span><small>${esc(mediaKind(a.mime) === 'image' ? '图片' : mediaKind(a.mime) === 'video' ? '视频' : mediaKind(a.mime) === 'audio' ? '音频' : '文档')}</small></div>
      <div class="asset-card-body">
        <div class="title-row"><h3>${esc(a.title)}</h3>${statusBadge(a.status)}</div>
        <p class="muted small">${esc(a.activity_title || '—')}</p>
        <div class="asset-card-meta"><span class="chip">v${a.current_version}</span><span class="muted small">${esc(a.uploader_name || '—')}</span><span class="muted small">备份 ${esc(BACKUP_LABELS[a.backup_status] || a.backup_status || '—')}</span></div>
      </div></a>`;
  }
  async function load(reset) {
    if (reset) state.page = 1;
    const p = query(); p.set('page', String(state.page)); p.set('per_page', '24');
    const mySeq = ++state.seq;
    try {
      const d = await api('/api/assets?' + p.toString());
      if (mySeq !== state.seq) return;
      state.pages = d.pages || 1;
      if (reset) grid.innerHTML = '';
      if (reset && !(d.items || []).length) grid.innerHTML = emptyBox('没有找到符合条件的素材。');
      else grid.insertAdjacentHTML('beforeend', (d.items || []).map(card).join(''));
      if (count) count.textContent = `共 ${d.total} 条素材`;
      if (loadMore) loadMore.hidden = state.page >= state.pages;
      if (d.total === 0 && !reset) grid.innerHTML = emptyBox('没有找到符合条件的素材。');
    } catch (err) { if (mySeq === state.seq) toast(err.message, 'err'); }
  }
  const refilter = debounce(() => load(true), 250);
  Object.values(qs).forEach((el) => {
    if (!el) return;
    el.addEventListener(el.tagName === 'SELECT' ? 'change' : 'input', refilter);
  });
  if (loadMore) loadMore.addEventListener('click', () => { if (state.page < state.pages) { state.page++; load(false); } });
  const up = $('#upload-asset-btn');
  if (up) up.addEventListener('click', () => openUploadModal(qs.activity ? qs.activity.value : ''));
  load(true);
  if (params.get('upload') === '1' && up) setTimeout(() => up.click(), 250);
  onLive(() => load(true), 1000);
}

function openUploadModal(presetActivityId, onDone) {
  (async () => {
    let acts = [];
    try { acts = (await api('/api/activities?per_page=100')).items || []; } catch (_) {}
    acts = acts.filter((a) => a.status !== 'CLOSED');
    if (!acts.length) { toast('请先创建一个活动，再上传素材。', 'err'); return; }
    const opts = acts.map((a) => `<option value="${a.id}" ${String(a.id) === String(presetActivityId) ? 'selected' : ''}>${esc(a.title)}</option>`).join('');
    modalOpen({
      title: '上传素材',
      body: `<form id="asset-upload-form" class="form-grid" enctype="multipart/form-data">
        <label class="field full file-field"><span>文件</span><input name="file" type="file" required></label>
        <label class="field"><span>所属活动</span><select name="activity_id" required>${opts}</select></label>
        <label class="field"><span>标题（默认使用文件名）</span><input name="title" maxlength="200" autocomplete="off"></label>
        <label class="field full"><span>描述</span><textarea name="description" rows="2" maxlength="5000"></textarea></label>
        <label class="field"><span>标签（逗号分隔）</span><input name="tags" placeholder="例如：航拍, 现场"></label>
        <label class="field"><span>版本备注</span><input name="note" maxlength="500"></label>
        <div class="progress-area full" id="upload-progress-wrap" hidden>
          <progress id="upload-progress" max="100" value="0"></progress>
          <span id="upload-progress-text" class="muted small">0%</span>
        </div>
        <div class="form-error full" hidden></div>
      </form>`,
      foot: `<button class="btn btn-ghost" type="button" data-modal-close>取消</button><button class="btn btn-primary" type="submit" form="asset-upload-form" id="asset-upload-submit">开始上传</button>`,
      onReady(el, close) {
        const form = el.querySelector('#asset-upload-form');
        const file = form.elements.file;
        file.addEventListener('change', () => {
          const f = file.files[0]; if (f && !form.elements.title.value) form.elements.title.value = f.name.replace(/\.[^.]+$/, '');
        });
        form.addEventListener('submit', async (ev) => {
          ev.preventDefault();
          const f = form.elements.file.files[0]; if (!f) { showFormError(form, { message: '请选择要上传的文件。' }); return; }
          const fd = new FormData(form);
          const wrap = el.querySelector('#upload-progress-wrap'); wrap.hidden = false;
          const bar = el.querySelector('#upload-progress'), txt = el.querySelector('#upload-progress-text');
          const btn = el.querySelector('#asset-upload-submit'); btn.disabled = true; btn.textContent = '上传中…';
          try {
            const res = await uploadXhr('/api/assets', fd, (pct) => { bar.value = pct; txt.textContent = `${pct}%`; });
            if (res && res.duplicate) toast('该活动内已有相同文件，已为你定位到已有素材（v' + res.asset.current_version + '）。', 'ok', 5000);
            else toast('素材已上传，已进入草稿。');
            close(); if (onDone) onDone(res); else if (res && res.asset) location.href = `/assets/${res.asset.id}`;
          } catch (err) { showFormError(form, err); btn.disabled = false; btn.textContent = '重新上传'; }
        });
      }
    });
  })();
}

function openAssetEditModal(asset) {
  modalOpen({
    title: '编辑素材信息',
    body: `<form id="asset-edit-form" class="form-grid">
      <label class="field full"><span>标题</span><input name="title" maxlength="200" required value="${esc(asset.title)}"></label>
      <label class="field full"><span>描述</span><textarea name="description" rows="3" maxlength="5000">${esc(asset.description || '')}</textarea></label>
      <label class="field full"><span>标签（逗号分隔）</span><input name="tags" value="${esc((asset.tags || []).join(', '))}"></label>
      <div class="form-error full" hidden></div>
    </form>`,
    foot: `<button class="btn btn-ghost" type="button" data-modal-close>取消</button><button class="btn btn-primary" type="submit" form="asset-edit-form">保存</button>`,
    onReady(el, close) {
      const form = el.querySelector('#asset-edit-form');
      form.addEventListener('submit', async (ev) => {
        ev.preventDefault();
        const f = form.elements;
        try {
          await api(`/api/assets/${asset.id}`, { method: 'PATCH', json: { title: f.title.value.trim(), description: f.description.value.trim(), tags: f.tags.value } });
          close(); toast('素材信息已保存。'); loadAssetDetail();
        } catch (err) { showFormError(form, err); }
      });
    }
  });
}

function openAssetVersionModal(assetId, onDone) {
  modalOpen({
    title: '上传新版本',
    body: `<form id="version-form" class="form-grid" enctype="multipart/form-data">
      <label class="field full file-field"><span>版本文件</span><input name="file" type="file" required></label>
      <label class="field full"><span>换版说明</span><input name="note" maxlength="500" placeholder="说明本版相对上一版的变化"></label>
      <div class="progress-area full" id="version-progress-wrap" hidden><progress id="version-progress" max="100" value="0"></progress><span class="muted small" id="version-progress-text">0%</span></div>
      <div class="form-error full" hidden></div>
    </form>`,
    foot: `<button class="btn btn-ghost" type="button" data-modal-close>取消</button><button class="btn btn-primary" type="submit" form="version-form" id="version-submit">上传新版本</button>`,
    onReady(el, close) {
      const form = el.querySelector('#version-form');
      form.addEventListener('submit', async (ev) => {
        ev.preventDefault();
        const f = form.elements.file.files[0]; if (!f) { showFormError(form, { message: '请选择文件。' }); return; }
        const wrap = el.querySelector('#version-progress-wrap'); wrap.hidden = false;
        const bar = el.querySelector('#version-progress'), txt = el.querySelector('#version-progress-text');
        const btn = el.querySelector('#version-submit'); btn.disabled = true; btn.textContent = '上传中…';
        try {
          const res = await uploadXhr(`/api/assets/${assetId}/versions`, new FormData(form), (pct) => { bar.value = pct; txt.textContent = `${pct}%`; });
          close(); toast('新版本已上传，素材状态回到草稿。'); loadAssetDetail(); if (onDone) onDone(res);
        } catch (err) { showFormError(form, err); btn.disabled = false; btn.textContent = '重新上传'; }
      });
    }
  });
}

function assetCanEdit(a) {
  return ['DRAFT', 'REJECTED'].includes(a.status) &&
    (ROLE === 'director' || ROLE === 'editor' || (ROLE === 'photographer' && a.uploader_id === USER_ID));
}
function assetReviewRender(r) {
  const label = r.decision === 'APPROVED' ? '通过' : '退回';
  const cls = r.decision === 'APPROVED' ? 'APPROVED' : 'REJECTED';
  return `<div class="doc-review decision-${cls}">
    <div class="review-head"><span class="badge badge-${cls.toLowerCase()}">${label}</span><strong>${esc(r.reviewer_name || '—')}</strong><span class="muted small">v${r.version_no ?? '—'} · ${fmtDT(r.created_at, true)}</span></div>
    ${r.comment ? `<p class="small">${esc(r.comment)}</p>` : ''}</div>`;
}

async function loadAssetDetail() {
  const assetId = PAGE_ID;
  if (!assetId) return;
  let a;
  try { a = await api(`/api/assets/${assetId}`); }
  catch (err) {
    $('#asset-actions').innerHTML = ''; $('#asset-preview').innerHTML = emptyBox(err.message); return;
  }
  window.__asset = a;
  document.title = `${a.title} · 素材 · 融媒工坊`;
  const setText = (sel, v) => { const el = $(sel); if (el) el.textContent = v ?? ''; };
  setText('#asset-title', a.title); setText('#asset-crumb-title', a.title);
  $('#asset-status-badge').innerHTML = statusBadge(a.status);
  $('#asset-meta-line').innerHTML = `<a href="/activities/${a.activity_id}">${esc(a.activity_title || '—')}</a><span>·</span><span>上传者 ${esc(a.uploader_name || '—')}</span><span>·</span><span>更新于 ${fmtDT(a.updated_at)}</span><span>·</span><span>v${a.current_version}</span>`;
  // preview
  const current = (a.versions || []).find((v) => v.version_no === a.current_version) || null;
  const preview = $('#asset-preview'), caption = $('#asset-preview-caption');
  if (current) {
    const kind = mediaKind(current.mime, current.original_filename), url = current.content_url || `/api/assets/${a.id}/versions/${current.version_no}/content`;
    if (kind === 'image') preview.innerHTML = `<img src="${esc(url)}" alt="${esc(a.title)}" loading="lazy">`;
    else if (kind === 'video') preview.innerHTML = `<video src="${esc(url)}" controls preload="metadata"></video>`;
    else if (kind === 'audio') preview.innerHTML = `<div class="audio-preview"><span class="audio-icon">♪</span><audio src="${esc(url)}" controls preload="metadata"></audio></div>`;
    else preview.innerHTML = `<div class="file-preview"><span class="file-big">${esc(mediaGlyph(current.mime, current.original_filename))}</span><a class="btn btn-ghost" href="${esc(url)}" target="_blank" rel="noopener">打开 / 下载文件</a></div>`;
    caption.innerHTML = `<span>${esc(current.original_filename || '')}</span><span>${bytesLabel(current.size)}</span><span>v${current.version_no}</span><span>${esc(current.mime || '')}</span>`;
  } else { preview.innerHTML = emptyBox('暂无版本文件。'); caption.innerHTML = ''; }
  // details
  const dl = $('#asset-detail-list');
  dl.innerHTML = [
    ['所属活动', a.activity_title ? `<a href="/activities/${a.activity_id}">${esc(a.activity_title)}</a>` : '—'],
    ['关联任务', a.task_title ? esc(a.task_title) : '—'],
    ['上传者', esc(a.uploader_name || '—')],
    ['当前版本', `v${a.current_version}（${esc(a.status === 'SUBMITTED' ? `送审 v${a.submitted_version_no ?? a.current_version}` : statusLabel(a.status))}）`],
    ['文件名', `<span class="mono small">${esc(a.original_filename || '—')}</span>`],
    ['类型', esc(a.mime || '—')],
    ['大小', bytesLabel(a.size)],
    ['SHA-256', `<span class="mono small hash" title="${esc(a.sha256 || '')}">${esc(a.sha256 || '—')}</span>`],
    ['标签', (a.tags || []).length ? a.tags.map((t) => `<span class="chip chip-soft">${esc(t)}</span>`).join(' ') : '—'],
    ['描述', a.description ? esc(a.description) : '—'],
    ['创建时间', fmtDT(a.created_at)], ['更新时间', fmtDT(a.updated_at)]
  ].map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join('');
  // edit / upload buttons
  const editBtn = $('#edit-asset-btn'), uploadBtn = $('#upload-version-btn');
  const canEdit = assetCanEdit(a);
  if (editBtn) editBtn.hidden = !canEdit;
  if (uploadBtn) uploadBtn.hidden = !canEdit;
  // actions
  const acts = [];
  if (canEdit) acts.push(`<button class="btn btn-primary" type="button" data-asset-action="submit">提交审核</button>`);
  if (a.status === 'SUBMITTED' && ROLE === 'director') acts.push(`<button class="btn btn-primary" type="button" data-asset-action="approve">通过</button><button class="btn btn-ghost" type="button" data-asset-action="reject">退回</button>`);
  if (a.status === 'APPROVED' && (ROLE === 'director' || ROLE === 'editor' || (ROLE === 'photographer' && a.uploader_id === USER_ID))) acts.push(`<button class="btn btn-primary" type="button" data-asset-action="publish">发布</button>`);
  if (a.status === 'PUBLISHED' && ROLE === 'director') acts.push(`<button class="btn btn-ghost" type="button" data-asset-action="archive">归档</button>`);
  $('#asset-actions').innerHTML = acts.join('');
  // versions
  const vers = $('#asset-versions');
  const vlist = (a.versions || []).slice().sort((x, y) => y.version_no - x.version_no);
  vers.innerHTML = vlist.length ? vlist.map((v) => `<div class="list-row asset-version">
    <div class="row between"><div><strong>v${v.version_no}</strong> <span class="muted small">${esc(v.creator_name || '—')} · ${fmtDT(v.created_at, true)}</span></div><a class="link small" href="${esc(v.content_url || `/api/assets/${a.id}/versions/${v.version_no}/content`)}" target="_blank" rel="noopener">查看文件</a></div>
    <div class="muted small">${esc(v.original_filename || '')} · ${bytesLabel(v.size)} · <span class="mono">${esc(String(v.sha256 || '').slice(0, 12))}…</span></div>
    ${v.note ? `<p class="small">${esc(v.note)}</p>` : ''}
  </div>`).join('') : emptyBox('暂无版本。');
  // workflow + backup
  const wf = $('#asset-workflow');
  try {
    const b = await api(`/api/assets/${assetId}/backup-status`);
    const latest = (b.jobs || [])[0];
    wf.innerHTML = `<div class="workflow-line"><span>当前状态</span>${statusBadge(a.status)}</div>
      <div class="workflow-line"><span>送审版本</span><strong>${a.submitted_version_no ? 'v' + a.submitted_version_no : '—'}</strong></div>
      <div class="workflow-line"><span>当前版本备份</span><span class="badge badge-${esc(String(a.backup_status || '').toLowerCase())}">${esc(BACKUP_LABELS[a.backup_status] || a.backup_status || '—')}</span></div>
      <div class="workflow-line"><span>备份更新时间</span><span class="muted small">${fmtDT(a.backup_updated_at)}</span></div>
      ${latest ? `<div class="backup-mini"><div class="muted small">最近任务 #${latest.id} · v${latest.version_no} · ${latest.attempts}/${latest.max_attempts} 次 · ${fmtDT(latest.updated_at, true)}</div>
        ${latest.last_error ? `<p class="form-error">${esc(latest.last_error)}</p>` : ''}
        ${(ROLE === 'director' && ['FAILED', 'PENDING'].includes(latest.status)) ? `<button class="btn btn-sm btn-ghost" type="button" data-retry-backup="${latest.id}">重试备份</button>` : ''}</div>` : ''}`;
  } catch (_) { wf.innerHTML = emptyBox('备份状态暂不可用。'); }
  // reviews
  try { const r = await api(`/api/assets/${assetId}/reviews`); const rv = (r.items || []).slice().reverse(); $('#asset-reviews').innerHTML = rv.length ? rv.map(assetReviewRender).join('') : emptyBox('还没有审核记录。'); }
  catch (_) { $('#asset-reviews').innerHTML = emptyBox('审核记录暂不可用。'); }
  $('#edit-asset-btn').onclick = () => openAssetEditModal(a);
  $('#upload-version-btn').onclick = () => openAssetVersionModal(assetId, () => loadAssetDetail());
}

function initAssetDetail() {
  if (!PAGE_ID) return;
  $('#asset-actions').addEventListener('click', async (ev) => {
    const btn = ev.target.closest('[data-asset-action]'); if (!btn) return;
    const action = btn.dataset.assetAction;
    const a = window.__asset; if (!a) return;
    let path = '', payload = {}, promptTitle = '';
    if (action === 'submit') {
      if (!(await confirmBox('确认把这个素材的当前版本提交审核？提交后不能再编辑，直到被退回。', '提交审核'))) return;
      path = 'submit';
    } else if (action === 'approve') {
      const v = await promptText({ title: '通过素材审核', label: '审核意见（可选）', value: '', ok: '确认通过' });
      if (v === null) return; payload = { comment: v }; path = 'approve';
    } else if (action === 'reject') {
      const v = await promptText({ title: '退回素材审核', label: '退回原因', required: true, ok: '确认退回' });
      if (v === null) return; payload = { comment: v }; path = 'reject';
    } else if (action === 'publish') {
      if (!(await confirmBox('确认发布该素材？发布后将对审阅账号可见。', '发布'))) return;
      path = 'publish';
    } else if (action === 'archive') {
      if (!(await confirmBox('确认归档该素材？归档前请确保备份已成功。', '归档'))) return;
      path = 'archive';
    }
    if (!path) return;
    setBtnBusy(btn, true);
    try {
      await api(`/api/assets/${PAGE_ID}/${path}`, { method: 'POST', json: payload });
      toast('操作成功。'); await loadAssetDetail();
    } catch (err) {
      setBtnBusy(btn, false);
      if (err.code === 'BACKUP_NOT_READY') toast('备份尚未成功，暂时不能归档。请到备份中心查看并重试。', 'err', 6000);
      else toast(err.message, 'err');
    }
  });
  const wf = $('#asset-workflow');
  if (wf) wf.addEventListener('click', async (ev) => {
    const btn = ev.target.closest('[data-retry-backup]'); if (!btn) return;
    btn.disabled = true;
    try { await api(`/api/backup-jobs/${btn.dataset.retryBackup}/retry`, { method: 'POST', json: {} }); toast('已重新排队备份任务。'); await loadAssetDetail(); }
    catch (err) { toast(err.message, 'err'); btn.disabled = false; }
  });
  loadAssetDetail();
  onLive(() => { if (!document.hidden) loadAssetDetail(); }, 500);
}

/* -------------------------------------------------------------- documents --- */
async function openDocumentCreateModal(presetActivityId) {
  let acts = [];
  try { acts = ((await api('/api/activities?per_page=100')).items || []).filter((a) => a.status === 'OPEN'); } catch (err) { toast(err.message, 'err'); return; }
  if (!acts.length) { toast('当前没有进行中的活动，请先创建或开启一个活动。', 'err'); return; }
  const opts = acts.map((a) => `<option value="${a.id}" ${String(a.id) === String(presetActivityId) ? 'selected' : ''}>${esc(a.title)}</option>`).join('');
  modalOpen({
    title: '新建文稿',
    body: `<form id="doc-create-form" class="form-grid">
      <label class="field"><span>所属活动</span><select name="activity_id" required>${opts}</select></label>
      <label class="field"><span>文稿类型</span><select name="doc_type" required><option value="NEWS">新闻稿</option><option value="PUSH">推送稿</option></select></label>
      <label class="field full"><span>标题</span><input name="title" maxlength="200" required autocomplete="off"></label>
      <label class="field full"><span>正文</span><textarea name="content" rows="10" maxlength="200000" required placeholder="开始写作…" spellcheck="false"></textarea></label>
      <label class="field full"><span>变更说明（可选）</span><input name="change_summary" maxlength="500" placeholder="初始版本"></label>
      <div class="form-error full" hidden></div>
    </form>`,
    className: 'modal-wide',
    foot: `<button class="btn btn-ghost" type="button" data-modal-close>取消</button><button class="btn btn-primary" type="submit" form="doc-create-form">创建文稿</button>`,
    onReady(el, close) {
      const form = el.querySelector('#doc-create-form');
      form.addEventListener('submit', async (ev) => {
        ev.preventDefault();
        const f = form.elements;
        const payload = {
          activity_id: Number(f.activity_id.value), doc_type: f.doc_type.value,
          title: f.title.value.trim(), content: f.content.value,
          change_summary: f.change_summary.value.trim() || '初始版本'
        };
        if (!payload.title) { showFormError(form, { message: '请填写标题。' }); return; }
        const btn = el.querySelector('[form="doc-create-form"]'); setBtnBusy(btn, true);
        try {
          const res = await api('/api/documents', { method: 'POST', json: payload });
          close(); toast('文稿已创建。'); location.href = `/documents/${res.document.id}`;
        } catch (err) { showFormError(form, err); setBtnBusy(btn, false); }
      });
    }
  });
}

function initDocuments() {
  const list = $('#document-list'), loadMore = $('#document-load-more'), count = $('#document-count');
  if (!list) return;
  const state = { page: 1, pages: 1, seq: 0 };
  const fields = { q: $('#document-search'), type: $('#document-type-filter'), status: $('#document-status-filter'), activity: $('#document-activity-filter') };
  function query() {
    const p = new URLSearchParams();
    if (fields.q && fields.q.value.trim()) p.set('q', fields.q.value.trim());
    if (fields.type && fields.type.value) p.set('doc_type', fields.type.value);
    if (fields.status && fields.status.value) p.set('status', fields.status.value);
    if (fields.activity && fields.activity.value) p.set('activity_id', fields.activity.value);
    return p;
  }
  function card(d) {
    return `<a class="card doc-card" href="/documents/${d.id}">
      <div class="doc-card-top">
        <span class="badge badge-type">${esc(docTypeLabel(d.doc_type))}</span>
        <span class="badge badge-${esc(String(d.status || '').toLowerCase())}">${esc(statusLabel(d.status))}</span>
      </div>
      <h3>${esc(d.title)}</h3>
      <p class="muted small clamp-2">${esc(d.activity_title || '—')}</p>
      <div class="doc-card-foot">
        <span class="owner-line"><span class="avatar xs">${esc((d.owner_name || '—').slice(0, 1))}</span>${esc(d.owner_name || '—')}</span>
        <span class="chip">v${d.current_version_no}</span>
        <time class="muted small">${esc(fmtDT(d.updated_at, true))}</time>
        <span class="arrow-link">查看 →</span>
      </div></a>`;
  }
  async function load(reset) {
    if (reset) state.page = 1;
    const p = query(); p.set('page', String(state.page)); p.set('per_page', '20');
    const mine = ++state.seq;
    try {
      const d = await api('/api/documents?' + p.toString());
      if (mine !== state.seq) return;
      state.pages = d.pages || 1;
      if (reset) list.innerHTML = '';
      if (!(d.items || []).length && reset) list.innerHTML = emptyBox('没有找到符合条件的文稿。');
      else list.insertAdjacentHTML('beforeend', (d.items || []).map(card).join(''));
      if (count) count.textContent = `共 ${d.total} 篇文稿`;
      if (loadMore) loadMore.hidden = state.page >= state.pages;
    } catch (err) { if (mine === state.seq) list.innerHTML = emptyBox(err.message); }
  }
  const refilter = debounce(() => load(true), 250);
  Object.values(fields).forEach((el) => { if (el) el.addEventListener(el.tagName === 'SELECT' ? 'change' : 'input', refilter); });
  if (loadMore) loadMore.addEventListener('click', () => { if (state.page < state.pages) { state.page++; load(false); } });
  const nb = $('#new-doc-btn'); if (nb) nb.addEventListener('click', () => openDocumentCreateModal(''));
  load(true);
  onLive(() => load(true), 1000);
}

function docCollabRole(d) {
  const c = (d.collaborators || []).find((x) => Number(x.user_id) === USER_ID);
  return c ? c.role : '';
}
function canEditDoc(d) {
  if (d.status !== 'DRAFT') return false;
  if (ROLE === 'director' || d.owner_id === USER_ID) return true;
  return d.doc_type === 'PUSH' && ['EDITOR', 'CONTRIBUTOR'].includes(docCollabRole(d));
}
function canSubmitDoc(d) { return d.status === 'DRAFT' && (ROLE === 'director' || d.owner_id === USER_ID); }
function canManageDoc(d) { return ROLE === 'director' || d.owner_id === USER_ID; }
function canReviewDoc(d) { return d.status === 'SUBMITTED' && ROLE === 'director'; }
function renderDiff(text) {
  return String(text || '').split('\n').map((line) => {
    let cls = '';
    if (line.startsWith('+++') || line.startsWith('---')) cls = 'diff-file';
    else if (line.startsWith('@@')) cls = 'diff-hunk';
    else if (line.startsWith('+')) cls = 'diff-add';
    else if (line.startsWith('-')) cls = 'diff-del';
    return `<span class="diff-line ${cls}">${esc(line) || ' '}</span>`;
  }).join('');
}
function docDecisionCard(r) {
  const approved = r.decision === 'APPROVED';
  return `<div class="doc-review decision-${approved ? 'approved' : 'rejected'}">
    <div class="review-head"><span class="badge badge-${approved ? 'approved' : 'rejected'}">${approved ? '审核通过' : '退回修改'}</span>
      <strong>${esc(r.reviewer_name || '—')}</strong><span class="muted small">v${r.version_no ?? '—'} · ${esc(fmtDT(r.created_at, true))}</span></div>
    ${r.comment ? `<p class="small">${esc(r.comment)}</p>` : ''}</div>`;
}

function initDocumentDetail() {
  const docId = PAGE_ID;
  if (!docId) return;
  let doc = null;
  let dirty = false;
  let savedTitle = '';
  let savedContent = '';
  let conflict = null;
  let loadSeq = 0;

  const titleInput = $('#doc-title-input'), contentInput = $('#doc-content-input');
  const summaryInput = $('#doc-change-summary');
  const statusEl = $('#doc-editor-status'), conflictBox = $('#doc-conflict');
  const saveBtn = $('#doc-save-btn'), submitBtn = $('#doc-submit-btn');

  function markDirty() {
    if (!doc) return;
    dirty = (titleInput.value !== savedTitle) || (contentInput.value !== savedContent);
    updateEditorStatus();
  }
  function updateEditorStatus() {
    if (!doc) return;
    if (statusEl) {
      if (dirty) statusEl.innerHTML = `<span class="dot dot-warn"></span>未保存的修改 · ${contentInput.value.length} 字 · 基于 v${doc.current_version_no}`;
      else statusEl.innerHTML = `<span class="dot dot-ok"></span>已保存 · ${contentInput.value.length} 字 · 当前 v${doc.current_version_no}`;
    }
  }
  function showConflict(details, message) {
    conflict = details || {};
    if (!conflictBox) return;
    const latest = conflict.latest || {};
    conflictBox.hidden = false;
    conflictBox.innerHTML = `<div class="conflict-row">
      <div><strong>检测到版本冲突</strong>：你正在编辑的基准版本 v${esc(details.base_version_no ?? '')} 已过期，当前最新为 v${esc(details.current_version_no ?? latest.version_no ?? '')}。
      ${latest.change_summary ? `<span class="muted small">最新版本说明：${esc(latest.change_summary)}</span>` : ''}</div>
      <div class="row gap-10"><button class="btn btn-sm btn-primary" type="button" data-conflict-refresh>刷新为最新版本</button>
      <button class="btn btn-sm btn-ghost" type="button" data-conflict-compare>对比我的修改</button></div></div>`;
  }
  function clearConflict() { conflict = null; if (conflictBox) { conflictBox.hidden = true; conflictBox.innerHTML = ''; } }

  function fitEditor(d, force) {
    const editable = canEditDoc(d);
    const canSub = canSubmitDoc(d);
    titleInput.disabled = !editable; contentInput.readOnly = !editable;
    summaryInput.disabled = !editable;
    saveBtn.hidden = !editable; submitBtn.hidden = !canSub;
    if (force || !dirty) {
      const current = d.current_version || (d.versions || []).find((v) => v.version_no === d.current_version_no);
      savedTitle = d.title || '';
      savedContent = current ? (current.content || '') : '';
      if (titleInput.value !== savedTitle) titleInput.value = savedTitle;
      if (contentInput.value !== savedContent) contentInput.value = savedContent;
      dirty = false;
      summaryInput.value = '';
    }
    updateEditorStatus();
  }

  function renderActions(d) {
    const el = $('#doc-actions'); if (!el) return;
    const b = [];
    if (canReviewDoc(d)) b.push(`<button class="btn btn-primary" type="button" data-doc-action="approve">通过审核</button><button class="btn btn-ghost" type="button" data-doc-action="return">退回修改</button>`);
    if (d.status === 'APPROVED' && canManageDoc(d)) b.push(`<button class="btn btn-primary" type="button" data-doc-action="publish">发布文稿</button>`);
    if (d.status === 'PUBLISHED' && canManageDoc(d)) b.push(`<button class="btn btn-ghost" type="button" data-doc-action="unpublish">取消发布</button><button class="btn btn-ghost" type="button" data-doc-action="archive">归档</button>`);
    if (d.status === 'PUBLISHED' && d.doc_type === 'NEWS' && ['director', 'editor'].includes(ROLE)) b.push(`<button class="btn btn-ghost" type="button" data-doc-action="copy-to-push">复制为推送稿</button>`);
    el.innerHTML = b.join('');
  }

  function renderVersions(d) {
    const el = $('#doc-versions'); if (!el) return;
    const versions = (d.versions || []).slice().sort((a, b) => b.version_no - a.version_no);
    if (!versions.length) { el.innerHTML = emptyBox('暂无版本记录。'); return; }
    function tag(v) {
      const arr = [];
      if (v.version_no === d.current_version_no) arr.push('<span class="chip">当前版本</span>');
      if (d.submitted_version_id === v.id) arr.push('<span class="badge badge-submitted">送审</span>');
      if (d.approved_version_id === v.id) arr.push('<span class="badge badge-approved">已通过</span>');
      if (d.published_version_id === v.id) arr.push('<span class="badge badge-published">已发布</span>');
      if (d.last_returned_version_no === v.version_no) arr.push('<span class="badge badge-rejected">被退回</span>');
      return arr.join(' ');
    }
    el.innerHTML = versions.map((v) => `<details class="version-entry">
      <summary><strong>v${v.version_no}</strong> ${tag(v)}<span class="muted small">${esc(v.author_name || '—')} · ${esc(fmtDT(v.created_at, true))}</span></summary>
      <div class="version-body">
        <div class="muted small">基准：${v.base_version_no ? 'v' + v.base_version_no : '—'} · 变更说明：${esc(v.change_summary || '—')}${v.source_change_request_id ? ' · 来源变更请求 #' + v.source_change_request_id : ''}</div>
        <div class="muted small mono">hash ${esc(v.content_hash || '—')}</div>
        <pre class="version-content">${esc(v.content || '')}</pre>
      </div></details>`).join('');
    const from = $('#diff-from'), to = $('#diff-to');
    if (from && to) {
      const opts = versions.slice().sort((a, b) => a.version_no - b.version_no).map((v) => `<option value="${v.version_no}">v${v.version_no}</option>`).join('');
      from.innerHTML = opts; to.innerHTML = opts;
      if (versions.length > 1) { from.value = String(versions[1].version_no); to.value = String(versions[0].version_no); }
      else { from.value = to.value = String(versions[0].version_no); }
    }
  }

  function renderCRs(d) {
    const wrap = $('#doc-change-requests'), countEl = $('#doc-cr-count'); if (!wrap) return;
    const crs = d.change_requests || [];
    if (countEl) countEl.textContent = d.open_change_requests ? String(d.open_change_requests) : '';
    const wrapCreate = $('#cr-create-wrap');
    if (wrapCreate) wrapCreate.hidden = !(['SUBMITTED', 'APPROVED', 'PUBLISHED'].includes(d.status) && ROLE !== 'viewer' && ROLE !== '');
    if (!crs.length) { wrap.innerHTML = emptyBox('还没有变更请求。'); return; }
    wrap.innerHTML = crs.map((cr) => {
      const open = cr.status === 'OPEN';
      const answer = open && canManageDoc(d)
        ? `<button class="btn btn-sm btn-primary" type="button" data-cr-action="accept" data-cr-id="${cr.id}" ${d.status !== 'DRAFT' ? 'disabled title="稿件须先回到草稿状态才能采纳"' : ''}>采纳</button>
           <button class="btn btn-sm btn-ghost" type="button" data-cr-action="reject" data-cr-id="${cr.id}">驳回</button>` : '';
      const withdraw = open && cr.proposer_id === USER_ID ? `<button class="btn btn-sm btn-ghost" type="button" data-cr-action="withdraw" data-cr-id="${cr.id}">撤回</button>` : '';
      const hint = open && canManageDoc(d) && d.status !== 'DRAFT' ? '<p class="muted small">当前稿件不在草稿状态；先由导演退回草稿后再采纳。</p>' : '';
      return `<div class="change-request">
        <div class="row between"><strong>#${cr.id} 基于 v${esc(cr.base_version_no ?? '—')}</strong>${statusBadge(cr.status)}</div>
        <p class="small"><strong>${esc(cr.proposer_name || '—')}</strong> · ${esc(fmtDT(cr.created_at, true))}</p>
        <p>${esc(cr.change_summary || '')}</p>
        <details><summary>查看建议正文</summary><pre class="version-content">${esc(cr.proposed_content || '')}</pre></details>
        ${cr.review_comment ? `<p class="muted small">处理意见：${esc(cr.review_comment)}</p>` : ''}
        ${cr.resolved_version_no ? `<p class="small">已采纳为 v${cr.resolved_version_no}</p>` : ''}
        <div class="row gap-10">${answer}${withdraw}</div>${hint}</div>`;
    }).join('');
  }

  function renderCollabs(d) {
    const wrap = $('#doc-collaborators'); if (!wrap) return;
    const form = $('#collaborator-form'); if (form) form.hidden = !canManageDoc(d);
    const list = d.collaborators || [];
    if (!list.length) { wrap.innerHTML = emptyBox('尚未添加协作者。'); return; }
    wrap.innerHTML = list.map((c) => `<div class="list-row collab-row">
      <span><strong>${esc(c.name || '—')}</strong> <span class="muted small">${esc(c.email || '')}</span></span>
      <span class="chip">${c.role === 'EDITOR' ? '协作编辑' : '记者/通讯员'}</span>
      ${canManageDoc(d) ? `<button class="btn btn-sm btn-ghost" type="button" data-collab-remove="${c.user_id}">移除</button>` : ''}
    </div>`).join('');
  }

  function renderReviews(d) {
    const el = $('#doc-reviews'); if (!el) return;
    const items = (d.reviews || []).slice().sort((a, b) => new Date(b.created_at) - new Date(a.created_at));
    el.innerHTML = items.length ? items.map(docDecisionCard).join('') : emptyBox('还没有审核记录。');
  }

  function helpText(d) {
    const editable = canEditDoc(d);
    if (d.status === 'DRAFT') {
      if (editable) return '正文或标题改动后请点“保存草稿”。内容变化会生成新版本并记录变更说明；保存冲突时会提示刷新或对比。';
      return '草稿只读：只有所有者、导演，或推送稿的被分配协作者可以编辑。';
    }
    if (d.status === 'SUBMITTED') return '文稿已送审，不能再直接编辑。如需修改，请在“变更请求”里提出建议；等导演退回草稿后再采纳。';
    if (d.status === 'APPROVED') return '审核已通过。所有者或导演可以发布；如需修改请先变更请求并由导演退回。';
    if (d.status === 'PUBLISHED') return '文稿已发布。可以取消发布后修改，或归档保留全部版本。';
    if (d.status === 'ARCHIVED') return '文稿已归档，版本和审核记录仍可查看。';
    return '按审核流程操作。';
  }

  function renderDoc(d, forceEditor) {
    doc = d;
    document.title = `${d.title} · 文稿 · 融媒工坊`;
    $('#doc-title').textContent = d.title;
    $('#doc-crumb-title').textContent = d.title;
    $('#doc-status-badge').innerHTML = statusBadge(d.status);
    $('#doc-meta').innerHTML = `<a href="/activities/${d.activity_id}">${esc(d.activity_title || '—')}</a><span>·</span><span class="badge badge-type">${esc(docTypeLabel(d.doc_type))}</span><span>·</span><span>所有者 ${esc(d.owner_name || '—')}</span><span>·</span><span>v${d.current_version_no}</span><span>·</span><span>更新 ${esc(fmtDT(d.updated_at))}</span>`;
    renderActions(d);
    fitEditor(d, forceEditor);
    renderVersions(d);
    renderReviews(d);
    renderCRs(d);
    renderCollabs(d);
    const side = $('#doc-side-info');
    if (side) side.innerHTML = [
      ['所属活动', `<a href="/activities/${d.activity_id}">${esc(d.activity_title || '—')}</a>`],
      ['文稿类型', esc(docTypeLabel(d.doc_type))],
      ['所有者', esc(d.owner_name || '—')],
      ['状态', statusBadge(d.status)],
      ['当前版本', `v${d.current_version_no}`],
      ['版本总数', String((d.versions || []).length)],
      ['基准版本', d.current_version && d.current_version.base_version_no ? `v${d.current_version.base_version_no}` : '—'],
      ['创建时间', esc(fmtDT(d.created_at))], ['更新时间', esc(fmtDT(d.updated_at))]
    ].map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join('');
    const vs = $('#doc-version-summary'), cv = d.current_version;
    if (vs) vs.innerHTML = cv ? [
      ['版本号', `v${cv.version_no}`], ['作者', esc(cv.author_name || '—')], ['创建时间', esc(fmtDT(cv.created_at))],
      ['变更说明', esc(cv.change_summary || '—')], ['字数', String((cv.content || '').length)],
      ['内容 SHA-256', `<span class="mono small hash">${esc(cv.content_hash || '—')}</span>`]
    ].map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join('') : emptyBox('暂无当前版本。');
    const help = $('#doc-help-text'); if (help) help.textContent = helpText(d);
  }

  async function loadDoc(force) {
    const seq = ++loadSeq;
    try {
      const res = await api(`/api/documents/${docId}`);
      if (seq !== loadSeq) return;
      if (dirty && !force) { doc = res.document; return; }
      renderDoc(res.document, !!force);
    } catch (err) { toast(err.message, 'err'); }
  }

  async function saveDraft(silentOk = false) {
    if (!doc) return false;
    if (!canEditDoc(doc)) { toast('当前文稿不可编辑。', 'err'); return false; }
    if (!dirty) { if (!silentOk) toast('没有需要保存的改动。'); return true; }
    const title = titleInput.value.trim();
    if (!title) { toast('标题不能为空。', 'err'); titleInput.focus(); return false; }
    setBtnBusy(saveBtn, true, '保存中…');
    try {
      const payload = { base_version_no: doc.current_version_no, title, content: contentInput.value };
      if (summaryInput.value.trim()) payload.change_summary = summaryInput.value.trim();
      const res = await api(`/api/documents/${docId}/draft`, { method: 'PUT', json: payload });
      clearConflict();
      dirty = false;
      const savedDoc = res.document;
      const cv = savedDoc.current_version;
      savedTitle = savedDoc.title; savedContent = cv ? (cv.content || '') : contentInput.value;
      renderDoc(savedDoc, true);
      if (!silentOk) toast('草稿已保存' + (savedDoc.current_version_no !== doc.current_version_no || (cv && cv.version_no > 1) ? '，已生成新版本 v' + savedDoc.current_version_no + '。' : '。'));
      return true;
    } catch (err) {
      if (err.code === 'VERSION_MISMATCH' || err.status === 409 && err.details && err.details.current_version_no) {
        showConflict(err.details, err.message); toast('保存失败：文稿已被更新，请刷新或对比后再保存。', 'err', 6000);
      } else toast(err.message, 'err');
      return false;
    } finally { setBtnBusy(saveBtn, false); }
  }

  titleInput.addEventListener('input', markDirty);
  contentInput.addEventListener('input', markDirty);

  saveBtn.addEventListener('click', () => saveDraft(false));

  submitBtn.addEventListener('click', async () => {
    if (!doc) return;
    if (dirty) { const ok = await saveDraft(true); if (!ok) return; }
    if (!(await confirmBox('确认提交当前版本审核？提交后文稿进入待审核状态，暂不可编辑。', '提交审核'))) return;
    try { const res = await api(`/api/documents/${docId}/submit`, { method: 'POST', json: {} }); toast('已提交审核。'); dirty = false; renderDoc(res.document, true); }
    catch (err) { toast(err.message, 'err'); }
  });

  const actions = $('#doc-actions');
  if (actions) actions.addEventListener('click', async (ev) => {
    const btn = ev.target.closest('[data-doc-action]'); if (!btn || !doc) return;
    const action = btn.dataset.docAction;
    let path = '', payload = {}, okMsg = '';
    if (action === 'approve') {
      const comment = await promptText({ title: '通过文稿审核', label: '审核意见（可选）', ok: '确认通过' });
      if (comment === null) return; path = 'approve'; payload = { comment }; okMsg = '审核已通过。';
    } else if (action === 'return') {
      const comment = await promptText({ title: '退回文稿修改', label: '退回原因', required: true, ok: '确认退回' });
      if (comment === null) return; path = 'return'; payload = { comment }; okMsg = '文稿已退回草稿。';
    } else if (action === 'publish') {
      if (!(await confirmBox('确认发布这篇文稿？'))) return;
      path = 'publish'; okMsg = '文稿已发布。';
    } else if (action === 'unpublish') {
      if (!(await confirmBox('确认取消发布？文稿将回到“已审核”状态。'))) return;
      path = 'unpublish'; okMsg = '已取消发布。';
    } else if (action === 'archive') {
      if (!(await confirmBox('确认归档这篇文稿？归档后保留版本和审核记录。'))) return;
      path = 'archive'; okMsg = '文稿已归档。';
    } else if (action === 'copy-to-push') {
      const title = await promptText({ title: '复制为推送稿', label: '推送稿标题（可修改）', value: `${doc.title}（推送稿）`, required: true, ok: '生成推送稿' });
      if (title === null) return;
      try { const res = await api(`/api/documents/${docId}/copy-to-push`, { method: 'POST', json: { title } }); toast('推送稿已生成。'); location.href = `/documents/${res.document.id}`; }
      catch (err) { toast(err.message, 'err'); }
      return;
    }
    if (!path) return;
    setBtnBusy(btn, true);
    try { const res = await api(`/api/documents/${docId}/${path}`, { method: 'POST', json: payload }); dirty = false; toast(okMsg); renderDoc(res.document, true); clearConflict(); }
    catch (err) { toast(err.message, 'err'); setBtnBusy(btn, false); }
  });

  const tabs = $$('.doc-tab[data-doc-tab]');
  tabs.forEach((btn) => btn.addEventListener('click', () => {
    tabs.forEach((b) => { b.classList.toggle('active', b === btn); b.setAttribute('aria-selected', String(b === btn)); });
    $$('.doc-pane').forEach((p) => p.classList.toggle('active', p.id === 'doc-pane-' + btn.dataset.docTab));
  }));

  const diffForm = $('#diff-form');
  if (diffForm) diffForm.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const from = $('#diff-from').value, to = $('#diff-to').value;
    if (!from || !to) { toast('请选择要对比的两个版本。', 'err'); return; }
    try {
      const res = await api(`/api/documents/${docId}/diff?from=${encodeURIComponent(from)}&to=${encodeURIComponent(to)}`);
      const out = $('#diff-output'); out.hidden = false;
      out.innerHTML = (res.diff ? renderDiff(res.diff) : '<span class="muted">两个版本正文相同。</span>');
    } catch (err) { toast(err.message, 'err'); }
  });

  const crWrap = $('#doc-change-requests');
  if (crWrap) crWrap.addEventListener('click', async (ev) => {
    const btn = ev.target.closest('[data-cr-action]'); if (!btn || !doc) return;
    const action = btn.dataset.crAction, crId = btn.dataset.crId;
    let path = '', payload = {}, okMsg = '';
    if (action === 'withdraw') {
      if (!(await confirmBox('确认撤回这条变更请求？'))) return;
      path = 'withdraw'; okMsg = '变更请求已撤回。';
    } else if (action === 'accept') {
      if (doc.status !== 'DRAFT') { toast('稿件须先回到草稿状态才能采纳变更请求。', 'err'); return; }
      const comment = await promptText({ title: '采纳变更请求', label: '处理意见（可选）', ok: '确认采纳' });
      if (comment === null) return;
      path = 'accept'; payload = comment ? { comment } : {}; okMsg = '已采纳，生成新草稿版本。';
    } else if (action === 'reject') {
      const comment = await promptText({ title: '驳回归档变更请求', label: '驳回原因', required: true, ok: '确认驳回' });
      if (comment === null) return;
      path = 'reject'; payload = { comment }; okMsg = '变更请求已驳回。';
    }
    if (!path) return;
    setBtnBusy(btn, true);
    try { await api(`/api/change-requests/${crId}/${path}`, { method: 'POST', json: payload }); toast(okMsg); clearConflict(); dirty = false; await loadDoc(true); }
    catch (err) { toast(err.message, 'err'); setBtnBusy(btn, false); }
  });

  const toggle = $('#new-cr-toggle'), crForm = $('#change-request-form');
  if (toggle && crForm) toggle.addEventListener('click', () => {
    crForm.hidden = !crForm.hidden;
    if (!crForm.hidden) { const proposed = $('#cr-proposed'); if (proposed && !proposed.value) proposed.value = contentInput.value; $('#cr-summary').focus(); }
  });
  const crCancel = $('#cr-cancel-btn'); if (crCancel && crForm) crCancel.addEventListener('click', () => { crForm.hidden = true; });
  if (crForm) crForm.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    if (!doc) return;
    const base = doc.current_version;
    if (!base) { toast('当前文稿没有版本，无法提交变更请求。', 'err'); return; }
    const summary = $('#cr-summary').value.trim(), proposed = $('#cr-proposed').value;
    if (!summary) { toast('请填写变更说明。', 'err'); return; }
    try {
      await api(`/api/documents/${docId}/change-requests`, { method: 'POST', json: { base_version_id: base.id, proposed_content: proposed, change_summary: summary } });
      crForm.hidden = true; crForm.reset(); toast('变更请求已提交。'); await loadDoc(true);
    } catch (err) { toast(err.message, 'err'); }
  });

  const collabWrap = $('#doc-collaborators');
  if (collabWrap) collabWrap.addEventListener('click', async (ev) => {
    const btn = ev.target.closest('[data-collab-remove]'); if (!btn) return;
    if (!(await confirmBox('确认移除该协作者？'))) return;
    try { await api(`/api/documents/${docId}/collaborators/${btn.dataset.collabRemove}`, { method: 'DELETE' }); toast('协作者已移除。'); await loadDoc(true); }
    catch (err) { toast(err.message, 'err'); }
  });
  const collabForm = $('#collaborator-form');
  if (collabForm) collabForm.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const email = $('#collab-email').value.trim(), role = $('#collab-role').value;
    if (!email) return;
    try { await api(`/api/documents/${docId}/collaborators`, { method: 'POST', json: { email, role } }); toast('协作者已添加。'); collabForm.reset(); await loadDoc(true); }
    catch (err) { toast(err.message, 'err'); }
  });

  if (conflictBox) conflictBox.addEventListener('click', async (ev) => {
    const refresh = ev.target.closest('[data-conflict-refresh]'), compare = ev.target.closest('[data-conflict-compare]');
    if (refresh) { clearConflict(); dirty = false; await loadDoc(true); toast('已载入最新版本。'); }
    if (compare) {
      try {
        const fresh = (await api(`/api/documents/${docId}`)).document;
        const latest = fresh.current_version || {};
        modalOpen({
          title: '对比：我的编辑 vs 最新版本', className: 'modal-wide',
          body: `<div class="diff-compare-grid">
            <div><h3>我的未保存修改（基于 v${esc(conflict && conflict.base_version_no !== undefined ? conflict.base_version_no : '?')}）</h3><pre class="version-content">${esc(contentInput.value)}</pre></div>
            <div><h3>最新版本 v${esc(latest.version_no ?? '?')}（${esc(fresh.updated_at ? fmtDT(fresh.updated_at, true) : '—')}）</h3><pre class="version-content">${esc(latest.content || '')}</pre></div>
          </div><p class="muted small">确认后可关闭本窗口，点击“刷新为最新版本”重新编辑；未保存的文字可先复制留存。</p>`,
          foot: `<button class="btn btn-primary" type="button" data-modal-close>关闭</button>`
        });
      } catch (err) { toast(err.message, 'err'); }
    }
  });

  $('#doc-save-btn').addEventListener('click', () => {});
  loadDoc(true);
  onLive(() => { if (!document.hidden && !dirty) loadDoc(false); }, 700);
}

/* ----------------------------------------------------------- review inbox --- */
function initReviewInbox() {
  const list = $('#review-inbox-list'), count = $('#review-inbox-count');
  let kind = '';
  function item(it) {
    const url = it.url || (it.kind === 'asset' ? `/assets/${it.id}` : `/documents/${it.id}`);
    const type = it.kind === 'asset' ? '素材' : '文稿';
    return `<div class="card review-item">
      <div class="review-item-main">
        <div class="row wrap gap-10"><span class="badge badge-type">${esc(type)}</span>${it.doc_type ? `<span class="chip">${esc(docTypeLabel(it.doc_type))}</span>` : ''}${statusBadge(it.status)}</div>
        <h3><a href="${esc(url)}">${esc(it.title)}</a></h3>
        <p class="muted small"><a href="/activities/${it.activity_id}">${esc(it.activity_title || '—')}</a> · 送审人 ${esc(it.owner_name || '—')} · v${esc(it.version_no ?? '—')} · 更新 ${esc(fmtDT(it.updated_at, true))}</p>
      </div>
      <a class="btn btn-ghost" href="${esc(url)}">查看并审核 →</a>
    </div>`;
  }
  async function load() {
    if (!list) return;
    try {
      const data = await api('/api/review-inbox' + (kind ? '?kind=' + encodeURIComponent(kind) : ''));
      if (count) count.textContent = `${data.total ?? (data.items || []).length} 条待审核`;
      list.innerHTML = (data.items || []).length ? data.items.map(item).join('') : emptyBox('当前没有待审核的内容。');
    } catch (err) { list.innerHTML = emptyBox(err.message); }
  }
  $$('#review-kind-filter [data-review-kind]').forEach((btn) => btn.addEventListener('click', () => {
    kind = btn.dataset.reviewKind;
    $$('#review-kind-filter [data-review-kind]').forEach((b) => b.classList.toggle('active', b === btn));
    load();
  }));
  const refresh = $('#review-inbox-refresh'); if (refresh) refresh.addEventListener('click', load);
  load(); onLive(load, 500);
}

/* ----------------------------------------------------------------- backup --- */
function initBackup() {
  const tbody = $('#backup-jobs-body'); if (!tbody) return;
  const state = { page: 1, pages: 1 };
  const statusSel = $('#backup-status-filter');
  function renderSummary(sm) {
    if (!sm) return;
    $$('[data-backup-stat]').forEach((el) => {
      const k = el.dataset.backupStat;
      el.textContent = k === 'total' ? (sm.total ?? 0) : (sm[k] ?? 0);
    });
  }
  function fillSummary() {
    api('/api/backup-jobs/summary').then(renderSummary).catch(() => {});
  }
  function row(j) {
    const url = `/assets/${j.asset_id}`;
    const retry = ROLE === 'director' && ['FAILED', 'PENDING'].includes(j.status)
      ? `<button class="btn btn-sm btn-ghost" type="button" data-backup-retry="${j.id}">重试</button>` : '';
    return `<tr>
      <td><span class="mono">#${j.id}</span><div class="muted small">${esc(j.target || '')}</div></td>
      <td><a href="${url}">${esc(j.asset_title || '素材 #' + j.asset_id)}</a> <span class="chip">v${j.version_no}</span></td>
      <td>${statusBadge(j.status)}</td>
      <td>${j.attempts ?? 0} / ${j.max_attempts ?? 0}</td>
      <td class="small">${j.last_error ? `<span class="form-error">${esc(j.last_error)}</span>` : '<span class="muted">—</span>'}</td>
      <td class="small">${esc(fmtDT(j.updated_at, true))}</td>
      <td>${retry}</td></tr>`;
  }
  async function load() {
    const p = new URLSearchParams({ page: String(state.page), per_page: '20' });
    if (statusSel && statusSel.value) p.set('status', statusSel.value);
    try {
      const d = await api('/api/backup-jobs?' + p.toString());
      state.pages = d.pages || 1;
      renderSummary(d.summary);
      tbody.innerHTML = (d.items || []).length ? d.items.map(row).join('') : `<tr><td colspan="7">${emptyBox('没有符合条件的备份任务。')}</td></tr>`;
      const cnt = $('#backup-count'); if (cnt) cnt.textContent = `共 ${d.total} 条任务`;
      const info = $('#backup-page-info'); if (info) info.textContent = `第 ${d.page || state.page} / ${d.pages || 1} 页`;
      const prev = $('#backup-prev'), next = $('#backup-next');
      if (prev) prev.disabled = state.page <= 1; if (next) next.disabled = state.page >= state.pages;
    } catch (err) { tbody.innerHTML = `<tr><td colspan="7">${emptyBox(err.message)}</td></tr>`; }
  }
  tbody.addEventListener('click', async (ev) => {
    const btn = ev.target.closest('[data-backup-retry]'); if (!btn) return;
    btn.disabled = true;
    try { await api(`/api/backup-jobs/${btn.dataset.backupRetry}/retry`, { method: 'POST', json: {} }); toast('已重新排队备份任务。'); await load(); fillSummary(); }
    catch (err) { toast(err.message, 'err'); btn.disabled = false; }
  });
  if (statusSel) statusSel.addEventListener('change', () => { state.page = 1; load(); });
  const prev = $('#backup-prev'), next = $('#backup-next');
  if (prev) prev.addEventListener('click', () => { if (state.page > 1) { state.page--; load(); } });
  if (next) next.addEventListener('click', () => { if (state.page < state.pages) { state.page++; load(); } });
  const refresh = $('#backup-refresh'); if (refresh) refresh.addEventListener('click', () => { fillSummary(); load(); });
  load(); fillSummary(); onLive(() => { if (!document.hidden) load(); }, 700);
}

/* ---------------------------------------------------------------- quality --- */
function initQuality() {
  const kpis = $('#quality-kpis'), checks = $('#quality-checks'); if (!kpis || !checks) return;
  function kpi(label, value, hint) {
    return `<div class="stat-card"><span class="stat-label">${esc(label)}</span><strong class="stat-value">${esc(value)}</strong>${hint ? `<span class="muted small">${esc(hint)}</span>` : ''}</div>`;
  }
  async function load() {
    try {
      const d = await api('/api/quality/summary');
      kpis.innerHTML = [
        kpi('备份成功率', `${d.backup_success_rate ?? 0}%`, `任务总数 ${d.backup ? d.backup.total : 0}`),
        kpi('素材备份覆盖率', `${d.asset_backup_success_rate ?? 0}%`, `${d.assets_backed_up} / ${d.assets_total}`),
        kpi('素材总数', d.assets_total), kpi('文稿总数', d.documents_total),
        kpi('素材版本总数', d.asset_versions), kpi('文稿版本总数', d.document_versions),
        kpi('审计记录', d.audit_entries), kpi('重复校验组', d.duplicate_checksum_groups, '按 sha256 近似的重复分组'),
        kpi('缺失版本的素材', d.assets_without_version, d.assets_without_version ? '需排查' : '完整性正常'),
        kpi('待审核素材', d.pending_asset_review), kpi('待审核文稿', d.pending_document_review),
        kpi('失败素材', d.assets_failed)
      ].join('');
      checks.innerHTML = (d.checks || []).map((c) => `<div class="list-row quality-check">
        <div><strong>${esc(c.name)}</strong><p class="muted small">${esc(c.detail || '')}</p></div>
        <span class="badge badge-${c.status === 'ok' ? 'approved' : 'rejected'}">${c.status === 'ok' ? '正常' : '注意'}</span></div>`).join('') || emptyBox('暂无检查项。');
    } catch (err) { kpis.innerHTML = emptyBox(err.message); checks.innerHTML = ''; }
  }
  const agentBox = $('#quality-agent-report');
  async function loadAgent() {
    if (!agentBox) return;
    try {
      const d = await api('/api/quality/agent-report');
      if (!d.available) {
        agentBox.innerHTML = emptyBox(d.message || '尚无质量巡检报告。');
        const verdict = $('#qa-verdict'); if (verdict) verdict.textContent = '暂无报告';
        return;
      }
      const r = d.report || {};
      const verdict = $('#qa-verdict');
      if (verdict) {
        verdict.textContent = r.failure_type || 'unknown';
        verdict.className = 'badge ' + (r.has_grounded_evidence ? 'badge-submitted' : 'badge-rejected');
      }
      const ev = (r.evidence || []).slice(0, 4).map((item) => `<li>
        <code>${esc(item.source)}:${esc(item.line)}</code>
        <div class="small muted">${esc(item.quote || '')}</div></li>`).join('');
      const validation = r.validation || {};
      agentBox.innerHTML = `<div class="qa-report">
        <p class="muted small">案例 ${esc(r.case_id || '')} · Provider ${esc(r.provider || '')} · ${esc(r.generated_at || '')}</p>
        <h3>${esc(r.failure_type || 'unknown')} · 置信度 ${esc(r.confidence)}</h3>
        <p>${esc(r.summary || '')}</p>
        <div class="callout"><strong>根因候选：</strong>${esc(r.root_cause || '')}</div>
        <p><strong>建议修复：</strong>${esc(r.suggested_fix || '')}</p>
        <h4>可复核证据</h4>
        <ul>${ev || '<li>暂无可复核证据，请人工审查。</li>'}</ul>
        <p class="muted small">证据复核 ${esc(validation.evidence_valid ?? 0)}/${esc(validation.evidence_total ?? 0)} 有效 ·
          需人工复核：${r.needs_human_review ? '是' : '否'} · 自动动作：${(r.actions_taken || []).length ? esc(r.actions_taken.join('、')) : '无'}</p>
      </div>`;
      const evaluation = d.evaluation || {};
      const meta = $('#qa-evaluation');
      if (meta && evaluation.n_cases) {
        meta.textContent = `最近评测：${evaluation.n_cases} 个样例 · Top-1 ${Math.round((evaluation.top1_accuracy || 0) * 100)}% · Top-3 ${Math.round((evaluation.top3_accuracy || 0) * 100)}% · 证据有效 ${Math.round((evaluation.evidence_valid_rate || 0) * 100)}% · 平均 ${evaluation.average_analysis_ms} ms（口径见 docs/evaluation.md）`;
      }
    } catch (err) { agentBox.innerHTML = emptyBox(err.message); }
  }
  const refresh = $('#quality-refresh'); if (refresh) refresh.addEventListener('click', () => { load(); loadAgent(); });
  load(); loadAgent(); onLive(() => { load(); loadAgent(); }, 1000);
}

/* ------------------------------------------------------------------ audit --- */
function auditText(a) {
  return Object.entries(a.detail || {}).filter(([, v]) => v !== null && v !== undefined && v !== '')
    .slice(0, 3).map(([k, v]) => `${k}=${typeof v === 'object' ? JSON.stringify(v) : v}`).join(' · ');
}
function initAudit() {
  const tbody = $('#audit-tbody'); if (!tbody) return;
  const state = { page: 1, pages: 1 };
  const q = $('#audit-search'), actor = $('#audit-actor'), entity = $('#audit-entity-type');
  function params() {
    const p = new URLSearchParams({ page: String(state.page), per_page: '25' });
    if (q && q.value.trim()) p.set('q', q.value.trim());
    if (actor && actor.value) p.set('actor_id', actor.value);
    if (entity && entity.value) p.set('entity_type', entity.value);
    return p;
  }
  async function load() {
    try {
      const d = await api('/api/audit-logs?' + params().toString());
      state.pages = d.pages || 1;
      tbody.innerHTML = (d.items || []).length ? d.items.map((a) => `<tr>
        <td class="small nowrap">${esc(fmtDT(a.created_at, true))}</td>
        <td>${esc(a.actor_name || '系统')}</td>
        <td><code>${esc(a.action)}</code></td>
        <td>${esc(a.entity_type || '—')} ${a.entity_id ? `#${esc(a.entity_id)}` : ''}</td>
        <td class="small"><span>${esc(auditText(a))}</span>${Object.keys(a.detail || {}).length ? `<details><summary>完整 JSON / request_id</summary><pre class="audit-detail">${esc(JSON.stringify({ request_id: a.request_id, detail: a.detail }, null, 2))}</pre></details>` : `<span class="muted small mono">${esc(a.request_id || '')}</span>`}</td>
      </tr>`).join('') : `<tr><td colspan="5">${emptyBox('没有符合条件的审计日志。')}</td></tr>`;
      const cnt = $('#audit-count'); if (cnt) cnt.textContent = `共 ${d.total} 条`;
      const info = $('#audit-page-info'); if (info) info.textContent = `第 ${d.page || state.page} / ${d.pages || 1} 页`;
      if ($('#audit-prev')) $('#audit-prev').disabled = state.page <= 1;
      if ($('#audit-next')) $('#audit-next').disabled = state.page >= state.pages;
    } catch (err) { tbody.innerHTML = `<tr><td colspan="5">${emptyBox(err.message)}</td></tr>`; }
  }
  const filters = $('#audit-filters'); if (filters) filters.addEventListener('submit', (ev) => { ev.preventDefault(); state.page = 1; load(); });
  if (actor) actor.addEventListener('change', () => { state.page = 1; load(); });
  if (entity) entity.addEventListener('change', () => { state.page = 1; load(); });
  const refresh = $('#audit-refresh'); if (refresh) refresh.addEventListener('click', load);
  const prev = $('#audit-prev'), next = $('#audit-next');
  if (prev) prev.addEventListener('click', () => { if (state.page > 1) { state.page--; load(); } });
  if (next) next.addEventListener('click', () => { if (state.page < state.pages) { state.page++; load(); } });
  load();
}

/* ------------------------------------------------------------------ users --- */
function initUsers() {
  const tbody = $('#users-tbody'); if (!tbody) return;
  const q = $('#users-search'), role = $('#users-role-filter'), inc = $('#users-include-inactive');
  function openUserModal(user) {
    const editing = !!user;
    modalOpen({
      title: editing ? '编辑用户' : '新建用户',
      body: `<form id="user-form" class="form-grid">
        <label class="field"><span>姓名</span><input name="name" maxlength="120" required value="${esc(user ? user.name : '')}"></label>
        ${editing ? '' : `<label class="field"><span>邮箱</span><input name="email" type="email" required autocomplete="off"></label>`}
        <label class="field"><span>角色</span><select name="role" required>${Object.entries(ROLE_LABELS).map(([v, l]) => `<option value="${v}" ${user && user.role === v ? 'selected' : ''}>${esc(l)}</option>`).join('')}</select></label>
        <label class="field"><span>${editing ? '重置密码（留空则不修改）' : '初始密码（至少 8 位）'}</span><input name="password" type="password" minlength="8" ${editing ? '' : 'required'} autocomplete="new-password"></label>
        ${editing ? `<label class="check-inline full"><input name="is_active" type="checkbox" ${user.is_active ? 'checked' : ''}> 账号启用</label>` : ''}
        <div class="form-error full" hidden></div>
        <p class="muted small full">${editing ? '停用后该账号立即失去访问能力；不能停用自己或修改自己的导演角色。' : '新用户默认启用，密码至少 8 位。'}</p>
      </form>`,
      foot: `<button class="btn btn-ghost" type="button" data-modal-close>取消</button><button class="btn btn-primary" type="submit" form="user-form">${editing ? '保存用户' : '创建用户'}</button>`,
      onReady(el, close) {
        const form = el.querySelector('#user-form');
        form.addEventListener('submit', async (ev) => {
          ev.preventDefault();
          const f = form.elements;
          const payload = { name: f.name.value.trim(), role: f.role.value };
          if (!payload.name) { showFormError(form, { message: '请填写姓名。' }); return; }
          if (f.password.value) payload.password = f.password.value;
          if (!editing) payload.email = f.email.value.trim();
          else payload.is_active = f.is_active.checked;
          const btn = el.querySelector('[form="user-form"]'); setBtnBusy(btn, true);
          try {
            if (editing) await api(`/api/users/${user.id}`, { method: 'PATCH', json: payload });
            else await api('/api/users', { method: 'POST', json: payload });
            close(); toast(editing ? '用户已更新。' : '用户已创建。'); await load();
          } catch (err) { showFormError(form, err); setBtnBusy(btn, false); }
        });
      }
    });
  }
  async function load() {
    const p = new URLSearchParams({ per_page: '200' });
    if (q && q.value.trim()) p.set('q', q.value.trim());
    if (role && role.value) p.set('role', role.value);
    if (inc && inc.checked) p.set('include_inactive', '1');
    try {
      const d = await api('/api/users?' + p.toString());
      tbody.innerHTML = (d.items || []).length ? d.items.map((u) => `<tr>
        <td><strong>${esc(u.name)}</strong>${u.id === USER_ID ? ' <span class="chip">我</span>' : ''}</td>
        <td class="small">${esc(u.email)}</td>
        <td>${esc(roleLabel(u.role))}</td>
        <td>${u.is_active ? '<span class="badge badge-approved">启用</span>' : '<span class="badge badge-archived">已停用</span>'}</td>
        <td class="small">${esc(fmtDT(u.created_at, true))}</td>
        <td><button class="btn btn-sm btn-ghost" type="button" data-user-edit="${u.id}">编辑</button>
        ${u.id === USER_ID ? '' : `<button class="btn btn-sm btn-ghost" type="button" data-user-toggle="${u.id}" data-active="${u.is_active ? '1' : '0'}">${u.is_active ? '停用' : '启用'}</button>`}</td>
      </tr>`).join('') : `<tr><td colspan="6">${emptyBox('没有找到用户。')}</td></tr>`;
      const cnt = $('#users-count'); if (cnt) cnt.textContent = `共 ${d.total} 个用户`;
      window.__users = d.items || [];
    } catch (err) { tbody.innerHTML = `<tr><td colspan="6">${emptyBox(err.message)}</td></tr>`; }
  }
  tbody.addEventListener('click', async (ev) => {
    const editBtn = ev.target.closest('[data-user-edit]'), toggleBtn = ev.target.closest('[data-user-toggle]');
    if (editBtn) { const u = (window.__users || []).find((x) => x.id === Number(editBtn.dataset.userEdit)); if (u) openUserModal(u); }
    if (toggleBtn) {
      const id = Number(toggleBtn.dataset.userToggle), active = toggleBtn.dataset.active === '1';
      if (!(await confirmBox(active ? '停用该账号后，对方将立即无法登录和调用接口。确定继续？' : '确认重新启用该账号？', active ? '停用' : '启用'))) return;
      toggleBtn.disabled = true;
      try { await api(`/api/users/${id}`, { method: 'PATCH', json: { is_active: !active } }); toast(active ? '账号已停用。' : '账号已启用。'); await load(); }
      catch (err) { toast(err.message, 'err'); toggleBtn.disabled = false; }
    }
  });
  const nb = $('#new-user-btn'); if (nb) nb.addEventListener('click', () => openUserModal(null));
  if (q) q.addEventListener('input', debounce(load, 250));
  if (role) role.addEventListener('change', load);
  if (inc) inc.addEventListener('change', load);
  load();
  onLive(load, 1000);
}

/* -------------------------------------------------------------------- boot --- */
function boot() {
  try {
    installShell();
    const pageMap = {
      login: initLogin,
      dashboard: initDashboard,
      activities: initActivities,
      activity: initActivityDetail,
      tasks: initTasks,
      assets: initAssets,
      asset: initAssetDetail,
      documents: initDocuments,
      document: initDocumentDetail,
      review_inbox: initReviewInbox,
      backup: initBackup,
      quality: initQuality,
      audit: initAudit,
      users: initUsers
    };
    const fn = pageMap[PAGE];
    if (fn) fn();
  } catch (err) {
    if (window.console && console.error) console.error(err);
  }
}

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
else boot();
