/* Agent Theater front end. Vanilla JS, no dependencies, fully offline.
   Data flow: GET /api/state for a snapshot, then /api/stream (Server-Sent Events) for live changes.
   Every card is built once and then updated in place, so videos never restart and nothing flickers. */
(() => {
'use strict';

/* ================================================================== errors (visible to a headless check) */
const ERRORS = [];
window.__theaterErrors = ERRORS;
function noteError(msg) {
  ERRORS.push(String(msg));
  document.documentElement.dataset.errors = String(ERRORS.length);
  if (ERRORS.length < 6) console.error(msg);
}
window.addEventListener('error', e => noteError((e.message || 'error') + ' @' + String(e.filename || '').split('/').pop() + ':' + e.lineno));
window.addEventListener('unhandledrejection', e => noteError('promise: ' + ((e.reason && e.reason.message) || e.reason)));

/* ================================================================== utils */
const $ = (s, r = document) => r.querySelector(s);

function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  if (props) {
    for (const k in props) {
      const v = props[k];
      if (v == null || v === false) continue;
      if (k === 'class') el.className = v;
      else if (k === 'text') el.textContent = v;
      else if (k === 'style' && typeof v === 'object') Object.assign(el.style, v);
      else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2), v);
      else el.setAttribute(k, v === true ? '' : v);
    }
  }
  for (const c of kids.flat()) if (c != null && c !== false) el.append(c.nodeType ? c : document.createTextNode(String(c)));
  return el;
}
const setText = (el, t) => { t = t == null ? '' : String(t); if (el.textContent !== t) el.textContent = t; };
const basename = p => String(p || '').replace(/[\\/]+$/, '').split(/[\\/]/).pop() || String(p || '');
const lastOf = (arr, pred) => { for (let i = arr.length - 1; i >= 0; i--) if (!pred || pred(arr[i])) return arr[i]; return null; };

