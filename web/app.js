/* 酷态科 10U 悬浮窗 — 前端逻辑（与本地 HTTP API 通信，pywebview / 浏览器通用） */
'use strict';

const PORT_KEYS = ['c1', 'c2', 'c3', 'a'];
const PORT_MAX_W = 100;       // 单口进度条满格参考
const TOTAL_MAX_W = 120;      // 10 号 Ultra 总功率满格参考
const HIST_MAX = 80;          // 迷你曲线保留点数（约 80 秒）
const CIRC = 213.63;          // ring 周长 2πr, r=34

let STATE = { devices: [], ui: { always_on_top: true, auto_start: false, background: 'solid', dock_ball: true }, demo: false, login: null, guard_gap: null };
let selectedId = null;
let tab = 'dash';
let history = { id: null, pts: [] };
let menuOpen = false;
let sheetPort = null;
let loginOpen = false;
let loginReadyAt = 0;
let loginBusy = false;
let freeze = null;            // {id, until} 写入期间不让轮询把旧状态盖回来
let busy = false;
let toastTimer = null;
let removeArmedTimer = null;
let pollTimer = null;
let lastDevicesSig = '';
let guardSeq = {};            // 设备 id -> 已提示过的最新防护事件 seq
let guardAliveWarn = {};      // 设备 id -> 是否已提示过「防护巡检异常」
let guardSeenActive = {};     // 设备 id -> 本次页面里是否见过防护在线（用于「离线/已恢复」提示）
let guardOfflineWarn = {};    // 设备 id -> 是否已提示过「防护离线」
let guardGapKeySeen = '';     // 已提示过的离线时段标识（to_ts）；出现新的离线时段可再次提示
let autoStopSeq = {};         // 设备 id -> 已提示过的「充满自动停」事件 seq
let holdReported = false;     // 已告诉 Python 端「页面有弹层，先别收起」的状态

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
  ));
}

function current() {
  return STATE.devices.find((d) => d.id === selectedId) || null;
}

async function api(path, { method = 'GET', body } = {}) {
  const opts = { method, headers: {} };
  if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(path, opts);
  } catch (e) {
    throw new Error('连不上本地服务（后端可能还没起来）');
  }
  let data = null;
  try { data = await res.json(); } catch (e) { /* ignore */ }
  if (!res.ok || !data || data.ok === false) {
    throw new Error((data && data.error) || `请求失败（HTTP ${res.status}）`);
  }
  return data;
}

/* ---------------- 提示 ---------------- */
function toast(msg, kind = '', ms = 0) {
  const el = $('#toast');
  el.textContent = msg;
  el.className = 'toast' + (kind ? ' ' + kind : '');
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, ms || (kind === 'error' ? 3600 : 1900));
}

/* ---------------- 文案映射 ---------------- */
function phaseText(phase) {
  return ({
    ready: '已连接', connecting: '连接中…', authenticating: '认证中…', reconnecting: '重连中…',
    paused: '已断开', stopped: '未启动', idle: '未连接', login: '未登录', auth_failed: '认证失败',
  })[phase] || phase || '未连接';
}
function dotClass(phase) {
  if (phase === 'ready') return 'ready';
  if (phase === 'connecting' || phase === 'authenticating' || phase === 'reconnecting') return 'busy';
  if (phase === 'paused' || phase === 'stopped' || phase === 'auth_failed') return 'bad';
  return '';
}
function protoClass(p) {
  const s = String(p || '').toUpperCase();
  if (s.includes('PPS')) return 'PPS';
  if (s === 'PD' || s.startsWith('PD ')) return 'PD';
  if (s === 'QC') return 'QC';
  if (s === 'UFCS') return 'UFCS';
  if (s === 'SCP') return 'SCP';
  return 'idle';
}
function protoLabel(p) {
  const s = String(p || '');
  if (!s || s === 'idle') return '空闲';
  if (s === 'PD Fixed') return 'PD';
  if (s === 'PD PPS') return 'PPS';
  if (s === 'USB-A') return 'USB';
  return s;
}
function protoShort(p) {
  const s = String(p || '');
  if (s.includes('PPS')) return 'PPS';
  if (s.startsWith('PD')) return 'PD';
  return s || '空闲';
}

/* ---------------- 初始化 ---------------- */
function buildPorts() {
  const box = $('#ports');
  box.innerHTML = PORT_KEYS.map((k) => `
    <div class="port idle" data-port="${k}" role="button" tabindex="0" title="点击查看详情">
      <div class="port-top">
        <span class="pbadge">${k.toUpperCase()}</span>
        <span class="proto idle" data-role="proto">空闲</span>
        <span class="pshield" data-role="shield" title="过压防护监控中"><svg viewBox="0 0 24 24" width="11" height="11"><path d="M12 3 5 6v5.5c0 4.3 2.9 7.6 7 9.5 4.1-1.9 7-5.2 7-9.5V6l-7-3Z" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"/><path d="m8.8 12 2.2 2.2 4.2-4.4" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg></span>
        <label class="switch" title="端口开关"><input type="checkbox" data-role="toggle"><i></i></label>
      </div>
      <div class="pw"><span class="pnum" data-role="w">0.0</span><span class="punit">W</span></div>
      <div class="pmeta"><span data-role="v">0.0 V</span><i>·</i><span data-role="a">0.0 A</span></div>
      <div class="pfill" data-role="fill"></div>
    </div>`).join('');

  box.querySelectorAll('.port').forEach((card) => {
    const key = card.dataset.port;
    const toggle = card.querySelector('[data-role=toggle]');
    toggle.addEventListener('click', (e) => e.stopPropagation());
    toggle.addEventListener('change', (e) => {
      e.stopPropagation();
      togglePort(key, e.target.checked);
    });
    card.addEventListener('click', (e) => {
      if (e.target.closest('.switch')) return;
      openSheet(key);
    });
    card.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openSheet(key); }
    });
  });
}

