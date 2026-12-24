/* Agent Theater, phone view. Read-only. No frameworks, no outside requests.
   Data: GET /api/state for a snapshot, /api/stream (Server-Sent Events) for live changes, a poll as the fallback.
   Every new field (needs, alerts, spend, level, history) is optional. */
'use strict';
(() => {
  const $ = (s, r) => (r || document).querySelector(s);
  const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));
  const SVGNS = 'http://www.w3.org/2000/svg';

  function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v == null || v === false) continue;
        if (k === 'class') el.className = v;
        else if (k === 'text') el.textContent = v;
        else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
        else el.setAttribute(k, v === true ? '' : String(v));
      }
    }
    for (const c of kids.flat(2)) if (c != null && c !== false) el.append(c.nodeType ? c : String(c));
    return el;
  }
  const ICONS = {
    permission: 'M7 11V8a5 5 0 0110 0v3M5 11h14v10H5zM12 15v2',
    question: 'M9 9a3 3 0 116 0c0 2-3 2-3 5M12 18.5v.01',
    plan: 'M5 6h14M5 12h14M5 18h9',
    input: 'M4 5h16v11H9l-5 4z',
    needs: 'M12 3l9 16H3zM12 10v4M12 17v.01',
    done: 'M5 12.5l4.5 4.5L19 7.5',
    gauge: 'M4 18a8 8 0 1116 0M12 18l4-6',
    live: 'M3 12h4l3-7 4 14 3-7h4',
    bell: 'M6 16V11a6 6 0 1112 0v5l2 2H4zM10 21h4',
    clock: 'M12 3a9 9 0 100 18 9 9 0 000-18zM12 7v5l3 2',
    play: 'M8 5l11 7-11 7z',
    note: 'M9 18V6l10-2v12M9 18a3 3 0 11-3-3M19 16a3 3 0 11-3-3',
    sound: 'M4 10v4h4l5 4V6L8 10zM16 9a4 4 0 010 6M18.5 6.5a8 8 0 010 11',
  };
  function icon(name) {
    const s = document.createElementNS(SVGNS, 'svg');
    s.setAttribute('viewBox', '0 0 24 24');
    s.setAttribute('fill', 'none');
    s.setAttribute('stroke', 'currentColor');
    s.setAttribute('stroke-width', '2');
    s.setAttribute('stroke-linecap', 'round');
    s.setAttribute('stroke-linejoin', 'round');
    s.setAttribute('aria-hidden', 'true');
    const p = document.createElementNS(SVGNS, 'path');
    p.setAttribute('d', ICONS[name] || ICONS.input);
    s.append(p);
    return s;
  }

  /* ------------------------------------------------------------------ state */
  const S = {
    sessions: new Map(), plan: null, spend: null, alerts: [], seq: 0, skew: 0, ready: false, loaded: false,
    tab: 'live', conn: false, lastFull: 0, sound: false, ringed: new Set(), lastRing: 0,
    sheet: null, alertsSeen: 0, hist: { q: '', loaded: false, data: null, err: false }, scroll: {},
  };
  const now = () => Date.now() + S.skew;
  const DONE_FOR = 10 * 60000;
  const KIND_TEXT = { permission: 'Needs your OK', question: 'Has a question', plan: 'Plan to approve', input: 'Needs you' };

  /* ------------------------------------------------------------------ helpers */
  const num = v => (typeof v === 'number' && isFinite(v) ? v : 0);
  function ago(ts) {
    if (!ts) return '';
    const s = Math.max(0, Math.round((now() - ts) / 1000));
    if (s < 10) return 'now';
    if (s < 60) return s + 's';
    if (s < 3600) return Math.floor(s / 60) + 'm';
    if (s < 86400) return Math.floor(s / 3600) + 'h';
    return Math.floor(s / 86400) + 'd';
  }
  function waitText(ts) {
    const s = Math.max(0, Math.round((now() - ts) / 1000)), p = n => String(n).padStart(2, '0');
    if (s >= 3600) return 'Waiting ' + Math.floor(s / 3600) + ':' + p(Math.floor(s / 60) % 60) + ':' + p(s % 60);
    return 'Waiting ' + Math.floor(s / 60) + ':' + p(s % 60);
  }
  function clock(ts) {
    const d = new Date(ts), p = n => String(n).padStart(2, '0');
    return p(d.getHours()) + ':' + p(d.getMinutes());
  }
  function hueOf(str) {
    let x = 7;
    for (let i = 0; i < str.length; i++) x = (x * 31 + str.charCodeAt(i)) >>> 0;
    return x % 360;
  }
  function levelOf(pct, given) {
    if (given === 'ok' || given === 'warn' || given === 'high') return given;
    return pct >= 95 ? 'high' : pct >= 80 ? 'warn' : 'ok';
  }
  function fmtTok(n) {
    n = num(n);
    if (n >= 1e6) return (n / 1e6).toFixed(n % 1e6 === 0 ? 0 : 1) + 'M';
    if (n >= 1e3) return Math.round(n / 1e3) + 'k';
    return String(n);
  }
  const usd = v => (typeof v === 'number' && isFinite(v) ? '$' + v.toFixed(2) : '');
  const tail = p => String(p || '').replace(/[\\/]+$/, '').split(/[\\/]/).slice(-2).join('/');
  const shortTool = t => String(t || '').split('__').pop();
  const titleOf = m => m.title || m.name || 'Session';

  /* ------------------------------------------------------------------ session model */
  function mk(d) {
    const m = Object.assign({}, d);
    m.events = Array.isArray(d.events) ? d.events.slice(-200) : [];
    m.media = Array.isArray(d.media) ? d.media.slice(-80) : [];
    m.helpers = Array.isArray(d.helpers) ? d.helpers.map(x => Object.assign({}, x, { events: x.events || [], media: x.media || [] })) : [];
    m._v = 0;
    return m;
  }
  const fp = m => [m.status, m.title, m.lastActivity, m.events.length, m.media.length, m.helpers.length, JSON.stringify(m.needs || null),
    m.usage ? m.usage.percent + '/' + m.usage.costUsd : '', m.helpers.map(x => (x.active ? 1 : 0) + (x.finished ? 1 : 0) + (x.media || []).length + (x.events || []).length).join(',')].join('|');
  const alive = m => m.alive !== false && m.status !== 'ended';
  const needsOf = m => (alive(m) && m.needs && typeof m.needs === 'object' && m.needs.kind ? m.needs : null);
  const activeHelpers = m => m.helpers.filter(x => x.active && !x.finished).length;
  function stateOf(m) {
    if (!alive(m)) return 'ended';
    if (needsOf(m)) return 'needs';
    if (m.busy || m.status === 'busy') return 'working';
    if (activeHelpers(m) > 0) return 'working';
    if (m.idleSince && m.events.length && now() - m.idleSince < DONE_FOR) return 'done';
    return 'idle';
  }
  const STATE_TEXT = { needs: 'Needs you', working: 'Working', done: 'Done', idle: 'Idle', ended: 'Ended' };
  const STATE_ORDER = { needs: 0, working: 1, done: 2, idle: 3, ended: 4 };
  function lastSaid(m) {
    for (let i = m.events.length - 1; i >= 0; i--) if (m.events[i].kind === 'say' && m.events[i].label) return m.events[i].label;
    for (let i = m.events.length - 1; i >= 0; i--) if (m.events[i].label) return m.events[i].label;
    return '';
  }
  function allMedia(m) {
    const seen = new Set(), out = [];
    for (const it of [...m.media, ...m.helpers.flatMap(x => x.media || [])]) {
      if (!it || !it.url || seen.has(it.id || it.url)) continue;
      seen.add(it.id || it.url);
      out.push(it);
    }
    return out.sort((a, b) => num(b.ts) - num(a.ts));
  }
  function newestImage(m) {
    let best = null;
    for (const it of allMedia(m)) if (it.kind === 'image' && it.state !== 'rendering' && (!best || num(it.ts) > num(best.ts))) best = it;
    return best;
  }

  /* ------------------------------------------------------------------ applying server data */
  function loadSnapshot(st) {
    const first = !S.loaded;
    S.skew = num(st.serverNow) ? st.serverNow - Date.now() : S.skew;
    const keep = new Set();
    for (const d of st.sessions || []) {
      const key = String(d.key != null ? d.key : d.sessionId);
      keep.add(key);
      const old = S.sessions.get(key);
      const m = mk(d);
      m.key = key;
      m._fp = fp(m);
      m._v = old ? old._v + (old._fp === m._fp ? 0 : 1) : 0;
      S.sessions.set(key, m);
      const nd = needsOf(m), sig = key + ':' + (nd ? nd.since : '');
      if (nd) {
        if (!first && !S.ringed.has(sig)) ring();
        S.ringed.add(sig);
      }
    }
    for (const k of [...S.sessions.keys()]) if (!keep.has(k)) S.sessions.delete(k);
    S.plan = st.plan || null;
    S.spend = st.spend || null;
    S.alerts = Array.isArray(st.alerts) ? st.alerts.slice(-60) : [];
    S.ready = !!st.ready;
    S.loaded = true;
    S.lastFull = Date.now();
  }
  function helperOf(m, hid) {
    let hp = m.helpers.find(x => x.id === hid);
    if (!hp) { hp = { id: hid, description: 'helper', active: true, events: [], media: [] }; m.helpers.push(hp); }
    return hp;
  }
  function pushMedia(list, d) {
    const i = list.findIndex(x => x.id === d.id);
    if (i >= 0) list[i] = d; else list.push(d);
    if (list.length > 120) list.splice(0, list.length - 120);
  }
  function apply(msg, live) {
    const t = msg.type, d = msg.data || {};
    if (t === 'plan') { S.plan = d; return; }
    if (t === 'alert') {
      if (d && d.id && !S.alerts.some(a => a.id === d.id)) {
        S.alerts.push(d);
        if (S.alerts.length > 60) S.alerts.shift();
        if (live && d.kind === 'needs') ring();
      }
      return;
    }
    if (t === 'spend') { S.spend = d; return; }
    if (msg.sessionId === 'studio') return;
    const key = String(msg.key != null ? msg.key : '');
    let m = S.sessions.get(key);
    if (t === 'session') {
      if (!m || d.full) {
        const nm = mk(d); nm.key = key || String(d.key); nm._v = m ? m._v + 1 : 0;
        S.sessions.set(nm.key, nm); m = nm;
      } else {
        const keepEv = m.events, keepMe = m.media, keepHe = m.helpers;
        Object.assign(m, d);
        m.events = keepEv; m.media = keepMe; m.helpers = keepHe; m._v++;
      }
      const nd = needsOf(m);
      if (nd) { const sig = m.key + ':' + nd.since; if (live && !S.ringed.has(sig)) ring(); S.ringed.add(sig); }
      return;
    }
    if (!m) return;
    m._v++;
    if (t === 'session_end') { m.alive = false; m.busy = false; m.status = 'ended'; m.needs = null; m.endedAt = d.endedAt || now(); }
    else if (t === 'session_drop') S.sessions.delete(key);
    else if (t === 'event') {
      const owner = msg.helperId ? helperOf(m, msg.helperId) : m;
      owner.events.push(d);
      if (owner.events.length > 200) owner.events.shift();
      if (num(d.ts) > num(m.lastActivity)) m.lastActivity = d.ts;
    } else if (t === 'media') {
      const owner = msg.helperId ? helperOf(m, msg.helperId) : m;
      pushMedia(owner.media, d);
      if (num(d.ts) > num(m.lastActivity)) m.lastActivity = d.ts;
    } else if (t === 'helper') {
      const hid = d.id || msg.helperId;
      if (d.removed) m.helpers = m.helpers.filter(x => x.id !== hid);
      else {
        const old = m.helpers.find(x => x.id === hid);
        if (!old) m.helpers.push(Object.assign({ events: [], media: [] }, d, { events: d.events || [], media: d.media || [] }));
        else Object.assign(old, d, { events: d.events || old.events, media: d.media || old.media });
      }
    }
  }

  /* ------------------------------------------------------------------ connection */
  let es = null, syncing = false, buffer = [], esRetry = 0;
  async function resync() {
    if (syncing) return;
    syncing = true; buffer = [];
    let st = null;
    try {
      const r = await fetch('/api/state', { cache: 'no-store' });
      if (r.ok) st = await r.json();
    } catch (e) { /* retry on the next poll */ }
    if (!st) { syncing = false; setConn(false); return; }
    try { loadSnapshot(st); } catch (e) { console.error(e); }
    S.seq = st.seq || 0;
    const pending = buffer; buffer = []; syncing = false;
    for (const msg of pending) if (msg.seq > S.seq) { S.seq = msg.seq; apply(msg, true); }
    if (!es || es.readyState === 2) connect();
    setConn(S.conn || (es && es.readyState === 1));
    scheduleRender();
  }
  function setConn(ok) {
    S.conn = !!ok;
    const c = $('#conn');
    c.classList.toggle('ok', !!ok);
    c.lastChild.textContent = ok ? 'Live' : 'Reconnecting';
  }
  function connect() {
    if (es) { try { es.close(); } catch (e) { /* ignore */ } }
    if (typeof EventSource === 'undefined') return;
    es = new EventSource('/api/stream');
    es.onopen = () => { esRetry = 0; setConn(true); resync(); };
    es.onmessage = ev => {
      let msg; try { msg = JSON.parse(ev.data); } catch (e) { return; }
      if (syncing) { buffer.push(msg); return; }
      if (msg.seq && msg.seq <= S.seq) return;
      if (msg.seq) S.seq = msg.seq;
      try { apply(msg, true); } catch (e) { console.error(e); }
      scheduleRender();
    };
    es.onerror = () => {
      setConn(false);
      if (es && es.readyState === 2) { es = null; setTimeout(connect, Math.min(15000, 1500 * (++esRetry))); }
    };
  }
  setInterval(() => {   // the fallback: a poll every 5 s while the stream is down, a safety net every 30 s while it is up
    if (document.hidden) return;
    if (Date.now() - S.lastFull > (S.conn ? 30000 : 4500)) resync();
  }, 1000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) { resync(); if (S.tab === 'history') loadHistory(); } });
  window.addEventListener('pageshow', () => resync());
  window.addEventListener('online', () => resync());

  /* ------------------------------------------------------------------ sound + vibration */
  let ctx = null;
  function audioOk() {
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return false;
      if (!ctx) ctx = new AC();
      if (ctx.state === 'suspended') ctx.resume();
      return true;
    } catch (e) { return false; }
  }
  function chime() {
    if (!audioOk()) return;
    const t0 = ctx.currentTime + 0.02;
    [[880, 0], [1318.5, 0.16]].forEach(([f, dt]) => {
      const o = ctx.createOscillator(), g = ctx.createGain();
      o.type = 'sine'; o.frequency.value = f;
      g.gain.setValueAtTime(0.0001, t0 + dt);
      g.gain.exponentialRampToValueAtTime(0.28, t0 + dt + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, t0 + dt + 0.55);
      o.connect(g); g.connect(ctx.destination);
      o.start(t0 + dt); o.stop(t0 + dt + 0.6);
    });
  }
  function ring() {
    if (!S.sound || Date.now() - S.lastRing < 3000) return;
    S.lastRing = Date.now();
    try { chime(); } catch (e) { /* ignore */ }
    try { if (navigator.vibrate) navigator.vibrate([220, 90, 220]); } catch (e) { /* ignore */ }
  }
  function syncSoundBtn() {
    const b = $('#sound');
    b.setAttribute('aria-pressed', String(S.sound));
    b.replaceChildren(icon('sound'), h('span', { text: S.sound ? 'Sound on' : 'Sound off' }));
  }
  $('#sound').addEventListener('click', () => {
    S.sound = !S.sound;
    if (S.sound) { audioOk(); S.lastRing = 0; chime(); try { if (navigator.vibrate) navigator.vibrate(40); } catch (e) { /* ignore */ } }
    syncSoundBtn();
  });

  /* ------------------------------------------------------------------ rendering */
  function reconcile(box, cache, items, keyFn, sigFn, build) {
    const want = [], keys = new Set();
    for (const it of items) {
      const k = keyFn(it), sig = sigFn(it);
      keys.add(k);
      let c = cache.get(k);
      if (!c || c.sig !== sig) { c = { sig, el: build(it) }; cache.set(k, c); }
      want.push(c.el);
    }
    for (const k of [...cache.keys()]) if (!keys.has(k)) cache.delete(k);
    const cur = Array.from(box.children);
    if (cur.length !== want.length || want.some((e, i) => cur[i] !== e)) box.replaceChildren(...want);
  }
  let renderTimer = 0;
  function scheduleRender() {
    if (renderTimer) return;
    renderTimer = setTimeout(() => { renderTimer = 0; try { renderAll(); } catch (e) { console.error(e); } }, 120);
  }

  function renderTop() {
    const wins = ((S.plan && S.plan.windows) || []).slice();
    const order = ['seven_day', 'five_hour', 'spend_limit'];
    wins.sort((a, b) => ((order.indexOf(a.kind) + 1) || 99) - ((order.indexOf(b.kind) + 1) || 99));
    const labels = { seven_day: 'Weekly', five_hour: '5-hour', spend_limit: 'Spend' };
    const box = $('#meters');
    const meters = wins.map(w => {
      const pct = Math.max(0, Math.min(100, num(w.percentUsed)));
      const el = h('div', { class: 'meter', 'data-level': levelOf(pct, w.level) },
        h('span', { text: labels[w.kind] || String(w.kind || '').replace(/_/g, ' ') }),
        h('div', { class: 'bar' }, h('i')), h('b', { text: (Math.round(pct * 10) / 10) + '%' }));
      el.querySelector('i').style.width = pct + '%';
      return el;
    });
    const sig = JSON.stringify(wins.map(w => [w.kind, w.percentUsed, w.level]));
    if (box._sig !== sig) { box._sig = sig; box.replaceChildren(...meters); }
    let today = S.spend && typeof S.spend.todayUsd === 'number' ? S.spend.todayUsd : null;
    const sp = $('#spend');
    sp.hidden = today == null;
    if (today != null) sp.textContent = usd(today) + ' today';
    document.documentElement.style.setProperty('--top-h', $('#top').offsetHeight + 'px');
  }

  const needCache = new Map(), listCache = new Map(), alertCache = new Map();

  function needCard(m) {
    const nd = needsOf(m);
    const b = h('button', { class: 'need', type: 'button', 'data-key': m.key, onclick: () => openLive(m.key) },
      h('div', { class: 'top' }, h('span', { class: 'kicon' }, icon(nd.kind)),
        h('div', null, h('div', { class: 'kind', text: KIND_TEXT[nd.kind] || 'Needs you' }),
          h('div', { class: 'wait', 'data-wait': num(nd.since) || Date.now(), text: waitText(num(nd.since) || Date.now()) }))),
      h('p', { class: 'text', text: nd.text || 'Waiting for you' }),
      h('p', { class: 'who', text: titleOf(m) }));
    return b;
  }
  function sessionCard(m) {
    const st = stateOf(m), u = m.usage || null, say = lastSaid(m), img = newestImage(m);
    const card = h('button', { class: 'card', type: 'button', 'data-key': m.key, 'data-state': st, onclick: () => openLive(m.key) });
    card.style.setProperty('--h', hueOf(String(m.sessionId || m.key)));
    card.append(
      h('div', { class: 'head' }, h('span', { class: 'state', 'data-state': st }, h('i'), STATE_TEXT[st]),
        h('span', { class: 'ago', 'data-ago': num(m.lastActivity), text: ago(m.lastActivity) })),
      h('div', { class: 'title', text: titleOf(m) }),
      h('div', { class: 'body' },
        h('div', { class: 'say' + (say ? '' : ' none'), text: say || 'Nothing said yet' }),
        img ? h('img', { class: 'thumb', src: img.thumb || img.url, alt: '', loading: 'lazy', decoding: 'async' }) : null));
    if (u && typeof u.percent === 'number') {
      const pct = Math.max(0, Math.min(100, u.percent));
      const row = h('div', { class: 'ctx', 'data-level': levelOf(pct, u.level) }, h('div', { class: 'bar' }, h('i')),
        h('span', { text: Math.round(pct) + '%' + (u.window ? ' of ' + fmtTok(u.window) : '') }),
        typeof u.costUsd === 'number' ? h('span', { class: 'cost', text: usd(u.costUsd) }) : null);
      row.querySelector('i').style.width = pct + '%';
      card.append(row);
    }
    return card;
  }
  function alertRow(a) {
    const kind = a.kind === 'done' ? 'done' : a.kind === 'plan' ? 'gauge' : 'needs';
    return h('button', { class: 'row', type: 'button', 'data-kind': a.kind || 'needs', onclick: () => {
      const m = [...S.sessions.values()].find(x => x.sessionId === a.sessionId || x.key === String(a.key));
      if (m) openLive(m.key);
    } },
      h('span', { class: 'ic' }, icon(kind)),
      h('div', { class: 'mid' }, h('div', { class: 't', text: a.title || 'Alert' }), h('div', { class: 's', text: a.text || '' })),
      h('span', { class: 'when', 'data-ago': num(a.ts), text: ago(a.ts) }));
  }

  function sortedSessions() {
    return [...S.sessions.values()].sort((a, b) => (STATE_ORDER[stateOf(a)] - STATE_ORDER[stateOf(b)]) || (num(b.lastActivity) - num(a.lastActivity)));
  }
  function renderLive() {
    const all = sortedSessions();
    const needers = all.filter(m => stateOf(m) === 'needs').sort((a, b) => num(needsOf(a).since) - num(needsOf(b).since));
    const nb = $('#needs');
    nb.hidden = !needers.length;
    reconcile(nb, needCache, needers, m => m.key, m => m._v + '|' + JSON.stringify(m.needs) + '|' + titleOf(m), needCard);
    const ul = $('#list');
    if (!all.length) {
      if (!ul._empty) { ul._empty = true; ul.replaceChildren(h('li', { class: 'empty', text: S.loaded ? 'No sessions are open right now.' : 'Loading...' })); listCache.clear(); }
    } else {
      ul._empty = false;
      reconcile(ul, listCache, all, m => m.key, m => m._v + '|' + stateOf(m) + '|' + (m.title || '') + '|' + (m.usage ? m.usage.percent : ''),
        m => { const li = h('li'); li.append(sessionCard(m)); return li; });
    }
    $('#sess-h').textContent = all.length ? 'Sessions (' + all.length + ')' : 'Sessions';
  }
  function renderAlerts() {
    const ul = $('#alert-list');
    const items = S.alerts.slice().sort((a, b) => num(b.ts) - num(a.ts));
    if (!items.length) { if (!ul._empty) { ul._empty = true; ul.replaceChildren(h('li', { class: 'empty', text: 'No alerts yet. They show up here when a session needs you or finishes.' })); alertCache.clear(); } return; }
    ul._empty = false;
    reconcile(ul, alertCache, items, a => a.id || a.ts, a => a.id + '|' + a.text, a => { const li = h('li'); li.append(alertRow(a)); return li; });
  }
  function renderTabs() {
    const needN = [...S.sessions.values()].filter(m => stateOf(m) === 'needs').length;
    const unseen = S.alerts.filter(a => num(a.ts) > S.alertsSeen).length;
    const defs = { live: ['live', 'Live', needN], alerts: ['bell', 'Alerts', S.tab === 'alerts' ? 0 : unseen], history: ['clock', 'History', 0] };
    for (const b of $$('#tabs button')) {
      const d = defs[b.dataset.tab], sig = d[1] + d[2] + (b.dataset.tab === S.tab);
      if (b._sig === sig) continue;
      b._sig = sig;
      b.setAttribute('aria-selected', String(b.dataset.tab === S.tab));
      b.replaceChildren(...[icon(d[0]), h('span', { text: d[1] }), d[2] ? h('span', { class: 'badge', text: d[2] > 9 ? '9+' : d[2] }) : null].filter(Boolean));
    }
    document.title = (needN ? '(' + needN + ') ' : '') + 'Agent Theater';
  }
  function renderAll() {
    renderTop();
    renderLive();
    renderAlerts();
    renderTabs();
    if (S.sheet) renderSheet();
  }

  /* ------------------------------------------------------------------ one-second clock */
  setInterval(() => {
    for (const el of $$('[data-wait]')) el.textContent = waitText(Number(el.dataset.wait));
    for (const el of $$('[data-ago]')) el.textContent = ago(Number(el.dataset.ago));
    if (Math.round(Date.now() / 1000) % 10 === 0) scheduleRender();   // "done" turns into "idle" with time alone
  }, 1000);

  /* ------------------------------------------------------------------ layers: sheet and viewer, with the phone's back gesture */
  const layers = [];
  function pushLayer(closeFn) { layers.push(closeFn); try { history.pushState({ l: layers.length }, ''); } catch (e) { /* ignore */ } }
  function popLayer() { if (layers.length) { try { history.back(); } catch (e) { layers.pop()(); } } }
  window.addEventListener('popstate', () => { const f = layers.pop(); if (f) f(); });

  /* ------------------------------------------------------------------ the detail sheet */
  function openLive(key) {
    S.sheet = { key, rec: null, sig: '' };
    showSheet();
  }
  function openRecord(rec) {
    S.sheet = { key: null, rec, sig: '' };
    showSheet();
  }
  function showSheet() {
    const sh = $('#sheet');
    const was = !sh.hidden;
    sh.hidden = false;
    document.body.classList.add('lock');
    sh.scrollTop = 0;
    renderSheet(true);
    if (!was) pushLayer(closeSheetNow);
  }
  function closeSheetNow() {
    S.sheet = null;
    $('#sheet').hidden = true;
    $('#sheet-body').replaceChildren();
    document.body.classList.remove('lock');
  }
  $('#sheet-back').addEventListener('click', popLayer);

  function renderSheet(force) {
    const sh = S.sheet;
    if (!sh) return;
    let m = sh.rec || S.sessions.get(sh.key);
    if (!m) { popLayer(); return; }
    const live = !sh.rec;
    const sig = live ? [m._v, stateOf(m)].join('|') : 'rec';
    if (!force && sig === sh.sig) return;
    sh.sig = sig;
    const box = $('#sheet'), top = box.scrollTop;
    $('#sheet-title').textContent = titleOf(m);
    const body = $('#sheet-body');
    const st = live ? stateOf(m) : (m.live ? 'working' : 'ended');
    const frag = [];
    box.style.setProperty('--h', hueOf(String(m.sessionId || m.id || m.key || '')));
    const nd = live ? needsOf(m) : null;
    if (nd) frag.push(needCard(m));
    const u = live ? m.usage : null;
    const facts = h('p', { class: 'facts' });
    facts.append(h('span', { class: 'state', 'data-state': st }, h('i'), live ? STATE_TEXT[st] : (m.live ? 'Live' : 'Saved')));
    facts.append(' ', m.name && m.name !== titleOf(m) ? h('b', { text: m.name }) : '', m.cwd ? ' ' + tail(m.cwd) : '');
    const cost = live ? (u && u.costUsd) : m.costUsd;
    if (typeof cost === 'number') facts.append(' ', h('b', { text: usd(cost) }));
    frag.push(facts);
    if (u && typeof u.percent === 'number') {
      const pct = Math.max(0, Math.min(100, u.percent));
      const row = h('div', { class: 'ctx', 'data-level': levelOf(pct, u.level), style: null }, h('div', { class: 'bar' }, h('i')),
        h('span', { text: 'Context ' + Math.round(pct) + '%' + (u.window ? ' of ' + fmtTok(u.window) : '') }));
      row.querySelector('i').style.width = pct + '%';
      row.style.marginBottom = '16px';
      frag.push(row);
    }
    const media = allMedia(m).slice(0, 60);
    if (media.length) {
      frag.push(h('h2', { class: 'sect', text: 'Pictures and clips (' + media.length + ')' }));
      frag.push(h('div', { class: 'grid' }, media.map((it, i) => tile(it, () => openViewer(media, i)))));
    }
    const evs = (m.events || []).filter(e => e && e.label).slice(-60).reverse();
    frag.push(h('h2', { class: 'sect', text: 'What it did' }));
    frag.push(evs.length ? h('ul', { class: 'feed' }, evs.map(e => h('li', { class: 'ev ' + (e.kind || '') },
      h('time', { text: clock(e.ts) }), h('span', { class: 'tag', text: tagOf(e) }), h('p', { text: e.label })))) : h('p', { class: 'empty', text: 'Nothing yet.' }));
    if ((m.helpers || []).length) {
      frag.push(h('h2', { class: 'sect', text: 'Helpers (' + m.helpers.length + ')' }));
      frag.push(h('div', null, m.helpers.map(x => {
        const on = x.active && !x.finished;
        return h('div', { class: 'help' },
          h('span', { class: 'state', 'data-state': on ? 'working' : 'done' }, h('i'), on ? 'Working' : 'Done'),
          h('div', { class: 'd' }, x.description || 'helper', h('small', { text: [x.agentType, x.model].filter(Boolean).join(' / ') })));
      })));
    }
    body.replaceChildren(...frag);
    box.scrollTop = top;
  }
  function tagOf(e) {
    if (e.kind === 'say') return 'Said';
    if (e.kind === 'prompt') return 'You';
    if (e.kind === 'tool') return shortTool(e.tool) || 'Tool';
    return e.kind === 'system' ? 'System' : (e.kind || '');
  }
  // A clip shows as one small still picture. The clip itself is only loaded when you open it.
  function poster(it, cls) {
    const img = h('img', { alt: '', loading: 'lazy', decoding: 'async' });
    if (cls) img.className = cls;
    img.addEventListener('error', () => { img.style.visibility = 'hidden'; });
    if (it.path) img.src = '/thumb?p=' + encodeURIComponent(it.path) + '&v=' + encodeURIComponent((it.size || 0) + '-' + Math.round(it.mtime || 0));
    else img.style.visibility = 'hidden';
    return img;
  }
  function tile(it, onTap) {
    const name = it.name || it.kind || 'file';
    let inner;
    if (it.state === 'rendering') inner = h('span', { class: 'txt', text: 'Rendering' });
    else if (it.kind === 'image') inner = h('img', { src: it.thumb || it.url, alt: '', loading: 'lazy', decoding: 'async' });
    else if (it.kind === 'video') inner = [poster(it), h('span', { class: 'play' }, icon('play'))];
    else inner = [h('span', { class: 'txt' }, icon('note')), h('span', { class: 'lbl', text: name })];
    const b = h('button', { class: 'tile' + (it.kind === 'audio' || it.state === 'rendering' ? ' txt' : ''), type: 'button', 'aria-label': 'Open ' + name, onclick: onTap }, inner);
    const v = $('video', b);
    if (v) v.muted = true;
    return b;
  }

  /* ------------------------------------------------------------------ full screen viewer */
  const VW = { list: [], i: 0 };
  function openViewer(list, i) {
    VW.list = list; VW.i = i;
    const lb = $('#lb'), was = !lb.hidden;
    lb.hidden = false;
    showViewer();
    if (!was) pushLayer(closeViewerNow);
  }
  function showViewer() {
    const it = VW.list[VW.i], st = $('#lb-stage');
    $('#lb-name').textContent = (it ? it.name : '') + (VW.list.length > 1 ? '  (' + (VW.i + 1) + '/' + VW.list.length + ')' : '');
    $('#lb-prev').hidden = $('#lb-next').hidden = VW.list.length < 2;
    st.replaceChildren();
    if (!it) return;
    let el;
    if (it.kind === 'video') {
      el = h('video', { src: it.url, controls: true, playsinline: true, 'webkit-playsinline': true, preload: 'metadata', autoplay: true });
      if (it.path) el.poster = '/thumb?p=' + encodeURIComponent(it.path) + '&v=' + encodeURIComponent((it.size || 0) + '-' + Math.round(it.mtime || 0));
      if (it.size > 8e6) $('#lb-name').textContent += '  ' + Math.round(it.size / 1e6) + ' MB';
      el.addEventListener('error', () => st.replaceChildren(h('p', { class: 'gone', text: 'This clip could not be played.' })));
      setTimeout(() => { try { const p = el.play(); if (p && p.catch) p.catch(() => {}); } catch (e) { /* ignore */ } }, 50);
    } else if (it.kind === 'audio') el = h('audio', { src: it.url, controls: true, preload: 'metadata' });
    else {
      el = h('img', { src: it.url, alt: it.name || '' });
      el.addEventListener('error', () => st.replaceChildren(h('p', { class: 'gone', text: 'This picture is gone.' })));
    }
    st.append(el);
  }
  function closeViewerNow() {
    const lb = $('#lb');
    lb.hidden = true;
    $('#lb-stage').replaceChildren();
  }
  $('#lb-close').addEventListener('click', popLayer);
  $('#lb-prev').addEventListener('click', () => { VW.i = (VW.i + VW.list.length - 1) % VW.list.length; showViewer(); });
  $('#lb-next').addEventListener('click', () => { VW.i = (VW.i + 1) % VW.list.length; showViewer(); });

  /* ------------------------------------------------------------------ history */
  let histTimer = 0, histSeq = 0;
  async function loadHistory() {
    const my = ++histSeq, q = S.hist.q;
    try {
      const r = await fetch('/api/history' + (q ? '?q=' + encodeURIComponent(q) : ''), { cache: 'no-store' });
      const data = r.ok ? await r.json() : null;
      if (my !== histSeq) return;
      S.hist.data = data || { days: [], total: 0 }; S.hist.err = !data;
    } catch (e) {
      if (my !== histSeq) return;
      S.hist.err = true;
    }
    S.hist.loaded = true;
    renderHistory();
  }
  function renderHistory() {
    const box = $('#hist-list'), d = S.hist.data;
    if (S.hist.err && !d) { box.replaceChildren(h('p', { class: 'empty', text: 'Could not load history. Pull back to this tab to try again.' })); return; }
    const days = (d && Array.isArray(d.days)) ? d.days : [];
    if (!days.length) { box.replaceChildren(h('p', { class: 'empty', text: S.hist.q ? 'Nothing matches that search.' : 'No history yet.' })); return; }
    const out = [];
    for (const day of days) {
      out.push(h('div', { class: 'daybar' }, h('h2', { class: 'sect', text: dayLabel(day.day) }),
        typeof day.spendUsd === 'number' ? h('span', { class: 'cost', text: usd(day.spendUsd) }) : null));
      out.push(h('ul', { class: 'list' }, (day.sessions || []).map(s => h('li', null, histRow(s)))));
    }
    box.replaceChildren(...out);
  }
  function dayLabel(day) {
    if (!day) return 'Earlier';
    const t = new Date(), p = n => String(n).padStart(2, '0');
    const today = t.getFullYear() + '-' + p(t.getMonth() + 1) + '-' + p(t.getDate());
    t.setDate(t.getDate() - 1);
    const yest = t.getFullYear() + '-' + p(t.getMonth() + 1) + '-' + p(t.getDate());
    return day === today ? 'Today' : day === yest ? 'Yesterday' : day;
  }
  function histRow(s) {
    const prev = (s.preview || []).filter(x => x && x.url && x.kind !== 'audio').slice(0, 4);
    const meta = [s.name && s.name !== s.title ? s.name : '', typeof s.costUsd === 'number' ? usd(s.costUsd) : '', s.live ? 'live' : ''].filter(Boolean).join(' / ');
    return h('button', { class: 'row', type: 'button', onclick: () => openHistoryItem(s) },
      h('div', { class: 'mid' }, h('div', { class: 't', text: s.title || s.name || 'Session' }),
        meta ? h('div', { class: 'm', text: meta }) : null,
        s.hit ? h('div', { class: 'hit', text: s.hit }) : (s.lastSaid ? h('div', { class: 's', text: s.lastSaid }) : null),
        prev.length ? h('div', { class: 'strip' }, prev.map(x => x.kind === 'video'
          ? poster(x, 'thumb')
          : h('img', { class: 'thumb', src: x.thumb || x.url, alt: '', loading: 'lazy' }))) : null),
      h('span', { class: 'when', text: ago(s.lastActivity || s.endedAt) }));
  }
  async function openHistoryItem(s) {
    try {
      const r = await fetch('/api/history/item?id=' + encodeURIComponent(s.id), { cache: 'no-store' });
      if (!r.ok) throw new Error('missing');
      const rec = await r.json();
      openRecord(Object.assign({}, s, rec));
    } catch (e) {
      openRecord(Object.assign({ events: [], media: [], helpers: [] }, s));
    }
  }
  $('#q').addEventListener('input', e => {
    clearTimeout(histTimer);
    histTimer = setTimeout(() => { S.hist.q = e.target.value.trim(); loadHistory(); }, 300);
  });
  $('#q').addEventListener('keydown', e => { if (e.key === 'Enter') e.target.blur(); });

  /* ------------------------------------------------------------------ tabs */
  function setTab(tab) {
    S.scroll[S.tab] = window.scrollY;
    if (S.tab === 'alerts') S.alertsSeen = Math.max(0, ...S.alerts.map(a => num(a.ts)));
    S.tab = tab;
    for (const t of ['live', 'alerts', 'history']) $('#pane-' + t).hidden = t !== tab;
    if (tab === 'alerts') S.alertsSeen = Math.max(0, ...S.alerts.map(a => num(a.ts)));
    if (tab === 'history') loadHistory();
    renderTabs();
    window.scrollTo(0, S.scroll[tab] || 0);
  }
  for (const b of $$('#tabs button')) b.addEventListener('click', () => setTab(b.dataset.tab));
  // the tab bar is built by renderTabs; build it once now so the page is usable before the first snapshot
  syncSoundBtn();
  renderTabs();
  renderTop();
  renderLive();
  renderAlerts();
  resync();

  // test hook: lets the layout check feed a fixture without a server stream. Read-only, no network.
  window.__phone = { S, loadSnapshot, apply, renderAll, setTab, openLive, openRecord, closeAll: () => { while (layers.length) layers.pop()(); } };
})();