function fmtAgo(ms) {
  const s = Math.max(0, Math.round(ms / 1000));
  if (s < 4) return 'just now';
  if (s < 60) return s + 's ago';
  const m = Math.floor(s / 60);
  if (m < 60) return m + 'm ago';
  const hr = Math.floor(m / 60);
  if (hr < 48) return hr + 'h ago';
  return Math.floor(hr / 24) + 'd ago';
}
const fmtMB = n => n < 10486 ? Math.max(1, Math.round(n / 1024)) + ' KB' : (n / 1048576).toFixed(n < 10485760 ? 2 : 1) + ' MB';
const fmtClock = s => { s = Math.max(0, Math.floor(s || 0)); return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0'); };
function hashStr(str) { let x = 2166136261; for (let i = 0; i < str.length; i++) { x ^= str.charCodeAt(i); x = Math.imul(x, 16777619); } return x >>> 0; }
const hueOf = str => hashStr(String(str || 'x')) % 360;
/* one colour per session, kept well apart from the others and away from the "needs you" orange and your own gold */
const HUE_MEM = (() => { try { const a = JSON.parse(localStorage.getItem('theater.hues') || '[]'); return new Map(Array.isArray(a) ? a.slice(-24) : []); } catch (e) { return new Map(); } })();
function sessionHue(id) {
  id = String(id || 'x');
  if (HUE_MEM.has(id)) return HUE_MEM.get(id);
  const near = (a, b) => { const d = Math.abs(a - b) % 360; return Math.min(d, 360 - d); };
  const recent = [...HUE_MEM.values()].slice(-9);
  let best = hueOf(id), score = -1;
  for (let i = 0; i < 36; i++) {
    const c = (hueOf(id) + i * 10) % 360;
    if ((c > 8 && c < 56) || (c > 222 && c < 262)) continue;      // orange and gold are taken, deep blue is too dark to read
    const s = Math.min(38, ...recent.map(x => near(x, c)));    // far enough is far enough: then the name decides
    if (s > score) { score = s; best = c; }
  }
  HUE_MEM.set(id, best);
  while (HUE_MEM.size > 24) HUE_MEM.delete(HUE_MEM.keys().next().value);
  try { localStorage.setItem('theater.hues', JSON.stringify([...HUE_MEM])); } catch (e) { /* storage off */ }
  return best;
}
const shortTool = t => String(t || '').replace(/^mcp__/, '').replace(/__/g, ' / ');
const shortModel = m => String(m || '').replace(/^claude-/, '').replace(/-\d{8}$/, '');
function fmtWait(ms) {
  const s = Math.max(0, Math.round(ms / 1000));
  if (s < 60) return s + 's';
  const m = Math.floor(s / 60);
  if (m < 60) return m + 'm';
  return Math.floor(m / 60) + 'h ' + (m % 60) + 'm';
}
function tickAgoEl(el) {
  if (el.dataset.since) { const t = +el.dataset.since; setText(el, t ? 'waiting ' + fmtWait(Date.now() - t) : ''); return; }
  const ts = +el.dataset.ts;
  if (el.dataset.elapsed) { setText(el, ts ? fmtClock((Date.now() - ts) / 1000) + ' elapsed' : ''); return; }
  setText(el, ts ? (el.dataset.pre || '') + fmtAgo(Date.now() - ts) : '');
}
function tickAgo() { for (const el of document.querySelectorAll('.ago[data-ts], .ago[data-since]')) tickAgoEl(el); }
const fmtMoney = n => '$' + Number(n || 0).toFixed(2);
const fmtDur = ms => {
  const m = Math.max(0, Math.round(ms / 60000));
  if (m < 1) return '<1m';
  if (m < 60) return m + 'm';
  return Math.floor(m / 60) + 'h' + (m % 60 ? ' ' + (m % 60) + 'm' : '');
};
const fmtHM = t => new Date(t).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
/* the usage level of a percentage: the server says it, and this is the same rule when it does not */
const levelOf = (pct, given) => (given === 'ok' || given === 'warn' || given === 'high') ? given : (pct >= 95 ? 'high' : pct >= 80 ? 'warn' : 'ok');

/* ================================================================== icons */
const SVG = {
  terminal: '<path d="M4 6l6 6-6 6M12 18h8"/>',
  file: '<path d="M7 3h7l5 5v13H7z"/><path d="M14 3v5h5"/>',
  search: '<circle cx="11" cy="11" r="6"/><path d="M16 16l5 5"/>',
  web: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c3.2 3 3.2 15 0 18M12 3c-3.2 3-3.2 15 0 18"/>',
  helper: '<circle cx="8.5" cy="8" r="3"/><circle cx="17" cy="9.5" r="2.4"/><path d="M2.8 20c.4-4 3-6 5.7-6s5.3 2 5.7 6M14.6 14.6c3-.4 5.9 1.2 6.6 5.2"/>',
  image: '<rect x="3" y="4.5" width="18" height="15" rx="2.2"/><circle cx="9" cy="10" r="1.8"/><path d="M4 18l5-5 4 4 3-3 4 4"/>',
  mcp: '<path d="M9 3v5M15 3v5M6 8h12v3.5a6 6 0 0 1-12 0zM12 17.5V21"/>',
  skill: '<path d="M12 3l2.3 5.7L20 10l-4.4 3.9L17 20l-5-3-5 3 1.4-6.1L4 10l5.7-1.3z"/>',
  other: '<circle cx="12" cy="12" r="2.6"/>',
  say: '<path d="M5 6h14v9h-8l-4 4v-4H5z"/>',
  prompt: '<circle cx="12" cy="8" r="3.4"/><path d="M5 20c.6-4 3.3-6 7-6s6.4 2 7 6"/>',
  play: '<path d="M8 5l11 7-11 7z" fill="currentColor"/>',
  pause: '<path d="M8.5 5v14M15.5 5v14" stroke-width="3.2"/>',
  video: '<rect x="3" y="6" width="13" height="12" rx="2"/><path d="M16 10.5l5-2.5v8l-5-2.5z"/>',
  audio: '<path d="M4 10v4M8 7v10M12 4v16M16 8v8M20 11v2"/>',
  check: '<path d="M5 12.5l4.2 4.2L19 7"/>',
  speaker: '<path d="M4 9.5h3.5L12 5.5v13l-4.5-4H4z"/><path d="M15.5 9a4.2 4.2 0 0 1 0 6M18.2 6.4a8 8 0 0 1 0 11.2"/>',
  mute: '<path d="M4 9.5h3.5L12 5.5v13l-4.5-4H4z"/><path d="M16 9.5l5 5M21 9.5l-5 5"/>',
  nosound: '<path d="M4 9.5h3.5L12 5.5v13l-4.5-4H4z" opacity=".55"/><path d="M3.5 4l17 16"/>',
  lock: '<rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>',
  question: '<circle cx="12" cy="12" r="9"/><path d="M9.6 9.6a2.5 2.5 0 1 1 3.5 2.3c-.8.4-1.1.9-1.1 1.7M12 16.8v.2"/>',
  plan: '<path d="M9 6.5h11M9 12h11M9 17.5h11"/><path d="M4 6.5h.01M4 12h.01M4 17.5h.01" stroke-width="3"/>',
  input: '<rect x="3" y="6" width="18" height="12" rx="2.2"/><path d="M7 10h.01M11 10h.01M15 10h.01M7.5 14h9"/>',
  bell: '<path d="M6 16.5V11a6 6 0 0 1 12 0v5.5l1.6 2H4.4z"/><path d="M10 21a2.2 2.2 0 0 0 4 0"/>',
  gauge: '<path d="M4 17.5a8 8 0 1 1 16 0"/><path d="M12 17.5l4-5.2"/>',
  close: '<path d="M6 6l12 12M18 6L6 18"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5.2l3.4 2"/>',
};
const NEED_ICON = { permission: 'lock', question: 'question', plan: 'plan', input: 'input' };
const NEED_WORD = { permission: 'Permission', question: 'Question', plan: 'Plan', input: 'Input' };
function icon(name, cls = 'ic') {
  const s = h('span', cls ? { class: cls } : null);
  s.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true">' + (SVG[name] || SVG.other) + '</svg>';
  return s;
}
function glyphSvg(name) {
  let x = hashStr(name), bars = '';
  for (let i = 0; i < 15; i++) {
    x = (Math.imul(x, 1103515245) + 12345) >>> 0;
    const v = 0.22 + ((x >>> 8) % 100) / 130;
    bars += `<rect x="${(3 + i * 4.3).toFixed(1)}" y="${(23 - v * 17).toFixed(1)}" width="2.5" height="${(v * 34).toFixed(1)}" rx="1.2"/>`;
  }
  const s = h('span', { class: 'glyph' });
  s.style.color = 'var(--a)';
  s.innerHTML = `<svg viewBox="0 0 70 46" width="100%" height="100%" fill="currentColor" aria-hidden="true">${bars}</svg>`;
  return s;
}

/* ================================================================== state */
const BIT = { HEAD: 1, STAGE: 2, SAY: 4, FEED: 8, STRIP: 16, HELPERS: 32, ALL: 63 };
const S = {
  sessions: new Map(),
  cards: new Map(),
  studio: null,
  seq: 0,
  ready: false,
  plan: null,
  alerts: [],            // the last 30 alerts, oldest first
  alertIds: new Set(),
  spend: null,           // { todayUsd, day } or null when the server cannot say
  ui: { sound: true, volume: 0.8, hideIdle: false, alerts: true, alertsRead: 0, view: 'grid', focus: null },
};
try {
  const saved = JSON.parse(localStorage.getItem('theater.ui') || '{}');
  if (typeof saved.hideIdle === 'boolean') S.ui.hideIdle = saved.hideIdle;
  if (typeof saved.sound === 'boolean') S.ui.sound = saved.sound;
  if (typeof saved.alerts === 'boolean') S.ui.alerts = saved.alerts;
  if (typeof saved.alertsRead === 'number') S.ui.alertsRead = saved.alertsRead;
  if (typeof saved.volume === 'number' && saved.volume >= 0 && saved.volume <= 1) S.ui.volume = saved.volume;
  if (['space', 'focus', 'grid', 'programs', 'history'].includes(saved.view)) S.ui.view = saved.view;
} catch (e) { /* storage unavailable: defaults */ }
try { if (!localStorage.getItem('theater.space.seen')) { localStorage.setItem('theater.space.seen', '1'); S.ui.view = 'space'; } } catch (e) { /* stays on the saved view */ }   // the Space view opens by itself once, when it is new
if (!S.ui.alertsRead) S.ui.alertsRead = Date.now();   // first run: nothing from before now counts as unread
const saveUi = () => { try { localStorage.setItem('theater.ui', JSON.stringify({ hideIdle: S.ui.hideIdle, sound: S.ui.sound, alerts: S.ui.alerts, alertsRead: S.ui.alertsRead, volume: S.ui.volume, view: S.ui.view })); } catch (e) { /* ignore */ } };

function mkHelper(d) {
  const hp = {
    id: d.id, description: d.description || 'helper', agentType: d.agentType || '', model: d.model || '',
    finished: !!d.finished, active: d.active !== false, depth: d.depth || 1, parentId: d.parentId || '',
    lastActivity: d.lastActivity || 0, events: (d.events || []).slice(-60), media: [],
  };
  for (const it of (d.media || []).slice(-30)) { it._h = hp; hp.media.push(it); }
  return hp;
}
function mkSession(d) {
  const m = {
    key: d.key, sessionId: d.sessionId, pid: d.pid, name: d.name || '', title: d.title || '', cwd: d.cwd || '',
    status: d.status, busy: !!d.busy, alive: d.alive !== false, startedAt: d.startedAt || 0, endedAt: d.endedAt || null,
    lastActivity: d.lastActivity || 0, finishedHelpers: d.finishedHelpers || 0, usage: d.usage || null,
    idleSince: d.idleSince || null, needs: d.needs || null,
    events: (d.events || []).slice(-60), media: (d.media || []).slice(-30), helpers: new Map(),
    pinned: null, selHelper: null, hue: sessionHue(d.sessionId || d.key),
  };
  for (const hd of d.helpers || []) m.helpers.set(hd.id, mkHelper(hd));
  return m;
}
function mkStudio(sd) {
  const dirs = sd.dirs || [];
  return {
    key: 'studio', isStudio: true, sessionId: 'studio', name: 'Studio', title: 'ComfyUI and other watched folders',
    cwd: dirs[0] || '', dirs, status: 'idle', busy: false, alive: true, startedAt: 0, endedAt: null,
    lastActivity: sd.lastActivity || 0, finishedHelpers: 0, events: [], media: (sd.media || []).slice(-30),
    helpers: new Map(), pinned: null, selHelper: null, hue: 36,
  };
}
function applyMeta(m, d) {
  for (const k of ['sessionId', 'pid', 'name', 'title', 'cwd', 'status', 'startedAt', 'endedAt', 'finishedHelpers']) {
    if (d[k] !== undefined) m[k] = d[k];
  }
  if (d.busy !== undefined) m.busy = !!d.busy;
  if (d.alive !== undefined) m.alive = !!d.alive;
  if ('usage' in d) m.usage = d.usage || null;
  if ('idleSince' in d) m.idleSince = d.idleSince || null;
  if ('needs' in d) m.needs = d.needs && d.needs.kind ? d.needs : null;
  if (d.lastActivity) m.lastActivity = Math.max(m.lastActivity || 0, d.lastActivity);
  m.hue = sessionHue(m.sessionId || m.key);
}
function replaceFull(m, d) {
  applyMeta(m, d);
  m.events = (d.events || []).slice(-60);
  m.media = (d.media || []).slice(-30);
  m.helpers = new Map();
  for (const hd of d.helpers || []) m.helpers.set(hd.id, mkHelper(hd));
  if (m.selHelper && !m.helpers.has(m.selHelper)) m.selHelper = null;
  if (m.pinned) {
    const all = [...m.media]; for (const hp of m.helpers.values()) all.push(...hp.media);
    if (!all.some(x => x.id === m.pinned)) m.pinned = null;
  }
}
function pushEvent(owner, ev) {
  owner.events.push(ev);
  if (owner.events.length > 60) owner.events.shift();
  if (ev.ts > (owner.lastActivity || 0)) owner.lastActivity = ev.ts;
}
/* returns true when the item is new to the owner */
function pushMedia(owner, it, helper) {
  if (it.state === 'gone') {
    const gi = owner.media.findIndex(x => x.id === it.id);
    if (gi >= 0) owner.media.splice(gi, 1);
    return false;
  }
  if (helper) it._h = helper;
  const i = owner.media.findIndex(x => x.id === it.id);
  if (i >= 0) { owner.media[i] = it; return false; }
  owner.media.push(it);
  if (owner.media.length > 30) owner.media.shift();
  if (it.ts > (owner.lastActivity || 0)) owner.lastActivity = it.ts;
  return true;
}
function viewOf(m) {
  const hp = m.selHelper ? m.helpers.get(m.selHelper) : null;
  if (m.selHelper && !hp) m.selHelper = null;
  if (hp) return { helper: hp, media: hp.media, events: hp.events };
  if (!m.helpers.size) return { helper: null, media: m.media, events: m.events };
  const all = m.media.slice();
  for (const x of m.helpers.values()) for (const it of x.media) all.push(it);
  all.sort((a, b) => a.ts - b.ts);
  return { helper: null, media: all, events: m.events };
}
/* What the agent is doing right now, for the big text on an empty stage. The assistant's own words are the
   subtitle line, so they are only a fallback here; a tool call or a fresh prompt is the activity. */
function latestActivity(m, view) {
  let best = null, via = null;
  const consider = (ev, hp) => { if (ev && (!best || ev.ts >= best.ts)) { best = ev; via = hp; } };
  const doing = e => e.kind === 'tool' || e.kind === 'prompt';
  consider(lastOf(view.events, doing), view.helper);
  if (!view.helper) for (const hp of m.helpers.values()) if (hp.active) consider(lastOf(hp.events, doing), hp);
  if (!best) consider(lastOf(view.events, e => e.kind === 'say'), view.helper);
  return { ev: best, via };
}
const activeHelpers = m => { let n = 0; for (const hp of m.helpers.values()) if (hp.active) n++; return n; };
/* What a session is doing, in one word. "done" = it stopped working a short while ago and waits for you;
   after DONE_FOR it is plain "idle". This drives the label on each card, the order, the counts and Hide idle. */
const DONE_FOR = 10 * 60000;
const STATE_TEXT = { needs: 'Needs you', working: 'Working', helpers: 'Helpers working', done: 'Done', idle: 'Idle', ended: 'Ended' };
function stateOf(m) {
  if (m.isStudio) return m.busy ? 'working' : 'idle';
  if (!m.alive) return 'ended';
  if (m.needs) return 'needs';   // it is waiting for you: the top state, whatever else is going on
  if (m.busy) return 'working';
  if (activeHelpers(m) > 0) return 'helpers';
  if (m.idleSince && m.events.length && Date.now() - m.idleSince < DONE_FOR) return 'done';
  return 'idle';
}

/* ================================================================== media loading helpers */
/* Video thumbnails: created lazily and loaded a few at a time so they cannot starve the connection pool. */
const VThumb = (() => {
  const queue = []; let active = 0; const MAX = 3;
  const io = new IntersectionObserver(es => {
    for (const e of es) if (e.isIntersecting) { io.unobserve(e.target); queue.push(e.target); }
    pump();
  }, { rootMargin: '160px' });
  function pump() {
    while (active < MAX && queue.length) {
      const v = queue.shift();
      if (!v.isConnected || v.src) continue;
      active++;
      let done = false;
      const release = () => { if (done) return; done = true; active--; pump(); };
      v.addEventListener('loadeddata', release, { once: true });
      v.addEventListener('error', release, { once: true });
      setTimeout(release, 8000);
      v.src = v.dataset.src;
    }
  }
  return { watch(v) { io.observe(v); } };
})();

/* Videos on a stage pause when off screen and let go of their connection after 30 s away. */
const VideoGate = (() => {
  const io = new IntersectionObserver(es => {
    for (const e of es) {
      const v = e.target;
      v._vis = e.isIntersecting;
      clearTimeout(v._off);
      if (e.isIntersecting) {
        if (v._unloaded) { v._unloaded = false; v.src = v._src; }
        const p = v.play(); if (p && p.catch) p.catch(() => {});
      } else {
        v.pause();
        v._off = setTimeout(() => {
          if (!v._vis && v.isConnected) { v._src = v.currentSrc || v.src; v._unloaded = true; v.removeAttribute('src'); v.load(); }
        }, 30000);
      }
    }
    Voice.update();   // the voice goes to a video you can see
  }, { threshold: 0.05 });
  return {
    add(v) { io.observe(v); },
    remove(v) { clearTimeout(v._off); clearInterval(v._fade); v._voiced = false; io.unobserve(v); try { v.pause(); v.removeAttribute('src'); v.load(); } catch (e) { /* ignore */ } },
  };
})();

/* ================================================================== audio */
const AudioHub = (() => {
  const el = new Audio();
  el.preload = 'auto';
  el.volume = S.ui.volume;
  let ctx = null, analyser = null, current = null, freq = null;
  const subs = new Set();
  const notify = () => subs.forEach(f => { try { f(); } catch (e) { noteError(e); } });
  ['play', 'pause', 'ended', 'loadedmetadata', 'durationchange'].forEach(n => el.addEventListener(n, notify));
  let lastT = 0;
  el.addEventListener('timeupdate', () => { const t = performance.now(); if (t - lastT > 200) { lastT = t; notify(); } });
  function graph() {
    if (ctx) return;
    const AC = window.AudioContext || window.webkitAudioContext;
    ctx = new AC();
    const src = ctx.createMediaElementSource(el);
    analyser = ctx.createAnalyser();
    analyser.fftSize = 256;
    analyser.smoothingTimeConstant = 0.78;
    freq = new Uint8Array(analyser.frequencyBinCount);
    src.connect(analyser); analyser.connect(ctx.destination);
  }
  const api = {
    el,
    get current() { return current; },
    get playing() { return !el.paused && !el.ended; },
    subscribe(f) { subs.add(f); return () => subs.delete(f); },
    unlock() { try { graph(); if (ctx.state === 'suspended') ctx.resume(); } catch (e) { /* ignore */ } },
    async play(it) {
      try { graph(); if (ctx.state === 'suspended') await ctx.resume(); } catch (e) { /* ignore */ }
      if (!current || current.id !== it.id) { current = it; el.src = it.url; }
      try { await el.play(); } catch (e) { /* blocked or failed: the play button stays available */ }
      notify();
    },
    pause() { el.pause(); },
    toggle(it) { if (current && current.id === it.id && api.playing) api.pause(); else api.play(it); },
    bars(n) {
      if (!analyser) return null;
      analyser.getByteFrequencyData(freq);
      const out = new Array(n), step = Math.max(1, Math.floor(freq.length * 0.75 / n));
      for (let i = 0; i < n; i++) { let s = 0; for (let j = 0; j < step; j++) s += freq[i * step + j] || 0; out[i] = s / step / 255; }
      return out;
    },
    isCurrent(it) { return !!current && current.id === it.id; },
    // Route a stage video through the analyser so its card can glow with the sound. Only when the
    // audio context is really running: a tapped element is silent while its context is suspended.
    tap(v) {
      if (v._tap) return true;
      try {
        graph();
        if (ctx.state !== 'running') { const p = ctx.resume(); if (p && p.catch) p.catch(() => {}); return false; }
        v._tap = ctx.createMediaElementSource(v);
        v._tap.connect(analyser);
        return true;
      } catch (e) { return false; }
    },
    get live() { return !!ctx && ctx.state === 'running'; },
    // loudness right now, 0..1 (null when there is no running analyser)
    level() {
      if (!analyser || ctx.state !== 'running') return null;
      analyser.getByteFrequencyData(freq);
      let sum = 0; const n = 56;
      for (let i = 1; i <= n; i++) sum += freq[i];
      return Math.min(1, (sum / n / 255) * 1.45);
    },
  };
  return api;
})();

/* ================================================================== voice
   One voice at a time. With Sound on, one stage video plays with its sound and every other stays muted:
   the card you picked with its speaker button, else the focused card, else the newest video on screen.
   Videos without an audio track never take the voice. A video the theater chose by itself is heard once
   (at least HEAR_MIN) and then keeps looping quietly, so nothing drones on; one you picked keeps its sound.
   An audio file playing, or the enlarged viewer (it has its own sound), takes the voice while it lasts.
   Switches fade instead of cutting. */
const FADE_IN = 420, FADE_OUT = 260, HEAR_MIN = 5000;
// true: has sound. false: no audio track (or none came out). null: not known yet.
const soundOf = it => (!it || it.hasAudio === false || it._silent) ? false : it.hasAudio === true ? true : null;
function fadeVol(v, to, ms, done) {
  clearInterval(v._fade);
  const from = v.volume, t0 = performance.now();
  // a timer, not requestAnimationFrame: a fade must also finish while the window is hidden
  v._fade = setInterval(() => {
    const k = Math.min(1, (performance.now() - t0) / ms);
    try { v.volume = Math.max(0, Math.min(1, from + (to - from) * k)); } catch (e) { /* ignore */ }
    if (k >= 1) { clearInterval(v._fade); v._fade = 0; if (done) done(); }
  }, 25);
}
const Voice = (() => {
  let picked = null, key = null, raf = 0, cur = null, since = 0;
  const heard = new Set();
  const stageVideo = c => {
    if (!c.cur || c.cur.kind !== 'video' || c.cur.state === 'rendering') return null;
    const l = c.layers.lastElementChild;
    return l ? l.querySelector('video') : null;
  };
  const audible = c => { const v = stageVideo(c); return !!v && v._vis !== false && soundOf(c.cur) !== false; };
  const fresh = c => audible(c) && !heard.has(c.cur.id);
  function choose() {
    if (!S.ui.sound || !$('#lightbox').hidden || AudioHub.playing) return null;
    const p = picked && S.cards.get(picked);
    if (p && audible(p)) return p;
    const f = S.ui.view === 'focus' && S.ui.focus && S.cards.get(S.ui.focus);
    if (f && fresh(f)) return f;
    let best = null, bestRank = -1;
    for (const c of S.cards.values()) {
      if (!fresh(c)) continue;
      // a video known to have sound beats one still being checked; then the newest wins
      const rank = (soundOf(c.cur) === true ? 1e15 : 0) + (c.cur.ts || 0);
      if (rank > bestRank) { best = c; bestRank = rank; }
    }
    return best;
  }
  function apply() {
    raf = 0;
    const c = choose(), v = c ? stageVideo(c) : null;
    for (const x of document.querySelectorAll('.layers video')) {
      if (x === v) continue;
      if (x._voiced) { x._voiced = false; fadeVol(x, 0, FADE_OUT, () => { if (!x._voiced) x.muted = true; }); }
      else if (!x.muted && !x._fade) x.muted = true;
    }
    if (v && !v._voiced) {
      v._voiced = true;
      if (v.muted) { v.volume = 0; v.muted = false; }   // else it was still fading out: come back from where it is
      AudioHub.tap(v);
      fadeVol(v, S.ui.volume, FADE_IN);
      since = performance.now(); v._lastT = v.currentTime;
      const p = v.play();
      // a browser that still blocks sound without a click keeps the picture moving, muted
      if (p && p.catch) p.catch(() => { clearInterval(v._fade); v._fade = 0; v._voiced = false; v.muted = true; v.play().catch(() => {}); });
    } else if (v && !v._fade && Math.abs(v.volume - S.ui.volume) > 0.001) v.volume = S.ui.volume;
    cur = v;
    key = c ? c.m.key : null;
    for (const cc of S.cards.values()) cc.updateSpeaker(cc.m.key === key);
    Hearing.sync();
  }
  // the chosen video has been heard: it and every video on a stage right now go quiet until something new shows up
  function rest() {
    for (const c of S.cards.values()) if (stageVideo(c)) heard.add(c.cur.id);
    if (heard.size > 600) { const keep = [...heard].slice(-300); heard.clear(); keep.forEach(x => heard.add(x)); }
    api.update();
  }
  const api = {
    get key() { return key; },
    get video() { return cur; },
    get picked() { return picked; },
    heard: id => heard.has(id),
    update() { if (!raf) raf = requestAnimationFrame(apply); },
    // the speaker on a card: hear this one (it keeps its sound), or stop it if it is the one speaking
    toggle(k) {
      const c = S.cards.get(k);
      if (!c || soundOf(c.cur) === false) return;
      if (S.ui.sound && key === k) { picked = null; rest(); return; }
      picked = k;
      heard.delete(c.cur && c.cur.id);
      const v = stageVideo(c);
      if (v && !v._voiced) { try { v.currentTime = 0; } catch (e) { /* ignore */ } }
      AudioHub.pause();
      setSound(true);
    },
    forget(k) { if (picked === k) picked = null; api.update(); },
    // called as a stage video plays: ends a self-chosen video's turn at the end of a pass, and
    // notices a video that turned out to have no sound when the server could not say
    tick(v) {
      const t = v.currentTime, last = v._lastT || 0;
      v._lastT = t;
      if (v !== cur || !v._voiced) return;
      const c = key && S.cards.get(key);
      if (!c || !c.cur) return;
      if (soundOf(c.cur) === null && t > 1.5 && !v.muted && v.webkitAudioDecodedByteCount === 0) {
        c.cur._silent = true; c.dirty(BIT.STRIP); api.update(); return;
      }
      if (picked === key) return;
      const dur = v.duration, played = performance.now() - since;
      const left = isFinite(dur) && dur > 0 ? (dur - t) * 1000 : Infinity;
      // fade out over the last moments of a pass, or right after a loop wrapped around
      if ((left < 380 && played + left >= HEAR_MIN) || (t + 0.3 < last && played >= HEAR_MIN)) rest();
    },
  };
  return api;
})();
AudioHub.subscribe(() => Voice.update());
function setSound(on) {
  S.ui.sound = on;
  saveUi();
  if (on) AudioHub.unlock(); else AudioHub.pause();
  for (const m of document.querySelectorAll('#lb-media video, #lb-media audio')) m.muted = !on;
  syncToggles();
  Voice.update();
}
function setVolume(x, quiet) {
  S.ui.volume = Math.max(0, Math.min(1, x));
  saveUi();
  AudioHub.el.volume = S.ui.volume;
  for (const m of document.querySelectorAll('#lb-media video, #lb-media audio')) m.volume = S.ui.volume;
  if (!quiet && S.ui.volume > 0 && !S.ui.sound) setSound(true); else { syncToggles(); Voice.update(); }
}

/* ================================================================== now hearing
   The chip in the top bar says what you hear and on which session; click it to go to that card.
   The stage of the card that is speaking glows with the loudness of the sound. */
function cardOfItem(it) {
  for (const c of S.cards.values()) {
    if (c.m.media.some(x => x.id === it.id)) return c;
    for (const hp of c.m.helpers.values()) if (hp.media.some(x => x.id === it.id)) return c;
  }
  return null;
}
function jumpTo(k) {
  const c = S.cards.get(k);
  if (!c) return;
  if (S.ui.view === 'focus') { setView('focus', k); return; }
  if (S.ui.view === 'space' && window.AgentSpace) { window.AgentSpace.jump(k); return; }
  const show = () => {
    c.root.scrollIntoView({ behavior: 'smooth', block: 'center' });
    c.root.classList.remove('jumped'); void c.root.offsetWidth; c.root.classList.add('jumped');
  };
  if (S.ui.view !== 'grid') { setView('grid'); requestAnimationFrame(show); return; }   // from Programs or History
  show();
}
const Hearing = (() => {
  let chip = null, nameEl = null, whereEl = null, eq = null, sig = '', glow = null, raf = 0, frame = 0, target = null;
  function now() {
    if (!S.ui.sound && !AudioHub.playing) return null;
    if (!$('#lightbox').hidden) {
      const it = LB.item;
      return it && it.kind !== 'image' && S.ui.sound ? { name: it.name, where: 'enlarged', card: null, live: false } : null;
    }
    if (AudioHub.playing && AudioHub.current) {
      const c = cardOfItem(AudioHub.current);
      return { name: AudioHub.current.name, card: c, where: c ? c.nameEl.textContent : '', live: true };
    }
    const c = Voice.key && S.cards.get(Voice.key), v = Voice.video;
    if (c && c.cur && v) return { name: c.cur.name, card: c, where: c.nameEl.textContent, live: !!v._tap };
    return null;
  }
  function meter() {
    raf = 0;
    if (!target) return;
    raf = requestAnimationFrame(meter);
    if (++frame % 2) return;   // 30 a second is plenty
    const lv = target.live ? AudioHub.level() : null;
    const x = lv == null ? 0.35 : lv;
    if (glow) glow.style.setProperty('--lvl', x.toFixed(3));
    if (eq) {
      eq.classList.toggle('auto', lv == null);
      if (lv != null) {
        const bars = AudioHub.bars(4) || [];
        for (let i = 0; i < 4; i++) eq.children[i].style.transform = 'scaleY(' + Math.max(0.16, Math.min(1, (bars[i] || 0) * 1.25)).toFixed(3) + ')';
      }
    }
  }
  function sync() {
    if (!chip) {
      chip = $('#hearing'); if (!chip) return;
      nameEl = $('#hearing-name'); whereEl = $('#hearing-where'); eq = chip.querySelector('.eq');
      chip.addEventListener('click', () => { if (target && target.card) jumpTo(target.card.m.key); });
    }
    target = now();
    const stage = target && target.card ? target.card.stage : null;
    if (glow !== stage) {
      if (glow) { glow.classList.remove('speaking'); glow.style.removeProperty('--lvl'); }
      glow = stage;
      if (glow) glow.classList.add('speaking');
    }
    const s2 = target ? [target.name, target.where, target.card ? target.card.m.key : '', target.card ? target.card.m.hue : ''].join('|') : '';
    if (s2 !== sig) {
      sig = s2;
      chip.hidden = !target;
      if (target) {
        setText(nameEl, target.name);
        setText(whereEl, target.where);
        whereEl.hidden = !target.where;
        chip.style.setProperty('--h', target.card ? target.card.m.hue : 38);
        chip.classList.toggle('nojump', !target.card);
        chip.title = 'You are hearing ' + target.name + (target.where ? ' (' + target.where + ')' : '')
          + (target.card ? '\nClick to go to that card' : '') + '\nM mutes';
      }
    }
    if (target && !raf) raf = requestAnimationFrame(meter);
  }
  return { sync, get now() { return target; } };
})();

const peakCache = new Map();
async function loadPeaks(it, buckets = 520) {
  if (peakCache.has(it.url)) return peakCache.get(it.url);
  if (it.size > 48 * 1048576) return null;
  try {
    const buf = await (await fetch(it.url)).arrayBuffer();
    const OC = window.OfflineAudioContext || window.webkitOfflineAudioContext;
    const audio = await new OC(1, 2, 44100).decodeAudioData(buf);
    const ch = audio.getChannelData(0), n = ch.length, per = Math.max(1, Math.floor(n / buckets));
    const stride = Math.max(1, (per / 48) | 0), out = new Float32Array(buckets);
    let top = 1e-6;
    for (let i = 0; i < buckets; i++) {
      let mx = 0; const a = i * per, b = Math.min(n, a + per);
      for (let j = a; j < b; j += stride) { const v = Math.abs(ch[j]); if (v > mx) mx = v; }
      out[i] = mx; if (mx > top) top = mx;
    }
    for (let i = 0; i < buckets; i++) out[i] /= top;
    const res = { peaks: out, duration: audio.duration };
    peakCache.set(it.url, res);
    if (peakCache.size > 40) peakCache.delete(peakCache.keys().next().value);
    return res;
  } catch (e) { return null; }
}

function buildAudio(layer, it, card) {
  const cv = h('canvas');
  const btn = h('button', { class: 'playbtn', title: 'Play / pause', onclick: e => { e.stopPropagation(); AudioHub.toggle(it); }, ondblclick: e => e.stopPropagation() });
  const time = h('span', { class: 'atime' }, '0:00');
  const wrap = h('div', { class: 'audio-stage' }, cv, btn, time);
  layer.append(wrap);
  let data = null, raf = 0, dead = false;
  const accent = () => getComputedStyle(card.root).getPropertyValue('--a').trim() || '#fff';
  const playing = () => AudioHub.isCurrent(it) && AudioHub.playing;
  const setBtn = () => btn.replaceChildren(icon(playing() ? 'pause' : 'play', ''));
  function draw() {
    const w = cv.clientWidth, hh = cv.clientHeight, dpr = window.devicePixelRatio || 1;
    if (!w || !hh) return;
    if (cv.width !== Math.round(w * dpr)) { cv.width = Math.round(w * dpr); cv.height = Math.round(hh * dpr); }
    const g = cv.getContext('2d');
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, w, hh);
    const col = accent();
    const cur = AudioHub.isCurrent(it);
    const dur = cur ? (AudioHub.el.duration || (data && data.duration) || 0) : (data ? data.duration : 0);
    const pos = cur ? AudioHub.el.currentTime : 0;
    const frac = dur ? Math.min(1, pos / dur) : 0;
    const mid = hh / 2;
    if (data && data.peaks) {
      const n = data.peaks.length, bw = w / n;
      for (let i = 0; i < n; i++) {
        const a = Math.max(0.025, data.peaks[i]) * (hh * 0.46);
        g.fillStyle = (i / n) < frac ? col : 'rgba(255,255,255,0.26)';
        g.fillRect(i * bw, mid - a, Math.max(1, bw - 1), a * 2);
      }
    } else {
      g.fillStyle = 'rgba(255,255,255,0.18)';
      for (let i = 0; i < 60; i++) g.fillRect(i * (w / 60), mid - 1.5, 2, 3);
    }
    if (playing()) {
      const bars = AudioHub.bars(48);
      if (bars) {
        const bw = w / bars.length;
        g.fillStyle = col; g.globalAlpha = 0.5;
        for (let i = 0; i < bars.length; i++) { const bh = Math.max(2, bars[i] * hh * 0.5); g.fillRect(i * bw + 1, hh - bh, Math.max(1, bw - 3), bh); }
        g.globalAlpha = 1;
      }
    }
    if (cur && dur) { g.fillStyle = '#fff'; g.fillRect(frac * w - 1, 0, 2, hh); }
    setText(time, fmtClock(pos) + ' / ' + fmtClock(dur));
  }
  function loop() { raf = 0; if (dead) return; draw(); if (playing()) raf = requestAnimationFrame(loop); }
  const kick = () => { if (!raf && !dead) raf = requestAnimationFrame(loop); };
  const unsub = AudioHub.subscribe(() => { setBtn(); kick(); });
  const ro = new ResizeObserver(kick); ro.observe(wrap);
  cv.addEventListener('click', e => {
    e.stopPropagation();
    if (AudioHub.isCurrent(it) && AudioHub.el.duration) {
      const r = cv.getBoundingClientRect();
      AudioHub.el.currentTime = ((e.clientX - r.left) / r.width) * AudioHub.el.duration;
      kick();
    } else AudioHub.toggle(it);
  });
  setBtn();
  loadPeaks(it).then(d => { data = d; kick(); });
  layer._dispose = () => { dead = true; unsub(); ro.disconnect(); if (raf) cancelAnimationFrame(raf); };
}