function bindStatic() {
  // 顶栏
  $('#devChip').addEventListener('click', (e) => {
    e.stopPropagation();
    menuOpen = !menuOpen;
    renderMenu();
  });
  $('#btnPin').addEventListener('click', async (e) => {
    e.stopPropagation();
    const next = !STATE.ui.always_on_top;
    try {
      const r = await api('/api/ui', { method: 'POST', body: { always_on_top: next } });
      STATE.ui = r.ui;
      renderPin();
      toast(next ? '窗口已置顶' : '已取消置顶（小球和面板都不再置顶）');
    } catch (e) { toast(e.message, 'error'); }
  });
  $('#btnQuit').addEventListener('click', async (e) => {
    e.stopPropagation();
    if (window.pywebview && window.pywebview.api && window.pywebview.api.quit) {
      toast('正在退出… 若开启过压防护，请在确认框点「是」');
      try {
        await window.pywebview.api.quit();
      } catch (err) {
        toast('退出请求失败：' + (err.message || err), 'error');
      }
    } else {
      toast('请在系统托盘图标右键菜单里选择「退出」');
    }
  });
  $('#btnMin').addEventListener('click', () => {
    if (window.pywebview && window.pywebview.api && window.pywebview.api.minimize) {
      window.pywebview.api.minimize();
    }
  });

  ['#ball'].forEach((sel) => {
    const el = $(sel);
    if (!el) return;
    el.addEventListener('pointerdown', (e) => {
      if (e.button !== 0 || !document.documentElement.classList.contains('ball-mode')) return;
      e.preventDefault();
      e.stopPropagation();
      try {
        if (window.pywebview && window.pywebview.api && window.pywebview.api.ball_press) {
          window.pywebview.api.ball_press();
        }
      } catch (err) { /* ignore */ }
    });
  });
  // 面板顶栏拖动（松手贴到屏幕边 → 缩成半圆停靠）；点击面板内容 → 固定展开
  document.addEventListener('pointerdown', (e) => {
    if (e.button !== 0 || document.documentElement.classList.contains('ball-mode')) return;
    if (e.target.closest('.top')) {
      if (e.target.closest('button, input, label, a, .devchip')) return;
      e.preventDefault();
      try {
        if (window.pywebview && window.pywebview.api && window.pywebview.api.begin_panel_drag) {
          window.pywebview.api.begin_panel_drag();
        }
      } catch (err) { /* ignore */ }
      return;
    }
    if (e.target.closest('#btnMin')) return;
    try {
      if (window.pywebview && window.pywebview.api && window.pywebview.api.pin_panel) {
        window.pywebview.api.pin_panel();
      }
    } catch (err) { /* ignore */ }
  }, true);

  // 点击空白关菜单
  document.addEventListener('click', (e) => {
    if (menuOpen && !e.target.closest('#devMenu') && !e.target.closest('#devChip')) {
      menuOpen = false; renderMenu();
    }
  });
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    if (sheetPort) { sheetPort = null; renderSheet(); }
    else if (loginOpen) closeLogin(true);
    else if (menuOpen) { menuOpen = false; renderMenu(); }
  });

  // 添加设备
  $('#menuAdd').addEventListener('click', () => { menuOpen = false; renderMenu(); openLogin('qr'); });
  $('#btnEmptyAdd').addEventListener('click', () => openLogin('qr'));

  // 底部 tab
  $$('#tabs button').forEach((b) => b.addEventListener('click', () => setTab(b.dataset.tab)));

  // 端口详情
  $('#sheetClose').addEventListener('click', () => { sheetPort = null; renderSheet(); });
  $('#portSheet').addEventListener('click', (e) => { if (e.target.id === 'portSheet') { sheetPort = null; renderSheet(); } });
  $('#sheetEnable').addEventListener('change', (e) => {
    if (sheetPort) togglePort(sheetPort, e.target.checked);
  });
  $('#cdChips').addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-min]');
    if (!btn || !sheetPort) return;
    setCountdown(sheetPort, Number(btn.dataset.min));
  });

  // 登录弹窗
  $('#loginClose').addEventListener('click', () => closeLogin(true));
  $('#loginModal').addEventListener('click', (e) => { if (e.target.id === 'loginModal') closeLogin(true); });
  $('#loginBody').addEventListener('click', onLoginBodyClick);

  // 场景模式
  $('#scenes').addEventListener('click', (e) => {
    const btn = e.target.closest('.scene[data-scene]');
    if (btn) setMode(Number(btn.dataset.scene));
  });
  // 息屏 / 语言
  $('#screenChips').addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-val]');
    if (btn) setSettings({ screen_timeout: Number(btn.dataset.val) });
  });
  $('#langChips').addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-val]');
    if (btn) setSettings({ language: Number(btn.dataset.val) });
  });
  // 开关
  $('#swIdle').addEventListener('change', (e) => setSettings({ idle_screen: e.target.checked ? 1 : 0 }));
  $('#swOrient').addEventListener('change', (e) => setSettings({ orientation_lock: e.target.checked ? 1 : 0 }));
  $('#swUsba').addEventListener('change', (e) => setSettings({ usb_a_low_current: e.target.checked ? 1 : 0 }));
  $('#swAutoStart').addEventListener('change', async (e) => {
    if (STATE.demo) { renderSettings(current()); return; }
    const next = e.target.checked;
    try {
      const r = await api('/api/ui', { method: 'POST', body: { auto_start: next } });
      STATE.ui = r.ui;
      toast(next ? '已开启开机自启（静默到托盘）' : '已关闭开机自启', 'ok');
    } catch (err) {
      toast(err.message, 'error');
    }
    renderSettings(current());
  });

  // 外观与悬浮球
  $('#bgChips').addEventListener('click', (e) => {
    const b = e.target.closest('button[data-bgv]');
    if (b) updateUi({ background: b.dataset.bgv });
  });
  $('#swDockBall').addEventListener('change', (e) => updateUi({ dock_ball: e.target.checked }));

  // 过压防护（纯本地配置，不依赖蓝牙在线）
  $('#swGuard').addEventListener('change', (e) => updateGuard({ enabled: e.target.checked }));
  $('#swGuardStrict').addEventListener('change', (e) => updateGuard({ strict: e.target.checked }));
  $('#guardPortChips').addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-gport]');
    if (!btn) return;
    const g = (current() || {}).guard || {};
    const list = Array.isArray(g.ports) ? g.ports.slice() : [];
    const p = btn.dataset.gport;
    const i = list.indexOf(p);
    if (i >= 0) list.splice(i, 1); else list.push(p);
    updateGuard({ ports: list });
  });
  $('#guardVChips').addEventListener('click', (e) => {
    const b = e.target.closest('button[data-gv]');
    if (b) updateGuard({ voltage: Number(b.dataset.gv) });
  });
  $('#guardAChips').addEventListener('click', (e) => {
    const b = e.target.closest('button[data-ga]');
    if (b) updateGuard({ current: Number(b.dataset.ga) });
  });
  $('#guardHChips').addEventListener('click', (e) => {
    const b = e.target.closest('button[data-gh]');
    if (b) updateGuard({ hold: Number(b.dataset.gh) });
  });
  $('#guardSimRow').addEventListener('click', (e) => {
    const b = e.target.closest('button[data-gsim]');
    const dev = current();
    if (!b || !dev) return;
    const port = b.dataset.gsim;
    const hold = (dev.guard && dev.guard.hold) || 2;
    api(`/api/devices/${encodeURIComponent(dev.id)}/guard/simulate`, {
      method: 'POST', body: { port, voltage: 20, current: 0.1, seconds: 8 },
    })
      .then(() => toast(`已注入模拟：${port.toUpperCase()} 口 20V / 0.1A 小电流，约 ${hold} 秒后自动切断`))
      .catch((err) => toast(err.message, 'error'));
  });

  // 充满自动停（纯本地配置；v0.6.0 各口独立开关）
  $('#swAutoStop').addEventListener('change', (e) => updateAutoStop({ enabled: e.target.checked }));
  $('#autoStopPortChips').addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-asport]');
    if (!btn) return;
    const a = (current() || {}).auto_stop || {};
    const list = Array.isArray(a.ports) ? a.ports.slice() : [];
    const p = btn.dataset.asport;
    const i = list.indexOf(p);
    if (i >= 0) list.splice(i, 1); else list.push(p);
    updateAutoStop({ ports: list });
  });
  $('#autoStopMinChips').addEventListener('click', (e) => {
    const b = e.target.closest('button[data-asmin]');
    if (b) updateAutoStop({ minutes: Number(b.dataset.asmin) });
  });

  // 设备操作
  $('#btnReconnect').addEventListener('click', () => reconnectDevice());
  $('#heroOverlayBtn').addEventListener('click', () => {
    const dev = current(); if (!dev) return;
    if (dev.phase === 'paused' || dev.phase === 'stopped') connectDevice(dev.id);
    else reconnectDevice();
  });
  $('#btnToggleConn').addEventListener('click', () => {
    const dev = current(); if (!dev) return;
    if (dev.phase === 'paused' || dev.phase === 'stopped') connectDevice(dev.id);
    else disconnectDevice(dev.id);
  });
  $('#btnRadio').addEventListener('click', async () => {
    try {
      const r = await api('/api/system/radio-reset', { method: 'POST', body: {} });
      toast(r.message || '蓝牙复位中…');
    } catch (e) { toast(e.message, 'error'); }
  });
  $('#btnRemove').addEventListener('click', () => {
    const dev = current(); if (!dev) return;
    const btn = $('#btnRemove');
    if (btn.dataset.armed !== '1') {
      btn.dataset.armed = '1';
      btn.classList.add('armed');
      btn.textContent = '再点一次确认移除';
      clearTimeout(removeArmedTimer);
      removeArmedTimer = setTimeout(disarmRemove, 3200);
      return;
    }
    disarmRemove();
    removeDevice(dev.id);
  });
}

function disarmRemove() {
  const btn = $('#btnRemove');
  btn.dataset.armed = '';
  btn.classList.remove('armed');
  btn.textContent = '移除设备';
  clearTimeout(removeArmedTimer);
}

/* ---------------- 轮询 ---------------- */
async function refresh() {
  try {
    const d = await api('/api/state');
    // 写入期间冻结该设备的快照，防止旧状态盖回来
    if (freeze && freeze.until > Date.now()) {
      const old = STATE.devices.find((x) => x.id === freeze.id);
      const fresh = d.devices.find((x) => x.id === freeze.id);
      if (old && fresh) {
        d.devices = d.devices.map((x) => (x.id === freeze.id ? old : x));
      }
    } else if (freeze) {
      freeze = null;
    }
    // 登录弹窗开着时，不让轮询拿到的 idle 状态冲掉本地错误提示（演示/失败场景）
    if (loginOpen && d.login && d.login.state === 'idle'
        && STATE.login && (STATE.login.state === 'error' || STATE.login.state === 'cancelled')) {
      d.login = STATE.login;
    }
    STATE = d;
    if (!STATE.devices.some((x) => x.id === selectedId)) {
      selectedId = STATE.devices.length ? STATE.devices[0].id : null;
    }
    const dev = current();
    if (dev) {
      if (history.id !== dev.id) {
        const init = dev.connected ? dev.total_power : 0;
        history = { id: dev.id, pts: new Array(HIST_MAX).fill(init) };
      }
      history.pts.push(dev.connected ? dev.total_power : 0);
      if (history.pts.length > HIST_MAX) history.pts.shift();
    } else {
      history = { id: null, pts: [] };
    }
    handleLoginState();
    handleGuardEvents();
    handleAutoStopEvents();
    render();
  } catch (e) {
    // 后端暂时不可达：顶栏显示状态即可，不刷错误 toast（避免每秒弹）
    const dot = $('#devDot');
    dot.className = 'dot bad';
    $('#devName').textContent = '服务未连接';
    $('#liveBadge').classList.add('off');
    $('#liveText').textContent = 'OFFLINE';
  }
}

function startPolling() {
  if (pollTimer !== null) return;
  refresh();
  pollTimer = setInterval(() => { if (!document.hidden) refresh(); }, 1000);
}
function stopPolling() {
  if (pollTimer !== null) { clearInterval(pollTimer); pollTimer = null; }
}

/* ---------------- 登录弹窗 ---------------- */
function handleLoginState() {
  const lg = STATE.login || {};
  if (!loginOpen) { loginReadyAt = 0; return; }
  if (lg.state === 'ready') {
    if (lg.added_id) {
      selectedId = lg.added_id;
      history = { id: null, pts: [] };
    }
    if (!loginReadyAt) loginReadyAt = Date.now();
    if (Date.now() - loginReadyAt > 1500) {
      loginOpen = false;
      loginReadyAt = 0;
      loginBusy = false;
      toast('设备已添加', 'ok');
      refresh();
    }
  } else {
    loginReadyAt = 0;
    if (lg.state === 'error' || lg.state === 'cancelled') loginBusy = false;
  }
}

async function openLogin(mode = 'qr') {
  loginOpen = true;
  loginReadyAt = 0;
  loginBusy = true;
  STATE.login = { state: 'waiting', message: '正在获取二维码…', qr: null, remain: 0, mode };
  renderLogin();
  try {
    const r = await api('/api/login/start', { method: 'POST', body: { mode } });
    STATE.login = r.login;
    if (r.login.state === 'error' || r.login.state === 'cancelled') loginBusy = false;
  } catch (e) {
    STATE.login = { state: 'error', message: e.message, mode };
    loginBusy = false;
  }
  renderLogin();
}

async function closeLogin(cancel) {
  const lg = STATE.login || {};
  if (cancel && !['ready', 'error', 'cancelled', 'idle'].includes(lg.state)) {
    try { await api('/api/login/cancel', { method: 'POST', body: {} }); } catch (e) { /* ignore */ }
  }
  loginOpen = false;
  loginReadyAt = 0;
  loginBusy = false;
  STATE.login = { state: 'idle', message: '', qr: null, remain: 0, mode: 'qr' };
  renderLogin();
}

function onLoginBodyClick(e) {
  const btn = e.target.closest('[data-act]');
  if (!btn) return;
  const act = btn.dataset.act;
  if (act === 'cancel') closeLogin(true);
  else if (act === 'retry' || act === 'refresh') openLogin('qr');
  else if (act === 'browser') openLogin('browser');
  else if (act === 'restart') openLogin('qr');
  else if (act === 'pick') {
    const did = btn.dataset.did;
    loginBusy = true;
    if (STATE.login) STATE.login = { ...STATE.login, state: 'fetching', message: '正在获取蓝牙密钥…' };
    renderLogin();
    api('/api/login/pick', { method: 'POST', body: { did } })
      .then((r) => { STATE.login = r.login; renderLogin(); })
      .catch((err) => {
        STATE.login = { state: 'error', message: err.message, mode: 'qr' };
        loginBusy = false;
        renderLogin();
      });
  }
}

function renderLogin() {
  reportHold();
  const modal = $('#loginModal');
  if (!loginOpen) { modal.hidden = true; return; }
  modal.hidden = false;
  const lg = STATE.login || { state: 'waiting' };
  const body = $('#loginBody');
  const st = lg.state || 'idle';
  const msg = esc(lg.message || '');

  if (st === 'waiting' || st === 'fetching' || st === 'idle') {
    if (st === 'waiting' && lg.qr) {
      body.innerHTML = `
        <div class="qr-box"><img src="${esc(lg.qr)}" alt="米家登录二维码" draggable="false"></div>
        <div class="login-msg">${msg || '用米家 App 扫下面的二维码'}</div>
        <div class="login-sub">打开米家 App → 右上角「扫一扫」<br>添加期间请先关闭米家对充电器的蓝牙连接</div>
        <button class="alt-link" data-act="browser">改用浏览器登录</button>
        <div class="modal-actions">
          <button class="btn small ghost" data-act="cancel">取消</button>
          <button class="btn small" data-act="refresh">刷新二维码</button>
        </div>`;
    } else {
      body.innerHTML = `<div class="spinner"></div><div class="login-msg">${msg || '正在准备…'}</div>`;
    }
  } else if (st === 'need_pick') {
    const devs = lg.devices || [];
    body.innerHTML = `
      <div class="login-msg">${msg || '请选择要添加的设备'}</div>
      <div class="pick-list">
        ${devs.map((d) => `
          <button class="pick-item" data-act="pick" data-did="${esc(d.did)}">
            <span class="pick-badge">${esc((d.name || '?').slice(0, 1).toUpperCase())}</span>
            <span class="pi-main">
              <span class="pick-name">${esc(d.name || '未命名设备')}</span>
              <span class="pick-sub">${esc(d.model || '')} · ${esc(d.mac || '')}</span>
            </span>
            <svg class="go" viewBox="0 0 24 24" width="14" height="14"><path d="m9 6 6 6-6 6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>
          </button>`).join('')}
      </div>
      <div class="modal-actions"><button class="btn small ghost" data-act="cancel">取消</button></div>`;
  } else if (st === 'ready') {
    body.innerHTML = `
      <div class="success-orb"><svg viewBox="0 0 24 24" width="22" height="22"><path d="m5 12.5 4.5 4.5L19 7.5" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/></svg></div>
      <div class="login-msg">${msg || '设备已添加'}</div>
      <div class="login-sub">即将进入控制面板…</div>`;
  } else if (st === 'error') {
    body.innerHTML = `
      <div class="err-orb"><svg viewBox="0 0 24 24" width="22" height="22"><path d="M12 7v6m0 4h.01" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/></svg></div>
      <div class="login-msg">${msg || '登录失败'}</div>
      <div class="modal-actions">
        <button class="btn small ghost" data-act="cancel">取消</button>
        <button class="btn small" data-act="retry">重试</button>
      </div>`;
  } else {
    body.innerHTML = `
      <div class="login-msg">${msg || '已取消'}</div>
      <div class="modal-actions">
        <button class="btn small ghost" data-act="cancel">关闭</button>
        <button class="btn small" data-act="restart">重新登录</button>
      </div>`;
  }
}

/* ---------------- 渲染 ---------------- */
function render() {
  const devs = STATE.devices || [];
  const dev = current();
  const bgv = (STATE.ui && STATE.ui.background) || 'solid';
  if (document.documentElement.dataset.bg !== bgv) document.documentElement.dataset.bg = bgv;
  syncWallpaperPlayback();

  // 空状态
  $('#emptyView').hidden = devs.length > 0;
  $('#pageDash').hidden = devs.length === 0 || tab !== 'dash';
  $('#pageSettings').hidden = devs.length === 0 || tab !== 'settings';
  $('#tabs').hidden = devs.length === 0;
  if (!dev) {
    $('#devName').textContent = STATE.demo ? '演示模式' : '还没有设备';
    $('#devDot').className = 'dot';
    renderPin();
    renderMenu();
    renderLogin();
    renderSheet();
    renderBall(null);
    reportHold();
    return;
  }

  // 顶栏
  const dot = $('#devDot');
  dot.className = 'dot ' + dotClass(dev.phase);
  $('#devName').textContent = dev.name;
  $('#devChip').title = '切换 / 添加设备 · ' + dev.name;
  renderPin();
  renderHero(dev);
  renderPorts(dev);
  renderBall(dev);
  if (tab === 'settings') renderSettings(dev);
  renderMenu();
  renderSheet();
  renderLogin();
  reportHold();
  if (tab === 'dash' && !document.documentElement.classList.contains('ball-mode')) drawSpark();
}

function renderPin() {
  // 置顶只看 always_on_top，与贴边悬浮球解耦（取消置顶在两种形态下都生效）
  const on = !!STATE.ui.always_on_top;
  const btn = $('#btnPin');
  btn.classList.toggle('on', on);
  btn.classList.remove('fixed');
  btn.title = on ? '窗口已置顶（点击取消）' : '窗口置顶（点击开启）';
}