/* ================================================================== lightbox */
/* The enlarged viewer. It steps through the list it was opened from (arrows, side buttons, the strip under it),
   in the order the agent saw or made things. A picture of any size sits in a fixed window inside a "frame" at its
   real size, and the frame is moved and scaled by transform: Fit, Width (fill the width from the top: tall page
   captures), 1:1, wheel zoom at the pointer, drag, and a small map of where you are on a big picture.
   Two extra modes, pictures only:
     Compare  - two pictures (before / after) on the same zoom: Wipe (drag the line), Side by side, or Diff.
     Flipbook - the pictures played in order like an animation, with a speed and an onion skin (the frame before,
                faint on top). */
const LB = { item: null, list: [], i: 0, down: null, seq: 0, mode: 'one' };
const CMP = { a: -1, pinned: false, how: 'wipe', p: 0.5, pickA: false };
const FL = { playing: false, fps: 6, onion: false, raf: 0, next: 0, busy: false };
const FL_SPEEDS = [1, 2, 4, 6, 8, 12, 18, 24];
try { const f = Number(localStorage.getItem('theater.flipFps')); if (FL_SPEEDS.includes(f)) FL.fps = f; FL.onion = localStorage.getItem('theater.flipOnion') === '1'; } catch (e) { /* ignore */ }
const ZM = { frames: [], nw: 0, nh: 0, s: 1, x: 0, y: 0, mode: 'fit' };
const LB_LIST_CAP = 300, SIDE_GAP = 8;
function lbNote(t) { setText($('#lb-note'), t); }

/* ---- pictures, loaded and decoded once (the flipbook reads ahead) ---- */
const IMGC = new Map();
function getImg(url) {
  let p = IMGC.get(url);
  if (p) { IMGC.delete(url); IMGC.set(url, p); return p; }   // most recently used last
  const img = new Image();
  img.decoding = 'async';
  img.src = url;
  p = (img.decode ? img.decode() : new Promise((ok, bad) => { img.onload = ok; img.onerror = bad; })).then(() => img);
  p.catch(() => IMGC.delete(url));
  IMGC.set(url, p);
  while (IMGC.size > 24) IMGC.delete(IMGC.keys().next().value);
  return p;
}
function useImg(img, used) {   // move the decoded picture into the new frame; a copy only when one frame needs it twice
  if (used.has(img)) return img.cloneNode();
  used.add(img);
  if (img.parentNode) img.remove();
  return img;
}
const isPic = it => it && it.kind === 'image' && it.state !== 'rendering';
const picCount = () => LB.list.reduce((n, x) => n + (isPic(x) ? 1 : 0), 0);
function picFrom(i, d) {   // the nearest picture from index i going d (+1/-1) steps, wrapping; -1 if none
  const n = LB.list.length;
  for (let k = 1; k <= n; k++) { const j = (((i + d * k) % n) + n) % n; if (isPic(LB.list[j])) return j; }
  return -1;
}
function picBefore(i) {   // the picture just before i in the list, else the one just after
  for (let j = i - 1; j >= 0; j--) if (isPic(LB.list[j])) return j;
  for (let j = i + 1; j < LB.list.length; j++) if (isPic(LB.list[j])) return j;
  return -1;
}

/* ---- open, step, close ---- */
function openLightbox(it, list, opts) {
  if (!it || it.state === 'rendering') return;
  let pool = (Array.isArray(list) ? list : []).filter(x => x && x.state !== 'rendering');
  let i = pool.findIndex(x => x === it || (x.id != null && x.id === it.id));
  if (i < 0) { pool = [it]; i = 0; }
  if (pool.length > LB_LIST_CAP) {   // a very long session: keep the stretch around the one clicked
    const a = Math.max(0, Math.min(pool.length - LB_LIST_CAP, i - (LB_LIST_CAP >> 1)));
    pool = pool.slice(a, a + LB_LIST_CAP); i -= a;
  }
  flipStop();
  LB.list = pool; LB.mode = 'one'; CMP.pinned = false; CMP.pickA = false;
  ZM.nw = ZM.nh = 0;
  $('#lightbox').hidden = false;   // shown first, so the picture can be fitted to a measured window
  buildLbStrip();
  showLb(i);
  if (opts && opts.flip) setLbMode('flip');
  if (opts && opts.compare) setLbMode('compare');
}
function buildLbStrip() {
  const strip = $('#lb-strip'), many = LB.list.length > 1;
  strip.hidden = !many;
  $('#lb-prev').hidden = $('#lb-next').hidden = !many;
  strip.replaceChildren(...(!many ? [] : LB.list.map((it, i) => {
    const b = h('button', { class: 'thumb', type: 'button',
      onclick: e => { e.stopPropagation(); stripPick(i, false); },
      oncontextmenu: e => { if (LB.mode === 'compare' && isPic(it)) { e.preventDefault(); stripPick(i, true); } } });
    b.append(...thumbInner(it), h('span', { class: 'tag' + (it.role === 'made' ? ' made' : '') }));
    return b;
  })));
  syncStrip();
}
function syncStrip() {
  const strip = $('#lb-strip'), cmp = LB.mode === 'compare';
  [...strip.children].forEach((b, k) => {
    const it = LB.list[k];
    b.classList.toggle('on', k === LB.i);
    const ab = cmp ? (k === LB.i ? 'AFTER' : k === CMP.a ? 'BEFORE' : '') : '';
    if ((b.dataset.ab || '') !== ab) { if (ab) b.dataset.ab = ab; else delete b.dataset.ab; }
    b.classList.toggle('off', LB.mode !== 'one' && !isPic(it));
    const tip = (it.name || '') + '\n' + (it.role === 'made' ? 'made' : 'looked at') + '  ' + shortTool(it.tool)
      + (cmp && isPic(it) ? '\nClick: show as AFTER  ·  Right-click: use as BEFORE' : '');
    if (b.title !== tip) b.title = tip;
  });
  const on = strip.children[LB.i];
  if (on && !strip.hidden) on.scrollIntoView({ block: 'nearest', inline: 'center' });
}
function stripPick(i, asBefore) {
  const it = LB.list[i];
  if (LB.mode === 'compare' && isPic(it) && (asBefore || CMP.pickA)) {
    CMP.a = i; CMP.pinned = true; CMP.pickA = false;
    lbRender(); lbBars(); syncStrip();
    return;
  }
  if (LB.mode === 'flip') flipPause();
  if (LB.mode !== 'one' && !isPic(it)) setLbMode('one', true);
  showLb(i);
}
function showLb(i) {
  const n = LB.list.length;
  if (!n) return;
  LB.i = ((i % n) + n) % n;
  LB.item = LB.list[LB.i];
  if (LB.mode !== 'one' && !isPic(LB.item)) LB.mode = 'one';
  if (LB.mode === 'compare' && !CMP.pinned) CMP.a = picBefore(LB.i);
  lbRender();
  setText($('#lb-name'), LB.item.name);
  setText($('#lb-path'), LB.item.path);
  lbNote('');
  lbMeta(); lbBars(); syncStrip();
  Voice.update();
}
function lbStep(d) {
  if (LB.list.length < 2) return;
  if (LB.mode === 'one') return showLb(LB.i + d);
  if (LB.mode === 'flip') flipPause();
  const j = picFrom(LB.i, d);
  if (j >= 0) showLb(j);
}
function stopLbMedia() {
  for (const m of $('#lb-view').querySelectorAll('video,audio')) { try { m.pause(); m.removeAttribute('src'); m.load(); } catch (e) { /* ignore */ } }
}
function closeLightboxMedia() { stopLbMedia(); $('#lb-view').replaceChildren(); ZM.frames = []; ZM.nw = ZM.nh = 0; }
function closeLightbox() {
  flipStop();
  LB.seq++; closeLightboxMedia();
  LB.item = null; LB.list = []; LB.down = null; LB.mode = 'one';
  $('#lightbox').hidden = true; $('#lb-strip').replaceChildren(); $('#lb-map').hidden = true;
  Voice.update();
}

/* ---- modes ---- */
function setLbMode(mode, quiet) {
  if (mode !== 'one' && (!isPic(LB.item) || picCount() < 2)) mode = 'one';
  if (mode === LB.mode) return;
  if (LB.mode === 'flip') flipStop();
  LB.mode = mode;
  if (mode === 'compare') { CMP.pinned = false; CMP.pickA = false; CMP.a = picBefore(LB.i); }
  if (!quiet) { lbRender(); lbMeta(); lbBars(); syncStrip(); }
  if (mode === 'flip') flipPlay();
}
function lbBars() {
  const it = LB.item, pic = isPic(it), two = picCount() >= 2;
  $('#lb-zoom').hidden = !pic;
  const bc = $('#lb-tool-compare'), bf = $('#lb-tool-flip');
  bc.hidden = bf.hidden = !pic;
  bc.disabled = bf.disabled = !two;
  bc.classList.toggle('on', LB.mode === 'compare');
  bf.classList.toggle('on', LB.mode === 'flip');
  bc.title = two ? 'Compare two pictures: wipe, side by side or difference (C)' : 'Needs two pictures in this list';
  bf.title = two ? 'Play the pictures in order like an animation (P)' : 'Needs two pictures in this list';
  // compare bar
  const cb = $('#lb-cmpbar');
  cb.hidden = LB.mode !== 'compare';
  if (LB.mode === 'compare') {
    for (const b of cb.querySelectorAll('[data-how]')) b.classList.toggle('on', b.dataset.how === CMP.how);
    const a = LB.list[CMP.a];
    const pick = $('#lb-cmp-a');
    pick.classList.toggle('on', CMP.pickA);
    setText(pick, CMP.pickA ? 'Now click a thumbnail…' : 'Before: ' + (a ? a.name : '-') + (CMP.pinned ? '' : '  (the one before)'));
  }
  // flipbook bar
  const fb = $('#lb-flipbar');
  fb.hidden = LB.mode !== 'flip';
  if (LB.mode === 'flip') {
    $('#lb-flip-play').classList.toggle('playing', FL.playing);
    setText($('#lb-flip-play'), FL.playing ? '❚❚  Pause' : '▶  Play');
    const pics = []; LB.list.forEach((x, k) => { if (isPic(x)) pics.push(k); });
    setText($('#lb-flip-n'), 'Frame ' + (pics.indexOf(LB.i) + 1) + ' / ' + pics.length);
    setText($('#lb-flip-fps'), FL.fps + ' fps');
    $('#lb-flip-onion').classList.toggle('on', FL.onion);
  }
}
function lbMeta() {
  const it = LB.item;
  if (!it) return setText($('#lb-meta'), '');
  const bits = [];
  if (LB.list.length > 1) bits.push((LB.i + 1) + ' / ' + LB.list.length);
  bits.push(it.role === 'made' ? 'made' : 'looked at');
  if (isPic(it) && ZM.nw && LB.mode !== 'compare') bits.push(ZM.nw + ' × ' + ZM.nh);
  if (it.size) bits.push(fmtMB(it.size));
  if (it.ts) bits.push(fmtAgo(Date.now() - it.ts));
  setText($('#lb-meta'), bits.join('  ·  '));
}
let lbHintShown = 0;
function lbHint() {
  if (lbHintShown >= 3) return;   // the first few pictures each time the app opens
  lbHintShown++;
  const el = $('#lb-hint');
  el.classList.add('show');
  clearTimeout(el._t); el._t = setTimeout(() => el.classList.remove('show'), 3400);
}

/* ---- drawing ---- */
function lbRender() {
  const it = LB.item, view = $('#lb-view'), seq = ++LB.seq;
  if (!it) return;
  if (!isPic(it)) {
    closeLightboxMedia();
    view.classList.remove('pic');
    $('#lb-map').hidden = true; $('#lb-wipe').hidden = true;
    if (it.kind === 'video') view.append(h('video', { src: it.url, controls: true, autoplay: true, loop: true }));
    else { AudioHub.pause(); view.append(h('audio', { src: it.url, controls: true, autoplay: true })); }
    for (const m of view.querySelectorAll('video,audio')) { m.volume = S.ui.volume; m.muted = !S.ui.sound; }
    return;
  }
  const a = LB.mode === 'compare' ? LB.list[CMP.a] : null;
  const prev = LB.mode === 'flip' && FL.onion ? LB.list[picFrom(LB.i, -1)] : null;
  const want = [getImg(it.url), a ? getImg(a.url) : null, prev && prev !== it ? getImg(prev.url).catch(() => null) : null];
  if (LB.mode === 'flip') FL.busy = true;
  Promise.all(want).then(([ib, ia, io]) => {
    if (seq !== LB.seq) return;
    if (LB.mode === 'compare' && ia) buildCompare(ia, ib, a, it);
    else buildOne(ib, io);
    $('#lb-map img').src = it.thumb || it.url;
    lbMeta(); lbHint();
  }, () => {
    if (seq !== LB.seq) return;
    closeLightboxMedia(); view.classList.remove('pic'); $('#lb-map').hidden = true; $('#lb-wipe').hidden = true;
    view.append(h('p', { class: 'gone', text: 'This picture could not be loaded. It may have been moved or deleted.' }));
  }).finally(() => { if (seq === LB.seq) FL.busy = false; });
  if (LB.mode === 'flip') for (let k = 1, j = LB.i; k <= 3; k++) { j = picFrom(j, 1); if (j >= 0) getImg(LB.list[j].url).catch(() => {}); }   // read ahead
}
function frameEl(...kids) { return h('div', { class: 'lb-frame' }, ...kids); }
function setSize(nw, nh) {   // a new picture size: keep the view when the size is the same (stepping through versions keeps your zoom)
  const same = ZM.frames.length && nw === ZM.nw && nh === ZM.nh;
  ZM.nw = nw; ZM.nh = nh;
  for (const f of ZM.frames) { f.style.width = nw + 'px'; f.style.height = nh + 'px'; }
  if (same && ZM.mode !== 'fit' && ZM.mode !== 'width') return zApply();
  if (same) return zSet(ZM.mode);
  // a new size starts whole on screen; Width carries on only to another tall page capture
  zSet(ZM.mode === 'width' && nh >= 2 * nw ? 'width' : 'fit');
}
function buildOne(img, onion) {
  const view = $('#lb-view');
  stopLbMedia();
  const used = new Set(), nw = img.naturalWidth || 1, nh = img.naturalHeight || 1;
  img = useImg(img, used); img.className = 'lb-img'; img.alt = LB.item.name || ''; img.draggable = false;
  const kids = [img];
  if (onion) { const o = useImg(onion, used); o.className = 'lb-onion'; o.alt = ''; kids.push(o); }
  const f = frameEl(...kids);
  view.classList.add('pic'); view.classList.remove('side', 'diff');
  view.replaceChildren(f);
  $('#lb-wipe').hidden = true;
  ZM.frames = [f];
  setSize(nw, nh);
}
function buildCompare(ia, ib, a, b) {
  const view = $('#lb-view');
  stopLbMedia();
  const used = new Set(), nw = ia.naturalWidth || 1, nh = ia.naturalHeight || 1, bw = ib.naturalWidth, bh = ib.naturalHeight;
  ia = useImg(ia, used); ib = useImg(ib, used);
  ia.className = 'lb-img'; ib.className = 'lb-img lb-b'; ia.draggable = ib.draggable = false;
  const lab = (t, it, cls) => h('div', { class: 'lb-lab ' + (cls || '') }, h('b', { text: t }), ' ' + (it.name || ''));
  view.classList.add('pic');
  view.classList.toggle('side', CMP.how === 'side');
  view.classList.toggle('diff', CMP.how === 'diff');
  if (CMP.how === 'side') {
    const fa = frameEl(ia), fb = frameEl(ib);
    view.replaceChildren(h('div', { class: 'lb-pane l' }, fa, lab('BEFORE', a)), h('div', { class: 'lb-pane r' }, fb, lab('AFTER', b)));
    ZM.frames = [fa, fb];
  } else {
    const f = frameEl(ia, ib);
    const labs = CMP.how === 'diff'
      ? [h('div', { class: 'lb-lab' }, h('b', { text: 'DIFFERENCE' }), ' black = the same, bright = changed')]
      : [lab('BEFORE', a), lab('AFTER', b, 'r')];
    view.replaceChildren(f, ...labs);
    ZM.frames = [f];
  }
  lbNote(bw !== nw || bh !== nh ? 'Sizes differ: ' + bw + '×' + bh + ' fitted into ' + nw + '×' + nh : '');
  $('#lb-wipe').hidden = CMP.how !== 'wipe';
  setSize(nw, nh);
}