function renderHero(dev) {
  const hero = $('#hero');
  const ready = dev.connected;
  hero.classList.toggle('notready', !ready);
  const total = ready ? dev.total_power : 0;
  $('#totalW').textContent = total.toFixed(1);

  const ratio = Math.max(0, Math.min(1, total / TOTAL_MAX_W));
  $('#ringVal').style.strokeDashoffset = String(CIRC * (1 - ratio));
  $('#ringPct').textContent = Math.round(ratio * 100) + '%';

  const badge = $('#liveBadge');
  badge.classList.toggle('off', !ready);
  $('#liveText').textContent = STATE.demo ? 'DEMO' : (ready ? 'LIVE' : phaseText(dev.phase).toUpperCase());

  const activeCount = ready ? PORT_KEYS.filter((k) => dev.ports[k].enabled && dev.ports[k].active && dev.ports[k].power > 0.05).length : 0;
  $('#heroSub').textContent = ready ? `${activeCount} 口工作中 · 共 4 口` : phaseText(dev.phase);
  $('#fwText').textContent = dev.firmware ? `固件 ${dev.firmware}` : '固件 —';

  const ov = $('#heroOverlay');
  ov.hidden = ready;
  if (!ready) {
    const detail = dev.detail ? `（${dev.detail}）` : '';
    let text = '';
    if (dev.phase === 'connecting') text = '正在连接充电器…\n请确认手机米家没有占用蓝牙';
    else if (dev.phase === 'authenticating') text = '正在认证…';
    else if (dev.phase === 'reconnecting') text = '连接断开，正在自动重连…' + detail;
    else if (dev.phase === 'paused') text = '已断开连接，充电器仍按自己的逻辑工作';
    else if (dev.phase === 'stopped') text = '会话已停止';
    else if (dev.phase === 'auth_failed') text = dev.detail || '认证失败：token 可能已失效\n请在设备菜单移除后重新扫码添加';
    else text = phaseText(dev.phase) + detail;
    if (dev.guard && dev.guard.enabled) text += '\n⚠ 过压防护已离线：当前没有自动断电保护';
    $('#heroOverlayText').innerHTML = esc(text).replace(/\n/g, '<br>');
    const btn = $('#heroOverlayBtn');
    const inProgress = (dev.phase === 'connecting' || dev.phase === 'authenticating');
    btn.hidden = inProgress;
    btn.textContent = (dev.phase === 'paused' || dev.phase === 'stopped') ? '连接' : '重新连接';
  }
}

function renderPorts(dev) {
  PORT_KEYS.forEach((k) => {
    const p = dev.ports[k];
    const card = $(`.port[data-port="${k}"]`);
    if (!card || !p) return;
    const ready = dev.connected;
    const active = ready && p.active && p.power > 0.05 && p.enabled;
    card.classList.toggle('on', active);
    card.classList.toggle('idle', !active);
    card.classList.toggle('disabled', !p.enabled);

    const g = dev.guard || {};
    const armed = !!(g.enabled && Array.isArray(g.ports) && g.ports.includes(k));
    const guardOnline = !!(armed && ready && g.active !== false && g.alive !== false);
    card.classList.toggle('armed', armed);
    card.classList.toggle('guard-offline', armed && !guardOnline);
    const shieldEl = card.querySelector('[data-role=shield]');
    if (shieldEl) {
      let tip;
      if (!armed) tip = '未开启过压防护';
      else if (guardOnline) {
        tip = g.strict
          ? `过压防护监控中（严格模式）：电压≥${g.voltage}V 持续 ${g.hold}s 自动断电`
          : `过压防护监控中：≥${g.voltage}V 且 0<电流≤${g.current}A 持续 ${g.hold}s 自动断电（0A 空载不切）`;
      } else if (g.alive === false) tip = '过压防护异常：看门狗心跳停止，请重启悬浮窗';
      else tip = '过压防护离线：未连接充电器，当前没有自动断电保护';
      shieldEl.title = tip;
    }

    const protoEl = card.querySelector('[data-role=proto]');
    const pendSec = (armed && ready && g.pending && g.pending[k] != null) ? Number(g.pending[k]) : null;
    let label, cls;
    if (!p.enabled) {
      const ev = lastGuardEvent(dev, k);
      if (ev && (Date.now() / 1000 - ev.ts) < 300) { label = ev.ok ? '防护切断' : '切断失败'; cls = 'warn'; }
      else { label = '已关闭'; cls = 'idle'; }
    }
    else if (!ready) { label = '—'; cls = 'idle'; }
    else if (pendSec !== null) { label = '判定 ' + pendSec.toFixed(1) + 's'; cls = 'warn'; }
    else if (active) { label = protoLabel(p.protocol); cls = protoClass(p.protocol); }
    else { label = '空闲'; cls = 'idle'; }
    protoEl.textContent = label;
    protoEl.className = 'proto ' + cls;

    card.querySelector('[data-role=w]').textContent = ready ? p.power.toFixed(1) : '--';
    card.querySelector('[data-role=v]').textContent = ready ? p.voltage.toFixed(1) + ' V' : '-- V';
    card.querySelector('[data-role=a]').textContent = ready ? p.current.toFixed(1) + ' A' : '-- A';
    const fill = card.querySelector('[data-role=fill]');
    const pct = (ready && p.enabled) ? Math.min(100, (p.power / PORT_MAX_W) * 100) : 0;
    fill.style.width = pct.toFixed(1) + '%';

    const toggle = card.querySelector('[data-role=toggle]');
    toggle.checked = !!p.enabled;
    toggle.disabled = !ready;
  });
}

function renderSettings(dev) {
  const s = dev.settings || {};
  const ready = dev.connected;
  const settings = STATE.settings;
  $$('#scenes .scene').forEach((b) => {
    b.classList.toggle('active', Number(b.dataset.scene) === s.scene);
    b.disabled = !ready;
  });
  $('#sceneHint').textContent = s.scene_label || '';
  $$('#screenChips button').forEach((b) => {
    b.classList.toggle('active', Number(b.dataset.val) === s.screen_timeout);
    b.disabled = !ready;
  });
  $$('#langChips button').forEach((b) => {
    b.classList.toggle('active', Number(b.dataset.val) === s.language);
    b.disabled = !ready;
  });
  setChecked('#swIdle', s.idle_screen === 1, !ready);
  setChecked('#swOrient', s.orientation_lock === 1, !ready);
  setChecked('#swUsba', s.usb_a_low_current === 1, !ready);
  setChecked('#swAutoStart', !!STATE.ui.auto_start, !!STATE.demo);

  $('#devStateHint').textContent = phaseText(dev.phase);
  $('#infoModel').textContent = dev.model || '—';
  $('#infoFw').textContent = dev.firmware || '—';
  $('#infoMac').textContent = dev.mac || '—';
  $('#infoApi').textContent = location.host || '127.0.0.1:8765';
  const conn = dev.conn || {};
  const drops = Number(conn.drops || 0);
  const reconn = Number(conn.reconnects || 0);
  $('#connDrops').textContent = drops
    ? `${drops} 次` + (reconn ? `（已恢复 ${reconn} 次）` : '')
    : '从未';
  $('#connLastDrop').textContent = conn.last_drop_ts
    ? fmtDateTime(conn.last_drop_ts) + (conn.last_detail ? ` · ${conn.last_detail}` : '')
    : '—';
  $('#connLastDrop').title = conn.last_detail || '';
  $('#connLastReady').textContent = conn.last_ready_ts ? fmtDateTime(conn.last_ready_ts) : '—';
  $('#btnReconnect').disabled = dev.demo && !ready ? false : false;
  const paused = dev.phase === 'paused' || dev.phase === 'stopped';
  $('#btnToggleConn').textContent = paused ? '连接' : '断开';
  const removeBtn = $('#btnRemove');
  if (dev.demo) {
    removeBtn.disabled = true;
    removeBtn.textContent = '演示设备';
  } else {
    removeBtn.disabled = false;
    if (removeBtn.dataset.armed !== '1') removeBtn.textContent = '移除设备';
  }
  $('#btnRadio').disabled = !!dev.demo;
  renderGuard(dev);
  renderAutoStop(dev);
  renderLook();
}

/* 外观与悬浮球面板（ui 偏好，与设备无关） */
function renderLook() {
  const ui = STATE.ui || {};
  const bg = ui.background || 'solid';
  $$('#bgChips button').forEach((b) => b.classList.toggle('active', b.dataset.bgv === bg));
  setChecked('#swDockBall', ui.dock_ball !== false, false);
  $('#lookHint').textContent = ({ solid: '经典', clear: '透明', blur: '模糊' })[bg] || '';
}

async function updateUi(payload) {
  try {
    const r = await api('/api/ui', { method: 'POST', body: payload });
    STATE.ui = r.ui;
    render();
    toast('已保存', 'ok');
  } catch (e) {
    toast(e.message, 'error');
    render();
  }
}

/* 贴边悬浮球（窗口被缩成 68px 时切到小球形态，只显示总功率） */
function renderBall(dev) {
  const ball = $('#ball');
  if (!ball) return;
  const ready = !!(dev && dev.connected);
  const total = ready ? Number(dev.total_power || 0) : 0;
  ball.classList.toggle('off', !ready);
  const num = $('#ballW');
  const txt = ready ? String(Math.round(total)) : '--';
  if (num) num.textContent = txt;
  ball.classList.toggle('wide', txt.length >= 3);
  ball.style.setProperty('--p', String(Math.max(0, Math.min(100, (total / TOTAL_MAX_W) * 100))));
  ball.title = ready
    ? `${(dev && dev.name) || ''} · ${total.toFixed(1)} W`
    : ((dev && dev.guard && dev.guard.enabled) ? '未连接 · 过压防护离线' : '未连接');
}

/* 形态过场动画（贴边小球 ⇄ 面板）
 * 几何约定（与 backend/dock.py 保持一致）：
 *   面板窗口 366×524，停在工作区右下角（距右 24、距下 14）；
 *   小球窗口 68×68，圆心贴屏幕右缘、距工作区底边 150（屏幕内只露左半圆）。
 *   → 小球圆心在「面板窗口坐标系」里的位置 = (366+24, 524-(150-14)) = (390, 388)。
 * 展开：Python 直接把窗口改到面板大小，页面把面板从球心位置放大淡入。
 * 收起：Python 先调 __dockAnim('out') 让页面把面板缩小淡出，过 170ms 再缩窗口。
 */