/* ---- zoom and pan ---- */
function viewBox() {
  const v = $('#lb-view'), side = v.classList.contains('side');
  const w = v.clientWidth || 1;
  return { v, side, w: side ? Math.max(1, (w - SIDE_GAP) / 2) : w, h: v.clientHeight || 1 };
}
function zFit() {
  const { w, h: vh } = viewBox();
  const s = Math.min(w / ZM.nw, vh / ZM.nh);
  if (s <= 1) return s;
  return Math.max(ZM.nw, ZM.nh) < 512 ? Math.floor(s) : 1;   // small sprites and icons grow by whole steps, sharp; screenshots stay real size
}
function zLimits() { const f = zFit(); return [Math.min(f, 1) * 0.5, 32]; }
function zSet(mode) {
  if (!ZM.frames.length || !ZM.nw) return;
  const { w, h: vh } = viewBox();
  ZM.mode = mode;
  if (mode === 'fit') ZM.s = zFit();
  else if (mode === 'width') ZM.s = Math.min(w / ZM.nw, Math.max(1, zFit()));
  else if (mode === '1') ZM.s = 1;
  ZM.x = (w - ZM.nw * ZM.s) / 2;
  ZM.y = mode === 'width' ? 0 : (vh - ZM.nh * ZM.s) / 2;
  zApply();
}
function zTo(s, cx, cy, mode) {   // zoom, keeping the picture point under (cx, cy) where it is
  if (!ZM.frames.length || !ZM.nw) return;
  const { w, h: vh } = viewBox(), [lo, hi] = zLimits();
  if (cx == null) { cx = w / 2; cy = vh / 2; }
  s = Math.max(lo, Math.min(hi, s));
  const k = s / ZM.s;
  ZM.x = cx - (cx - ZM.x) * k; ZM.y = cy - (cy - ZM.y) * k; ZM.s = s;
  ZM.mode = mode || 'free';
  zApply();
}
function zPan(dx, dy) { if (!ZM.frames.length || !ZM.nw) return; ZM.x += dx; ZM.y += dy; zApply(); }
function zApply() {
  if (!ZM.frames.length || !ZM.nw) return;
  const { w, h: vh } = viewBox(), sw = ZM.nw * ZM.s, sh = ZM.nh * ZM.s;
  ZM.x = sw <= w ? (w - sw) / 2 : Math.min(0, Math.max(w - sw, ZM.x));
  ZM.y = sh <= vh ? (vh - sh) / 2 : Math.min(0, Math.max(vh - sh, ZM.y));
  const tf = 'translate(' + ZM.x + 'px,' + ZM.y + 'px) scale(' + ZM.s + ')';
  for (const f of ZM.frames) { f.style.transform = tf; f.classList.toggle('px', ZM.s >= 2); }
  setText($('#lb-pct'), (ZM.s < 0.1 ? (ZM.s * 100).toFixed(1) : Math.round(ZM.s * 100)) + '%');
  for (const b of document.querySelectorAll('#lb-zoom button[data-z]')) b.classList.toggle('on', b.dataset.z === ZM.mode);
  wipeApply();
  // the map: only when the picture is bigger than the window
  const map = $('#lb-map'), big = sw > w + 1 || sh > vh + 1;
  map.hidden = !big;
  if (!big) return;
  const r = Math.min(200 / ZM.nw, 240 / ZM.nh);
  const mw = Math.max(36, ZM.nw * r), mh = Math.max(36, ZM.nh * r), rx = mw / ZM.nw, ry = mh / ZM.nh;
  map.style.width = mw + 'px'; map.style.height = mh + 'px';
  const L = Math.max(0, -ZM.x / ZM.s), T = Math.max(0, -ZM.y / ZM.s);
  const W = Math.min(ZM.nw - L, w / ZM.s), H = Math.min(ZM.nh - T, vh / ZM.s);
  Object.assign($('#lb-map-view').style, { left: L * rx + 'px', top: T * ry + 'px', width: W * rx + 'px', height: H * ry + 'px' });
}
function wipeApply() {   // the wipe line sits at CMP.p across the picture; AFTER shows to its right
  const wipe = $('#lb-wipe');
  if (LB.mode !== 'compare' || CMP.how !== 'wipe' || !ZM.frames.length) { wipe.hidden = true; return; }
  const b = ZM.frames[0].querySelector('.lb-b');
  if (b) b.style.clipPath = 'inset(0 0 0 ' + (CMP.p * 100) + '%)';
  const { w } = viewBox();
  wipe.hidden = false;
  wipe.style.left = Math.max(0, Math.min(w, ZM.x + CMP.p * ZM.nw * ZM.s)) + 'px';
}
function zMapJump(e) {   // centre the window on the map point under the pointer
  const map = $('#lb-map'), rc = map.getBoundingClientRect(), { w, h: vh } = viewBox();
  const px = (e.clientX - rc.left) / rc.width * ZM.nw, py = (e.clientY - rc.top) / rc.height * ZM.nh;
  ZM.x = w / 2 - px * ZM.s; ZM.y = vh / 2 - py * ZM.s;
  zApply();
}

/* ---- flipbook ---- */
function flipTick(ts) {
  if (!FL.playing) return;
  FL.raf = requestAnimationFrame(flipTick);
  if (ts < FL.next || FL.busy) return;   // a frame that is still loading holds the beat instead of skipping
  FL.next = ts + 1000 / FL.fps;
  const j = picFrom(LB.i, 1);
  if (j >= 0 && j !== LB.i) showLb(j);
}
function flipPlay() { if (LB.mode !== 'flip') return; FL.playing = true; FL.next = 0; cancelAnimationFrame(FL.raf); FL.raf = requestAnimationFrame(t => { FL.next = t + 1000 / FL.fps; flipTick(t); }); lbBars(); }
function flipPause() { FL.playing = false; cancelAnimationFrame(FL.raf); if (LB.mode === 'flip') lbBars(); }
function flipStop() { FL.playing = false; cancelAnimationFrame(FL.raf); }
function flipSpeed(d) {
  const i = FL_SPEEDS.indexOf(FL.fps);
  FL.fps = FL_SPEEDS[Math.max(0, Math.min(FL_SPEEDS.length - 1, (i < 0 ? 3 : i) + d))];
  try { localStorage.setItem('theater.flipFps', String(FL.fps)); } catch (e) { /* ignore */ }
  lbBars();
}
function flipOnion() {
  FL.onion = !FL.onion;
  try { localStorage.setItem('theater.flipOnion', FL.onion ? '1' : '0'); } catch (e) { /* ignore */ }
  lbRender(); lbBars();
}

/* ---- wiring ---- */
(() => {
  const view = $('#lb-view'), map = $('#lb-map'), wipe = $('#lb-wipe');
  const local = e => {   // pointer position in the window the picture sits in (the pane under it, side by side)
    const rc = view.getBoundingClientRect(), { side, w } = viewBox();
    let x = e.clientX - rc.left;
    if (side && x > w + SIDE_GAP / 2) x -= w + SIDE_GAP;
    return [x, e.clientY - rc.top];
  };
  view.addEventListener('pointerdown', e => {
    if (e.button !== 0) return;
    LB.down = { t: e.target, x: e.clientX, y: e.clientY, lx: e.clientX, ly: e.clientY, moved: false, id: e.pointerId };
    if (view.classList.contains('pic') && ZM.frames.length) { try { view.setPointerCapture(e.pointerId); } catch (err) { /* ignore */ } e.preventDefault(); }
  });
  view.addEventListener('pointermove', e => {
    const d = LB.down;
    if (!d || d.id !== e.pointerId) return;
    if (!d.moved && Math.hypot(e.clientX - d.x, e.clientY - d.y) > 4) { d.moved = true; if (ZM.frames.length) view.classList.add('grabbing'); }
    if (d.moved && ZM.frames.length) zPan(e.clientX - d.lx, e.clientY - d.ly);
    d.lx = e.clientX; d.ly = e.clientY;
  });
  const up = e => {
    const d = LB.down;
    if (!d || d.id !== e.pointerId) return;
    LB.down = null;
    view.classList.remove('grabbing');
    if (e.type === 'pointerup' && !d.moved && d.t === view) closeLightbox();   // a plain click on the empty dark area
  };
  view.addEventListener('pointerup', up);
  view.addEventListener('pointercancel', up);
  view.addEventListener('dblclick', e => {
    if (!ZM.frames.length || !ZM.nw) return;
    e.preventDefault();
    const [cx, cy] = local(e), f = zFit();
    if (ZM.mode === 'fit' || ZM.s < Math.max(1, f) - 1e-6) zTo(f >= 1 ? Math.max(2, f * 2) : 1, cx, cy, f >= 1 ? 'free' : '1');
    else zSet('fit');
  });
  view.addEventListener('wheel', e => {
    if (!ZM.frames.length || !ZM.nw) return;
    e.preventDefault();
    const dy = e.deltaY * (e.deltaMode === 1 ? 33 : e.deltaMode === 2 ? 400 : 1);
    const [cx, cy] = local(e);
    zTo(ZM.s * Math.exp(-dy * 0.0016), cx, cy);
  }, { passive: false });
  // the wipe line: drag it; the rest of the picture still drags the view
  const wipeAt = e => { const [x] = local(e); CMP.p = Math.max(0, Math.min(1, (x - ZM.x) / (ZM.nw * ZM.s))); wipeApply(); };
  wipe.addEventListener('pointerdown', e => { e.stopPropagation(); e.preventDefault(); try { wipe.setPointerCapture(e.pointerId); } catch (err) { /* ignore */ } wipe._drag = true; wipeAt(e); });
  wipe.addEventListener('pointermove', e => { if (wipe._drag) wipeAt(e); });
  wipe.addEventListener('pointerup', () => { wipe._drag = false; });
  wipe.addEventListener('pointercancel', () => { wipe._drag = false; });
  wipe.addEventListener('dblclick', e => { e.stopPropagation(); CMP.p = 0.5; wipeApply(); });
  map.addEventListener('pointerdown', e => { e.stopPropagation(); try { map.setPointerCapture(e.pointerId); } catch (err) { /* ignore */ } map._drag = true; zMapJump(e); });
  map.addEventListener('pointermove', e => { if (map._drag) zMapJump(e); });
  map.addEventListener('pointerup', () => { map._drag = false; });
  map.addEventListener('pointercancel', () => { map._drag = false; });
  new ResizeObserver(() => {
    if ($('#lightbox').hidden || !ZM.frames.length || !ZM.nw) return;
    if (ZM.mode === 'fit' || ZM.mode === '1') zSet(ZM.mode);
    else if (ZM.mode === 'width') { const fy = ZM.y / (ZM.nh * ZM.s); zSet('width'); ZM.y = fy * ZM.nh * ZM.s; zApply(); }
    else zApply();
  }).observe(view);
  for (const b of document.querySelectorAll('#lb-zoom button[data-z]')) {
    b.addEventListener('click', e => {
      e.stopPropagation();
      const z = b.dataset.z;
      if (z === 'in') zTo(ZM.s * 1.25);
      else if (z === 'out') zTo(ZM.s / 1.25);
      else zSet(z);
    });
  }
  const on = (id, fn) => $(id).addEventListener('click', e => { e.stopPropagation(); fn(e); });
  on('#lb-prev', () => lbStep(-1));
  on('#lb-next', () => lbStep(1));
  on('#lb-tool-compare', () => setLbMode(LB.mode === 'compare' ? 'one' : 'compare'));
  on('#lb-tool-flip', () => setLbMode(LB.mode === 'flip' ? 'one' : 'flip'));
  for (const b of document.querySelectorAll('#lb-cmpbar [data-how]')) b.addEventListener('click', e => { e.stopPropagation(); CMP.how = b.dataset.how; lbRender(); lbBars(); });
  on('#lb-cmp-a', () => { CMP.pickA = !CMP.pickA; lbBars(); });
  on('#lb-cmp-swap', () => {
    if (CMP.a < 0) return;
    const a = CMP.a; CMP.a = LB.i; CMP.pinned = true; showLb(a);
  });
  on('#lb-cmp-x', () => setLbMode('one'));
  on('#lb-flip-play', () => (FL.playing ? flipPause() : flipPlay()));
  on('#lb-flip-slower', () => flipSpeed(-1));
  on('#lb-flip-faster', () => flipSpeed(1));
  on('#lb-flip-onion', flipOnion);
  on('#lb-flip-x', () => setLbMode('one'));
})();
function lbKey(e) {   // keys while the viewer is open; true when used
  if (e.ctrlKey || e.altKey || e.metaKey) return false;
  const k = e.key, { h: vh } = viewBox(), pic = isPic(LB.item);
  if (k === 'ArrowLeft') lbStep(-1);
  else if (k === 'ArrowRight') lbStep(1);
  else if (!pic) return false;
  else if (k === 'c' || k === 'C') setLbMode(LB.mode === 'compare' ? 'one' : 'compare');
  else if (k === 'p' || k === 'P') { if (LB.mode !== 'flip') setLbMode('flip'); else if (FL.playing) flipPause(); else flipPlay(); }
  else if (LB.mode === 'flip' && k === ' ') { if (FL.playing) flipPause(); else flipPlay(); }
  else if (LB.mode === 'flip' && k === '[') flipSpeed(-1);
  else if (LB.mode === 'flip' && k === ']') flipSpeed(1);
  else if (LB.mode === 'flip' && (k === 'o' || k === 'O')) flipOnion();
  else if (LB.mode === 'compare' && (k === 'x' || k === 'X')) $('#lb-cmp-swap').click();
  else if (!ZM.frames.length || !ZM.nw) return false;
  else if (k === '+' || k === '=') zTo(ZM.s * 1.25);
  else if (k === '-' || k === '_') zTo(ZM.s / 1.25);
  else if (k === 'f' || k === 'F' || k === '0') zSet('fit');
  else if (k === 'w' || k === 'W') zSet('width');
  else if (k === '1') zSet('1');
  else if (k === 'ArrowUp') zPan(0, vh * 0.15);
  else if (k === 'ArrowDown') zPan(0, -vh * 0.15);
  else if (k === 'PageUp') zPan(0, vh * 0.9);
  else if (k === 'PageDown' || k === ' ') zPan(0, -vh * 0.9);
  else if (k === 'Home') { ZM.y = 0; zApply(); }
  else if (k === 'End') { ZM.y = -1e9; zApply(); }
  else return false;
  return true;
}
async function lbAction(kind) {
  if (!LB.item) return;
  lbNote(kind === 'open' ? 'Opening...' : 'Revealing...');
  try {
    const r = await fetch('/api/' + (kind === 'open' ? 'open' : 'reveal') + '?p=' + encodeURIComponent(LB.item.path), { method: 'POST' });
    const j = await r.json().catch(() => ({}));
    lbNote(j.ok ? (kind === 'open' ? 'Opened' : 'Shown in folder') : ('Could not: ' + (j.error || r.status)));
  } catch (e) { lbNote('Could not reach the server'); }
}

/* ================================================================== the card */
function disposeLayer(layer) {
  try { if (layer._dispose) layer._dispose(); } catch (e) { noteError(e); }
  for (const v of layer.querySelectorAll('video')) VideoGate.remove(v);
  layer.remove();
}

function thumbInner(it) {
  const out = [];
  if (it.state === 'rendering') { out.push(h('div', { class: 'mini-render' }, h('i'))); return out; }
  if (it.kind === 'image') {
    // a small copy made by the server when there is one; the full picture if that fails
    const img = h('img', { src: it.thumb || it.url, loading: 'lazy', decoding: 'async', alt: '', draggable: 'false' });
    if (it.thumb) img.addEventListener('error', () => { img.src = it.url; }, { once: true });
    out.push(img);
  }
  else if (it.kind === 'video') {
    const v = h('video', { preload: 'metadata', muted: true, playsinline: true, 'data-src': it.url + '#t=0.1' });
    v.muted = true; VThumb.watch(v);
    out.push(v, icon('video', 'kindmark'), icon('speaker', 'sndmark'));
  } else out.push(glyphSvg(it.name), icon('audio', 'kindmark'));
  return out;
}

class Card {
  constructor(m) {
    this.m = m;
    this.isStudio = !!m.isStudio;
    this.bits = 0; this.raf = 0;
    this.stageKey = ''; this.metaKey = ''; this.cur = null; this.idleRefs = null; this.rtRefs = null;
    this.thumbs = new Map(); this.rows = new Map(); this.helperEls = new Map();
    this.feedLimit = 6; this.feedReady = false; this.lastSay = null; this.stripCount = 0; this.fchip = null;
    this.build();
    this.dirty(BIT.ALL);
  }

  build() {
    this.dot = h('span', { class: 'dot' });
    this.nameEl = h('div', { class: 'name' });
    this.subEl = h('div', { class: 'sub' });
    this.folderEl = h('span', { class: 'folder' });
    this.agoEl = h('span', { class: 'ago' });
    this.stateEl = h('span', { class: 'state' });
    this.lastState = '';
    this.head = h('header', { class: 'card-head', onclick: () => toggleFocus(this.m.key) },
      this.dot, h('div', { class: 'titles' }, this.nameEl, this.subEl), this.stateEl, this.folderEl, this.agoEl);
    this.needIc = h('span', { class: 'nb-ic' });
    this.needKind = h('b', { class: 'nb-kind' });
    this.needTxt = h('span', { class: 'nb-txt' });
    this.needTime = h('span', { class: 'nb-time ago' });
    this.needEl = h('div', { class: 'needs-wrap' }, h('div', { class: 'needs-in' },
      h('div', { class: 'needs-banner', role: 'status' }, this.needIc, this.needKind, this.needTxt, this.needTime)));
    this.needSig = '';
    this.ctxFill = h('i');
    this.ctxText = h('span', { class: 'ctx-text' });
    this.costEl = h('span', { class: 'cost' });
    this.usageEl = h('div', { class: 'usage-row', hidden: true },
      h('span', { class: 'ctx-lbl' }, 'Context'), h('span', { class: 'ctx-bar' }, this.ctxFill), this.ctxText, this.costEl);
    this.layers = h('div', { class: 'layers' });
    this.badge = h('div', { class: 'badge' });
    this.caption = h('div', { class: 'caption' });
    this.spk = h('button', { class: 'spk', hidden: true, onclick: e => { e.stopPropagation(); Voice.toggle(this.m.key); }, ondblclick: e => e.stopPropagation() });
    this.spkState = '';
    this.stage = h('div', { class: 'stage', title: 'Double-click to enlarge', ondblclick: () => this.enlarge() }, this.layers, this.badge, this.caption, this.spk);
    this.sayEl = h('div', { class: 'say' });
    this.noteEl = h('div', { class: 'viewnote', hidden: true });
    this.watchEl = h('div', { class: 'watching' });
    this.feedEl = h('ul', { class: 'feed' });
    this.stripItems = h('div', { class: 'strip-items' });
    this.liveBtn = h('button', { class: 'livebtn on', title: 'Follow the newest media', onclick: () => this.goLive() }, h('i'), h('span', null, 'LIVE'));
    this.flipBtn = h('button', { class: 'flipbtn', type: 'button', hidden: true, title: "Play this session's pictures in order, like an animation", onclick: e => { e.stopPropagation(); this.flipbook(); } }, h('i'), h('span', null, 'FLIPBOOK'));
    this.strip = h('div', { class: 'strip' }, this.stripItems, this.flipBtn, this.liveBtn);
    this.helpersEl = h('div', { class: 'helpers' });
    this.main = h('div', { class: 'card-main' }, this.stage, this.sayEl, this.strip);
    this.side = h('div', { class: 'card-side' }, this.noteEl, this.watchEl, this.feedEl, this.helpersEl);
    this.root = h('article', { class: 'card', 'data-key': this.m.key }, this.head, this.needEl, this.usageEl, h('div', { class: 'card-body' }, this.main, this.side));
    this.root.style.setProperty('--h', this.m.hue);
  }