const FOLD_X_EXTRA = 24;          // PANEL_MARGIN_RIGHT（页面还没收到 Python 的 dock 状态时的回退值）
const FOLD_Y_FROM_BOTTOM = 136;   // BALL_CENTER_FROM_BOTTOM(150) - PANEL_MARGIN_BOTTOM(14)
let panelAnim = null;             // 面板入场/退场/回弹动画（Web Animations API）
let dockOutPlaying = false;       // 正在播放「缩回小球」
let dockOrigin = { ox: null, oy: null };   // 小球圆心相对面板窗口左上角的 CSS px（Python 动态传入）

function foldOrigin() {
  const ox = Number.isFinite(dockOrigin.ox) ? dockOrigin.ox : (window.innerWidth + FOLD_X_EXTRA);
  const oy = Number.isFinite(dockOrigin.oy) ? dockOrigin.oy : (window.innerHeight - FOLD_Y_FROM_BOTTOM);
  return `${ox}px ${oy}px`;
}

function cancelPanelAnim() {
  const a = panelAnim;
  panelAnim = null;
  if (a) { try { a.cancel(); } catch (e) { /* ignore */ } }
}

function pageLog(msg) {
  try {
    if (window.pywebview && window.pywebview.api && window.pywebview.api.jslog) {
      window.pywebview.api.jslog(msg);
    }
  } catch (e) { /* ignore */ }
}

function playPanelIn() {
  const app = $('.app');
  if (!app || !app.animate) return;
  cancelPanelAnim();
  const origin = foldOrigin();
  const a = app.animate([
    { transformOrigin: origin, transform: 'scale(0.18)', opacity: 0 },
    { transformOrigin: origin, opacity: 1, offset: 0.45 },
    { transformOrigin: origin, transform: 'scale(1)', opacity: 1 },
  ], { duration: 240, easing: 'cubic-bezier(0.22, 0.9, 0.24, 1)' });
  panelAnim = a;
  pageLog('panel-in start');
  a.onfinish = () => {
    if (panelAnim === a) {
      panelAnim = null;
      try { a.cancel(); } catch (e) { /* ignore */ }
      pageLog('panel-in end');
    }
  };
}

/* 实测 WebView2 在透明窗口改尺寸后，画面要约 0.2~0.45 秒才真正刷新到新尺寸（渲染在跑但
 * 屏幕上还是旧的球/空白，DWM 尚未呈现新表面）。这段时间里开动画会被「吞掉」——动画按时间
 * 跑完时画面才切过去，看起来仍是硬切。所以先保持透明等 PANEL_IN_DELAY_MS，再开 260ms
 * 的放大淡入；慢机上动画正好在首帧可见之后播放，快机上也只是多一拍停顿。
 * 期间用 html.panel-enter-hold 把面板压成透明，避免闪一帧完整面板。 */
const PANEL_IN_DELAY_MS = 320;
let panelInTok = 0;
function setPanelHold(on) {
  document.documentElement.classList.toggle('panel-enter-hold', !!on);
}
function playPanelInDeferred() {
  cancelPanelAnim();
  const tok = ++panelInTok;
  setPanelHold(true);
  setTimeout(() => {
    if (tok !== panelInTok || document.documentElement.classList.contains('ball-mode') || dockOutPlaying) {
      if (tok === panelInTok) setPanelHold(false);
      return;
    }
    pageLog('panel-in start');
    setPanelHold(false);
    playPanelIn();
  }, PANEL_IN_DELAY_MS);
}

function playPanelOut() {
  const app = $('.app');
  if (!app || !app.animate || dockOutPlaying) return true;
  cancelPanelAnim();
  const origin = foldOrigin();
  const cur = getComputedStyle(app).transform;
  const from = (cur && cur !== 'none') ? cur : 'scale(1)';
  dockOutPlaying = true;
  panelAnim = app.animate([
    { transformOrigin: origin, transform: from, opacity: 1 },
    { transformOrigin: origin, transform: 'scale(0.16)', opacity: 0 },
  ], { duration: 170, easing: 'cubic-bezier(0.5, 0, 0.8, 0.5)', fill: 'both' });
  pageLog('panel-out start');
  return true;
}

function cancelPanelOut() {
  if (!dockOutPlaying) return true;
  dockOutPlaying = false;
  const app = $('.app');
  if (!app || !app.animate) { cancelPanelAnim(); return true; }
  const cs = getComputedStyle(app);
  const curT = cs.transform;
  const curO = cs.opacity;
  cancelPanelAnim();
  const origin = foldOrigin();
  const a = app.animate([
    { transformOrigin: origin, transform: curT, opacity: curO },
    { transformOrigin: origin, transform: 'scale(1)', opacity: 1 },
  ], { duration: 130, easing: 'ease-out' });
  panelAnim = a;
  a.onfinish = () => { if (panelAnim === a) { panelAnim = null; try { a.cancel(); } catch (e) { /* ignore */ } } };
  return true;
}

function clearPanelDockAnim() {
  dockOutPlaying = false;
  setPanelHold(false);
  cancelPanelAnim();
}

function playBallPop() {
  const root = document.documentElement;
  const el = $('#ball');
  if (!el || !el.animate) return;
  try {
    el.animate([
      { transform: 'scale(0.72)', opacity: 0 },
      { transform: 'scale(1)', opacity: 1 },
    ], { duration: 150, easing: 'cubic-bezier(0.2, 0.9, 0.3, 1.1)' });
  } catch (e) { /* ignore */ }
}

/* Python 端（dock.py）在收起前/取消时调用 */
window.__dockAnim = function (action) {
  if (action === 'out') return playPanelOut();
  if (action === 'cancel') return cancelPanelOut();
  if (action === 'clear') { clearPanelDockAnim(); return true; }
  return false;
};

/* Python 端同步：小球停靠边（left/right/top/bottom/空=自由漂浮）、面板是否固定、
 * 以及过场动画原点（小球圆心相对面板窗口的 CSS px）。 */
window.__setDockState = function (meta) {
  try {
    meta = meta || {};
    const root = document.documentElement;
    root.dataset.ballDock = meta.dock || '';
    root.classList.toggle('dock-pinned', !!meta.pinned);
    if (typeof meta.ox === 'number' && typeof meta.oy === 'number') {
      dockOrigin.ox = meta.ox;
      dockOrigin.oy = meta.oy;
    }
    const btn = document.querySelector('#btnMin');
    if (btn) btn.title = meta.pinned ? '收起面板（取消固定）' : '最小化';
  } catch (e) { /* ignore */ }
  return true;
};
window.__setBallDrag = function (on) {
  try { document.documentElement.classList.toggle('ball-dragging', !!on); } catch (e) { /* ignore */ }
  return true;
};

/* 小球/面板形态由窗口宽度决定（Python 端改窗口大小，这里只跟随） */
function applyLayout() {
  const isBall = window.innerWidth <= 200 && window.innerHeight <= 200;
  const root = document.documentElement;
  const wasBall = root.classList.contains('ball-mode');
  if (wasBall === isBall) { syncWallpaperPlayback(); return; }
  pageLog(`layout → ${isBall ? 'ball' : 'panel'} (wasBall=${wasBall})`);
  if (isBall) {
    // 面板 → 小球：后端已播完收起动画并改完窗口尺寸，清掉面板动画、播放小球入场
    clearPanelDockAnim();
    root.classList.add('ball-mode');
    playBallPop();
    syncWallpaperPlayback();
  } else {
    root.classList.remove('ball-mode');
    syncWallpaperPlayback();
    requestAnimationFrame(() => { if (tab === 'dash') drawSpark(); });
    if (wasBall) playPanelInDeferred();   // 小球 → 面板：下一帧从球心位置放大淡入
  }
}

/* 弹层/模态打开时告诉 Python 端：先别把窗口收回收起形态 */
function reportHold() {
  const hold = !!(loginOpen || sheetPort || menuOpen);
  if (hold === holdReported) return;
  holdReported = hold;
  try {
    if (window.pywebview && window.pywebview.api && window.pywebview.api.set_hold) {
      window.pywebview.api.set_hold(hold);
    }
  } catch (e) { /* ignore */ }
}

function fmtGap(sec) {
  const s = Math.max(0, Math.round(Number(sec) || 0));
  if (s < 60) return `${s} 秒`;
  if (s < 3600) return `${Math.floor(s / 60)} 分钟`;
  if (s < 86400) return `${(s / 3600).toFixed(1)} 小时`;
  return `${(s / 86400).toFixed(1)} 天`;
}
function fmtTime(ts) {
  const d = new Date(Number(ts) * 1000);
  const p = (n) => String(n).padStart(2, '0');
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}
function fmtDateTime(ts) {
  const d = new Date(Number(ts) * 1000);
  const p = (n) => String(n).padStart(2, '0');
  const hms = `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  if (d.toDateString() === new Date().toDateString()) return hms;
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${hms.slice(0, 5)}`;
}