  destroy() {
    for (const l of [...this.layers.children]) disposeLayer(l);
    this.root.remove();
    Voice.forget(this.m.key);
  }

  // the speaker on a video stage: lit when this is the one you hear, a plain "No sound" label on a silent video
  updateSpeaker(on) {
    const it = this.cur;
    const has = !!(it && it.kind === 'video' && it.state !== 'rendering');
    const snd = has ? soundOf(it) : null;
    const st = !has ? 'none' : snd === false ? 'silent' : on ? 'on' : S.ui.sound ? 'quiet' : 'off';
    if (st === this.spkState) return;
    this.spkState = st;
    this.spk.hidden = !has;
    this.spk.dataset.state = st;
    if (!has) return;
    this.spk.classList.toggle('on', st === 'on');
    this.spk.classList.toggle('silent', st === 'silent');
    this.spk.disabled = st === 'silent';
    if (st === 'silent') this.spk.replaceChildren(icon('nosound', ''), h('span', { class: 'spk-t' }, 'No sound'));
    else this.spk.replaceChildren(icon(st === 'off' ? 'mute' : 'speaker', ''));
    this.spk.title = st === 'silent' ? 'This video has no sound'
      : st === 'on' ? 'You are hearing this video. Click to stop it'
      : st === 'off' ? 'Sound is off. Click to hear this video' : 'Hear this video (it keeps its sound until you click again)';
    this.spk.setAttribute('aria-label', this.spk.title);
  }

  dirty(bits) {
    this.bits |= bits;
    if (!this.raf) this.raf = requestAnimationFrame(() => this.flush());
  }

  flush() {
    this.raf = 0;
    const b = this.bits; this.bits = 0;
    try {
      if (b & BIT.HEAD) this.updateHead();
      const view = viewOf(this.m);
      if (b & (BIT.STAGE | BIT.STRIP)) { this.updateStage(view); this.updateStrip(view); Voice.update(); }
      if (b & BIT.SAY) this.updateSay(view);
      if (b & BIT.FEED) this.updateFeed(view);
      if (b & BIT.HELPERS) this.updateHelpers(view);
      this.updateNote(view);
    } catch (e) { noteError('card flush: ' + (e && e.stack || e)); }
  }

  setFocused(on) {
    this.root.classList.toggle('focused', on);
    this.feedLimit = on ? 22 : 6;
    this.dirty(BIT.FEED);
  }

  /* ---- header ---- */
  updateHead() {
    const m = this.m;
    this.root.style.setProperty('--h', m.hue);
    this.root.classList.toggle('busy', !!(m.alive && m.busy));
    this.root.classList.toggle('ended', !m.alive);
    this.root.classList.toggle('studio', this.isStudio);
    const st = stateOf(m);
    if (st !== this.lastState) {
      this.lastState = st;
      this.root.dataset.state = st;
      this.stateEl.dataset.state = st;
      this.stateEl.hidden = this.isStudio;
      const txt = h('span', { text: STATE_TEXT[st] });
      if (st === 'done') { txt.className = 'ago'; txt.dataset.ts = m.idleSince; txt.dataset.pre = 'Done '; tickAgoEl(txt); }
      this.stateEl.replaceChildren(st === 'done' ? icon('check', 'sic') : h('i'), txt);
      this.stateEl.title = st === 'needs' ? 'This session is waiting for you'
        : st === 'working' ? 'This session is working right now'
        : st === 'helpers' ? 'Its helpers are still working'
        : st === 'done' ? 'It finished and waits for you'
        : st === 'idle' ? 'Nothing is running here' : 'This session was closed';
    }
    // The session's title (a /rename name, else the auto title) leads; the folder-name-xx id sits small below.
    const lead = this.isStudio ? m.name : (m.title || m.name || 'Session');
    setText(this.nameEl, lead);
    setText(this.subEl, this.isStudio ? (m.title || '') : (m.title && m.title !== m.name ? m.name : ''));
    if (this.isStudio) {
      const parts = String(m.cwd || '').split(/[\\/]+/).filter(Boolean);
      setText(this.folderEl, parts.slice(-2).join('/'));
      setText(this.watchEl, 'Watching ' + (m.dirs || []).join('  |  '));
    } else setText(this.folderEl, basename(m.cwd));
    this.folderEl.title = m.cwd || '';
    this.head.title = (m.cwd || '') + (m.sessionId && !this.isStudio ? '\nsession ' + m.sessionId : '') + (m.pid ? '  pid ' + m.pid : '') + '\nClick to focus';
    const ts = m.alive ? m.lastActivity : m.endedAt;
    this.agoEl.dataset.ts = ts || 0;
    this.agoEl.dataset.pre = !m.alive ? 'ended ' : this.isStudio ? 'last render ' : 'active ';
    tickAgoEl(this.agoEl);
    this.updateNeeds();
    this.updateUsage();
  }

  /* ---- the "needs you" banner: it slides open under the header (a grid-row transition, so nothing jumps) ---- */
  updateNeeds() {
    const nd = !this.isStudio && this.m.alive ? this.m.needs : null;
    if (!nd) { delete this.root.dataset.needs; return; }
    this.root.dataset.needs = nd.kind;
    const sig = [nd.kind, nd.text, nd.since].join('|');
    if (sig === this.needSig) return;
    this.needSig = sig;
    this.needIc.replaceChildren(icon(NEED_ICON[nd.kind] || 'other', ''));
    setText(this.needKind, NEED_WORD[nd.kind] || 'Needs you');
    setText(this.needTxt, nd.text || 'Waiting for you');
    this.needTxt.title = nd.text || '';
    this.needTime.dataset.since = nd.since || Date.now();
    tickAgoEl(this.needTime);
  }

  /* ---- context window + session cost ---- */
  updateUsage() {
    const u = this.isStudio ? null : this.m.usage;
    this.usageEl.hidden = !u;
    if (!u) return;
    const pct = Math.max(0, Math.min(100, u.percent || 0));
    this.ctxFill.style.width = pct + '%';
    this.usageEl.dataset.level = levelOf(pct, u.level);
    setText(this.ctxText, u.source === 'new' ? 'new conversation' : pct + '%  ' + fmtTok(u.tokens) + (u.window ? ' / ' + fmtTok(u.window) : ''));
    setText(this.costEl, typeof u.costUsd === 'number' ? '$' + u.costUsd.toFixed(2) : '');
    this.costEl.hidden = typeof u.costUsd !== 'number';
    this.usageEl.title = 'Context window: ' + (u.tokens || 0).toLocaleString() + ' of ' + (u.window || 0).toLocaleString() + ' tokens'
      + (u.model ? ' (' + u.model + ')' : '')
      + (typeof u.costUsd === 'number' ? '\nThis session so far: $' + u.costUsd.toFixed(2) + ' at API prices (Claude Code /cost)' : '')
      + (u.source === 'transcript' ? '\nFrom the transcript; live figures start once this session loads the agent-theater-usage mod' : '');
  }

  /* ---- stage ---- */
  pushLayer(layer) {
    const old = [...this.layers.children];
    this.layers.append(layer);
    requestAnimationFrame(() => requestAnimationFrame(() => layer.classList.add('on')));
    for (const o of old) { o.classList.remove('on'); setTimeout(() => disposeLayer(o), 650); }
  }

  updateStage(view) {
    const list = view.media;
    let cur = null;
    if (this.m.pinned) { cur = list.find(x => x.id === this.m.pinned) || null; if (!cur) this.m.pinned = null; }
    if (!cur && list.length) cur = list[list.length - 1];
    this.cur = cur;
    this.liveBtn.classList.toggle('on', !this.m.pinned);
    setText(this.liveBtn.lastChild, this.m.pinned ? 'GO LIVE' : 'LIVE');
    if (!cur) { this.showIdle(view); return; }
    const key = cur.id + '|' + cur.state;
    if (key !== this.stageKey) {
      this.stageKey = key; this.idleRefs = null; this.rtRefs = null;
      const layer = h('div', { class: 'layer' });
      this.buildMedia(layer, cur);
      this.pushLayer(layer);
      this.metaKey = '';
    }
    this.updateMeta(cur);
  }

  buildMedia(layer, it) {
    if (it.state === 'rendering') {
      const name = h('div', { class: 'rf', text: it.name }), size = h('div', { class: 'rs', text: fmtMB(it.size) });
      // some muxers (ffmpeg's mp4) keep the file at a few bytes until the very end, so also count the time
      const since = h('div', { class: 'rw ago', 'data-ts': it.born || it.ts, 'data-elapsed': '1', text: fmtClock((Date.now() - (it.born || it.ts)) / 1000) + ' elapsed' });
      this.rtRefs = { name, size };
      layer.append(h('div', { class: 'render-tile' }, h('div', { class: 'ring' }), h('div', { class: 'rt', text: 'Rendering' }), name, size, since));
    } else if (it.kind === 'image') {
      layer.classList.add('checker');
      const img = h('img', { src: it.url, alt: it.name, decoding: 'async' });
      img.addEventListener('error', () => { img.replaceWith(h('div', { class: 'broken' }, "Can't show " + it.name)); });
      layer.append(img);
    } else if (it.kind === 'video') {
      const v = h('video', { src: it.url, autoplay: true, loop: true, muted: true, playsinline: true, preload: 'auto' });
      v.muted = true; v.defaultMuted = true;
      v.addEventListener('error', () => { v.replaceWith(h('div', { class: 'broken' }, "Can't play " + it.name)); });
      v.addEventListener('timeupdate', () => Voice.tick(v));
      layer.append(v); VideoGate.add(v);
    } else buildAudio(layer, it, this);
  }

  updateMeta(cur) {
    const key = [cur.id, cur.state, cur.role, cur._h ? cur._h.id : ''].join('|');
    if (this.rtRefs && cur.state === 'rendering') setText(this.rtRefs.size, fmtMB(cur.size));
    if (key === this.metaKey) return;
    this.metaKey = key;
    const rendering = cur.state === 'rendering';
    const made = rendering || cur.role === 'made';
    const via = this.m.selHelper ? null : cur._h;
    this.badge.replaceChildren(
      h('span', { class: 'pill ' + (made ? 'made' : 'seen') }, rendering ? 'Rendering' : made ? 'Made' : 'Looking at'),
      h('span', { class: 'pill kind' }, cur.kind));
    this.caption.replaceChildren(...[
      h('span', { class: 'fname', text: cur.name, title: cur.path }),
      via ? h('span', { class: 'via', text: 'via ' + via.description, title: via.description }) : null,
      h('span', { class: 'tool', text: shortTool(cur.tool) }),
      h('span', { class: 'when ago', 'data-ts': cur.ts, text: fmtAgo(Date.now() - cur.ts) }),
    ].filter(Boolean));
  }

  showIdle(view) {
    const { ev, via } = latestActivity(this.m, view);
    if (this.stageKey !== 'idle') {
      this.stageKey = 'idle'; this.metaKey = ''; this.rtRefs = null;
      const kick = h('div', { class: 'kick' }), big = h('div', { class: 'big' });
      this.idleRefs = { kick, big, full: null };
      const layer = h('div', { class: 'layer' }, h('div', { class: 'stage-empty' }, kick, big));
      this.pushLayer(layer);
      this.badge.replaceChildren(); this.caption.replaceChildren();
    }
    const m = this.m;
    const state = !m.alive ? 'Session ended' : m.busy ? 'Working now' : 'Standing by';
    setText(this.idleRefs.kick, (this.isStudio ? 'Watching for renders' : state + (via ? '  /  via ' + via.description : '')).toUpperCase());
    const text = ev ? (ev.kind === 'prompt' ? 'You asked: ' + ev.label : ev.label)
      : (this.isStudio ? 'Nothing new yet. New pictures, video and audio in the watched folders appear here.' : (m.busy ? 'Starting up...' : 'No pictures, video or audio yet.'));
    this.typeInto(this.idleRefs, text);
  }

  typeInto(refs, text) {
    if (refs.full === text) return;
    refs.full = text;
    clearInterval(refs.t);
    const node = document.createTextNode(''), caret = h('span', { class: 'caret' });
    refs.big.replaceChildren(node, caret);
    const total = text.length, step = Math.max(1, Math.ceil(total / 28));
    let i = 0;
    refs.t = setInterval(() => {
      i = Math.min(total, i + step); node.data = text.slice(0, i);
      if (i >= total) clearInterval(refs.t);
    }, 22);
  }

  enlarge() { if (this.cur) openLightbox(this.cur, viewOf(this.m).media); }
  flipbook() {
    const media = viewOf(this.m).media, first = media.find(x => x.kind === 'image' && x.state !== 'rendering');
    if (first) openLightbox(first, media, { flip: true });
  }
  pin(id) { this.m.pinned = id; this.dirty(BIT.STAGE | BIT.STRIP); }
  goLive() { this.m.pinned = null; this.dirty(BIT.STAGE | BIT.STRIP); }

  /* ---- subtitle ---- */
  updateSay(view) {
    const say = lastOf(view.events, e => e.kind === 'say');
    const t = say ? say.label : '';
    if (this.lastSay === t) return;
    this.lastSay = t;
    this.sayEl.textContent = t;
    this.sayEl.classList.remove('flash'); void this.sayEl.offsetWidth; this.sayEl.classList.add('flash');
  }

  /* ---- activity feed ---- */
  updateFeed(view) {
    if (this.isStudio) return;
    const evs = view.events.slice(-this.feedLimit).reverse();
    const ids = new Set(evs.map(e => e.id));
    for (const [id, el] of this.rows) if (!ids.has(id)) { el.remove(); this.rows.delete(id); }
    evs.forEach((ev, i) => {
      let el = this.rows.get(ev.id);
      if (!el) {
        el = h('li', { class: 'ev ' + ev.kind + (this.feedReady ? '' : ' still'), title: (ev.tool ? ev.tool + (ev.detail ? ': ' + ev.detail : '') : ev.label) },
          icon(ev.family || 'other'), h('span', { class: 'lb', text: ev.label }), h('span', { class: 'tm ago', 'data-ts': ev.ts, text: fmtAgo(Date.now() - ev.ts) }));
        this.rows.set(ev.id, el);
      }
      const at = this.feedEl.children[i];
      if (at !== el) this.feedEl.insertBefore(el, at || null);
    });
    this.feedReady = true;
  }

  /* ---- filmstrip ---- */
  updateStrip(view) {
    const items = view.media.slice(-14);
    const ids = new Set(items.map(x => x.id));
    for (const [id, el] of this.thumbs) if (!ids.has(id)) { el.remove(); this.thumbs.delete(id); }
    let grew = false;
    items.forEach((it, i) => {
      let el = this.thumbs.get(it.id);
      const sig = it.state + '|' + it.size + '|' + it.role;
      if (!el) {
        el = h('button', {
          class: 'thumb', 'data-id': it.id,
          onclick: e => { e.stopPropagation(); this.pin(it.id); },
          ondblclick: e => { e.stopPropagation(); const media = viewOf(this.m).media, live = media.find(x => x.id === it.id) || it; openLightbox(live, media); },
        });
        this.thumbs.set(it.id, el); grew = true;
      }
      if (el._sig !== sig) {
        el._sig = sig;
        el.replaceChildren(...thumbInner(it), h('span', { class: 'tag' + (it.role === 'made' || it.state === 'rendering' ? ' made' : '') }));
      }
      const snd = it.kind === 'video' && it.state !== 'rendering' ? soundOf(it) : null;
      el.classList.toggle('snd', snd === true);
      const tip = it.name + '\n' + (it.role === 'made' ? 'made' : 'looking at') + '  ' + shortTool(it.tool)
        + (snd === true ? '\nhas sound' : it.kind === 'video' && snd === false ? '\nno sound' : '');
      if (el.title !== tip) el.title = tip;
      el.classList.toggle('on', !!this.cur && this.cur.id === it.id);
      const at = this.stripItems.children[i];
      if (at !== el) this.stripItems.insertBefore(el, at || null);
    });
    const empty = this.stripItems.querySelector('.strip-empty');
    if (!items.length) {
      if (!empty) this.stripItems.append(h('span', { class: 'strip-empty' }, this.isStudio ? 'New renders land here.' : 'Pictures, video and audio this session sees or makes land here.'));
    } else if (empty) empty.remove();
    if (grew && !this.m.pinned) this.stripItems.scrollLeft = this.stripItems.scrollWidth;
    let pics = 0;
    for (const x of view.media) if (x.kind === 'image' && x.state !== 'rendering' && ++pics >= 2) break;
    this.flipBtn.hidden = pics < 2;
  }

  /* ---- helpers ---- */
  toggleHelper(id) {
    this.m.selHelper = this.m.selHelper === id ? null : id;
    this.m.pinned = null;
    this.stageKey = ''; this.feedReady = false; this.lastSay = null;
    for (const el of this.rows.values()) el.remove();
    this.rows.clear();
    this.dirty(BIT.ALL);
  }

  updateNote(view) {
    const hp = view.helper;
    this.noteEl.hidden = !hp;
    if (!hp) return;
    if (!this.noteEl.firstChild) {
      this.noteEl.append(h('b', null, 'Helper'), h('span'), h('button', { onclick: () => this.toggleHelper(this.m.selHelper) }, 'Back to session'));
    }
    setText(this.noteEl.children[1], hp.description);
  }

  updateHelpers() {
    if (this.isStudio) return;
    const m = this.m;
    const list = [...m.helpers.values()].sort((a, b) => ((b.active ? 1 : 0) - (a.active ? 1 : 0)) || (b.lastActivity - a.lastActivity)).slice(0, 12);
    const ids = new Set(list.map(x => x.id));
    for (const [id, el] of this.helperEls) if (!ids.has(id)) { el.remove(); this.helperEls.delete(id); }
    list.forEach((hp, i) => {
      let el = this.helperEls.get(hp.id);
      if (!el) {
        el = h('button', { class: 'helper', onclick: () => this.toggleHelper(hp.id) });
        el._r = { hs: h('span', { class: 'hs' }), hd: h('span', { class: 'hd' }), hm: h('span', { class: 'hm' }), ha: h('span', { class: 'ha' }), ht: h('span', { class: 'ht' }) };
        el.append(el._r.hs, el._r.hd, el._r.hm, el._r.ha, el._r.ht);
        this.helperEls.set(hp.id, el);
      }
      this.fillHelper(el, hp);
      const at = this.helpersEl.children[i];
      if (at !== el) this.helpersEl.insertBefore(el, at || null);
    });
    const n = m.finishedHelpers || 0;
    if (n > 0) {
      if (!this.fchip) this.fchip = h('span', { class: 'fchip' });
      setText(this.fchip, n + ' finished helper' + (n === 1 ? '' : 's'));
      if (this.helpersEl.lastChild !== this.fchip) this.helpersEl.append(this.fchip);
    } else if (this.fchip) { this.fchip.remove(); this.fchip = null; }
  }