function lastGuardEvent(dev, port) {
  const evs = (dev && dev.guard && Array.isArray(dev.guard.events)) ? dev.guard.events : [];
  return evs.find((e) => e && e.port === port) || null;
}

/* 过压防护面板（纯本地配置 + 运行态展示） */
function renderGuard(dev) {
  const g = dev.guard || {};
  const ports = Array.isArray(g.ports) ? g.ports : [];
  const pending = g.pending || {};
  const evs = Array.isArray(g.events) ? g.events : [];

  setChecked('#swGuard', !!g.enabled, false);
  setChecked('#swGuardStrict', !!g.strict, !g.enabled);
  $$('#guardPortChips button').forEach((b) => {
    b.classList.toggle('active', ports.includes(b.dataset.gport));
    b.disabled = !g.enabled;
  });
  $$('#guardVChips button').forEach((b) => {
    b.classList.toggle('active', Math.abs(Number(b.dataset.gv) - Number(g.voltage)) < 0.01);
    b.disabled = !g.enabled;
  });
  $$('#guardAChips button').forEach((b) => {
    b.classList.toggle('active', Math.abs(Number(b.dataset.ga) - Number(g.current)) < 0.005);
    b.disabled = !g.enabled || !!g.strict;
  });
  $$('#guardHChips button').forEach((b) => {
    b.classList.toggle('active', Math.abs(Number(b.dataset.gh) - Number(g.hold)) < 0.01);
    b.disabled = !g.enabled;
  });

  const abnormal = !!(g.enabled && g.active && g.alive === false);
  const offline = !!(g.enabled && !g.active && !abnormal);
  const stateText = !g.enabled ? '已关闭' : (abnormal ? '防护异常' : (g.active ? '监控中' : '防护离线'));
  $('#guardHint').textContent = stateText;

  const live = $('#guardLive');
  const hasPending = Object.keys(pending).length > 0;
  const recentFail = evs.some((e) => e && !e.ok && (Date.now() / 1000 - e.ts) < 120);
  const cls = ['guard-live'];
  if (g.enabled && g.active && !abnormal) cls.push('on');
  if (hasPending) cls.push('warn');
  if (recentFail || abnormal || offline) cls.push('alarm');
  live.className = cls.join(' ');

  let html = `<div class="gl-state"><span class="gl-dot"></span>${esc(stateText)}`
    + (g.enabled && g.active ? ` · 监控 ${ports.length ? ports.map((p) => p.toUpperCase()).join(' / ') : '（未选端口）'}` : '')
    + (g.enabled && g.active && g.strict ? ' · 严格模式' : '')
    + '</div>';
  if (abnormal) {
    html += '<div class="gl-ev bad">看门狗心跳已停止，自动断电保护暂时失效，请重启悬浮窗</div>';
  }
  if (offline) {
    html += '<div class="gl-ev bad">防护当前离线：未连接充电器（蓝牙断开 / 充电器休眠 / 手机米家占用），当前没有自动断电保护</div>';
  }
  if (g.enabled && !STATE.demo && STATE.ui && STATE.ui.auto_start === false) {
    html += '<div class="gl-ev warn">开机自启未开启：电脑重启后悬浮窗不会自动运行，过压防护将失效</div>';
  }
  const gap = STATE.guard_gap;
  if (gap && Number(gap.seconds || 0) >= 60) {
    const cause = gap.during === 'runtime' ? '，疑似电脑休眠/系统挂起' : '';
    html += `<div class="gl-ev warn">上次离线 ${fmtGap(gap.seconds)}${cause}（${esc(fmtDateTime(gap.from_ts))} → ${esc(fmtDateTime(gap.to_ts))}），该时段没有自动断电保护</div>`;
  }
  html += g.strict
    ? `<div>判定：电压 ≥ ${Number(g.voltage).toFixed(1)} V（严格模式：不看电流），持续 ${Number(g.hold).toFixed(1)} 秒 → 自动切断端口</div>`
    : `<div>判定：电压 ≥ ${Number(g.voltage).toFixed(1)} V 且 0 < 电流 ≤ ${Number(g.current)} A，持续 ${Number(g.hold).toFixed(1)} 秒 → 自动切断端口（0A 空载不切）</div>`;
  Object.keys(pending).forEach((port) => {
    html += `<div class="gl-ev warn">… ${esc(port.toUpperCase())} 已满足条件 ${Number(pending[port]).toFixed(1)}s / ${Number(g.hold).toFixed(1)}s</div>`;
  });
  if (g.trips > 0) html += `<div class="gl-ev">已自动断电 ${Number(g.trips)} 次</div>`;
  evs.slice(0, 4).forEach((e) => {
    if (!e) return;
    html += `<div class="gl-ev ${e.ok ? 'ok' : 'bad'}">${esc(fmtDateTime(e.ts))} ${esc(String(e.port).toUpperCase())} `
      + `${Number(e.voltage).toFixed(1)}V / ${Number(e.current).toFixed(1)}A → `
      + (e.ok ? '已切断' : '切断失败：' + esc(e.error || '设备无响应')) + '</div>';
  });
  if (!evs.length) html += '<div class="gl-ev">还没有触发记录</div>';
  const logTotal = Number(g.log_total || 0);
  if (logTotal > 0) {
    const full = String(g.log_file || 'guard-events.csv');
    const base = full.split(/[\\/]/).pop();
    html += `<div class="gl-ev" title="${esc(full)}">触发记录已落盘 ${logTotal} 条（${esc(base)}，重启不丢）</div>`;
  }
  live.innerHTML = html;

  // 演示模式的模拟按钮（真机不出现）
  const simRow = $('#guardSimRow');
  if (dev.demo && g.enabled && ports.length) {
    simRow.hidden = false;
    simRow.innerHTML = ports.map((p) => (
      `<button class="btn ghost" data-gsim="${esc(p)}">模拟 ${esc(p.toUpperCase())} 20V 小电流</button>`
    )).join('');
  } else {
    simRow.hidden = true;
    simRow.innerHTML = '';
  }
}

async function updateGuard(payload) {
  const dev = current();
  if (!dev) return;
  try {
    const r = await api(`/api/devices/${encodeURIComponent(dev.id)}/guard`, { method: 'POST', body: payload });
    if (r.device) applyDevice(r.device);
    toast('防护设置已保存', 'ok');
  } catch (e) {
    toast(e.message, 'error');
    renderSettings(dev);
  }
}

/* 充满自动停（高压口 0A 空载持续 N 分钟 → 自动断电；各口独立开关） */
function renderAutoStop(dev) {
  const a = dev.auto_stop || {};
  const pending = a.pending || {};
  const evs = Array.isArray(a.events) ? a.events : [];
  const ports = Array.isArray(a.ports) ? a.ports : [];
  const mins = Number(a.minutes || 10);
  setChecked('#swAutoStop', !!a.enabled, false);
  $$('#autoStopPortChips button').forEach((b) => {
    b.classList.toggle('active', ports.includes(b.dataset.asport));
    b.disabled = !a.enabled;
  });
  $$('#autoStopMinChips button').forEach((b) => {
    b.classList.toggle('active', Math.abs(Number(b.dataset.asmin) - mins) < 0.01);
    b.disabled = !a.enabled;
  });
  const abnormal = !!(a.enabled && a.active && a.alive === false);
  const stateText = !a.enabled ? '已关闭' : (abnormal ? '异常' : (a.active ? '监控中' : '等待连接'));
  $('#autoStopHint').textContent = stateText;
  const live = $('#autoStopLive');
  const cls = ['guard-live'];
  if (a.enabled && a.active && !abnormal) cls.push('on');
  if (Object.keys(pending).length) cls.push('warn');
  if (evs.some((e) => e && !e.ok && (Date.now() / 1000 - e.ts) < 120) || abnormal) cls.push('alarm');
  live.className = cls.join(' ');
  const portTxt = ports.length ? ports.map((p) => String(p).toUpperCase()).join(' / ') : '（未选端口）';
  let html = `<div class="gl-state"><span class="gl-dot"></span>${esc(stateText)}`
    + (a.enabled && a.active ? ` · 端口 ${esc(portTxt)} · 电压 ≥ ${Number(a.voltage).toFixed(1)} V 且 0A 空载持续 ${mins} 分钟 → 自动断电` : '')
    + '</div>';
  if (abnormal) html += '<div class="gl-ev bad">看门狗心跳已停止，充满自动停暂时失效，请重启悬浮窗</div>';
  Object.keys(pending).forEach((port) => {
    const p = Number(pending[port]);
    html += `<div class="gl-ev warn">… ${esc(port.toUpperCase())} 空载已持续 ${p.toFixed(0)}s / ${(mins * 60).toFixed(0)}s</div>`;
  });
  if (a.trips > 0) html += `<div class="gl-ev">已自动断电 ${Number(a.trips)} 次</div>`;
  evs.slice(0, 3).forEach((e) => {
    if (!e) return;
    const el = Number(e.elapsed || 0);
    const dur = el >= 60 ? (el / 60).toFixed(1) + ' 分钟' : el.toFixed(0) + ' 秒';
    html += `<div class="gl-ev ${e.ok ? 'ok' : 'bad'}">${fmtTime(e.ts)} ${esc(String(e.port).toUpperCase())} `
      + `${Number(e.voltage).toFixed(1)}V / ${Number(e.current).toFixed(1)}A 空载 ${dur} → `
      + (e.ok ? '已自动断电' : '断电失败：' + esc(e.error || '设备无响应')) + '</div>';
  });
  if (!evs.length) html += '<div class="gl-ev">还没有触发记录</div>';
  live.innerHTML = html;
}

async function updateAutoStop(payload) {
  const dev = current();
  if (!dev) return;
  try {
    const r = await api(`/api/devices/${encodeURIComponent(dev.id)}/auto_stop`, { method: 'POST', body: payload });
    if (r.device) applyDevice(r.device);
    toast('充满自动停设置已保存', 'ok');
  } catch (e) {
    toast(e.message, 'error');
    renderSettings(dev);
  }
}

/* 新的防护事件（自动断电 / 切断失败）→ 弹出提示，别的设备选中也能看到 */
function handleGuardEvents() {
  (STATE.devices || []).forEach((d) => {
    const g = d.guard;
    if (!g) return;
    // 看门狗心跳：已连接但巡检线程停了 → 提示一次
    if (d.connected && g.enabled && g.alive === false) {
      if (!guardAliveWarn[d.id]) {
        guardAliveWarn[d.id] = true;
        toast('过压防护巡检异常，自动断电可能失效，请重启悬浮窗', 'error', 6000);
      }
    } else {
      guardAliveWarn[d.id] = false;
    }
    // 防护在线/离线切换提示：见过在线后掉线 → 明确告知「当前没有自动断电保护」
    if (!g.enabled) {
      guardSeenActive[d.id] = false;
      guardOfflineWarn[d.id] = false;
    } else if (g.active) {
      guardSeenActive[d.id] = true;
      if (guardOfflineWarn[d.id]) {
        guardOfflineWarn[d.id] = false;
        toast(`过压防护已恢复：${d.name || '充电器'} 已重新连接`, 'ok', 3200);
      }
    } else if (guardSeenActive[d.id] && !guardOfflineWarn[d.id]) {
      guardOfflineWarn[d.id] = true;
      toast('过压防护离线：蓝牙连接断开，充电器当前没有自动断电保护', 'error', 6000);
    }
    if (typeof g.seq !== 'number') return;
    const last = guardSeq[d.id];
    if (last === undefined) { guardSeq[d.id] = g.seq; return; }   // 首次同步不提示旧事件
    if (g.seq <= last) return;
    guardSeq[d.id] = g.seq;
    const fresh = (g.events || []).filter((e) => e && e.seq > last).sort((a, b) => a.seq - b.seq);
    const e = fresh[fresh.length - 1];
    if (!e) return;
    if (e.ok) {
      toast(`过压防护：${String(e.port).toUpperCase()} 口 ${Number(e.voltage).toFixed(1)}V / ${Number(e.current).toFixed(1)}A，已自动断电`, 'error', 5200);
    } else {
      toast(`过压防护切断 ${String(e.port).toUpperCase()} 失败：${e.error || '设备无响应'}`, 'error', 5200);
    }
  });
  // 离线时段（启动时的上次离线 / 运行中检测到的休眠中断）：每个新时段提示一次
  const gap = STATE.guard_gap;
  if (gap && Number(gap.seconds || 0) >= 60) {
    const key = String(gap.to_ts || gap.seconds);
    let seen = '';
    try { seen = sessionStorage.getItem('cuk.gap') || ''; } catch (e) { /* ignore */ }
    if (key !== guardGapKeySeen && seen !== key) {
      guardGapKeySeen = key;
      try { sessionStorage.setItem('cuk.gap', key); } catch (e) { /* ignore */ }
      const cause = gap.during === 'runtime' ? '（可能电脑休眠/系统挂起）' : '';
      setTimeout(() => {
        toast(`过压防护离线提醒：离线 ${fmtGap(gap.seconds)}${cause}，期间充电器没有自动断电保护`, 'error', 6500);
      }, 500);
    }
  }
}

/* 新的「充满自动停」事件 → 弹出提示 */
function handleAutoStopEvents() {
  (STATE.devices || []).forEach((d) => {
    const a = d.auto_stop;
    if (!a || typeof a.seq !== 'number') return;
    const last = autoStopSeq[d.id];
    if (last === undefined) { autoStopSeq[d.id] = a.seq; return; }
    if (a.seq <= last) return;
    autoStopSeq[d.id] = a.seq;
    const fresh = (a.events || []).filter((e) => e && e.seq > last).sort((x, y) => x.seq - y.seq);
    const e = fresh[fresh.length - 1];
    if (!e) return;
    if (e.ok) {
      toast(`充满自动停：${String(e.port).toUpperCase()} 口已充满（${Number(e.voltage).toFixed(1)}V / 0A），已自动断电`, 'ok', 5200);
    } else {
      toast(`充满自动停：${String(e.port).toUpperCase()} 口断电失败：${e.error || '设备无响应'}`, 'error', 5200);
    }
  });
}

function setChecked(sel, checked, disabled) {
  const el = $(sel);
  el.checked = !!checked;
  el.disabled = !!disabled;
}

function renderMenu() {
  reportHold();
  const menu = $('#devMenu');
  menu.hidden = !menuOpen;
  $('#devChip').classList.toggle('open', menuOpen);
  if (!menuOpen) return;
  const box = $('#menuDevices');
  const devs = STATE.devices || [];
  if (!devs.length) {
    box.innerHTML = '<div class="menu-empty">还没有设备</div>';
    return;
  }
  box.innerHTML = devs.map((d) => {
    const on = d.id === selectedId;
    const right = d.connected ? d.total_power.toFixed(1) + ' W' : phaseText(d.phase);
    return `
      <button class="menu-item ${on ? 'active' : ''}" data-id="${esc(d.id)}">
        <span class="dot ${dotClass(d.phase)}"></span>
        <span class="mname">${esc(d.name)}</span>
        <span class="mpower">${esc(right)}</span>
      </button>`;
  }).join('');
  box.querySelectorAll('.menu-item').forEach((b) => {
    b.addEventListener('click', (e) => {
      e.stopPropagation();
      selectedId = b.dataset.id;
      history = { id: null, pts: [] };
      menuOpen = false;
      sheetPort = null;
      render();
    });
  });
}

function renderSheet() {
  reportHold();
  const mask = $('#portSheet');
  const dev = current();
  if (!sheetPort || !dev) { mask.hidden = true; return; }
  const p = dev.ports[sheetPort];
  if (!p) { mask.hidden = true; return; }
  mask.hidden = false;
  const ready = dev.connected;
  const active = ready && p.active && p.power > 0.05 && p.enabled;
  $('#sheetBadge').textContent = sheetPort.toUpperCase();
  $('#sheetTitle').textContent = sheetPort.toUpperCase() + ' 口';
  const proto = $('#sheetProto');
  proto.textContent = !p.enabled ? '已关闭' : (active ? protoLabel(p.protocol) : '空闲');
  proto.className = 'proto ' + (!p.enabled || !active ? 'idle' : protoClass(p.protocol));
  $('#sheetV').innerHTML = (ready ? p.voltage.toFixed(1) : '--') + '<small>V</small>';
  $('#sheetA').innerHTML = (ready ? p.current.toFixed(1) : '--') + '<small>A</small>';
  $('#sheetW').innerHTML = (ready ? p.power.toFixed(1) : '--') + '<small>W</small>';
  const sw = $('#sheetEnable');
  sw.checked = !!p.enabled;
  sw.disabled = !ready;
  $('#sheetCdHint').textContent = p.countdown > 0 ? `当前 ${p.countdown} 分钟` : '未开启';
  $$('#cdChips button').forEach((b) => {
    b.classList.toggle('active', p.countdown === Number(b.dataset.min));
    b.disabled = !ready;
  });
}