  fillHelper(el, hp) {
    const r = el._r;
    el.classList.toggle('on', this.m.selHelper === hp.id);
    el.classList.toggle('fin', !hp.active);
    el.classList.toggle('deep', hp.depth > 1);
    const st = hp.active ? 'run' : 'done';
    if (el._st !== st) { el._st = st; r.hs.replaceChildren(st === 'run' ? h('i', { class: 'spin' }) : icon('check', 'check')); }
    setText(r.hd, (hp.depth > 1 ? '↳ ' : '') + hp.description);
    r.hd.title = hp.description + (hp.agentType ? '  (' + hp.agentType + ')' : '');
    setText(r.hm, shortModel(hp.model)); r.hm.hidden = !hp.model;
    const last = lastOf(hp.events, e => e.kind !== 'system');
    setText(r.ha, last ? last.label : (hp.active ? 'starting...' : 'finished'));
    const lm = hp.media[hp.media.length - 1];
    const sig = lm ? lm.id + lm.state : '';
    if (el._ts !== sig) { el._ts = sig; r.ht.replaceChildren(); if (lm) r.ht.append(...thumbInner(lm)); }
  }
}

/* ================================================================== app: cards, ordering, focus */
const gridEl = $('#grid'), railEl = $('#rail');

function addCard(m) {
  const c = new Card(m);
  S.cards.set(m.key, c);
  gridEl.append(c.root);
  return c;
}
function removeSession(key) {
  const c = S.cards.get(key);
  if (c) { c.destroy(); S.cards.delete(key); }
  S.sessions.delete(key);
  if (S.ui.focus === key) { S.ui.focus = null; if (S.ui.view === 'focus') setView('grid'); }
}
const cardOf = m => S.cards.get(m.key);
const allModels = () => [...S.sessions.values(), ...(S.studio ? [S.studio] : [])];

let topQueued = false;
function scheduleTop() { if (!topQueued) { topQueued = true; requestAnimationFrame(() => { topQueued = false; refreshTop(); }); } }

function isIdleHidden(m) {
  if (!S.ui.hideIdle) return false;
  if (S.ui.view === 'focus' && S.ui.focus === m.key) return false;
  const st = stateOf(m);
  return !(st === 'needs' || st === 'working' || st === 'helpers' || st === 'done');   // one that waits for you, or just finished, stays until it is plain idle
}
const needers = () => [...S.sessions.values()].filter(m => m.alive && m.needs).sort((a, b) => (a.needs.since || 0) - (b.needs.since || 0));
function refreshTop() {
  const live = [...S.sessions.values()].filter(m => m.alive);
  setText($('#cnt-live'), live.length);
  setText($('#cnt-busy'), live.filter(m => m.busy).length);
  const nDone = live.filter(m => stateOf(m) === 'done').length;
  setText($('#cnt-done'), nDone);
  $('#cnt-done-wrap').hidden = !nDone;
  const need = needers();
  const nb = $('#needs-btn');
  nb.hidden = !need.length;
  setText($('#needs-n'), need.length);
  nb.title = need.length ? need.length + (need.length === 1 ? ' session is' : ' sessions are') + ' waiting for you. Click to jump to the first one' : '';
  const wantTitle = need.length ? '(' + need.length + ') Needs you - Agent Theater' : 'Agent Theater';
  if (document.title !== wantTitle) document.title = wantTitle;
  const sorted = [...S.sessions.values()].sort((a, b) => (a.startedAt || 0) - (b.startedAt || 0));
  sorted.forEach((m, i) => {
    const c = cardOf(m); if (!c) return;
    const st = stateOf(m);
    const grp = st === 'ended' ? 4 : (st === 'working' || st === 'helpers') ? 0 : st === 'done' ? 1 : 3;
    // waiting-for-you cards come before everything; the one waiting longest is first
    c.root.style.order = String(st === 'needs' ? -10000 + need.indexOf(m) : grp * 100 + i);
    c.root.hidden = isIdleHidden(m);
  });
  if (S.studio) {
    const c = cardOf(S.studio);
    if (c) { c.root.style.order = String((S.studio.busy ? 0 : 2) * 100 + 99); c.root.hidden = isIdleHidden(S.studio); }
  }
  const total = allModels().length;
  const anyVisible = allModels().some(m => !isIdleHidden(m));
  $('#empty').hidden = anyVisible;
  setText($('#empty-title'), total ? 'Everyone is idle' : 'Waiting for the curtain');
  setText($('#empty-sub'), total ? 'Nothing is working right now. Turn off Hide idle to see all sessions.' : (S.ready ? 'No open Claude Code sessions yet. Start one and it appears here.' : 'Looking for sessions...'));
  renderRail();
  renderPlan();
}

function renderRail() {
  if (S.ui.view !== 'focus') { if (railEl.firstChild) railEl.replaceChildren(); railEl._want = null; return; }
  const models = allModels().filter(m => !isIdleHidden(m) || S.ui.focus === m.key);
  // the ones waiting for you come first on the rail too
  models.sort((a, b) => (b.needs && b.alive ? 1 : 0) - (a.needs && a.alive ? 1 : 0));
  const want = models.map(m => m.key).join(',');
  if (railEl._want !== want) {
    railEl._want = want;
    railEl.replaceChildren(...models.map(m => h('button', { class: 'rail-chip', 'data-key': m.key, onclick: () => setView('focus', m.key) }, h('i'), h('span'))));
  }
  models.forEach((m, i) => {
    const el = railEl.children[i];
    el.style.setProperty('--h', m.hue);
    el.classList.toggle('on', S.ui.focus === m.key);
    el.classList.toggle('busy', !!(m.alive && m.busy));
    el.classList.toggle('ended', !m.alive);
    el.dataset.state = stateOf(m);
    const lead = (m.key === 'studio' ? m.name : (m.title || m.name)) || '';
    setText(el.lastChild, lead.length > 34 ? lead.slice(0, 33) + '…' : lead);
    el.title = lead + (m.title && m.title !== m.name ? '\n' + m.name : '') + '\n' + STATE_TEXT[stateOf(m)];
  });
}

function pickBusiest() {
  const live = [...S.sessions.values()].filter(m => m.alive).sort((a, b) => ((b.busy ? 1 : 0) - (a.busy ? 1 : 0)) || (b.lastActivity - a.lastActivity));
  if (live.length) return live[0].key;
  if (S.studio) return 'studio';
  const any = [...S.sessions.values()][0];
  return any ? any.key : null;
}
function setView(view, key) {
  if (view === 'focus') {
    if (!key || !S.cards.has(key)) key = (S.ui.focus && S.cards.has(S.ui.focus)) ? S.ui.focus : pickBusiest();
    if (!key) view = 'grid';
    S.ui.focus = key;
  }
  S.ui.view = view;
  document.body.dataset.view = view;
  for (const [k, c] of S.cards) c.setFocused(view === 'focus' && k === S.ui.focus);
  for (const b of document.querySelectorAll('#t-view button')) b.setAttribute('aria-pressed', String(b.dataset.v === view));
  gridEl.scrollTop = 0;
  saveUi();
  scheduleTop();
  Voice.update();
  Programs.onView(view);
  History.onView(view);
  tellSpace('onView', view);
}
/* the Space view (space.js) follows along; a fault in it must never stop the cards */
function tellSpace(what, arg) { if (window.AgentSpace) try { window.AgentSpace[what](arg); } catch (e) { noteError('space: ' + (e && e.stack || e)); } }
function toggleFocus(key) { if (S.ui.view === 'focus' && S.ui.focus === key) setView('grid'); else setView('focus', key); }

/* ================================================================== applying server data */
function loadSnapshot(st) {
  const keep = new Set();
  for (const d of st.sessions || []) {
    keep.add(d.key);
    let m = S.sessions.get(d.key);
    if (!m) { m = mkSession(d); S.sessions.set(m.key, m); addCard(m); }
    else replaceFull(m, d);
    cardOf(m).dirty(BIT.ALL);
  }
  for (const k of [...S.sessions.keys()]) if (!keep.has(k)) removeSession(k);
  const sd = st.studio;
  if (sd && sd.enabled) {
    if (!S.studio) { S.studio = mkStudio(sd); addCard(S.studio); }
    else { S.studio.media = (sd.media || []).slice(-30); S.studio.dirs = sd.dirs || []; S.studio.cwd = S.studio.dirs[0] || ''; S.studio.lastActivity = sd.lastActivity || S.studio.lastActivity; }
    cardOf(S.studio).dirty(BIT.ALL);
  } else if (S.studio) { const c = cardOf(S.studio); if (c) c.destroy(); S.cards.delete('studio'); S.studio = null; }
  S.ready = !!st.ready;
  S.plan = st.plan || null;
  S.spend = st.spend || null;
  Alerts.load(st.alerts);   // already happened: listed, never chimed
  renderPlan();
  document.body.dataset.cards = String(S.cards.size);
  if (S.ui.view === 'focus') setView('focus', S.ui.focus);
  scheduleTop();
  tellSpace('onSnapshot');
}

function apply(msg, live) {
  const t = msg.type, d = msg.data || {};
  if (t === 'plan') { S.plan = msg.data || null; renderPlan(); return; }
  if (t === 'alert') { Alerts.add(msg.data, live); return; }
  if (msg.sessionId === 'studio') {
    if (!S.studio) return;
    if (t === 'media') {
      const isNew = pushMedia(S.studio, d);
      S.studio.busy = Date.now() - (S.studio.lastActivity || 0) < 20000;
      cardOf(S.studio).dirty(BIT.HEAD | BIT.STAGE | BIT.STRIP);
      if (live && isNew && S.ui.sound && d.kind === 'audio' && d.state === 'ready') AudioHub.play(d);
      scheduleTop();
    }
    return;
  }
  let m = S.sessions.get(msg.key);
  if (t === 'session') {
    if (!m) { m = mkSession(d); S.sessions.set(m.key, m); addCard(m); }
    else if (d.full) replaceFull(m, d);
    else applyMeta(m, d);
    cardOf(m).dirty(BIT.ALL);
    document.body.dataset.cards = String(S.cards.size);
    scheduleTop();
    return;
  }
  if (!m) return;
  const c = cardOf(m);
  if (t === 'session_end') {
    m.alive = false; m.busy = false; m.status = 'ended'; m.endedAt = d.endedAt || Date.now(); m.needs = null;
    c.dirty(BIT.HEAD | BIT.STAGE); scheduleTop();
  } else if (t === 'session_drop') {
    removeSession(m.key); scheduleTop();
  } else if (t === 'event') {
    const owner = msg.helperId ? helperFor(m, msg.helperId) : m;
    pushEvent(owner, d);
    if (owner !== m && d.ts > m.lastActivity) m.lastActivity = d.ts;
    const viewing = !m.selHelper || m.selHelper === msg.helperId;
    c.dirty(BIT.HEAD | BIT.HELPERS | (viewing ? BIT.FEED | BIT.SAY | BIT.STAGE : 0));
  } else if (t === 'media') {
    const owner = msg.helperId ? helperFor(m, msg.helperId) : m;
    const isNew = pushMedia(owner, d, owner !== m ? owner : null);
    if (d.ts > m.lastActivity) m.lastActivity = d.ts;
    c.dirty(BIT.HEAD | BIT.STAGE | BIT.STRIP | BIT.HELPERS);
    if (live && isNew && S.ui.sound && d.kind === 'audio' && d.state === 'ready') AudioHub.play(d);
  } else if (t === 'helper') {
    if (d.removed) { m.helpers.delete(d.id || msg.helperId); if (m.selHelper === (d.id || msg.helperId)) m.selHelper = null; }
    else {
      const hid = d.id || msg.helperId;
      const old = m.helpers.get(hid);
      if (!old || d.full) { const hp = mkHelper(d); if (old && !d.events) { hp.events = old.events; hp.media = old.media; } m.helpers.set(hid, hp); }
      else Object.assign(old, { description: d.description, agentType: d.agentType, model: d.model, finished: !!d.finished, active: d.active !== false, depth: d.depth || 1, lastActivity: Math.max(old.lastActivity || 0, d.lastActivity || 0) });
    }
    c.dirty(BIT.HELPERS | BIT.HEAD | BIT.FEED | BIT.STAGE | BIT.STRIP);
    scheduleTop();
  }
}
function helperFor(m, hid) {
  let hp = m.helpers.get(hid);
  if (!hp) { hp = mkHelper({ id: hid, description: 'helper', active: true }); m.helpers.set(hid, hp); }
  return hp;
}

/* ================================================================== connection */
let syncing = false, buffer = [], es = null;
async function resync() {
  if (syncing) return;
  syncing = true; buffer = [];
  let st = null;
  try { st = await (await fetch('/api/state', { cache: 'no-store' })).json(); } catch (e) { /* retry below */ }
  if (!st) { syncing = false; setTimeout(resync, 1500); return; }
  try { loadSnapshot(st); } catch (e) { noteError('snapshot: ' + (e && e.stack || e)); }
  S.seq = st.seq || 0;
  const pending = buffer; buffer = []; syncing = false;
  for (const msg of pending) if (msg.seq > S.seq) { S.seq = msg.seq; apply(msg, true); tellSpace('onMessage', msg); }
}
function setConn(ok) {
  const c = $('#conn');
  c.classList.toggle('ok', ok);
  setText(c.lastChild, ok ? 'LIVE' : 'RECONNECTING');
}
function connect() {
  if (es) { try { es.close(); } catch (e) { /* ignore */ } }
  es = new EventSource('/api/stream');
  es.onopen = () => { setConn(true); resync(); };
  es.onmessage = ev => {
    let msg; try { msg = JSON.parse(ev.data); } catch (e) { return; }
    if (syncing) { buffer.push(msg); return; }
    if (msg.seq && msg.seq <= S.seq) return;
    if (msg.seq) S.seq = msg.seq;
    try { apply(msg, true); } catch (e) { noteError('apply: ' + (e && e.stack || e)); }
    tellSpace('onMessage', msg);
  };
  es.onerror = () => { setConn(false); if (es.readyState === 2) setTimeout(connect, 2000); };
}

/* ================================================================== top bar, keys, timers */
function syncToggles() {
  $('#t-sound').setAttribute('aria-pressed', String(S.ui.sound));
  const vol = $('#vol');
  if (vol) {
    const pct = Math.round(S.ui.volume * 100);
    if (Number(vol.value) !== pct) vol.value = String(pct);
    vol.style.setProperty('--p', pct + '%');
    vol.classList.toggle('off', !S.ui.sound);
    vol.title = 'Volume ' + pct + '%' + (S.ui.sound ? '' : ' (sound is off)');
  }
  $('#t-idle').setAttribute('aria-pressed', String(S.ui.hideIdle));
  $('#t-alerts').setAttribute('aria-pressed', String(S.ui.alerts));
  for (const b of document.querySelectorAll('#t-view button')) b.setAttribute('aria-pressed', String(b.dataset.v === S.ui.view));
}
$('#t-sound').addEventListener('click', () => setSound(!S.ui.sound));
$('#t-alerts').addEventListener('click', () => { S.ui.alerts = !S.ui.alerts; saveUi(); syncToggles(); if (S.ui.alerts) Alerts.unlock(); });
$('#needs-btn').addEventListener('click', () => { const n = needers()[0]; if (n) jumpTo(n.key); });
if ($('#vol')) {
  $('#vol').addEventListener('input', e => setVolume(Number(e.target.value) / 100));
  $('#vol').addEventListener('wheel', e => { e.preventDefault(); setVolume(S.ui.volume + (e.deltaY < 0 ? 0.05 : -0.05)); }, { passive: false });
}
$('#t-idle').addEventListener('click', () => { S.ui.hideIdle = !S.ui.hideIdle; saveUi(); syncToggles(); scheduleTop(); tellSpace('onSnapshot'); });
for (const b of document.querySelectorAll('#t-view button')) {
  b.addEventListener('click', () => {
    if (b.dataset.v === 'focus') setView('focus', S.ui.focus);
    else if (b.dataset.v === 'space') setView('space');
    else if (b.dataset.v === 'programs') setView('programs');
    else if (b.dataset.v === 'history') setView('history');
    else setView('grid');
  });
}
$('#lb-close').addEventListener('click', closeLightbox);
$('#lb-open').addEventListener('click', () => lbAction('open'));
$('#lb-reveal').addEventListener('click', () => lbAction('reveal'));
$('#lightbox').addEventListener('click', e => { if (e.target === e.currentTarget) closeLightbox(); });
window.addEventListener('keydown', e => {
  if ((e.key === 'm' || e.key === 'M') && !e.ctrlKey && !e.altKey && !e.metaKey && !e.repeat
      && !/^(TEXTAREA|SELECT)$/.test(e.target.tagName || '') && !(e.target.tagName === 'INPUT' && e.target.type !== 'range')) {
    e.preventDefault(); setSound(!S.ui.sound); return;
  }
  if (e.key !== 'Escape') {
    if (!$('#lightbox').hidden && lbKey(e)) e.preventDefault();
    return;
  }
  if (!$('#lightbox').hidden) closeLightbox();
  else if (Alerts.isOpen()) Alerts.close();
  else if (History.detailOpen()) History.closeDetail();
  else if (S.ui.view === 'space') tellSpace('escape');
  else if (S.ui.view === 'focus') setView('grid');
});

function tickClock() {
  const d = new Date(), p = n => String(n).padStart(2, '0');
  setText($('#clock'), p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds()));
}

/* ================================================================== plan limits + spend */
function fmtTok(n) {
  n = Number(n) || 0;
  if (n >= 1e6) return (n / 1e6).toFixed(n % 1e6 === 0 ? 0 : 1) + 'M';
  if (n >= 1e3) return Math.round(n / 1e3) + 'k';
  return String(n);
}
function fmtReset(iso) {
  const t = Date.parse(iso || '');
  if (!t) return '';
  let s = Math.max(0, Math.round((t - Date.now()) / 1000));
  if (s <= 0) return 'resetting';
  const d = Math.floor(s / 86400); s -= d * 86400;
  const hh = Math.floor(s / 3600); s -= hh * 3600;
  const mm = Math.floor(s / 60);
  if (d > 0) {
    const when = new Date(t);
    return 'resets ' + when.toLocaleDateString(undefined, { weekday: 'short' }) + ' ' + when.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
  }
  return 'resets in ' + (hh ? hh + 'h ' : '') + mm + 'm';
}
// One meter per window Claude Code reports for this account. Ultra has only the weekly window;
// Pro and Max also report a 5-hour one; a gateway may report a spend limit. Nothing is assumed.
const PLAN_LABELS = { seven_day: 'Weekly', five_hour: '5-hour', spend_limit: 'Spend' };
const PLAN_ORDER = ['seven_day', 'five_hour', 'spend_limit'];
function planMeter(kind) {
  let el = document.getElementById('pm-' + kind);
  if (!el) {
    const label = PLAN_LABELS[kind] || kind.replace(/_/g, ' ');
    el = h('div', { class: 'pmeter', id: 'pm-' + kind },
      h('span', { class: 'plbl' }, label), h('span', { class: 'pbar' }, h('i')), h('b', { class: 'pval' }, '--'), h('small', { class: 'preset' }));
  }
  return el;
}
/* "resets 3:00 PM" today, "resets Fri 3:00 PM" on another day, in this PC's time */
function fmtResetAt(iso) {
  const t = Date.parse(iso || '');
  if (!t) return '';
  const d = new Date(t);
  const same = d.toDateString() === new Date().toDateString();
  return 'resets ' + (same ? '' : d.toLocaleDateString([], { weekday: 'short' }) + ' ') + fmtHM(t);
}
const LIMIT_WORD = { seven_day: 'Weekly limit', five_hour: '5-hour limit', spend_limit: 'Spend limit' };
const LIMIT_SHORT = { seven_day: 'Weekly', five_hour: '5-hour', spend_limit: 'Spend' };
const narrowMQ = window.matchMedia ? window.matchMedia('(max-width: 1040px)') : { matches: false };
if (narrowMQ.addEventListener) narrowMQ.addEventListener('change', () => renderPlan());
const chipEls = new Map();
function renderLimitChips(hot) {
  const box = $('#limit-chips');
  const keep = new Set(hot.map(x => x.w.kind));
  for (const [k, el] of chipEls) if (!keep.has(k)) { el.remove(); chipEls.delete(k); }
  for (const { w, pct, lvl } of hot) {
    let el = chipEls.get(w.kind);
    if (!el) {
      el = h('div', { class: 'limit-chip', role: 'status' }, h('span', { class: 'lc-bar' }, h('i')), h('span', { class: 'lc-t' }));
      chipEls.set(w.kind, el);
      box.append(el);
    }
    const shown = Math.round(pct);
    const reset = fmtResetAt(w.resetsAt);
    el.dataset.level = lvl;
    el.querySelector('.lc-bar i').style.width = pct + '%';
    setText(el.querySelector('.lc-t'), narrowMQ.matches
      ? (LIMIT_SHORT[w.kind] || w.kind.replace(/_/g, ' ')) + ' ' + shown + '%'
      : (LIMIT_WORD[w.kind] || w.kind.replace(/_/g, ' ')) + ' ' + shown + '%' + (reset ? ', ' + reset : ''));
    el.title = (LIMIT_WORD[w.kind] || w.kind) + ' ' + shown + '% used' + (reset ? ', ' + reset : '') + (lvl === 'high' ? '. Almost out.' : '. Getting close.');
  }
}
function renderPlan() {
  const p = S.plan, wins = ((p && p.windows) || []).slice()
    .sort((a, b) => ((PLAN_ORDER.indexOf(a.kind) + 1) || 99) - ((PLAN_ORDER.indexOf(b.kind) + 1) || 99));
  const box = $('#plan-meters');
  const want = wins.length ? wins.map(w => planMeter(w.kind)) : [planMeter('seven_day')];
  if (want.length !== box.children.length || want.some((el, i) => box.children[i] !== el)) box.replaceChildren(...want);
  if (!wins.length) {
    const el = want[0];
    el.querySelector('.pbar i').style.width = '0%';
    el.dataset.level = 'none';
    setText(el.querySelector('.pval'), '--');
    setText(el.querySelector('.preset'), 'waiting for a session to report');
  }
  const hot = [];
  for (const w of wins) {
    const el = planMeter(w.kind);
    const pct = Math.max(0, Math.min(100, Number(w.percentUsed) || 0));
    const lvl = levelOf(pct, w.level);
    el.querySelector('.pbar i').style.width = pct + '%';
    el.dataset.level = lvl;
    setText(el.querySelector('.pval'), (Math.round(pct * 10) / 10) + '%');
    setText(el.querySelector('.preset'), fmtReset(w.resetsAt));
    // a window that is close to its limit gets a chip of its own (it stands in for the meter)
    el.hidden = lvl !== 'ok';
    if (lvl !== 'ok') hot.push({ w, pct, lvl });
  }
  renderLimitChips(hot);
  const live = [...S.sessions.values()].filter(m => m.alive && m.usage && typeof m.usage.costUsd === 'number');
  const total = live.reduce((a, m) => a + m.usage.costUsd, 0);
  $('#plan-spend').hidden = !live.length;
  setText($('#spend-open'), live.length ? fmtMoney(total) : '');
  const sd = S.spend && typeof S.spend.todayUsd === 'number' ? S.spend : null;
  $('#spend-today').hidden = !sd;
  setText($('#spend-today-v'), sd ? fmtMoney(sd.todayUsd) : '');
  $('#plan').title = 'Your plan\'s usage limits, as Claude Code reports them'
    + (p && p.updatedAt ? '\nLast reading ' + new Date(p.updatedAt).toLocaleTimeString() : '\nNo reading yet: sessions report once they load the agent-theater-usage mod');
}
setInterval(() => {
  tickClock(); tickAgo();
  if (Date.now() % 30000 < 1000) renderPlan();
  // a state can change with time alone ("done" turns into "idle")
  for (const c of S.cards.values()) if (stateOf(c.m) !== c.lastState) { c.dirty(BIT.HEAD); scheduleTop(); }
  if (S.studio) {
    const busy = Date.now() - (S.studio.lastActivity || 0) < 20000;
    if (busy !== S.studio.busy) { S.studio.busy = busy; cardOf(S.studio).dirty(BIT.HEAD); scheduleTop(); }
  }
}, 1000);

/* ================================================================== programs view */
/* One card per program, from GET /api/apps (the app.card.json files). Each card is built once and then updated in
   place, so an opened "What it can do" list stays open. The list is read again every 3 seconds, but only while this
   view is showing. Start, Stop and Open are POSTs that carry the card id; the answer is a plain sentence. */
const Programs = (() => {
  const root = $('#programs');
  const ORDER = ['Video', 'Trading', 'Agents', 'Desk'];
  const KIND_TEXT = { server: 'Local server', window: 'Desktop app', file: 'Opens a file', tool: 'Command tool', plugin: 'Obsidian plugin' };
  const IDLE_TEXT = { file: 'Opens a file', tool: 'Runs when asked', plugin: 'Lives in Obsidian' };
  const POLL_MS = 3000;
  const BUSY_TEXT = { start: 'Starting...', stop: 'Stopping...', open: 'Opening...' };
  const cards = new Map();    // id -> { root, parts..., data }
  const working = new Map();  // id -> 'start' | 'stop' | 'open' while its request is out
  const notes = new Map();    // id -> { text, bad, until } the last answer, shown for a few seconds
  let timer = null, inflight = false, again = false, loaded = false, failed = false, stale = false, layoutSig = '', skipped = [];

  const button = (label, cls, what) => h('button', { class: 'pbtn' + (cls ? ' ' + cls : ''), type: 'button', onclick: () => act(what.id, what.kind) }, label);

  function build(app) {
    const c = { id: app.id, actSig: null };
    c.dot = h('span', { class: 'dot', 'aria-hidden': 'true' });
    c.name = h('div', { class: 'name' });
    c.kind = h('div', { class: 'sub' });
    c.state = h('span', { class: 'state' });
    c.port = h('span', { class: 'folder', title: 'The port this program listens on' });
    c.blurb = h('p', { class: 'blurb' });
    c.start = button('Start', 'primary', { id: app.id, kind: 'start' });
    c.stop = button('Stop', 'danger', { id: app.id, kind: 'stop' });
    c.open = button('Open', '', { id: app.id, kind: 'open' });
    c.btns = h('div', { class: 'pbtns' }, c.start, c.stop, c.open);
    c.note = h('div', { class: 'pnote', role: 'status' });
    c.list = h('ul');
    c.summary = h('summary');
    c.acts = h('details', { class: 'pacts' }, c.summary, c.list);
    if (app.kind === 'tool' || app.kind === 'plugin') c.acts.open = true;   // a tool is mostly its list of things to ask it
    c.root = h('article', { class: 'prog', 'data-id': app.id },
      h('header', { class: 'prog-head' }, c.dot, h('div', { class: 'titles' }, c.name, c.kind), c.state, c.port),
      c.blurb, c.btns, c.note, c.acts);
    c.root.style.setProperty('--h', hueOf(app.id));
    return c;
  }

  function stateWord(app) {
    if (app.self) return ['self', 'This window'];
    if (app.foreign) return ['taken', 'Port in use'];   // something else holds the port: this program is not the one running
    if (app.starting) return ['starting', 'Starting'];
    if (app.status === 'running') return ['running', 'Running'];
    if (app.status === 'stopped') return ['stopped', 'Stopped'];
    return ['na', IDLE_TEXT[app.kind] || 'Not a program'];
  }

  function paint(c) {
    const app = c.data, busy = working.get(app.id) || '';
    const [st, word] = stateWord(app);
    c.root.dataset.state = st;
    c.state.dataset.state = st;
    if (c.stateWord !== word) { c.stateWord = word; c.state.replaceChildren(h('i'), h('span', { text: word })); }
    c.state.title = st === 'running' ? 'Something is answering on its port' : st === 'starting' ? 'It was launched and is getting ready'
      : st === 'taken' ? 'Another program is using the port this one needs' : st === 'stopped' ? 'It is not running'
      : st === 'self' ? 'You are looking at it right now' : '';
    setText(c.name, app.name);
    setText(c.kind, KIND_TEXT[app.kind] || app.kind);
    setText(c.blurb, app.blurb);
    c.blurb.hidden = !app.blurb;
    c.port.hidden = !app.port;
    setText(c.port, app.port ? ':' + app.port : '');
    const taken = !!app.foreign;
    const running = app.status === 'running' && !taken;   // a port held by another program does not make this one running
    c.start.hidden = !(app.canStart && !running && !app.starting && !taken) || busy === 'stop';
    c.stop.hidden = !(app.canStop && (running || app.starting)) || busy === 'start';
    c.open.hidden = !app.canOpen;
    const lock = !!busy;
    for (const [b, what, label] of [[c.start, 'start', 'Start'], [c.stop, 'stop', 'Stop'], [c.open, 'open', app.openLabel || 'Open']]) {
      const mine = busy === what;
      b.classList.toggle('busy', mine);
      b.disabled = lock;
      setText(b, mine ? BUSY_TEXT[what] : label);
    }
    c.open.disabled = lock || (app.kind === 'server' && !running);
    c.open.title = app.kind === 'server' && !running ? (taken ? 'Another program is using its port' : 'Start it first')
      : app.kind === 'tool' || app.kind === 'plugin' ? 'Show its folder in Explorer' : '';
    c.start.title = 'Start ' + app.name;
    c.stop.title = 'Stop ' + app.name;
    c.btns.hidden = c.start.hidden && c.stop.hidden && c.open.hidden;
    const n = notes.get(app.id);
    const showNote = !!n && Date.now() < n.until;
    const held = taken ? 'Port ' + app.port + ' is in use by ' + app.foreign + ', and I cannot tell that it is ' + app.name + '. Close that program first.' : '';
    c.note.hidden = !showNote && !held;
    c.note.classList.toggle('bad', showNote && n.bad);
    c.note.classList.toggle('warn', !showNote && !!held);
    setText(c.note, showNote ? n.text : held);
    const acts = app.actions || [], sig = JSON.stringify(acts);
    c.acts.hidden = !acts.length;
    if (c.actSig !== sig) {
      c.actSig = sig;
      setText(c.summary, 'What it can do (' + acts.length + ')');
      c.list.replaceChildren(...acts.map(a => h('li', null, h('b', { text: a.name }), h('span', { text: a.how }))));
    }
  }

  function layout(apps) {
    const sig = apps.map(a => a.family + '/' + a.id).join('|') + '#' + skipped.length;
    if (sig === layoutSig) return;
    layoutSig = sig;
    const fams = [...ORDER, ...new Set(apps.map(a => a.family).filter(f => !ORDER.includes(f)))];
    const out = [];
    for (const fam of fams) {
      const list = apps.filter(a => a.family === fam);
      if (list.length) out.push(h('section', { class: 'pfam' }, h('h2', { class: 'pfam-h', text: fam }), h('div', { class: 'pgrid' }, list.map(a => cards.get(a.id).root))));
    }
    if (!apps.length) {
      out.push(h('div', { class: 'pempty' }, h('b', { text: 'No programs yet' }), h('span', { text: 'Put an app.card.json file in a program folder and it shows up here.' })));
    }
    if (skipped.length) {
      out.push(h('div', { class: 'pskip' }, h('b', { text: (skipped.length === 1 ? '1 card' : skipped.length + ' cards') + ' could not be read' }),
        skipped.map(s => h('div', { class: 'mono', text: s.path + ': ' + s.reason }))));
    }
    root.replaceChildren(...out);
  }

  function showMessage(title, sub) {
    layoutSig = '';
    root.replaceChildren(h('div', { class: 'pempty' }, h('b', { text: title }), h('span', { text: sub })));
  }

  function apply(d) {
    const apps = d.apps || [];
    skipped = d.skipped || [];
    const keep = new Set(apps.map(a => a.id));
    for (const id of [...cards.keys()]) if (!keep.has(id)) { cards.delete(id); working.delete(id); notes.delete(id); layoutSig = ''; }
    for (const a of apps) {
      let c = cards.get(a.id);
      if (!c) { c = build(a); cards.set(a.id, c); layoutSig = ''; }
      c.data = a;
      paint(c);
    }
    layout(apps);
    loaded = true; failed = false;
  }

  async function refresh() {
    if (inflight) { again = true; return; }
    inflight = true;
    try {
      const r = await fetch('/api/apps', { cache: 'no-store' });
      stale = r.status === 404;   // a Theater started before this view existed has no such route
      const d = await r.json();
      if (!d || !d.ok) throw new Error('bad answer');
      apply(d);
    } catch (e) {
      failed = true;
      if (!loaded) {
        if (stale) showMessage('Restart Agent Theater once', 'This window was started before the Programs view existed. Close it and open Agent Theater again.');
        else showMessage('Could not read the program list', 'The Theater server did not answer. It will try again.');
      }
    } finally {
      inflight = false;
      if (again) { again = false; refresh(); }
    }
  }

  async function act(id, what) {
    const c = cards.get(id);
    if (!c || working.has(id)) return;
    working.set(id, what);
    notes.delete(id);
    paint(c);
    let note;
    try {
      const r = await fetch('/api/apps/' + what, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id }) });
      const d = await r.json().catch(() => null);
      note = d && d.ok ? { text: d.message || 'Done.', bad: false } : { text: (d && d.error) || 'That did not work.', bad: true };
    } catch (e) {
      note = { text: 'I could not reach the Theater server.', bad: true };
    }
    working.delete(id);
    notes.set(id, { ...note, until: Date.now() + (note.bad ? 15000 : 5000) });
    await refresh();
    if (cards.get(id)) paint(cards.get(id));
    setTimeout(() => { const k = cards.get(id); if (k && !working.has(id)) paint(k); }, (note.bad ? 15000 : 5000) + 100);
  }

  function onView(view) {
    if (view === 'programs') {
      if (!loaded && !failed) showMessage('Looking for programs...', 'Reading the program cards.');
      if (!timer) { refresh(); timer = setInterval(() => { if (!document.hidden) refresh(); }, POLL_MS); }
    } else if (timer) {
      clearInterval(timer);
      timer = null;
    }
  }
  document.addEventListener('visibilitychange', () => { if (timer && !document.hidden) refresh(); });
  return { onView, refresh, cards };
})();

/* ================================================================== alerts
   The server decides when something is worth an alert (a session needs you, finished, or a limit is close) and sends an
   `alert` event. Here each new one gets a short chime (WebAudio, no files), a toast in the window, and a line in the bell
   list. Alerts that are already in the snapshot at load are listed but never chime or toast. Everything is optional. */