/* ---------------- 迷你功率曲线 ---------------- */
function drawSpark() {
  const c = $('#spark');
  if (!c || !c.clientWidth) return;
  const dpr = window.devicePixelRatio || 1;
  const w = c.clientWidth, h = 36;
  const pw = Math.round(w * dpr), ph = Math.round(h * dpr);
  if (c.width !== pw || c.height !== ph) { c.width = pw; c.height = ph; }
  const ctx = c.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  const pts = history.pts;
  if (!pts.length) return;
  const maxV = Math.max(TOTAL_MAX_W, ...pts) * 1.05;
  const step = w / (HIST_MAX - 1);
  const x = (i) => w - (pts.length - 1 - i) * step;
  const y = (v) => h - 4 - (Math.min(v, maxV) / maxV) * (h - 9);

  // 基线
  ctx.beginPath();
  ctx.moveTo(0, h - 3.5); ctx.lineTo(w, h - 3.5);
  ctx.strokeStyle = 'rgba(255,255,255,0.06)'; ctx.lineWidth = 1; ctx.stroke();

  if (pts.length > 1) {
    // 填充
    ctx.beginPath();
    pts.forEach((v, i) => { const px = x(i), py = y(v); i ? ctx.lineTo(px, py) : ctx.moveTo(px, py); });
    ctx.lineTo(x(pts.length - 1), h - 2); ctx.lineTo(x(0), h - 2); ctx.closePath();
    const fg = ctx.createLinearGradient(0, 0, 0, h);
    fg.addColorStop(0, 'rgba(74,222,255,0.24)');
    fg.addColorStop(1, 'rgba(74,222,255,0.0)');
    ctx.fillStyle = fg; ctx.fill();

    // 折线
    ctx.beginPath();
    pts.forEach((v, i) => { const px = x(i), py = y(v); i ? ctx.lineTo(px, py) : ctx.moveTo(px, py); });
    const lg = ctx.createLinearGradient(0, 0, w, 0);
    lg.addColorStop(0, 'rgba(139,124,255,0.25)');
    lg.addColorStop(0.45, 'rgba(74,222,255,0.75)');
    lg.addColorStop(1, 'rgba(130,240,255,1)');
    ctx.lineWidth = 1.8; ctx.lineJoin = 'round'; ctx.lineCap = 'round';
    ctx.strokeStyle = lg; ctx.shadowColor = 'rgba(74,222,255,0.55)'; ctx.shadowBlur = 6;
    ctx.stroke(); ctx.shadowBlur = 0;
  }
  // 最新点
  const lx = x(pts.length - 1), ly = y(pts[pts.length - 1]);
  ctx.beginPath(); ctx.arc(lx, ly, 2.3, 0, Math.PI * 2);
  ctx.fillStyle = '#bff4ff'; ctx.shadowColor = '#4adeff'; ctx.shadowBlur = 9; ctx.fill(); ctx.shadowBlur = 0;
}

/* ---------------- 写入动作 ---------------- */
function applyDevice(dev) {
  if (!dev) return;
  const i = STATE.devices.findIndex((d) => d.id === dev.id);
  if (i >= 0) STATE.devices[i] = dev;
  render();
}

function setFreeze(id, ms) {
  freeze = { id, until: Date.now() + ms };
}

async function doAction(fn, okMsg) {
  if (busy) return;
  const dev = current();
  busy = true;
  if (dev) setFreeze(dev.id, 4000);
  try {
    const data = await fn();
    if (data && data.device) {
      applyDevice(data.device);
      freeze = null;
    }
    if (okMsg) toast(okMsg, 'ok');
  } catch (e) {
    freeze = null;
    toast(e.message, 'error');
    setTimeout(refresh, 250);
  } finally {
    busy = false;
  }
}

function togglePort(port, on) {
  const dev = current();
  if (!dev || !dev.connected) { render(); return; }
  const name = port.toUpperCase();
  doAction(
    () => api(`/api/devices/${encodeURIComponent(dev.id)}/ports/${port}`, { method: 'POST', body: { on } }),
    on ? `${name} 口已开启` : `${name} 口已关闭`,
  );
}

function setCountdown(port, minutes) {
  const dev = current();
  if (!dev || !dev.connected) return;
  const name = port.toUpperCase();
  doAction(
    () => api(`/api/devices/${encodeURIComponent(dev.id)}/ports/${port}/countdown`, { method: 'POST', body: { minutes } }),
    minutes > 0 ? `${name} 口将在 ${minutes} 分钟后断电` : `${name} 口倒计时已关闭`,
  );
}

function setMode(mode) {
  const dev = current();
  if (!dev || !dev.connected) return;
  doAction(
    () => api(`/api/devices/${encodeURIComponent(dev.id)}/mode`, { method: 'POST', body: { mode } }),
    '场景模式已切换',
  );
}

function setSettings(payload) {
  const dev = current();
  if (!dev || !dev.connected) { render(); return; }
  doAction(
    () => api(`/api/devices/${encodeURIComponent(dev.id)}/settings`, { method: 'POST', body: payload }),
    '已保存',
  );
}

function reconnectDevice() {
  const dev = current();
  if (!dev) return;
  doAction(
    () => api(`/api/devices/${encodeURIComponent(dev.id)}/reconnect`, { method: 'POST', body: {} }),
    '正在重新连接…',
  );
}

function connectDevice(id) {
  doAction(
    () => api(`/api/devices/${encodeURIComponent(id)}/connect`, { method: 'POST', body: {} }),
    '正在连接…',
  );
}

function disconnectDevice(id) {
  doAction(
    () => api(`/api/devices/${encodeURIComponent(id)}/disconnect`, { method: 'POST', body: {} }),
    '已断开',
  );
}

function removeDevice(id) {
  doAction(
    async () => {
      await api(`/api/devices/${encodeURIComponent(id)}`, { method: 'DELETE' });
      if (selectedId === id) selectedId = null;
      history = { id: null, pts: [] };
      return null;
    },
    '设备已移除',
  ).then(() => refresh());
}

/* ---------------- 端口详情弹层 ---------------- */
function openSheet(port) {
  sheetPort = port;
  renderSheet();
}

/* ---------------- Tab ---------------- */
function setTab(t) {
  const next = t === 'settings' ? 'settings' : 'dash';
  const changed = next !== tab;
  tab = next;
  $$('#tabs button').forEach((b) => b.classList.toggle('active', b.dataset.tab === tab));
  render();
  if (changed && !document.documentElement.classList.contains('ball-mode')) {
    const page = tab === 'dash' ? $('#pageDash') : $('#pageSettings');
    if (page && page.animate) {
      try {
        page.animate([
          { opacity: 0.35, transform: 'translateY(8px)' },
          { opacity: 1, transform: 'translateY(0)' },
        ], { duration: 190, easing: 'cubic-bezier(0.2, 0.8, 0.2, 1)' });
      } catch (e) { /* ignore */ }
    }
  }
  if (tab === 'dash') requestAnimationFrame(drawSpark);
}

/* ---------------- 壁纸底图（透明模式：跟随 Wallpaper Engine / 回退系统壁纸） ---------------- */
const wpState = { key: '' };

function inClearPanel() {
  return document.documentElement.dataset.bg === 'clear'
      && !document.documentElement.classList.contains('ball-mode');
}

function syncWallpaperPlayback() {
  const v = $('#bgVideo');
  if (!v || !v.classList.contains('show')) return;
  if (inClearPanel()) {
    if (v.paused) { const p = v.play(); if (p && p.catch) p.catch(() => {}); }
  } else if (!v.paused) {
    v.pause();
  }
}

function applyWallpaper(meta) {
  const wall = $('#bgWall'), video = $('#bgVideo'), img = $('#bgImg');
  if (!wall || !video || !img) return;
  const key = (meta && meta.url) ? (meta.kind + '|' + meta.url) : '';
  if (key === wpState.key) return;
  wpState.key = key;
  try { video.pause(); } catch (e) { /* ignore */ }
  video.classList.remove('show'); video.removeAttribute('src'); try { video.load(); } catch (e) { /* ignore */ }
  img.classList.remove('show', 'soft'); img.removeAttribute('src');
  if (!meta || !meta.url || meta.kind === 'none') return;
  if (meta.kind === 'video') {
    video.muted = true; video.defaultMuted = true;
    video.src = meta.url;
    video.classList.add('show');
    syncWallpaperPlayback();
  } else {
    img.onload = () => { img.classList.toggle('soft', !!(img.naturalWidth && img.naturalWidth < 360)); };
    img.src = meta.url;
    img.classList.add('show');
  }
}

async function refreshWallpaper() {
  try {
    const meta = await api('/api/wallpaper/meta');
    applyWallpaper(meta);
  } catch (e) { /* ignore：后端不可用/旧版时保持现状 */ }
}

/* ---------------- 启动 ---------------- */
function boot() {
  applyLayout();
  buildPorts();
  bindStatic();
  selectedId = localStorage.getItem('cuktech.selected') || null;
  startPolling();
  refreshWallpaper();
  setInterval(() => { if (!document.hidden) refreshWallpaper(); }, 2500);
  window.addEventListener('resize', applyLayout);
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) stopPolling();
    else { startPolling(); refreshWallpaper(); }
  });
  // 记住选中的设备
  setInterval(() => {
    if (selectedId) { try { localStorage.setItem('cuktech.selected', selectedId); } catch (e) { /* ignore */ } }
  }, 2000);
}

// 供本地预览/自动化测试注入状态用（不影响正常功能）
window.__dbg = {
  get state() { return STATE; },
  set state(v) { STATE = v; },
  setLoginOpen(v) { loginOpen = !!v; },
  setMenuOpen(v) { menuOpen = !!v; },
  stopPolling,
  render,
  renderMenu,
  renderLogin,
  openSheet,
  setTab,
};

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
else boot();