const Alerts = (() => {
  const btn = $('#bell'), pop = $('#bell-pop'), dot = $('#bell-dot'), list = $('#bp-list'), toasts = $('#toasts'), sub = $('#bp-sub');
  $('#bell-ic').append(icon('bell', 'ico'));
  const KIND_ICON = { needs: 'bell', done: 'check', plan: 'gauge' };
  const MAX_TOASTS = 4, TOAST_MS = 6000;
  const chimes = [];        // what was played, newest last (the headless check reads this)
  let ctx = null, listSig = '';
  // a short note: a soft attack and a smooth fade, so it never clicks
  function note(c, t, freq, dur, vol, type) {
    const o = c.createOscillator(), g = c.createGain();
    o.type = type || 'sine'; o.frequency.value = freq;
    g.gain.setValueAtTime(0.0001, t);
    g.gain.exponentialRampToValueAtTime(Math.max(0.0002, vol), t + 0.018);
    g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
    o.connect(g); g.connect(c.destination);
    o.start(t); o.stop(t + dur + 0.05);
  }
  // needs: a clear rising pair. done: one soft note. plan: a low double note.
  const TUNES = {
    needs: [[659.25, 0, 0.24, 1, 'sine'], [987.77, 0.17, 0.42, 1, 'sine']],
    done: [[783.99, 0, 0.55, 0.7, 'sine']],
    plan: [[196, 0, 0.24, 1, 'triangle'], [196, 0.3, 0.34, 1, 'triangle']],
  };
  function audio() {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return null;
    if (!ctx) { try { ctx = new AC(); } catch (e) { return null; } }
    if (ctx.state === 'suspended') { const p = ctx.resume(); if (p && p.catch) p.catch(() => {}); }
    return ctx;
  }
  function chime(kind) {
    if (!S.ui.alerts || S.ui.volume <= 0) return false;
    const tune = TUNES[kind] || TUNES.needs;
    chimes.push({ kind, at: Date.now(), vol: +S.ui.volume.toFixed(2) });
    if (chimes.length > 50) chimes.shift();
    const c = audio();
    if (!c) return true;
    const t0 = c.currentTime + 0.03, base = 0.22 * S.ui.volume;
    try { for (const [f, dt, dur, k, type] of tune) note(c, t0 + dt, f, dur, base * k, type); } catch (e) { noteError('chime: ' + e); }
    return true;
  }
  const unread = () => S.alerts.filter(a => (a.ts || 0) > S.ui.alertsRead).length;
  const isOpen = () => !pop.hidden;

  function jump(a) {
    close();
    if (!a || a.kind === 'plan') return;
    const m = [...S.sessions.values()].find(x => (a.key && x.key === a.key) || (a.sessionId && x.sessionId === a.sessionId));
    if (m && S.cards.has(m.key)) jumpTo(m.key);
    else History.openSession(a.sessionId || a.key);   // the session is gone: its record is in History
  }
  function iconOf(a) { return icon(KIND_ICON[a.kind] || 'bell', 'ico'); }

  function render() {
    const n = unread();
    dot.hidden = n === 0;
    btn.dataset.unread = String(n);
    btn.title = n ? n + ' new alert' + (n === 1 ? '' : 's') : 'Alerts: when a session needs you or finishes';
    setText(sub, S.alerts.length ? 'last ' + S.alerts.length : '');
    if (!isOpen()) { listSig = ''; return; }
    const items = S.alerts.slice().reverse();
    const sig = items.map(a => a.id).join(',');
    if (sig === listSig) return;
    listSig = sig;
    if (!items.length) {
      list.replaceChildren(h('div', { class: 'bp-empty' }, h('b', null, 'No alerts yet'), h('span', null, 'You will see a line here when a session needs you, finishes, or a limit gets close.')));
      return;
    }
    list.replaceChildren(...items.map(a => h('button', { class: 'al k-' + a.kind, type: 'button', 'data-id': a.id, onclick: () => jump(a) },
      iconOf(a),
      h('span', { class: 'al-t' }, h('b', { text: a.title || 'Agent Theater' }), h('span', { text: a.text || '' })),
      h('span', { class: 'ago', 'data-ts': a.ts || Date.now(), text: fmtAgo(Date.now() - (a.ts || Date.now())) }))));
  }
  function open() {
    pop.hidden = false; btn.setAttribute('aria-expanded', 'true');
    listSig = '';
    S.ui.alertsRead = Math.max(Date.now(), ...S.alerts.map(a => a.ts || 0));
    saveUi(); render();
  }
  function close() {
    if (pop.hidden) return;
    pop.hidden = true; btn.setAttribute('aria-expanded', 'false');
  }
  btn.addEventListener('click', () => { audio(); if (isOpen()) close(); else open(); });
  document.addEventListener('pointerdown', e => { if (isOpen() && !e.target.closest('#bellbox')) close(); });
  // a browser lets sound start only after you touch the page once: do the one-time setup then
  window.addEventListener('pointerdown', () => audio(), { once: true });
  window.addEventListener('keydown', () => audio(), { once: true });

  function dismiss(el) {
    if (!el || el._gone) return;
    el._gone = true; clearTimeout(el._t);
    el.classList.add('out');
    setTimeout(() => el.remove(), 260);
  }
  function toast(a) {
    const el = h('div', { class: 'toast k-' + a.kind, role: 'button', tabindex: '0', title: 'Click to go there' },
      iconOf(a),
      h('span', { class: 'al-t' }, h('b', { text: a.title || 'Agent Theater' }), h('span', { text: a.text || '' })),
      h('button', { class: 'tx', type: 'button', 'aria-label': 'Dismiss', onclick: e => { e.stopPropagation(); dismiss(el); } }, icon('close', 'ico')));
    el.addEventListener('click', () => { dismiss(el); jump(a); });
    el.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); dismiss(el); jump(a); } });
    toasts.append(el);
    for (let live = [...toasts.children].filter(x => !x._gone); live.length > MAX_TOASTS; live.shift()) dismiss(live[0]);
    el._t = setTimeout(() => dismiss(el), TOAST_MS);
  }

  function norm(a) {
    if (!a || typeof a !== 'object') return null;
    if (!a.id) a.id = [a.kind, a.key, a.ts].join('-');
    return a;
  }
  const api = {
    chimes, chime, isOpen, close, open,
    unlock() { audio(); },
    // the snapshot: these already happened, so they are listed and never chime or toast
    load(list0) {
      if (!Array.isArray(list0)) { render(); return; }
      for (const a of list0) { if (norm(a) && !S.alertIds.has(a.id)) { S.alertIds.add(a.id); S.alerts.push(a); } }
      S.alerts.sort((x, y) => (x.ts || 0) - (y.ts || 0));
      if (S.alerts.length > 30) S.alerts.splice(0, S.alerts.length - 30);
      listSig = ''; render();
    },
    // one new alert from the live stream
    add(a, live) {
      if (!norm(a) || S.alertIds.has(a.id)) return;
      S.alertIds.add(a.id);
      S.alerts.push(a);
      if (S.alerts.length > 30) S.alerts.shift();
      if (isOpen()) S.ui.alertsRead = Math.max(S.ui.alertsRead, a.ts || Date.now());
      listSig = ''; render();
      if (!live) return;
      chime(a.kind);
      toast(a);
      btn.classList.remove('ring'); void btn.offsetWidth; btn.classList.add('ring');
    },
  };
  return api;
})();

/* ================================================================== history view
   Past sessions from GET /api/history?q=&day=, newest day first, with a search box and a detail panel (the whole
   feed and every picture) from GET /api/history/item?id=. A 404 (an older server) is a plain message, not an error. */
const History = (() => {
  const listEl = $('#hist-list'), qEl = $('#hist-q'), clr = $('#hist-clear'), cnt = $('#hist-count');
  const det = $('#hist-detail'), dTitle = $('#hd-title'), dSub = $('#hd-sub'), dBody = $('#hd-body'), dLive = $('#hd-live');
  $('#hist-ic').append(icon('search', 'ico'));
  clr.append(icon('close', 'ico'));
  $('#hd-close').append(icon('close', 'ico'));
  const POLL_MS = 15000, DEBOUNCE = 250, EVENT_CAP = 300, MEDIA_CAP = 160;
  let q = '', deb = 0, poll = 0, inflight = false, again = false, sig = '', loaded = false, missing = false, failed = false;
  let detailId = null, detailSeq = 0, detailLive = null;

  const dayKey = d => d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
  function dayLabel(day) {
    const [y, mo, da] = String(day).split('-').map(Number);
    if (!y) return String(day || 'Earlier');
    const d = new Date(y, mo - 1, da), now = new Date();
    const yest = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
    if (dayKey(d) === dayKey(now)) return 'Today';
    if (dayKey(d) === dayKey(yest)) return 'Yesterday';
    return d.toLocaleDateString([], { weekday: 'short' }) + ' ' + d.toLocaleDateString([], { month: 'short' }) + ' ' + d.getDate() + (y !== now.getFullYear() ? ' ' + y : '');
  }
  function mark(text, term) {
    text = String(text == null ? '' : text);
    if (!term) return [text];
    const out = [], low = text.toLowerCase(), t = term.toLowerCase();
    let i = 0, j;
    while ((j = low.indexOf(t, i)) >= 0) { out.push(text.slice(i, j), h('mark', { text: text.slice(j, j + t.length) })); i = j + t.length; }
    out.push(text.slice(i));
    return out;
  }
  const sessionOf = id => [...S.sessions.values()].find(m => m.sessionId === id);
  function goLive(id) {
    const m = sessionOf(id);
    if (!m) return;
    closeDetail();
    jumpTo(m.key);
  }
  function span(t) { const [a, b] = t; return fmtHM(a) + (b ? ' to ' + fmtHM(b) : ''); }
  function facts(s) {
    const out = [];
    const end = s.live ? Date.now() : (s.endedAt || s.lastActivity);
    if (s.startedAt) out.push(h('span', { class: 'hf time', text: span([s.startedAt, s.live ? 0 : end]) + (end > s.startedAt ? '  (' + fmtDur(end - s.startedAt) + ')' : '') }));
    if (typeof s.costUsd === 'number') out.push(h('span', { class: 'hf money', text: fmtMoney(s.costUsd) }));
    const n = (c, w, ws) => c + ' ' + (c === 1 ? w : (ws || w + 's'));
    out.push(h('span', { class: 'hf cnt', text: [n(s.eventCount || 0, 'event'), n(s.mediaCount || 0, 'media', 'media'), n(s.helperCount || 0, 'helper')].join(' · ') }));
    return out;
  }
  function previews(items) {
    const box = h('div', { class: 'hprev' });
    for (const it of (items || []).slice(0, 4)) {
      const b = h('button', { class: 'thumb hth', type: 'button', title: it.name || '',
        onclick: e => { e.stopPropagation(); openLightbox(it, items); } });
      b.append(...thumbInner(it));
      box.append(b);
    }
    return box;
  }
  function row(s, term) {
    const title = s.title || s.name || 'Untitled session';
    const el = h('article', { class: 'hrow' + (s.live ? ' live' : ''), 'data-id': s.id, tabindex: '0', role: 'button', title: 'Open the full record',
      onclick: () => openDetail(s.id),
      onkeydown: e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openDetail(s.id); } } },
      h('div', { class: 'hmain' },
        h('div', { class: 'hline1' },
          h('span', { class: 'htitle' }, ...mark(title, term)),
          s.live ? h('button', { class: 'hlive', type: 'button', title: 'This session is open now. Go to its card',
            onclick: e => { e.stopPropagation(); goLive(s.id); } }, h('i'), 'LIVE') : null,
          s.name && s.name !== title ? h('span', { class: 'hname' }, ...mark(s.name, term)) : null),
        h('div', { class: 'hline2' }, ...facts(s)),
        s.lastSaid ? h('div', { class: 'hsaid', title: s.lastSaid }, s.lastSaid) : null,
        term && s.hit ? h('div', { class: 'hhit' }, icon('search', 'ico'), h('span', null, ...mark(s.hit, term))) : null),
      previews(s.preview));
    return el;
  }
  function empty(title, subText) {
    sig = '';
    listEl.replaceChildren(h('div', { class: 'hempty' }, h('b', { text: title }), h('span', { text: subText })));
  }
  function render(d) {
    const days = Array.isArray(d.days) ? d.days : [];
    const n = days.reduce((a, x) => a + ((x.sessions || []).length), 0);
    const total = typeof d.total === 'number' ? d.total : n;
    setText(cnt, q ? n + (n === 1 ? ' match' : ' matches') : (total ? total + (total === 1 ? ' session saved' : ' sessions saved') : ''));
    const s2 = JSON.stringify([q, days, dayKey(new Date())]);
    if (s2 === sig) return;
    if (!n) {
      if (q) empty('Nothing matches "' + q + '"', 'Try fewer words, or part of a file name.');
      else empty('No past sessions yet', 'A session is saved here once it has done something. Come back after your next one.');
      return;
    }
    sig = s2;
    const keep = listEl.scrollTop;
    listEl.replaceChildren(...days.map(day => h('section', { class: 'hday', 'data-day': day.day },
      h('h2', { class: 'hday-h' }, h('span', { text: dayLabel(day.day) }),
        typeof day.spendUsd === 'number' ? h('span', { class: 'hday-s', title: 'Spent on this day, at API prices', text: fmtMoney(day.spendUsd) }) : null),
      ...(day.sessions || []).map(s => row(s, q)))));
    listEl.scrollTop = keep;
  }
  async function load() {
    if (inflight) { again = true; return; }
    inflight = true;
    const asked = q;
    try {
      const r = await fetch('/api/history?q=' + encodeURIComponent(asked) + '&day=', { cache: 'no-store' });
      if (r.status === 404) { missing = true; if (!loaded) { setText(cnt, ''); empty('History is not available yet', 'Close Agent Theater and open it again to turn it on.'); } return; }
      const d = await r.json();
      if (!d || typeof d !== 'object') throw new Error('bad answer');
      missing = false; failed = false; loaded = true;
      if (d.spendToday && typeof d.spendToday.todayUsd === 'number') { S.spend = d.spendToday; renderPlan(); }
      if (asked !== q) again = true; else render(d);
    } catch (e) {
      failed = true;
      if (!loaded) { setText(cnt, ''); empty('Could not read History', 'The Theater server did not answer. It will try again.'); }
    } finally {
      inflight = false;
      if (again) { again = false; load(); }
    }
  }

  /* ---- the detail panel ---- */
  const detailOpen = () => !det.hidden;
  function closeDetail() { detailId = null; detailSeq++; det.hidden = true; dBody.replaceChildren(); }
  function section(title, kids, extra) {
    return h('section', { class: 'hd-sec' }, h('h3', null, title, extra ? h('small', { text: extra }) : null), kids);
  }
  function fill(d) {
    const title = d.title || d.name || 'Untitled session';
    setText(dTitle, title);
    setText(dSub, [d.name && d.name !== title ? d.name : '', d.cwd || ''].filter(Boolean).join('   '));
    dSub.title = d.cwd || '';
    detailLive = d.live ? d.id : null;
    dLive.hidden = !(d.live && sessionOf(d.id));
    const evs = (d.events || []).slice().sort((a, b) => b.ts - a.ts);
    const media = (d.media || []);
    const parts = [h('div', { class: 'hd-facts' }, ...facts(Object.assign({}, d, { eventCount: d.eventCount != null ? d.eventCount : evs.length, mediaCount: d.mediaCount != null ? d.mediaCount : media.length })))];
    if (d.lastSaid) parts.push(h('p', { class: 'hd-said', text: d.lastSaid }));
    if (media.length) {
      const cells = media.slice(-MEDIA_CAP).reverse().map(it => {
        const b = h('button', { class: 'thumb hm', type: 'button', title: (it.name || '') + '\n' + (it.path || ''), onclick: () => openLightbox(it, media) });
        b.append(...thumbInner(it));
        return h('div', { class: 'hm-cell' }, b, h('span', { class: 'hm-n', text: it.name || '' }));
      });
      parts.push(section('Pictures, video and audio', h('div', { class: 'hm-grid' }, cells), String(media.length)));
    } else parts.push(section('Pictures, video and audio', h('p', { class: 'hd-none', text: 'This session did not show or make any media.' })));
    const hel = d.helpers || [];
    if (hel.length) parts.push(section('Helpers', h('div', { class: 'hd-helpers' }, hel.map(x => h('span', { class: 'hd-h', title: x.agentType || '' }, x.description || 'helper', x.model ? h('small', { text: shortModel(x.model) }) : null))), String(hel.length)));
    parts.push(section('What happened', evs.length ? h('ul', { class: 'hd-feed' }, evs.slice(0, EVENT_CAP).map(ev =>
      h('li', { class: 'hev k-' + (ev.kind || 'other'), title: ev.tool ? ev.tool + (ev.detail ? ': ' + ev.detail : '') : ev.label },
        icon(ev.family || (ev.kind === 'say' ? 'say' : ev.kind === 'prompt' ? 'prompt' : 'other')),
        h('span', { class: 'lb', text: ev.label }), h('span', { class: 'tm', text: fmtHM(ev.ts) })))) : h('p', { class: 'hd-none', text: 'Nothing was recorded.' }),
      evs.length > EVENT_CAP ? 'newest ' + EVENT_CAP + ' of ' + evs.length : String(evs.length)));
    dBody.replaceChildren(...parts);
    dBody.scrollTop = 0;
  }
  async function openDetail(id) {
    if (!id) return;
    detailId = id; const my = ++detailSeq;
    det.hidden = false;
    setText(dTitle, 'Opening...'); setText(dSub, ''); dLive.hidden = true;
    dBody.replaceChildren(h('div', { class: 'hd-msg' }, 'Reading this session...'));
    try {
      const r = await fetch('/api/history/item?id=' + encodeURIComponent(id), { cache: 'no-store' });
      if (my !== detailSeq) return;
      if (!r.ok) throw new Error('status ' + r.status);
      const d = await r.json();
      if (my !== detailSeq) return;
      fill(d);
    } catch (e) {
      if (my !== detailSeq) return;
      setText(dTitle, 'Could not open this session');
      dBody.replaceChildren(h('div', { class: 'hd-msg' }, h('b', null, 'It may have been cleaned up.'), h('span', null, 'Close this and pick another one.')));
    }
  }

  $('#hd-close').addEventListener('click', closeDetail);
  $('#hd-scrim').addEventListener('click', closeDetail);
  dLive.addEventListener('click', () => { if (detailLive) goLive(detailLive); });
  qEl.addEventListener('input', () => {
    clr.hidden = !qEl.value;
    clearTimeout(deb);
    deb = setTimeout(() => { q = qEl.value.trim(); sig = ''; load(); }, DEBOUNCE);
  });
  qEl.addEventListener('keydown', e => { if (e.key === 'Escape' && qEl.value) { e.stopPropagation(); clr.click(); } });
  clr.addEventListener('click', () => { qEl.value = ''; clr.hidden = true; clearTimeout(deb); q = ''; sig = ''; load(); qEl.focus(); });

  // the top bar's "Today $" number also comes from here, so ask now and then even when History is not showing
  let spendOff = false;
  async function spend() {
    if (spendOff) return;
    try {
      const r = await fetch('/api/history?limit=1', { cache: 'no-store' });
      if (r.status === 404) { spendOff = true; return; }
      const d = await r.json();
      if (d && d.spendToday && typeof d.spendToday.todayUsd === 'number') { S.spend = d.spendToday; renderPlan(); }
    } catch (e) { /* the server may be busy: next time */ }
  }
  setInterval(() => { if (!document.hidden) spend(); }, 60000);

  return {
    spend, load,
    _reset() { loaded = false; failed = false; missing = false; sig = ''; },   // for the headless check
    detailOpen, closeDetail, openDetail,
    get missing() { return missing; },
    openSession(id) { setView('history'); openDetail(id); },
    onView(view) {
      if (view === 'history') {
        if (!loaded && !failed && !missing) empty('Looking through History...', 'Reading the saved sessions.');
        load();
        if (!poll) poll = setInterval(() => { if (!document.hidden) load(); }, POLL_MS);
      } else {
        if (poll) { clearInterval(poll); poll = 0; }
        closeDetail();
      }
    },
  };
})();

/* ================================================================== go */
document.body.dataset.view = S.ui.view === 'focus' ? 'grid' : S.ui.view;   // focus is applied once cards exist
tickClock();
syncToggles();
Programs.onView(S.ui.view);
History.onView(S.ui.view);
History.spend();
connect();
resync();
window.AT = { S, h, $, setText, icon, glyphSvg, hashStr, stateOf, STATE_TEXT, NEED_WORD, NEED_ICON, fmtAgo, fmtWait, fmtMoney, fmtDur, fmtHM, hueOf: sessionHue, shortModel, levelOf, lastOf, basename, viewOf, isIdleHidden, openLightbox, setView, noteError };   // what space.js uses
window.__theater = { S, apply, resync, AudioHub, Voice, Hearing, setSound, setVolume, Programs, Alerts, History, jumpTo, LB, FL, ZM, CMP };   // handles for the headless check and for poking around in F12
})();
