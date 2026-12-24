/* Agent Theater, Space view: every agent in one open space.
   You (left) -> sessions -> their helpers -> the project folders they work in, joined by cables. Every live action runs
   down a cable as a light. The timeline at the bottom rewinds all of it. Nodes are DOM (crisp text, real pictures and
   video) inside one transformed layer; cables, lights, stars and glow are one canvas behind them.
   Data: the live state app.js already keeps (window.AT.S) plus GET /api/tape for the past. */
(() => {
'use strict';
const AT = window.AT;
if (!AT) return;
const { S, h, $, setText, icon, stateOf, STATE_TEXT, NEED_WORD, NEED_ICON, fmtAgo, fmtWait, fmtMoney, fmtDur, fmtHM, hueOf, shortModel, levelOf, lastOf, basename, isIdleHidden, noteError } = AT;

const root = $('#space'), cv = $('#sp-canvas'), g = cv.getContext('2d'), world = $('#sp-world');
const dock = $('#sp-dock'), lanesCv = $('#sp-lanes'), lg = lanesCv.getContext('2d'), tip = $('#sp-tip');
const panel = $('#sp-panel'), panelBody = $('#sp-panel-body'), mapCv = $('#sp-map'), mg = mapCv.getContext('2d');
const findBox = $('#sp-find'), findQ = $('#sp-find-q'), findList = $('#sp-find-list'), cap = $('#sp-caption');

const FAM = { terminal: '#7ee0a8', file: '#7db2ff', search: '#b79bff', web: '#5fd6ea', image: '#ffc25c', helper: '#ff8fc2', mcp: '#d7a6ff', skill: '#ffe07a', other: '#a9a9bd', say: '#f4f4fa', prompt: '#ffcf6b' };
const FAM_WORD = { terminal: 'Commands', file: 'Files', search: 'Searches', web: 'Web', image: 'Pictures', helper: 'Helpers', mcp: 'Connected tools', skill: 'Skills', other: 'Other' };
const famColor = f => FAM[f] || FAM.other;
const MIN = 60000, HOUR = 60 * MIN;
const WORK_WINDOW = 75000;         // in a rewind: an action this recent means "working"
const PLACE_WINDOW = HOUR;         // a place stays on the map this long after the last action there
const CLASH_WINDOW = 30 * MIN;
/* plain words: "cd C:/a/b && npm test" reads "npm test", a long path reads as its last part, a model as its name */
function plain(s) {
  s = String(s || '').replace(/^\s*(?:cd|Set-Location)\s+(?:"([^"]*)"?|(\S+))\s*(?:&&|;)?\s*/, (_, a, b) => { rest = basename(a || b); return ''; }) || 'Working in ' + rest;
  return s.replace(/"?(?:[A-Za-z]:|~)?(?:[\\/][^\\/"'\s]+){3,}"?/g, m => /^https?|^\/\//.test(m) ? m : basename(m.replace(/"/g, '')));
}
let rest = '';
/* a command that came without a description is raw code: say what kind of work it is instead */
const RAW = [[/\bffmpeg|ffprobe\b/, 'Working on video or sound'], [/\bgit\b/, 'Using git'], [/\b(node|python[\d.]*|pythonw|py|pwsh|bash)\b|\.(mjs|py|js)\b/, 'Running a script'], [/\b(npm|npx|pip)\b/, 'Running a package tool'], [/\b(grep|rg|find)\b/, 'Searching files'], [/\b(cat|sed|head|tail|ls|wc)\b/, 'Looking at files'], [/\b(sleep|timeout|until|while)\b/, 'Waiting for something']];
function doText(e) {
  const l = e.label || '';
  if (e.family === 'terminal' && e.kind === 'tool' && !/^[A-Z][a-z]/.test(l)) { const r = RAW.find(x => x[0].test(l)); return r ? r[1] : 'Running a command'; }
  return e.kind === 'tool' ? plain(l) : l;      // what an agent says is shown exactly as it said it
}
const modelName = m => { const s = shortModel(m); const q = /^([a-z]+)-(\d+)(?:-(\d+))?/.exec(s); return q ? q[1][0].toUpperCase() + q[1].slice(1) + ' ' + q[2] + (q[3] ? '.' + q[3] : '') : s ? s[0].toUpperCase() + s.slice(1) : ''; };
const clamp = (v, a, b) => v < a ? a : v > b ? b : v;
const calm = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

/* ================================================================== saved choices */
const P = { layout: 'flow', map: 'flow', pos: {}, span: 2 * HOUR, speed: 60, dock: true };
try {
  const o = JSON.parse(localStorage.getItem('theater.space') || '{}');
  if (['flow', 'around', 'wall'].includes(o.layout)) P.layout = o.layout;
  if (o.map === 'around') P.map = 'around';
  if (o.pos && typeof o.pos === 'object') P.pos = o.pos;
  if ([30 * MIN, 2 * HOUR, 8 * HOUR].includes(o.span)) P.span = o.span;
  if ([10, 60, 300].includes(o.speed)) P.speed = o.speed;
  if (typeof o.dock === 'boolean') P.dock = o.dock;
} catch (e) { /* defaults */ }
function save() {
  const keys = Object.keys(P.pos);
  if (keys.length > 300) for (const k of keys.slice(0, keys.length - 300)) delete P.pos[k];
  try { localStorage.setItem('theater.space', JSON.stringify(P)); } catch (e) { /* storage off */ }
}

/* ================================================================== the tape (what everyone did, with places) */
const T = { by: new Map(), owners: {}, ends: {}, used: new Map(), loaded: false, busy: false, again: false, first: 0 };
function lane(o) { let b = T.by.get(o); if (!b) T.by.set(o, b = { ev: [], md: [] }); return b; }
function insert(arr, x) { let i = arr.length; while (i && arr[i - 1].ts > x.ts) i--; arr.splice(i, 0, x); if (arr.length > 6000) arr.shift(); }
async function loadTape() {
  if (T.busy) { T.again = true; return; }
  T.busy = true;
  try {
    const d = await (await fetch('/api/tape', { cache: 'no-store' })).json();
    const by = new Map();
    const put = (k, x) => { let b = by.get(x.o); if (!b) by.set(x.o, b = { ev: [], md: [] }); b[k].push(x); };
    for (const e of d.events || []) put('ev', e);
    for (const m of d.media || []) put('md', m);
    for (const [o, b] of T.by) {     // anything that arrived over the live stream while this was loading
      const nb = by.get(o); if (!nb) continue;
      const le = nb.ev.length ? nb.ev[nb.ev.length - 1].ts : 0;
      for (const e of b.ev) if (e.ts > le) nb.ev.push(e);
      const back = new Map(b.ev.slice(-40).filter(e => e.c && e.end).map(e => [e.c, e]));
      for (const e of nb.ev.slice(-40)) { const r = e.c && !e.end && back.get(e.c); if (r) { e.end = r.end; if (r.x) e.x = r.x; } }
    }
    for (const [o, l] of Object.entries(T.ends)) for (const x of l) { const n = (d.ends || (d.ends = {}))[o] || (d.ends[o] = []); if (x > (n[n.length - 1] || 0)) n.push(x); }
    T.ends = d.ends || {}; T.used = new Map(Object.entries(d.used || {})); T.runs = new Map(Object.entries(d.runs || {}));
    T.by = by; T.owners = d.owners || {}; T.loaded = true;
    T.first = Math.min(Date.now(), ...[...by.values()].map(b => b.ev.length ? b.ev[0].ts : Infinity));
    touch(); laneDirty = true;
  } catch (e) { setTimeout(() => { if (active()) loadTape(); }, 4000); }
  T.busy = false;
  if (T.again) { T.again = false; loadTape(); }
}
/* index of the last item at or before t, or -1 */
function at(arr, t) { let a = 0, b = arr.length; while (a < b) { const m = (a + b) >> 1; if (arr[m].ts <= t) a = m + 1; else b = m; } return a - 1; }

/* ---- what an agent has used, in dollars at API prices: all of it up to t, and only the last 8 hours before t */
const DAY = 8 * HOUR;
function usedAt(o, t) { const l = T.used.get(o); if (!l) return 0; let a = 0, b = l.length; while (a < b) { const m = (a + b) >> 1; if (l[m][0] <= t) a = m + 1; else b = m; } return a ? l[a - 1][1] : 0; }
const usedLately = (o, t) => Math.max(0, usedAt(o, t) - usedAt(o, t - DAY));
const kidsOf = key => [...T.used.keys()].filter(o => o.startsWith('h' + key + ':'));
/* ---- the clocks: when it was given the job it is on, and since when its newest step has been running (0: no step is open) */
function jobAt(o, t) {
  const l = (T.runs && T.runs.get(o)) || []; let s = 0;
  for (let i = l.length - 1; i >= 0; i--) if (l[i] <= t) { s = l[i]; break; }
  const b = o[0] === 's' && T.by.get(o);      // your newest message counts at once, before the server has read the file
  if (b) for (let i = at(b.ev, t); i >= 0 && b.ev[i].ts > s; i--) if (b.ev[i].kind === 'prompt') return b.ev[i].ts;
  return s;
}
function stepAt(o, t) { const b = T.by.get(o), e = b && b.ev[at(b.ev, t)]; return e && e.kind === 'tool' && e.c && !(e.end && e.end <= t) ? e.ts : 0; }
const span = ms => ms < 60000 ? Math.max(1, Math.floor(ms / 1000)) + 's' : fmtDur(Math.floor(ms / 60000) * 60000);
const usd = v => v >= 100 ? '$' + Math.round(v).toLocaleString('en-US') : v >= .01 ? fmtMoney(v) : '';

/* ================================================================== time: live, or a moment in the past */
const R = { t: null, play: false };
const Wall = window.AgentWall, onWall = () => P.layout === 'wall';
const now = () => Date.now();
const clockT = () => R.t == null ? now() : R.t;

/* ================================================================== the model: what is on the map at a moment */
const doing = e => e.kind === 'tool' || e.kind === 'prompt';
const oS = key => 's' + key, oH = (key, hid) => 'h' + key + ':' + hid;

function liveOwners() {
  const out = [];
  for (const m of [...S.sessions.values()].sort((a, b) => (a.startedAt || 0) - (b.startedAt || 0))) {
    if (isIdleHidden(m)) continue;
    const st = stateOf(m), id = oS(m.key);
    const node = {
      id, type: 'session', pid: 's:' + (m.sessionId || m.key), key: m.key, title: m.title || m.name || 'Session', hue: m.hue, state: st, parent: 'you', on: !!m.busy && st !== 'needs',
      act: lastOf(m.events, doing), say: lastOf(m.events, e => e.kind === 'say'), media: m.media, usage: m.usage, needs: m.needs,
      last: m.lastActivity, big: st !== 'idle' && st !== 'ended', model: (m.usage && m.usage.model) || '', idleSince: m.idleSince, events: m.events,
    };
    out.push(node);
    for (const hp of m.helpers.values()) {
      const fresh = now() - (hp.lastActivity || 0) < 4 * MIN;
      out.push({
        id: oH(m.key, hp.id), type: 'helper', pid: 'h:' + hp.id, key: m.key, hid: hp.id, title: hp.description, hue: m.hue,
        state: hp.finished || !hp.active ? 'done' : fresh ? 'working' : 'quiet', on: !hp.finished && hp.active,
        parent: hp.parentId && m.helpers.has(hp.parentId) ? oH(m.key, hp.parentId) : id,
        act: lastOf(hp.events, doing), say: lastOf(hp.events, e => e.kind === 'say'), media: hp.media, last: hp.lastActivity, model: hp.model, events: hp.events, role: hp.agentType,
      });
    }
    // a session whose own work has no pictures shows the newest one its helpers made
    if (!m.media.length && node.big) { const all = AT.viewOf({ ...m, selHelper: null }).media; if (all.length) node.media = all; }
  }
  return out;
}
function pastOwners(t) {
  const ses = new Map(), helpers = [];
  for (const [o, b] of T.by) {
    const own = T.owners[o]; if (!own || o === 'studio') continue;
    const i = at(b.ev, t);
    if (own.hid) {
      if (i < 0) continue;
      const end = b.ev[b.ev.length - 1].ts, over = t > end + 90000 && own.end;
      const ended = own.end || (T.ends[o] || []).some(x => x >= end);
      if (t > end + (ended ? 3 : 45) * MIN) continue;        // one that never finished stays: it may have been stuck
      helpers.push([o, own, b, i, over]);
    } else if (i >= 0 && t - b.ev[i].ts < 90 * MIN) ses.set(own.key, [o, own, b, i]);
  }
  for (const x of helpers) if (!ses.has(x[1].key)) { const o = oS(x[1].key), own = T.owners[o]; if (own) { const b = lane(o); ses.set(own.key, [o, own, b, at(b.ev, t)]); } }
  const lastEv = (b, i, f) => { for (let k = i; k >= 0 && k > i - 80; k--) if (f(b.ev[k])) return b.ev[k]; return null; };
  const mk = (o, own, b, i) => {
    const mi = at(b.md, t), last = i >= 0 ? b.ev[i].ts : 0;
    return { id: o, key: own.key, title: own.title || 'Session', hue: hueOf(own.sid || own.key), act: lastEv(b, i, doing), say: lastEv(b, i, e => e.kind === 'say'),
      media: mi >= 0 ? b.md.slice(Math.max(0, mi - 29), mi + 1) : [], last, model: own.model || '', events: b.ev.slice(Math.max(0, i - 59), i + 1) };
  };
  const out = [], busyKids = new Set(helpers.filter(x => !x[4]).map(x => x[1].key));
  for (const [key, [o, own, b, i]] of [...ses].sort((a, c) => (a[1][1].start || 0) - (c[1][1].start || 0))) {
    const n = mk(o, own, b, i);
    n.type = 'session'; n.parent = 'you'; n.pid = 's:' + own.sid;
    n.state = t - n.last < WORK_WINDOW ? 'working' : busyKids.has(key) ? 'helpers' : 'idle';
    n.big = n.state !== 'idle'; n.on = true;
    out.push(n);
  }
  for (const [o, own, b, i, over] of helpers) {
    const n = mk(o, own, b, i);
    n.type = 'helper'; n.role = own.role; n.pid = 'h:' + own.hid; n.hid = own.hid; n.state = over ? 'done' : t - n.last < 4 * MIN ? 'working' : 'quiet'; n.on = !over;
    const par = own.parentId && oH(own.key, own.parentId);
    n.parent = par && helpers.some(x => x[0] === par) ? par : oS(own.key);
    out.push(n);
  }
  return out;
}
function buildModel() {
  const live = R.t == null, t = clockT();
  const nodes = new Map(), links = new Map();
  nodes.set('you', { id: 'you', pid: 'you', type: 'you', hue: 38 });
  const owners = live ? liveOwners() : pastOwners(t);
  for (const n of owners) nodes.set(n.id, n);
  // what each one used, with everyone below it: that is how thick its cable is
  for (const n of owners) { n.used = usedAt(n.id, t); n.own = n.lately = usedLately(n.id, t); }
  for (const n of owners) if (n.type === 'helper') { const seen = new Set([n.id]); for (let p = nodes.get(n.parent); p && p.type !== 'you' && !seen.has(p.id); p = nodes.get(p.parent)) { seen.add(p.id); p.lately += n.own; } }
  for (const n of owners) if (n.type === 'session') { n.all = n.used; for (const o of kidsOf(n.key)) { n.all += usedAt(o, t); if (!nodes.has(o)) n.lately += usedLately(o, t); } }
  const most = Math.max(1, ...owners.map(n => n.lately));
  const troubles = [];
  for (const n of owners) {
    n.job = jobAt(n.id, t); n.step = n.on ? stepAt(n.id, t) : 0;
    const e = (T.ends[n.id] || []).filter(x => x <= t).pop() || 0;
    n.took = n.state === 'done' && n.job ? Math.max(0, (e > n.job ? e : n.last || 0) - n.job) : 0;
  }
  for (const n of owners) {
    const b = n.on && T.by.get(n.id), tr = b && window.AgentWatch.trouble(b.ev, T.ends[n.id], at(b.ev, t), t);
    if (tr) { n.trouble = tr; troubles.push(n); }
  }
  const places = new Map();
  for (const n of owners) {
    links.set(n.parent + '>' + n.id, { a: n.parent, b: n.id, hue: n.hue, last: n.last || 0, w: n.lately > .01 ? 2 + 26 * Math.pow(n.lately / most, .7) : 2, bad: !!n.trouble, kind: n.type, need: n.state === 'needs', on: n.state === 'working' || n.state === 'helpers' });
    const b = T.by.get(n.id); if (!b) continue;
    for (let i = at(b.ev, t); i >= 0; i--) {
      const e = b.ev[i];
      if (t - e.ts > PLACE_WINDOW) break;
      if (!e.place) continue;
      const id = 'p:' + e.place.id;
      let p = places.get(id);
      if (!p) places.set(id, p = { id, pid: id, type: 'place', title: e.place.name, path: e.place.path, hue: 38, last: 0, n: 0, files: new Map(), who: new Map(), recent: [] });
      p.n++; p.last = Math.max(p.last, e.ts);
      if (!p.who.has(n.id) || p.who.get(n.id) < e.ts) p.who.set(n.id, e.ts);
      if (p.recent.length < 60) p.recent.push({ e, o: n.id });
      if (e.file) {
        let f = p.files.get(e.file);
        if (!f) p.files.set(e.file, f = { path: e.file, ts: 0, act: 'read', by: null, edits: new Map() });
        if (e.act === 'edit') { if (t - e.ts < CLASH_WINDOW && !f.edits.has(n.id)) f.edits.set(n.id, e.ts); }
        if (e.ts > f.ts) { f.ts = e.ts; f.act = e.act; f.by = n.id; }
      }
    }
  }
  const top = [...places.values()].sort((a, b) => b.last - a.last).slice(0, 12);
  let clashes = 0;
  for (const p of top) {
    // a helper and the agent it works for hand files to each other all the time: only unrelated editors are a warning
    const kin = (a, b) => { for (let x = a, i = 0; x && i < 8; i++) { if (x === b) return true; const q = nodes.get(x); x = q && q.parent; } return false; };
    for (const f of p.files.values()) { const e = [...f.edits.keys()]; f.clash = e.some((a, i) => e.slice(i + 1).some(b => !kin(a, b) && !kin(b, a))); }
    p.clash = [...p.files.values()].filter(f => f.clash);
    clashes += p.clash.length;
    p.list = [...p.files.values()].sort((a, b) => b.clash - a.clash || b.ts - a.ts).slice(0, 4);
    nodes.set(p.id, p);
    for (const [o, ts] of p.who) links.set(o + '>' + p.id, { a: o, b: p.id, hue: nodes.get(o).hue, last: ts, kind: 'place', on: t - ts < 90000 });
  }
  const you = nodes.get('you');
  you.need = owners.filter(n => n.state === 'needs'); you.busy = owners.filter(n => n.state === 'working' || n.state === 'helpers').length;
  you.done = owners.filter(n => n.type === 'session' && n.state === 'done').length;
  you.lately = owners.filter(n => n.type === 'session').reduce((s, n) => s + n.lately, 0);
  if (onWall()) return { nodes: Wall.model(T, now() - P.span, t, nodes), links: [], clashes, troubles, t };
  return { nodes, links: [...links.values()], clashes, troubles, t };
}

/* ================================================================== nodes on screen */
const N = new Map();      // id -> { el, d, x, y, tx, ty, w, h, refs }
let M = { nodes: new Map(), links: [], clashes: 0, troubles: [] };
const SIZE = { you: [220, 220], big: [440, 404], small: [440, 98], helper: [264, 270], over: [264, 74], place: [252, 74] };
function sizeOf(d) {
  if (d.type === 'pic' || d.type === 'maker') return Wall.sizeOf(d);
  if (d.type === 'session') return d.big ? SIZE.big : SIZE.small;
  if (d.type === 'place') return [252, 74 + (d.list.length ? 8 + d.list.length * 25 : 0)];
  if (d.type === 'helper' && d.state === 'done') return SIZE.over;      // finished: just its name
  return SIZE[d.type];
}
const seen = new IntersectionObserver(es => { for (const e of es) { const v = e.target; v._vis = e.isIntersecting; gateVideo(v); } });
function gateVideo(v) { if (v._vis && active() && !document.hidden) { const p = v.play(); if (p) p.catch(() => {}); } else v.pause(); }

/* the little robot on a box's corner: a session is a Master Agent (it wears a crown), a helper is a Sub-Agent */
function botBubble(master) {
  const b = h('div', { class: 'sn-bot' + (master ? ' master' : '') }), face = h('span', { class: 'bot-f' });
  face.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path class="b" d="M2.6 12.5v3.4M21.4 12.5v3.4"/>' + (master ? '<path class="e" d="M6 5.6 5.2.4l3.7 2.2L12-.6l3.1 3.2L18.8.4 18 5.6z"/>' : '<path class="b" d="M12 6.5V3.6"/><circle class="e" cx="12" cy="2.9" r="1.5"/>') + '<rect class="b" x="5" y="6.8" width="14" height="13" rx="4.2"/><g class="eyes"><circle class="e" cx="9.2" cy="12.4" r="1.6"/><circle class="e" cx="14.8" cy="12.4" r="1.6"/></g><path class="b" d="M9.6 16.4h4.8"/></svg>';
  b.append(face, h('span', { class: 'bot-t', text: master ? 'Master Agent' : 'Sub-Agent' }));
  return b;
}
function mkNode(d) {
  const el = h('div', { class: 'sn sn-' + d.type, 'data-id': d.id, tabindex: '-1' });
  const r = {};
  if (d.type === 'pic' || d.type === 'maker') Wall.make(d, el, r);
  else if (d.type === 'you') {
    el.append(h('div', { class: 'you-ring' }), h('div', { class: 'you-in' }, h('span', { class: 'you-l', text: 'You' }), r.big = h('b'), r.sub = h('span', { class: 'you-s' })));
  } else if (d.type === 'place') {
    el.append(h('div', { class: 'pl-head' }, h('span', { class: 'pl-ic' }), h('div', { class: 'pl-t' }, r.title = h('b'), r.sub = h('span')), r.dots = h('div', { class: 'pl-dots' })), r.files = h('div', { class: 'pl-files' }));
    r.title.parentNode.previousSibling.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 6.5h6.2l2 2.3H21v10.4H3z"/></svg>';
  } else {
    r.pill = h('span', { class: 'sn-pill' }); r.title = h('b', { class: 'sn-title' }); r.sub = h('span', { class: 'sn-sub' });
    r.stage = h('div', { class: 'sn-stage' }, h('div', { class: 'sn-blank' }, r.glyph = h('span', { class: 'sn-glyph' }), r.quote = h('p')), r.media = h('div', { class: 'sn-media' }));
    r.warn = h('div', { class: 'sn-warn', hidden: true }, h('i', { text: '!' }), r.warnT = h('span'));
    r.clock = h('div', { class: 'sn-clock', hidden: true }, h('i'), r.clockT = h('span')); r.stage.append(r.clock);
    r.act = h('div', { class: 'sn-act' }, r.actIc = h('span', { class: 'sn-ic' }), r.actT = h('span', { class: 'sn-actt' }));
    if (d.type === 'session') {
      r.foot = h('div', { class: 'sn-foot' }, r.ctx = h('div', { class: 'sn-ctx' }, h('i')), r.ctxT = h('span'), r.cost = h('span', { class: 'sn-cost' }));
      r.prints = h('div', { class: 'sn-prints' });
      el.append(h('div', { class: 'sn-head' }, h('div', { class: 'sn-heads' }, r.title, r.sub), r.pill), r.stage, r.act, r.foot, r.prints, r.warn, r.bot = botBubble(true));
    } else el.append(r.stage, h('div', { class: 'sn-heads' }, r.tag = h('span', { class: 'sn-tag' }), r.title), r.act, h('div', { class: 'sn-hfoot' }, r.pill, r.sub, r.cost = h('span', { class: 'sn-cost' })), r.warn, r.bot = botBubble());
  }
  world.append(el);
  const [w, hh] = sizeOf(d);
  return { el, d, r, x: 0, y: 0, tx: 0, ty: 0, w, h: hh, born: performance.now(), mk: '', ck: '', pk: '', fresh: true };
}

/* put a picture, video or sound tile on a node's screen; the old one stays until the new one has loaded */
function showMedia(n, it) {
  const box = n.r.media, key = it ? it.id + '|' + (it.mtime || '') + '|' + it.state : '';
  if (n.mk === key) return;
  n.mk = key;
  const drop = keep => { for (const c of [...box.children]) if (c !== keep) { const v = c.tagName === 'VIDEO' && c; if (v) { seen.unobserve(v); v.pause(); v.removeAttribute('src'); v.load(); } c.remove(); } };
  if (!it) { drop(null); n.el.classList.remove('has-media'); return; }
  const on = el => { if (n.mk !== key) { el.remove(); return; } drop(el); el.classList.add('in'); n.el.classList.add('has-media'); };
  const off = el => { el.remove(); if (n.mk === key) { drop(null); n.el.classList.remove('has-media'); } };
  if (it.kind === 'image') {
    const img = h('img', { alt: '', draggable: 'false', decoding: 'async' });
    const small = n.d.type === 'helper' || !n.d.big;
    img.addEventListener('load', () => on(img), { once: true });
    img.addEventListener('error', () => { if (img._full) off(img); else { img._full = true; img.src = it.url; } });
    img._full = !(small && it.thumb);
    box.append(img); img.src = small && it.thumb ? it.thumb : it.url;
  } else if (it.kind === 'video' && n.d.type === 'session' && n.d.big) {
    const v = h('video', { muted: true, loop: true, playsinline: true, preload: 'metadata' });
    v.muted = true;
    v.addEventListener('loadeddata', () => { on(v); seen.observe(v); }, { once: true });
    v.addEventListener('error', () => off(v), { once: true });
    box.append(v); v.src = it.url;
  } else if (it.kind === 'video') {
    const img = h('img', { alt: '', draggable: 'false' });
    img.addEventListener('load', () => on(img), { once: true }); img.addEventListener('error', () => off(img), { once: true });
    box.append(img); img.src = it.thumb || it.url.replace('/file?', '/thumb?');
  } else { const s = h('div', { class: 'sn-audio' }, AT.glyphSvg(it.name)); box.append(s); on(s); }
}
const readyMedia = d => (d.media || []).filter(x => x.state !== 'rendering' && x.state !== 'gone');

/* the clock on a box: [what it says, what it means] */
function clockOf(d) {
  if (d.state === 'needs') return d.needs && d.needs.since ? ['waiting ' + span(M.t - d.needs.since), 'Waiting for you since ' + fmtHM(d.needs.since)] : null;
  if (d.took) return ['took ' + span(d.took), 'Started at ' + fmtHM(d.job)];
  if (!d.job || !['working', 'helpers', 'quiet'].includes(d.state)) return null;
  return [span(M.t - d.job), (d.type === 'session' ? 'Working since your last message, at ' : 'On this job since ') + fmtHM(d.job)];
}
const roleOf = d => d.role && d.role !== 'general-purpose' && d.role !== 'claude' ? 'Sub-Agent (' + d.role + ')' : 'Sub-Agent';
function patchNode(n, d) {
  const r = n.r, el = n.el;
  n.d = d; [n.w, n.h] = sizeOf(d);
  el.style.width = n.w + 'px'; el.style.height = n.h + 'px';
  el.style.setProperty('--h', d.hue);
  if (d.type === 'pic' || d.type === 'maker') { Wall.patch(n, d, touch); return; }
  if (d.type === 'you') {
    const need = d.need.length;
    el.classList.toggle('need', need > 0);
    setText(r.big, need ? need + (need === 1 ? ' needs you' : ' need you') : d.busy ? d.busy + (d.busy === 1 ? ' agent' : ' agents') + ' working' : 'All quiet');
    const sp = S.spend && typeof S.spend.todayUsd === 'number' && R.t == null ? fmtMoney(S.spend.todayUsd) + ' today' : '';
    setText(r.sub, R.t != null ? fmtHM(R.t) : [d.done ? d.done + ' done' : '', sp].filter(Boolean).join(' · '));
    return;
  }
  if (d.type === 'place') {
    setText(r.title, d.title);
    setText(r.sub, d.n + (d.n === 1 ? ' action' : ' actions') + ' · ' + fmtAgo(M.t - d.last));
    el.classList.toggle('hot', M.t - d.last < 90000);
    el.classList.toggle('clash', d.clash.length > 0);
    el.title = d.path;
    const ck = d.list.map(f => f.path + f.act + f.by + f.clash).join('|') + [...d.who.keys()].join();
    if (ck !== n.ck) {
      n.ck = ck;
      r.dots.replaceChildren(...[...d.who.keys()].slice(0, 6).map(o => h('i', { style: 'background:' + hueCss(o) })));
      r.files.replaceChildren(...d.list.map(f => h('div', { class: 'pl-f' + (f.clash ? ' clash' : ''), title: f.path },
        h('i', { style: 'background:' + hueCss(f.by) }), h('span', { text: basename(f.path) }), h('em', { text: f.clash ? f.edits.size + ' agents editing' : f.act === 'edit' ? 'edited' : 'read' }))));
    }
    return;
  }
  el.dataset.state = d.state;
  el.classList.toggle('big', !!d.big);
  setText(r.title, d.title);
  el.classList.toggle('trouble', !!d.trouble);
  r.warn.hidden = !d.trouble;
  if (d.trouble) { setText(r.warnT, d.trouble.word + ' · ' + span(M.t - d.trouble.since)); r.warn.title = d.trouble.text; }
  r.title.title = d.title;
  const ck = clockOf(d); r.clock.hidden = !ck; if (ck) { setText(r.clockT, ck[0]); r.clock.title = ck[1]; }
  const words = { working: 'Working', quiet: 'Quiet', done: 'Done' };
  setText(r.pill, d.type === 'helper' ? words[d.state] : d.state === 'needs' ? (NEED_WORD[d.needs && d.needs.kind] || 'Needs you') : STATE_TEXT[d.state]);
  const media = readyMedia(d);
  if (d.type === 'session') {
    setText(r.sub, d.big ? ['Session', modelName(d.model)].filter(Boolean).join(' · ') : (d.say ? d.say.label : 'Nothing yet'));
    r.bot.title = 'Master Agent: the one you talk to. It can start Sub-Agents.';
    const u = R.t == null && d.usage;
    r.foot.hidden = !d.big;
    if (d.big) {
      const pct = u && typeof u.percent === 'number' ? u.percent : null;
      r.ctx.style.setProperty('--p', (pct || 0) + '%'); r.ctx.dataset.level = pct == null ? 'none' : levelOf(pct, u.level);
      setText(r.ctxT, R.t != null ? 'as it was at ' + fmtHM(R.t) : pct == null ? 'new conversation' : pct + '% of memory used');
      setText(r.cost, usd(Math.max(d.all || 0, (u && u.costUsd) || 0)));
    }
    const pr = d.big ? media.slice(-7, -1).reverse() : [], pk = pr.map(x => x.id).join();
    if (pk !== n.pk) {
      n.pk = pk;
      r.prints.replaceChildren(...pr.map((it, i) => {
        const b = h('button', { class: 'print', type: 'button', title: it.name, style: `--r:${((AT.hashStr(it.id) % 90) / 10 - 4.5).toFixed(1)}deg;--i:${i}`, onclick: e => { e.stopPropagation(); AT.openLightbox(it, readyMedia(n.d)); } });
        if (it.kind === 'audio') b.append(icon('audio')); else { const im = h('img', { alt: '', draggable: 'false', src: it.thumb || it.url.replace('/file?', '/thumb?') }); im.addEventListener('error', () => b.remove(), { once: true }); b.append(im); }
        return b;
      }));
    }
  } else { const par = M.nodes.get(d.parent); setText(r.tag, roleOf(d) + (par ? ' · ' + par.title : '')); r.tag.title = par ? 'Started by ' + par.title : ''; r.bot.title = 'Sub-Agent' + (par ? ', started by ' + par.title : '');
    setText(r.cost, usd(d.used)); setText(r.sub, [d.took ? 'took ' + span(d.took) : d.step ? 'this step ' + span(M.t - d.step) : d.last ? fmtAgo(M.t - d.last) : '', modelName(d.model)].filter(Boolean).join(' · ')); }
  const a = d.needs && d.state === 'needs' ? { label: d.needs.text, need: d.needs.kind } : d.state === 'done' && d.say ? d.say : d.act || d.say;
  setText(r.actT, a ? doText(a) : 'Just started');
  setText(r.quote, d.say ? d.say.label : a ? doText(a) : '');
  el.classList.toggle('over', d.type === 'helper' && d.state === 'done');
  const ic = a && a.need ? NEED_ICON[a.need] || 'input' : (a && a.family) || 'other';
  if (n.ck !== ic) { n.ck = ic; r.actIc.replaceChildren(icon(ic)); r.glyph.replaceChildren(icon(ic)); r.actIc.style.color = r.glyph.style.color = a && a.need ? 'var(--need)' : famColor(ic); }
  showMedia(n, media.length ? media[media.length - 1] : null);
}
function hueCss(o) { const d = M.nodes.get(o); return d ? `hsl(${d.hue} 80% 64%)` : '#888'; }

/* ================================================================== layout */
let lastPick = 0;
function layout() {
  if (onWall()) {
    const i = insets(); Wall.layout(N, M.nodes, Math.max(.6, (W - i.l - i.r) / Math.max(1, H - i.t - i.b)));
    for (const n of N.values()) if (n.fresh && !n.dead) { n.fresh = false; n.x = n.tx; n.y = n.ty; }
    return;
  }
  const ses = [], kids = new Map(), places = [];
  for (const n of N.values()) {
    if (n.dead) continue;
    if (n.d.type === 'session') ses.push(n);
    else if (n.d.type === 'helper') { const k = oS(n.d.key); if (!kids.has(k)) kids.set(k, []); kids.get(k).push(n); }
    else if (n.d.type === 'place') places.push(n);
  }
  const order = [...M.nodes.keys()], rank = n => order.indexOf(n.d.id);
  ses.sort((a, b) => (b.d.big ? 1 : 0) - (a.d.big ? 1 : 0) || rank(a) - rank(b));
  const auto = new Map(), HW = 264, HG = 26, HH = 236;
  const cols = c => c <= 2 ? 1 : c <= 4 ? 2 : c <= 9 ? 3 : 4;
  const grid = s => {
    const ks = (kids.get(s.d.id) || []).sort((a, b) => b.h - a.h || rank(a) - rank(b)), c = cols(ks.length), tops = [];
    let kh = 0; for (let i = 0; i < ks.length; i += c) { tops.push(kh); kh += ks[i].h + HG; }
    return { ks, c, kh: kh - HG, tops };
  };
  const tall = s => Math.max(s.h + (s.d.big ? 158 : 30), grid(s).kh + 84);
  const split = (list, n) => { const out = Array.from({ length: n }, () => []), hs = Array(n).fill(0); for (const s of list) { const i = hs.indexOf(Math.min(...hs)); out[i].push(s); hs[i] += tall(s); } return out.filter(x => x.length); };
  const stack = (list, x0, dir) => {      // sessions down a column, their helpers in a small grid beside them
    let y = 0, far = x0 + dir * 440;
    for (const s of list) {
      const { ks, c, kh, tops } = grid(s), sh = s.h + (s.d.big ? 74 : 0), bh = Math.max(sh, kh, 0);
      auto.set(s, [dir > 0 ? x0 : x0 - s.w, y + (bh - sh) / 2]);
      ks.forEach((k, i) => {
        const cx = x0 + dir * (440 + 150 + (i % c) * (HW + HG));
        auto.set(k, [dir > 0 ? cx : cx - HW, y + (bh - kh) / 2 + tops[Math.floor(i / c)]]);
        far = dir > 0 ? Math.max(far, cx + HW) : Math.min(far, cx - HW);
      });
      y += bh + (s.d.big ? 84 : 30);
    }
    return { h: Math.max(0, y - 40), far };
  };
  const you = N.get('you');
  if (P.layout === 'flow') {
    const i = insets(), ratio = Math.max(.6, (W - i.l - i.r) / Math.max(1, H - i.t - i.b));
    let st = null, pick = 1, best = 0, kept = 0;
    for (let n = 1; n <= Math.min(3, ses.length); n++) {       // how many banks of sessions make everything biggest?
      const bs = split(ses, n), hh = Math.max(700, ...bs.map(l => l.reduce((t, s) => t + tall(s), 0)));
      const w = 900 + bs.reduce((t, l) => t + 700 + Math.max(0, ...l.map(s => { const g2 = grid(s); return g2.ks.length ? g2.c * (HW + HG) : 0; })), 0);
      const k = Math.min(ratio * 1000 / w, 1000 / hh); if (k > best * 1.08) { best = k; pick = n; }
      if (n === lastPick) kept = k;
    }
    if (kept * 1.25 > best) pick = lastPick; else lastPick = pick;      // no flipping back and forth over small changes
    const banks = split(ses, pick); let bx = 430; const parts = [];
    for (const l of banks) { const q = stack(l, bx, 1); parts.push([l, q]); bx = q.far + 210; }
    st = { h: Math.max(0, ...parts.map(q => q[1].h)), far: parts.length ? parts[parts.length - 1][1].far : 500 };
    for (const [l, q] of parts) for (const s of l) for (const n of [s, ...(kids.get(s.d.id) || [])]) auto.get(n)[1] += (st.h - q.h) / 2;
    auto.set(you, [0, st.h / 2 - 110]);
    const mid = p => { let t = 0, c = 0; for (const o of p.d.who.keys()) { const q = N.get(o); if (q && auto.has(q)) { t += auto.get(q)[1] + q.h / 2; c++; } } return c ? t / c : 0; };
    places.sort((a, b) => mid(a) - mid(b));
    const nc = places.reduce((t, p) => t + p.h + 34, 0) > Math.max(st.h, 700) * 1.15 ? 2 : 1, ys = [0, 0];
    places.forEach((p, i) => { const c = nc === 2 ? i % 2 : 0; p._c = c; p._y = ys[c]; ys[c] += p.h + 34; });
    for (const p of places) auto.set(p, [st.far + 190 + p._c * 310, st.h / 2 - (ys[p._c] - 34) / 2 + p._y]);
  } else {
    const [Rr = [], L = []] = split([...ses].sort((a, b) => tall(b) - tall(a) || rank(a) - rank(b)), 2);
    const a = stack(Rr, 330, 1), keep = new Map(auto); auto.clear();
    const b = stack(L, -330, -1);
    const sh = (map, dy) => { for (const [n, p] of map) p[1] += dy; };
    sh(keep, -a.h / 2); sh(auto, -b.h / 2);
    for (const [n, p] of keep) auto.set(n, p);
    auto.set(you, [-110, -110]);
    places.sort((x, y) => y.d.last - x.d.last);
    const per = places.length > 9 ? Math.ceil(places.length / 2) : 9, top = Math.max(a.h, b.h) / 2 + 120;
    places.forEach((p, i) => { const row = Math.floor(i / per), cnt = Math.min(per, places.length - row * per); auto.set(p, [(i % per - cnt / 2) * 290 + 19, top + row * 220]); });
  }
  const shift = new Map();
  for (const pass of ['session', 'rest']) for (const [n, p] of auto) {
    if ((n.d.type === 'session') !== (pass === 'session')) continue;
    const own = P.pos[n.d.pid], s = n.d.type === 'helper' && shift.get(oS(n.d.key));
    const x = own ? own[0] : p[0] + (s ? s[0] : 0), y = own ? own[1] : p[1] + (s ? s[1] : 0);
    if (n.d.type === 'session') shift.set(n.d.id, [x - p[0], y - p[1]]);
    if (drag && drag.moved && drag.set.has(n)) continue;
    n.tx = x; n.ty = y;
    if (n.fresh) {       // a new helper comes out of the agent that started it
      const par = N.get(n.d.parent); n.fresh = false;
      if (par && booted && !calm) { n.x = par.x + par.w / 2 - n.w / 2; n.y = par.y + par.h / 2 - n.h / 2; } else { n.x = x; n.y = y; }
    }
  }
}

/* ================================================================== keep the screen in step with the model */
let queued = 0, booted = false, layoutSig = '';
function touch() { if (!queued && active()) queued = setTimeout(() => { queued = 0; try { reconcile(); } catch (e) { noteError('space: ' + (e && e.stack || e)); } }, 90); }
function reconcile() {
  M = buildModel();
  const born = [];
  for (const [id, d] of M.nodes) {
    let n = N.get(id);
    if (n && n.dead) { n.el.remove(); N.delete(id); n = null; }
    if (!n) { n = mkNode(d); N.set(id, n); if (booted) { born.push(n); n.el.classList.add('born'); } }
    patchNode(n, d);
  }
  for (const [id, n] of N) if (!M.nodes.has(id) && !n.dead) {
    n.dead = true; n.el.classList.add('gone');
    if (n.r.media) showMedia(n, null);
    if (sel === id) select(null);
    if (cable && cable.endsWith('>' + id)) select(null);
    setTimeout(() => { if (n.dead) { n.el.remove(); if (N.get(id) === n) N.delete(id); } }, 450);
  }
  const sig = P.layout + [...N.values()].filter(n => !n.dead).map(n => n.d.id + n.w + 'x' + n.h).join();
  if (sig !== layoutSig || born.length) { layoutSig = sig; layout(); if (booted && !userMoved && !dir.on && !drag) fitAll(false, 3); }     // until you move the camera, it keeps everyone in view
  if (!onWall()) for (const n of born) if (n.d.type !== 'place') pulse(n.d.parent, n.d.id, `hsl(${n.d.hue} 90% 70%)`, 5);
  const c = $('#sp-clash');
  c.hidden = !M.clashes; if (M.clashes) setText(c.lastChild, M.clashes === 1 ? '1 file with two editors' : M.clashes + ' files with two editors');
  const q = $('#sp-trouble');
  q.hidden = !M.troubles.length; if (M.troubles.length) { const l = Math.max(...M.troubles.map(d => M.t - d.trouble.since)); setText(q.lastChild, M.troubles.length === 1 ? M.troubles[0].title : M.troubles.length + ' agents'); setText(q.querySelector('em'), ' may be stuck · ' + (M.troubles.length > 1 ? 'up to ' : '') + span(l)); }
  $('#sp-empty').hidden = !(onWall() && T.loaded && !M.nodes.size);
  if (!$('#sp-empty').hidden) setText($('#sp-empty').lastChild, P.span < 8 * HOUR ? 'Nobody made a picture in the last ' + (P.span < HOUR ? '30 minutes' : '2 hours') + '. Try a longer time, bottom right.' : 'Nobody made a picture in the last 8 hours.');
  if (!booted && N.size > 1) { booted = true; fitAll(true); }
  laneDirty = mapDirty = true;
  if (sel || cable) drawPanel();
  root.classList.toggle('past', R.t != null);
  wake();
}

/* ================================================================== camera */
const cam = { x: 0, y: 0, k: 0.5 }, goal = { x: 0, y: 0, k: 0.5, rate: 7 };
let W = 0, H = 0, dpr = 1, userMoved = false;
const KMIN = 0.08, KMAX = 2.4;
function insets() { return { l: 24, r: panel.hidden ? 24 : 404, t: 64, b: P.dock && !root.classList.contains('cinema') ? dock.offsetHeight + 26 : 40 }; }
function lookAt(x0, y0, x1, y1, max, rate, snap) {
  const i = insets(), vw = Math.max(200, W - i.l - i.r), vh = Math.max(160, H - i.t - i.b);
  const k = clamp(Math.min(vw / (x1 - x0), vh / (y1 - y0)) * 0.95, KMIN, max || 1.1);
  goal.k = k; goal.x = (x0 + x1) / 2 + (i.r - i.l) / 2 / k; goal.y = (y0 + y1) / 2 + (i.b - i.t) / 2 / k; goal.rate = rate || 5;
  if (snap || calm) Object.assign(cam, { x: goal.x, y: goal.y, k: goal.k });
  wake();
}
function boxOf(ns) {
  let a = Infinity, b = Infinity, c = -Infinity, d = -Infinity;
  for (const n of ns) { a = Math.min(a, n.tx); b = Math.min(b, n.ty); c = Math.max(c, n.tx + n.w); d = Math.max(d, n.ty + n.h + (n.d.big ? 60 : 0)); }
  return [a, b, c, d];
}
const alive = () => [...N.values()].filter(n => !n.dead);
function fitAll(snap, rate) { const ns = alive(); if (ns.length) lookAt(...boxOf(ns), 1, rate, snap); userMoved = false; }
function flyTo(n, rate, max) {
  if (n && n.d.type === 'maker') lookAt(...boxOf([n, ...alive().filter(x => x.d.parent === n.d.id)]), max || 1.6, rate);
  else if (n && n.d.type === 'pic') lookAt(...boxOf([n]), max || KMAX, rate);
  else if (n) lookAt(...boxOf([n]), max || (n.d.type === 'session' ? 1.25 : 1.4), rate);
  userMoved = true;
}
function zoomAt(f, px, py) {
  const k = clamp(goal.k * f, KMIN, KMAX), wx = goal.x + (px - W / 2) / goal.k, wy = goal.y + (py - H / 2) / goal.k;
  goal.x = wx - (px - W / 2) / k; goal.y = wy - (py - H / 2) / k; goal.k = k; goal.rate = 14; userMoved = true; wake();
}
const toWorld = (px, py) => [cam.x + (px - W / 2) / cam.k, cam.y + (py - H / 2) / cam.k];

/* ================================================================== lights on the cables */
const pulses = [], rings = [];
function pulse(a, b, color, size, delay) {
  if (!active() || document.hidden || pulses.length > 160) return;
  pulses.push({ a, b, color, size: size || 4, t: performance.now() + (delay || 0), d: calm ? 1 : 850 }); wake();
}
function ring(id, color, big) { if (rings.length < 60 && !document.hidden) { rings.push({ id, color, t: performance.now(), big }); wake(); } }
function show(o, e) {       // one action, as light
  const n = N.get(o); if (!n || n.dead) return;
  const c = famColor(e.family);
  if (e.kind === 'prompt') { pulse(n.d.parent, o, FAM.prompt, 7); return; }
  if (e.kind === 'say') { pulse(o, n.d.parent, FAM.say, 3.4); return; }
  if (e.kind !== 'tool') return;
  if (e.place && N.has('p:' + e.place.id)) pulse(o, 'p:' + e.place.id, e.act === 'edit' ? '#fff3c9' : c, e.act === 'edit' ? 6.5 : 4.4);
  else ring(o, c);
}

/* ================================================================== drawing */
const HUES = new Map();
function glow(hue) {        // one soft light per hue, drawn once and then stretched
  let c = HUES.get(hue);
  if (!c) { c = document.createElement('canvas'); c.width = c.height = 128; const x = c.getContext('2d'), r = x.createRadialGradient(64, 64, 0, 64, 64, 64); r.addColorStop(0, `hsla(${hue},85%,55%,.36)`); r.addColorStop(.45, `hsla(${hue},85%,45%,.12)`); r.addColorStop(1, `hsla(${hue},85%,40%,0)`); x.fillStyle = r; x.fillRect(0, 0, 128, 128); HUES.set(hue, c); }
  return c;
}
const stars = Array.from({ length: 190 }, (_, i) => { const f = s => ((Math.sin(i * s) * 43758.5453) % 1 + 1) % 1; return { x: f(12.9), y: f(78.2), z: .06 + f(37.7) * .3, s: f(93.9) < .12 ? 2 : 1, a: .12 + f(51.3) * .4 }; });
const tile = document.createElement('canvas'); tile.width = tile.height = 64; { const x = tile.getContext('2d'); x.fillStyle = 'rgba(255,255,255,.16)'; x.fillRect(31, 31, 2, 2); }
const dots = g.createPattern(tile, 'repeat');

function curve(a, b) {      // the cable between two nodes, leaving from the sides that face each other
  const ac = a.x + a.w / 2, bc = b.x + b.w / 2, right = bc >= ac;
  const gap = right ? b.x - (a.x + a.w) : a.x - (b.x + b.w);
  if (gap < 20) {           // one above the other: go from bottom to top
    const down = b.y > a.y, y0 = down ? a.y + a.h : a.y, y1 = down ? b.y : b.y + b.h, dy = Math.max(50, Math.abs(y1 - y0) * .5) * (down ? 1 : -1);
    return [ac, y0, ac, y0 + dy, bc, y1 - dy, bc, y1];
  }
  const x0 = right ? a.x + a.w : a.x, x1 = right ? b.x : b.x + b.w, dx = Math.max(60, Math.abs(x1 - x0) * .48) * (right ? 1 : -1);
  const y0 = a.y + Math.min(a.h / 2, 200), y1 = b.y + Math.min(b.h / 2, 200);
  return [x0, y0, x0 + dx, y0, x1 - dx, y1, x1, y1];
}
function on(c, u) { const v = 1 - u, a = v * v * v, b = 3 * v * v * u, d = 3 * v * u * u, e = u * u * u; return [a * c[0] + b * c[2] + d * c[4] + e * c[6], a * c[1] + b * c[3] + d * c[5] + e * c[7]]; }
function wire(c) { g.beginPath(); g.moveTo(c[0], c[1]); g.bezierCurveTo(c[2], c[3], c[4], c[5], c[6], c[7]); }

function draw(ts) {
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.fillStyle = R.t == null ? '#08080c' : '#0b0907'; g.fillRect(0, 0, W, H);
  for (const s of stars) {
    const x = ((s.x * W - cam.x * s.z * cam.k) % W + W) % W, y = ((s.y * H - cam.y * s.z * cam.k) % H + H) % H;
    g.globalAlpha = s.a; g.fillStyle = '#dfe3ff'; g.fillRect(x, y, s.s, s.s);
  }
  g.globalAlpha = 1;
  const k = cam.k, ox = W / 2 - cam.x * k, oy = H / 2 - cam.y * k;
  if (k > .3) { dots.setTransform(new DOMMatrix([k, 0, 0, k, ox, oy])); g.globalAlpha = clamp((k - .3) * 2, 0, .8); g.fillStyle = dots; g.fillRect(0, 0, W, H); g.globalAlpha = 1; }
  g.setTransform(dpr * k, 0, 0, dpr * k, dpr * ox, dpr * oy);
  g.globalCompositeOperation = 'lighter';
  for (const n of N.values()) {
    if (n.dead || n.d.type === 'place' || n.d.type === 'pic' || n.d.later || (n.d.type === 'session' && !n.d.big)) continue;
    const need = n.d.state === 'needs' || (n.d.type === 'you' && n.d.need.length), lit = need || n.d.type === 'you' || n.d.state === 'working' || n.d.state === 'helpers';
    const r = n.w * (n.d.type === 'helper' ? 1 : 1.35);
    g.globalAlpha = lit ? .85 + .15 * Math.sin(ts / 1400 + n.d.hue) : .35;
    g.drawImage(glow(need ? 26 : n.d.hue), n.x + n.w / 2 - r, n.y + n.h / 2 - r, r * 2, r * 2);
  }
  g.globalAlpha = 1;
  const t = clockT(), px = 1 / k;      // px = one screen pixel in world units: cables never get thinner than that
  if (onWall()) Wall.ropes(g, N, M.nodes, px);
  for (const l of M.links) {
    const a = N.get(l.a), b = N.get(l.b); if (!a || !b || a.dead || b.dead) continue;
    const c = curve(a, b), age = Math.max(0, t - l.last), heat = Math.exp(-age / 25000);
    const id = l.a + '>' + l.b, focus = cable ? id === cable : (sel && (l.a === sel || l.b === sel)) || id === over, dim = (sel || cable) && !focus ? .35 : 1;
    const hue = l.need ? 26 : l.hue;
    const base = (l.need ? .9 : l.kind === 'place' ? clamp(.42 - age / HOUR * .34, .08, .42) : l.on ? .55 : .2) * dim;
    wire(c);
    if (heat > .03 || focus || l.need) { g.lineWidth = Math.max(9, 5 * px); g.strokeStyle = `hsla(${hue},95%,60%,${(focus ? .26 : l.need ? .22 : .2 * heat) * dim})`; g.stroke(); }
    const thick = l.w || 2;
    if (thick > 3) { g.lineWidth = thick * Math.max(1, .55 * px); g.strokeStyle = `hsla(${hue},70%,52%,${(l.on ? .42 : .26) * dim})`; g.stroke(); }     // the pipe: as wide as what ran through it cost
    g.lineWidth = Math.max(focus ? 3 : 2, 1.1 * px); g.strokeStyle = `hsla(${hue},75%,${focus ? 72 : 60}%,${focus ? .95 : base})`; g.stroke();
    if ((l.on || l.need) && !calm) {
      g.setLineDash([2, 34]); g.lineCap = 'round'; g.lineDashOffset = (l.need ? 1 : -1) * ts / 26;
      g.lineWidth = Math.max(4.5, 2.4 * px); g.strokeStyle = `hsla(${hue},95%,78%,${.75 * dim})`; g.stroke(); g.setLineDash([]); g.lineCap = 'butt';
    }
  }
  for (let i = pulses.length - 1; i >= 0; i--) {
    const p = pulses[i], a = N.get(p.a), b = N.get(p.b), u = (ts - p.t) / p.d;
    if (!a || !b || a.dead || b.dead) { pulses.splice(i, 1); continue; }
    if (u < 0) continue;
    if (u >= 1) { pulses.splice(i, 1); rings.push({ id: p.b, color: p.color, t: ts }); continue; }
    const c = curve(a, b), e = u * u * (3 - 2 * u);
    g.fillStyle = p.color;
    for (let q = 0; q < 14; q++) {
      const v = e - q * .016; if (v < 0) break;
      const [x, y] = on(c, v), s = Math.max(p.size, p.size * .55 * px) * (1 - q / 15);
      g.globalAlpha = (1 - q / 14) * .9; g.beginPath(); g.arc(x, y, s, 0, 7); g.fill();
      if (!q) { g.globalAlpha = .22; g.beginPath(); g.arc(x, y, s * 3.4, 0, 7); g.fill(); }
    }
    g.globalAlpha = 1;
  }
  for (let i = rings.length - 1; i >= 0; i--) {
    const r = rings[i], n = N.get(r.id), u = (ts - r.t) / (r.big ? 1300 : 700);
    if (!n || u >= 1) { rings.splice(i, 1); continue; }
    const s = 4 + (r.big ? 60 : 24) * (1 - (1 - u) ** 3);
    g.globalAlpha = (1 - u) * .8; g.strokeStyle = r.color; g.lineWidth = Math.max(3 * (1 - u) + 1, 1.2 * px);
    g.beginPath(); if (n.d.type === 'you') g.arc(n.x + 110, n.y + 110, 110 + s, 0, 7); else g.roundRect(n.x - s, n.y - s, n.w + 2 * s, n.h + 2 * s, 18 + s); g.stroke();
  }
  for (const n of N.values()) if ((n.d.state === 'needs' || n.d.trouble) && !n.dead) {     // a beacon you can see from any distance
    const bad = n.d.state !== 'needs', u = (ts / (bad ? 3400 : 2200)) % 1, s = 10 + (bad ? 60 : 130) * u;
    g.globalAlpha = (1 - u) * .7; g.strokeStyle = bad ? '#ff5f6d' : 'hsl(26 100% 60%)'; g.lineWidth = Math.max(4, 2 * px); g.beginPath(); g.roundRect(n.x - s, n.y - s, n.w + 2 * s, n.h + 2 * s, 18 + s); g.stroke();
  }
  g.globalAlpha = 1; g.globalCompositeOperation = 'source-over';
}

/* ---- the loop: full speed while something moves, 30 a second while only the cables glow, stopped when hidden */
let raf = 0, last = 0, drawn = 0, moveEnd = 0, mapDirty = true, laneDirty = true, laneAt = 0, lod = '';
const active = () => document.body.dataset.view === 'space';
let nap = 0;
function wake() { if (nap) { clearTimeout(nap); nap = 0; } if (!raf && active() && !document.hidden) { last = performance.now(); raf = requestAnimationFrame(frame); } }
function frame(ts) {
  raf = 0;
  if (!active() || document.hidden) return;
  const dt = Math.min(.1, Math.max(0, (ts - last) / 1000)); last = ts;
  if (R.play) stepReplay(dt);
  if (dir.on) direct(ts);
  const e = 1 - Math.exp(-dt * goal.rate);
  const far = Math.abs(goal.x - cam.x) * cam.k + Math.abs(goal.y - cam.y) * cam.k + Math.abs(goal.k / cam.k - 1) * 900;
  let moving = far > .4;
  if (moving) { cam.k *= Math.pow(goal.k / cam.k, e); cam.x += (goal.x - cam.x) * e; cam.y += (goal.y - cam.y) * e; }
  else if (far) Object.assign(cam, { x: goal.x, y: goal.y, k: goal.k });
  const ne = calm ? 1 : 1 - Math.exp(-dt * 8);
  let shifting = false;
  for (const n of N.values()) {
    const dx = n.tx - n.x, dy = n.ty - n.y;
    if (Math.abs(dx) + Math.abs(dy) > .3) { n.x += dx * ne; n.y += dy * ne; shifting = true; } else { n.x = n.tx; n.y = n.ty; }
    if (n.x !== n.px || n.y !== n.py) { n.px = n.x; n.py = n.y; n.el.style.transform = `translate(${n.x.toFixed(1)}px,${n.y.toFixed(1)}px)`; mapDirty = true; }
  }
  if (moving || shifting || pulses.length || ts - drawn > 30) {
    drawn = ts;
    if (moving) { if (!moveEnd) world.style.willChange = 'transform'; moveEnd = ts + 160; mapDirty = true; }
    else if (moveEnd && ts > moveEnd) { moveEnd = 0; world.style.willChange = ''; sharpen(); }     // sharp text again once it stops
    world.style.transform = `translate(${(W / 2 - cam.x * cam.k).toFixed(2)}px,${(H / 2 - cam.y * cam.k).toFixed(2)}px) scale(${cam.k.toFixed(4)})`;
    const l = cam.k < .3 ? 'far' : cam.k < .5 ? 'mid' : 'near';
    if (l !== lod) root.dataset.lod = lod = l;
    draw(ts);
  }
  if (mapDirty) { mapDirty = false; drawMap(); }
  if (P.dock && (laneDirty || ts - laneAt > 1000)) { laneDirty = false; laneAt = ts; drawLanes(); }
  // at rest only the cables move: sleep between frames instead of waking for every refresh of a fast screen
  if (moving || shifting || pulses.length || moveEnd || drag || panFrom || R.play) raf = requestAnimationFrame(frame);
  else { last = ts; nap = setTimeout(() => { nap = 0; if (!raf && active() && !document.hidden) raf = requestAnimationFrame(frame); }, onWall() ? 250 : 40); }
}
/* up close, a helper's small preview is swapped for the real picture */
function sharpen() {
  if (onWall()) { Wall.sharpen(N, cam, W, H, dpr); return; }
  if (cam.k * dpr < .95) return;
  for (const n of N.values()) {
    const im = n.d.type === 'helper' && !n.dead && n.r.media.querySelector('img.in'); if (!im || im._full) continue;
    const x = (n.x - cam.x) * cam.k + W / 2, y = (n.y - cam.y) * cam.k + H / 2;
    if (x > W || y > H || x + n.w * cam.k < 0 || y + n.h * cam.k < 0) continue;
    const it = lastOf(readyMedia(n.d)); if (!it || it.kind !== 'image') continue;
    const big = new Image(), key = n.mk; im._full = true;
    big.onload = () => { if (n.mk === key && im.isConnected) im.src = big.src; }; big.src = it.url;
  }
}
function resize() {
  const b = root.getBoundingClientRect(); if (!b.width) return;
  W = b.width; H = b.height; dpr = Math.min(1.5, window.devicePixelRatio || 1);
  cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr);
  for (const c of [lanesCv, mapCv]) { const r = c.getBoundingClientRect(); c.width = Math.max(1, Math.round(r.width * dpr)); c.height = Math.max(1, Math.round(r.height * dpr)); }
  drawn = 0; laneDirty = mapDirty = true;
  if (booted && !userMoved && !dir.on) fitAll(true);
  wake();
}
new ResizeObserver(() => { if (active()) resize(); }).observe(root);

/* ================================================================== small map */
let mapV = null;
function drawMap() {
  const w = mapCv.width, hh = mapCv.height, ns = alive(); if (!ns.length || w < 9) return;
  const b = boxOf(ns), pad = 160, bw = b[2] - b[0] + pad * 2, bh = b[3] - b[1] + pad * 2, k = Math.min(w / bw, hh / bh);
  const ox = (w - bw * k) / 2 - (b[0] - pad) * k, oy = (hh - bh * k) / 2 - (b[1] - pad) * k;
  mapV = { k, ox, oy };
  const i = insets(), all = (b[0] - cam.x) * cam.k + W / 2 >= 0 && (b[2] - cam.x) * cam.k + W / 2 <= W && (b[1] - cam.y) * cam.k + H / 2 >= 0 && (b[3] - cam.y) * cam.k + H / 2 <= H - i.b + 30;
  mapCv.classList.toggle('off', all && !mapCv.matches(':active'));     // nothing is out of sight: no need for a map
  mg.clearRect(0, 0, w, hh);
  for (const n of ns) {
    if (n.d.later) continue;
    const lit = n.d.state === 'working' || n.d.state === 'helpers';
    mg.fillStyle = n.d.state === 'needs' ? 'hsl(26 100% 58%)' : n.d.trouble ? '#ff5f6d' : n.d.type === 'place' ? 'rgba(255,220,170,.35)' : `hsla(${n.d.hue},75%,60%,${lit || n.d.type === 'you' || n.d.type === 'maker' ? .95 : n.d.type === 'pic' ? .5 : .35})`;
    mg.fillRect(ox + n.x * k, oy + n.y * k, Math.max(2, n.w * k), Math.max(2, n.h * k));
  }
  mg.strokeStyle = 'rgba(255,255,255,.75)'; mg.lineWidth = dpr;
  mg.strokeRect(ox + (cam.x - W / 2 / cam.k) * k, oy + (cam.y - H / 2 / cam.k) * k, W / cam.k * k, H / cam.k * k);
}
function mapGo(e) { if (!mapV) return; const r = mapCv.getBoundingClientRect(); goal.x = ((e.clientX - r.left) * dpr - mapV.ox) / mapV.k; goal.y = ((e.clientY - r.top) * dpr - mapV.oy) / mapV.k; goal.rate = 12; userMoved = true; directorOff(); wake(); }
mapCv.addEventListener('pointerdown', e => { mapCv.setPointerCapture(e.pointerId); mapGo(e); });
mapCv.addEventListener('pointermove', e => { if (e.buttons & 1) mapGo(e); });

/* ================================================================== timeline: a lane per session, a tick per action */
const LANE_L = 176; let laneRows = [], hoverX = null;
function timeRange() { const t1 = now(); return [t1 - P.span, t1]; }
function drawLanes() {
  const w = lanesCv.width / dpr, hh = lanesCv.height / dpr; if (w < 50) return;
  const [t0, t1] = timeRange(), X = t => LANE_L + (t - t0) / (t1 - t0) * (w - LANE_L - 14);
  lg.setTransform(dpr, 0, 0, dpr, 0, 0); lg.clearRect(0, 0, w, hh);
  const rows = [];
  for (const [o, own] of Object.entries(T.owners)) if (!own.hid) {
    const kids = [...T.by].filter(([x]) => x.startsWith('h' + own.key + ':'));
    const n = (T.by.get(o) ? T.by.get(o).ev.length - 1 - at(T.by.get(o).ev, t0) : 0) + kids.reduce((s, [, b]) => s + b.ev.length - 1 - at(b.ev, t0), 0);
    if (n > 0) rows.push({ o, own, kids, n });
  }
  rows.sort((a, b) => b.n - a.n); rows.splice(7); rows.sort((a, b) => (a.own.start || 0) - (b.own.start || 0));
  const lh = rows.length ? Math.min(20, (hh - 20) / rows.length) : 0;
  lg.font = '11px "Segoe UI Variable Text","Segoe UI",sans-serif'; lg.textBaseline = 'middle';
  const step = P.span <= 30 * MIN ? 5 * MIN : P.span <= 2 * HOUR ? 15 * MIN : HOUR;
  lg.textAlign = 'center';
  for (let t = Math.ceil(t0 / step) * step; t < t1; t += step) { const x = X(t); lg.fillStyle = 'rgba(255,255,255,.055)'; lg.fillRect(x, 0, 1, hh - 17); if (x < w - 34 && x > LANE_L + 16) { lg.fillStyle = '#77778c'; lg.fillText(fmtHM(t), x, hh - 7); } }
  lg.textAlign = 'left';
  rows.forEach((r, i) => {
    const y = i * lh + 1, hue = hueOf(r.own.sid || r.own.key), live = S.sessions.get(r.own.key);
    r.y = y; r.h = lh;
    lg.fillStyle = live && live.alive ? '#c9c9d6' : '#77778c';
    let s = (live && live.title) || r.own.title || 'Session'; if (lg.measureText(s).width > LANE_L - 30) { while (s.length > 4 && lg.measureText(s + '…').width > LANE_L - 30) s = s.slice(0, -1); s += '…'; }
    lg.fillText(s, 20, y + lh / 2);
    lg.fillStyle = `hsl(${hue} 80% 62%)`; lg.beginPath(); lg.arc(9, y + lh / 2, 3.2, 0, 7); lg.fill();
    lg.fillStyle = `hsla(${hue},60%,60%,.09)`; lg.fillRect(LANE_L, y + 1, w - LANE_L - 14, lh - 3);
    for (const [, b] of r.kids) { if (!b.ev.length) continue; const a = Math.max(t0, b.ev[0].ts), z = b.ev[b.ev.length - 1].ts; if (z > t0) { lg.fillStyle = `hsla(${hue},75%,58%,.2)`; lg.fillRect(X(a), y + 1, Math.max(2, X(z) - X(a)), lh - 3); } }
    const tick = (b, kid) => { for (let j = at(b.ev, t0) + 1; j < b.ev.length; j++) { const e = b.ev[j], big = e.kind === 'prompt'; lg.fillStyle = e.x ? '#ff5f6d' : famColor(e.family); lg.globalAlpha = big || e.x ? 1 : kid ? .5 : .8; const ph = big || e.x ? lh - 1 : e.act === 'edit' ? lh * .8 : lh * .5; lg.fillRect(X(e.ts), y + (lh - 1 - ph) / 2, big ? 2.4 : 1.4, ph); } lg.globalAlpha = 1; };
    for (const [, b] of r.kids) tick(b, true);
    if (T.by.get(r.o)) tick(T.by.get(r.o), false);
  });
  laneRows = rows;
  if (!rows.length) { lg.fillStyle = '#77778c'; lg.fillText(T.loaded ? 'Nothing happened in this stretch.' : 'Loading the past...', 20, hh / 2 - 8); }
  const line = (t, c, wd) => { const x = clamp(X(t), LANE_L, w - 14); lg.fillStyle = c; lg.fillRect(x - wd / 2, 0, wd, hh - 16); return x; };
  if (hoverX != null) { lg.fillStyle = 'rgba(255,255,255,.35)'; lg.fillRect(hoverX, 0, 1, hh - 16); }
  const x = line(clockT(), R.t == null ? '#5fdc8f' : '#ffc25c', 2);
  lg.beginPath(); lg.moveTo(x - 5, 0); lg.lineTo(x + 5, 0); lg.lineTo(x, 7); lg.fill();
  setText($('#sp-when'), R.t == null ? 'Live' : fmtHM(R.t) + ', ' + fmtDur(now() - R.t) + ' ago');
}
function timeAt(e) { const r = lanesCv.getBoundingClientRect(), [t0, t1] = timeRange(); return t0 + clamp((e.clientX - r.left - LANE_L) / (r.width - LANE_L - 14), 0, 1) * (t1 - t0); }
function scrub(t, keep) {
  directorOff();
  if (t > now() - 4000) { goLive(); return; }
  R.t = t; if (!keep) R.play = false;
  touch(); syncBar(); laneDirty = true; wake();
}
function goLive() { R.t = null; R.play = false; touch(); syncBar(); laneDirty = true; wake(); }
function playPause() {
  if (R.t == null) { R.t = Math.max(now() - P.span, T.first || 0); if (now() - R.t < 5000) { R.t = null; return; } R.play = true; } else R.play = !R.play;
  touch(); syncBar(); wake();
}
function stepReplay(dt) {
  const a = R.t, b = a + dt * 1000 * P.speed;
  let n = 0;
  for (const [o, l] of T.by) for (let i = at(l.ev, a) + 1; i < l.ev.length && l.ev[i].ts <= b && n < 10; i++) { show(o, l.ev[i]); n++; }
  R.t = b; laneDirty = true; touch();
  if (b >= now() - 1500) goLive();
}
lanesCv.addEventListener('pointerdown', e => {
  const r = lanesCv.getBoundingClientRect();
  if (e.clientX - r.left < LANE_L) { const row = laneRows.find(q => e.clientY - r.top >= q.y && e.clientY - r.top < q.y + q.h); if (row && onWall()) { const l = alive().filter(n => n.d.type === 'maker' && n.d.key === row.own.key), s = new Set(l.map(n => n.d.id)); if (l.length) { directorOff(); lookAt(...boxOf(alive().filter(n => s.has(n.d.id) || s.has(n.d.parent))), 1.4); userMoved = true; } } else if (row && N.has(row.o)) { select(row.o); flyTo(N.get(row.o)); } return; }
  lanesCv.setPointerCapture(e.pointerId); scrub(timeAt(e));
});
lanesCv.addEventListener('pointermove', e => {
  const r = lanesCv.getBoundingClientRect(), x = e.clientX - r.left, y = e.clientY - r.top;
  if ((e.buttons & 1) && lanesCv.hasPointerCapture(e.pointerId)) scrub(timeAt(e));
  hoverX = x >= LANE_L && x < r.width - 14 ? x : null; laneDirty = true;
  const row = hoverX != null && laneRows.find(q => y >= q.y && y < q.y + q.h);
  if (!row) { tip.hidden = true; return; }
  const t = timeAt(e), near = 5 * P.span / Math.max(200, r.width - LANE_L);
  let best = null, md = null;
  for (const o of [row.o, ...row.kids.map(q => q[0])]) {
    const b = T.by.get(o); if (!b) continue;
    for (const i of [at(b.ev, t), at(b.ev, t) + 1]) { const v = b.ev[i]; if (v && Math.abs(v.ts - t) < near && (!best || Math.abs(v.ts - t) < Math.abs(best.ts - t))) best = v; }
    const q = b.md[at(b.md, t)]; if (q && t - q.ts < near * 4 && q.kind !== 'audio' && (!md || q.ts > md.ts)) md = q;
  }
  if (!best && !md) { tip.hidden = true; return; }
  const kid = best && best.o !== row.o ? (T.owners[best.o] || {}).title : '';
  tip.replaceChildren(...[md && h('img', { src: md.thumb || md.url.replace('/file?', '/thumb?'), alt: '' }), h('b', { text: fmtHM(best ? best.ts : md.ts) + (kid ? ' · ' + kid : '') }), best && h('span', { text: doText(best) }), best && best.x && h('span', { class: 'bad', text: 'Failed: ' + best.x })].filter(Boolean));
  tip.hidden = false; tip.style.left = clamp(e.clientX, 150, innerWidth - 150) + 'px'; tip.style.bottom = innerHeight - dock.getBoundingClientRect().top + 8 + 'px';
});
lanesCv.addEventListener('pointerleave', () => { hoverX = null; tip.hidden = true; laneDirty = true; });

/* ================================================================== the director: a camera that finds the action */
const dir = { on: false, until: 0, target: null, shots: 0, heat: new Map(), told: new Set() };
function heatUp(o, v) { dir.heat.set(o, (dir.heat.get(o) || 0) * .8 + v); }
/* on the wall the camera walks along the lines, from the first picture to the last, starting with whoever hung one last */
function walk(ts) {
  if (ts < dir.until) return;
  const ls = [...M.nodes.values()].filter(d => d.type === 'maker' && !d.later).sort((a, b) => b.last - a.last), pics = o => alive().filter(n => n.d.type === 'pic' && !n.d.more && !n.d.later && n.d.o === o).sort((a, b) => a.d.when - b.d.when);
  const run = ls.flatMap(d => [N.get(d.id), ...pics(d.o)]).filter(Boolean), n = run[(run.findIndex(x => x.d.id === dir.target) + 1) % Math.max(1, run.length)];
  if (!n) { dir.until = ts + 3000; caption(null); return; }
  dir.target = n.d.id; dir.until = ts + (n.d.type === 'maker' ? 5000 : 4200); flyTo(n, 1.8, n.d.type === 'pic' ? 2 : 1.2); caption(n);
}
function direct(ts) {
  if (onWall()) { walk(ts); return; }
  for (const id of [...dir.told]) if (!M.troubles.some(d => d.id + d.trouble.kind === id)) dir.told.delete(id);
  const need = alive().find(n => n.d.state === 'needs' && dir.target !== n.d.id && dir.lastNeed !== n.d.id + (n.d.needs && n.d.needs.since))
    || alive().find(n => n.d.trouble && !dir.told.has(n.d.id + n.d.trouble.kind));      // each trouble gets one shot of its own
  if (ts < dir.until && !need) return;
  dir.shots++;
  let n = need, wide = false;
  if (need && need.d.state !== 'needs') dir.told.add(need.d.id + need.d.trouble.kind);
  else if (need) dir.lastNeed = need.d.id + (need.d.needs && need.d.needs.since);
  else {
    wide = dir.shots % 5 === 1;
    const c = alive().filter(x => (x.d.type === 'session' || x.d.type === 'helper') && (x.d.state === 'working' || x.d.state === 'helpers')).map(x => [x, (dir.heat.get(x.d.id) || 0) + (x.el.classList.contains('has-media') ? 1.5 : 0) + Math.max(0, 2 - (clockT() - x.d.last) / 30000) - (x.d.id === dir.target ? 99 : 0)]).sort((a, b) => b[1] - a[1]);
    n = c.length ? c[0][0] : null;
    for (const [k, v] of dir.heat) dir.heat.set(k, v * .5);
  }
  dir.until = ts + (wide || !n ? 7000 : 9000);
  if (wide || !n) { dir.target = null; fitAll(false, 1.5); caption(null); return; }
  dir.target = n.d.id;
  const near = M.links.filter(l => l.a === n.d.id && l.kind === 'place' && l.on).map(l => N.get(l.b)).filter(Boolean).slice(0, 1);
  const par = n.d.type === 'helper' ? [N.get(n.d.parent)].filter(Boolean) : [];
  if (dir.shots % 3 === 0 && (near.length || par.length)) lookAt(...boxOf([n, ...par, ...near]), 1.2, 1.5); else flyTo(n, 1.5, 1.45);
  caption(n);
}
function caption(n) {
  cap.classList.toggle('on', !!n);
  if (!n) return;
  if (onWall()) { const d = n.d, m = d.type === 'pic' ? M.nodes.get(d.parent) : d; cap.style.setProperty('--h', d.hue); cap.replaceChildren(h('span', { text: d === m ? d.by : 'Made by ' + m.title }), h('b', { text: d === m ? d.title : n.r.name.textContent }), h('p', { text: d === m ? d.count + ', ' + d.from : fmtHM(d.when) })); return; }
  cap.style.setProperty('--h', n.d.state === 'needs' ? 26 : n.d.trouble ? 355 : n.d.hue);
  const par = n.d.type === 'helper' && M.nodes.get(oS(n.d.key));
  cap.replaceChildren(h('span', { text: n.d.state === 'needs' ? 'Needs you' : n.d.trouble ? n.d.trouble.word : par ? 'Sub-Agent for ' + par.title : 'Master Agent' }), h('b', { text: n.d.title }), h('p', { text: (n.d.needs && n.d.needs.text) || (n.d.trouble && n.d.trouble.text) || (n.d.say ? n.d.say.label : n.d.act ? doText(n.d.act) : '') }));
}
function director(v) { dir.on = v; dir.until = 0; dir.target = null; if (!v) caption(null); else { select(null); wake(); } root.classList.toggle('directing', v); syncBar(); }
function directorOff() { if (dir.on) director(false); }

/* ================================================================== picking, dragging, panning */
let sel = null, drag = null, panFrom = null;
let cable = null, over = null;      // the cable whose handoff is open, and the one under the pointer
/* the cable at a spot on the screen, if it joins two who talk (a cable to a folder has nothing to read) */
function cableAt(sx, sy) {
  if (onWall()) return null;
  const r = root.getBoundingClientRect(), x = (sx - r.left - W / 2) / cam.k + cam.x, y = (sy - r.top - H / 2) / cam.k + cam.y;
  let best = null, near = 1;
  for (const l of M.links) {
    if (l.kind === 'place') continue;
    const a = N.get(l.a), b = N.get(l.b); if (!a || !b || a.dead || b.dead) continue;
    const c = curve(a, b), reach = Math.max(9 / cam.k, (l.w || 2) / 2 + 4 / cam.k);
    if (x < Math.min(c[0], c[2], c[4], c[6]) - reach || x > Math.max(c[0], c[2], c[4], c[6]) + reach || y < Math.min(c[1], c[3], c[5], c[7]) - reach || y > Math.max(c[1], c[3], c[5], c[7]) + reach) continue;
    let p = on(c, 0);
    for (let i = 1; i <= 32; i++) {
      const q = on(c, i / 32), dx = q[0] - p[0], dy = q[1] - p[1], u = clamp(((x - p[0]) * dx + (y - p[1]) * dy) / (dx * dx + dy * dy || 1), 0, 1);
      const far = Math.hypot(x - p[0] - u * dx, y - p[1] - u * dy) / reach; p = q;
      if (far < near) { near = far; best = l.a + '>' + l.b; }
    }
  }
  return best;
}
function overCable(id) { if (id === over) return; over = id; root.classList.toggle('on-cable', !!id); drawn = 0; wake(); }
function pickCable(id) { select(null); cable = id; panel.hidden = false; panelSig = ''; hand = null; drawPanel(); panelBody.scrollTop = 0; drawn = 0; wake(); }
function select(id) {
  if (sel && N.has(sel)) N.get(sel).el.classList.remove('sel');
  sel = id && !onWall() && N.has(id) ? id : null; cable = null;
  if (sel) N.get(sel).el.classList.add('sel');
  root.classList.toggle('has-sel', !!sel);
  panel.hidden = !sel; panelSig = '';
  if (sel) { drawPanel(); panelBody.scrollTop = 0; }
  drawn = 0; wake();
}
root.addEventListener('wheel', e => {
  if (e.target.closest('.sp-ui')) return;
  e.preventDefault(); directorOff();
  const r = root.getBoundingClientRect(); zoomAt(Math.exp(-clamp(e.deltaY, -240, 240) * (e.ctrlKey ? .008 : .0016)), e.clientX - r.left, e.clientY - r.top);
}, { passive: false });
root.addEventListener('pointerdown', e => {
  if (e.target.closest('.sp-ui') || e.target.closest('.print') || e.button > 1) return;
  if (!findBox.hidden) closeFind();
  const el = e.button === 0 && e.target.closest('.sn'), n = el && N.get(el.dataset.id);
  if (n && !onWall()) {
    const set = new Set([n]);
    if (n.d.type === 'session' && !e.shiftKey) for (const k of N.values()) if (k.d.type === 'helper' && k.d.key === n.d.key) set.add(k);
    drag = { n, set, x: e.clientX, y: e.clientY, from: new Map([...set].map(k => [k, [k.tx, k.ty]])), moved: false };
  } else panFrom = { x: e.clientX, y: e.clientY, cx: goal.x, cy: goal.y, moved: false, n };
  root.setPointerCapture(e.pointerId);
});
root.addEventListener('pointermove', e => {
  if (drag) {
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (!drag.moved && Math.hypot(dx, dy) < 5) return;
    if (!drag.moved) { drag.moved = true; directorOff(); root.classList.add('dragging'); }
    for (const [k, p] of drag.from) { k.tx = k.x = p[0] + dx / cam.k; k.ty = k.y = p[1] + dy / cam.k; }
    wake();
  } else if (panFrom) {
    const dx = e.clientX - panFrom.x, dy = e.clientY - panFrom.y;
    if (!panFrom.moved && Math.hypot(dx, dy) < 4) return;
    if (!panFrom.moved) { panFrom.moved = true; directorOff(); root.classList.add('panning'); }
    goal.x = panFrom.cx - dx / goal.k; goal.y = panFrom.cy - dy / goal.k; goal.rate = 30; userMoved = true; wake();
  } else overCable(e.target.closest('.sp-ui') || e.target.closest('.sn') ? null : cableAt(e.clientX, e.clientY));
});
function release() {
  if (drag) {
    if (drag.moved) { P.pos[drag.n.d.pid] = [drag.n.tx, drag.n.ty].map(Math.round); for (const k of drag.set) if (P.pos[k.d.pid]) P.pos[k.d.pid] = [k.tx, k.ty].map(Math.round); save(); syncBar(); }
    else select(sel === drag.n.d.id ? null : drag.n.d.id);
  } else if (panFrom && !panFrom.moved) { if (panFrom.n && onWall()) { const d = panFrom.n.d; directorOff(); if (d.type === 'maker') flyTo(panFrom.n); else if (d.p) Wall.open(d, M.nodes.get(d.parent)); } else { const c = !panFrom.n && cableAt(panFrom.x, panFrom.y); if (c && c !== cable) { directorOff(); pickCable(c); } else select(null); } }
  drag = panFrom = null; root.classList.remove('dragging', 'panning');
}
root.addEventListener('pointerup', release);
for (const [ev, v] of [['pointerover', true], ['pointerout', false]]) world.addEventListener(ev, e => { const el = onWall() && e.target.closest('.sn'), n = el && !el.contains(e.relatedTarget) && N.get(el.dataset.id); if (n) Wall.hover(n, v); });
root.addEventListener('pointerleave', () => overCable(null));
root.addEventListener('pointercancel', () => { drag = panFrom = null; root.classList.remove('dragging', 'panning'); });
root.addEventListener('dblclick', e => {
  if (e.target.closest('.sp-ui') || e.target.closest('.print')) return;
  // the pointer is captured while it is down, so ask the page what is really under it
  const el = (document.elementsFromPoint(e.clientX, e.clientY).find(x => x.closest && x.closest('.sn')) || root).closest('.sn'), n = el && N.get(el.dataset.id);
  if (n) { if (!onWall()) { directorOff(); select(n.d.id); flyTo(n); } } else fitAll();
});

/* ================================================================== the side panel: everything about one node */
let panelSig = '';
const stuckFor = d => 'This has been going on for ' + span(M.t - d.trouble.since) + ', since ' + fmtHM(d.trouble.since) + '.';
const evRow = (e, who) => h('div', { class: 'pe' + (e.kind === 'say' ? ' say' : e.kind === 'prompt' ? ' ask' : '') }, h('span', { class: 'pe-i', style: 'color:' + famColor(e.family) }, icon(e.family || 'other')), h('div', null, who && h('em', { text: who }), h('span', { text: doText(e) }), e.x && h('span', { class: 'bad', text: 'Failed: ' + e.x })), h('time', { text: fmtHM(e.ts) }));
const sec = (t, ...k) => h('section', null, h('h3', { text: t }), ...k);
const resultOf = (o, c) => { const b = T.by.get(o), e = b && b.ev.slice(-60).find(x => x.c === c); return e ? (e.end || 0) + (e.x || '') : ''; };
const go = (id, text, hue) => h('button', { class: 'pgo', type: 'button', style: '--h:' + hue, onclick: () => { select(id); flyTo(N.get(id)); } }, h('i'), h('span', { text }));
/* bars: who used how much. rows = [node id or null, name, hue, dollars] */
const bars = rows => { const top = Math.max(.01, ...rows.map(r => r[3])), sum = rows.reduce((s, r) => s + r[3], 0) || 1; return h('div', { class: 'p-used' }, ...rows.map(([id, name, hue, v]) => h(id ? 'button' : 'div', { class: 'pu', style: `--h:${hue};--w:${(v / top * 100).toFixed(1)}%`, ...(id ? { type: 'button', onclick: () => { select(id); flyTo(N.get(id)); } } : {}) }, h('span', { text: name }), h('b', { text: usd(v) }), h('em', { text: Math.round(v / sum * 100) + '%' }), h('i')))); };
/* an order or a report as it was written, with its headings, bold words and code */
function prose(text) {
  const line = s => s.split(/(\*\*[^*\n]+\*\*|`[^`\n]+`)/).filter(Boolean).map(p => /^\*\*.+\*\*$/.test(p) ? h('b', { text: p.slice(2, -2) }) : /^`.+`$/.test(p) ? h('code', { text: p.slice(1, -1) }) : p);
  const out = []; let code = null;
  for (const l of text.split(/\r?\n/)) {
    if (/^\s*```/.test(l)) { if (code) { out.push(h('pre', { text: code.join('\n') })); code = null; } else code = []; continue; }
    if (code) { code.push(l); continue; }
    const m = l.match(/^\s*(#{1,6}\s+|[-*]\s+|\d+[.)]\s+)?(.*)$/), k = m[1] || '';
    if (!m[2].trim()) continue;
    out.push(k[0] === '#' ? h('h4', null, ...line(m[2])) : k ? h('p', { class: 'li' }, h('span', { text: /^\d/.test(k) ? k.trim() : '•' }), h('span', null, ...line(m[2]))) : h('p', null, ...line(m[2])));
  }
  if (code) out.push(h('pre', { text: code.join('\n') }));
  return out;
}
let hand = null;          // { id, sig, data } of the open handoff
const unfolded = new Set();
function letter(id, cls, title, ts, text) {
  const key = id + cls + ts, long = text.length > 700 || text.split('\n').length > 14, body = h('div', { class: 'ho-t' + (long && !unfolded.has(key) ? ' cut' : '') }, ...prose(text));
  const more = long && h('button', { type: 'button', class: 'ho-more', text: unfolded.has(key) ? 'Show less' : 'Show all of it', onclick: () => { const all = body.classList.toggle('cut'); if (all) unfolded.delete(key); else unfolded.add(key); more.textContent = all ? 'Show all of it' : 'Show less'; } });
  return h('section', { class: 'ho ' + cls }, h('h3', null, title, ts ? h('time', { text: fmtHM(ts) }) : null), body, more);
}
function drawCable() {
  const [a, b] = cable.split('>').map(x => M.nodes.get(x)); if (!a || !b) return;
  const mine = a.type === 'you', ev = T.by.get(b.id), t = clockT(), ends = T.ends[b.id] || [];
  const lastAsk = ev ? ev.ev.reduce((x, e) => e.kind === 'prompt' ? e.ts : x, 0) : 0, want = [cable, b.key, lastAsk, ends[ends.length - 1] || 0, b.state].join('|');
  if (!hand || hand.sig !== want) {
    const mineNow = hand = { sig: want, data: hand && hand.data };
    fetch('/api/handoff?o=' + encodeURIComponent(b.id)).then(r => r.ok ? r.json() : { turns: [] }, () => ({ turns: [], lost: true })).then(j => { if (hand === mineNow) { hand.data = j; panelSig = ''; if (cable) drawPanel(); } });
  }
  const sig = [want, !!hand.data, b.title, a.title, b.state, R.t == null ? '' : Math.floor(t / 1000), hand.data && hand.data.turns.length].join('|');
  if (sig === panelSig) return; panelSig = sig;
  panel.style.setProperty('--h', b.hue);
  setText($('#sp-panel-k'), mine ? 'You and a Master Agent' : 'Handoff'); setText($('#sp-panel-t'), b.title);
  const out = [h('div', { class: 'ho-who' }, go(a.id, mine ? 'You' : a.title, a.hue), h('em', { text: 'to' }), go(b.id, b.title, b.hue))], keep = panelBody.scrollTop;
  if (!hand.data) out.push(h('p', { class: 'p-note', text: 'Reading…' }));
  else {
    const turns = hand.data.turns.filter(x => x.askTs <= t), n = turns.length, busy = ['working', 'helpers', 'needs', 'quiet'].includes(b.state);
    if (!n) out.push(h('p', { class: 'p-note', text: hand.data.lost ? 'Agent Theater did not answer. Close it and open it again.' : 'Nothing written down for this one' + (R.t == null ? '.' : ' yet at this time.') }));
    turns.map((x, i) => {
      const said = x.say && x.sayTs <= t;
      const back = said ? letter(b.id, 'back', mine ? 'It answered' : 'It reported back', x.sayTs, x.say)
        : h('section', { class: 'ho back' }, h('h3', { text: mine ? 'It answered' : 'It reported back' }), h('p', { class: 'p-note', text: i < n - 1 ? 'No answer before the next message.' : busy ? 'Not yet. It is still working.' : 'It stopped without a written report.' }), i === n - 1 && b.say && busy ? h('p', { class: 'p-quote', text: 'Last thing it said: ' + b.say.label }) : null);
      return h('div', { class: 'ho-pair' }, letter(b.id, 'ask', mine ? 'You asked' : i ? 'Then it was told' : 'It was asked to', x.askTs, x.ask), back);
    }).reverse().forEach((x, i) => { if (i === n - 1 && n > 1 && hand.data.left) out.push(h('p', { class: 'p-note', text: hand.data.left + ' older messages in between are left out.' })); out.push(x); });
  }
  panelBody.replaceChildren(...out); panelBody.scrollTop = keep;
}
function drawPanel() {
  if (cable) { drawCable(); return; }
  const n = N.get(sel), d = n && M.nodes.get(sel); if (!d) return;
  const lastE = d.events && d.events[d.events.length - 1];
  const sig = [sel, d.state, d.title, lastE && lastE.ts, (d.media || []).length, d.n, d.usage && d.usage.percent, d.trouble && d.trouble.text, d.type === 'you' ? '' : usd(d.all || d.used || 0), lastE && lastE.c && resultOf(d.id, lastE.c), d.type === 'you' ? d.need.length + '/' + d.busy : '', Math.floor(M.t / 30000)].join('|');
  if (sig === panelSig) return; panelSig = sig;
  panel.style.setProperty('--h', d.state === 'needs' ? 26 : d.hue);
  const out = [], keep = panelBody.scrollTop;
  if (d.type === 'you') {
    setText($('#sp-panel-k'), 'You'); setText($('#sp-panel-t'), d.need.length ? 'Waiting for you' : 'Nothing is waiting for you');
    for (const x of d.need) out.push(sec(x.title, h('p', { class: 'p-need', text: (x.needs && x.needs.text) || 'Needs you' }), go(x.id, 'Fly there', 26)));
    if (M.troubles.length) out.push(sec('May be stuck', ...M.troubles.map(x => h('div', { class: 'p-clash' }, go(x.id, x.title, x.hue), h('p', { text: x.trouble.text }), h('p', { class: 'p-why', text: stuckFor(x) })))));
    const spent = [...T.used.keys()].map(o => { const x = M.nodes.get(o), w = T.owners[o]; return { id: x ? o : null, title: (x && x.title) || (w && w.title) || '', hue: x ? x.hue : w ? hueOf(w.sid || w.key) : 240, own: usedLately(o, M.t) }; }).filter(x => x.own > .01 && x.title).sort((a, b) => b.own - a.own);
    if (spent.length) {
      const rest = d.lately - spent.slice(0, 8).reduce((s, x) => s + x.own, 0), rows = spent.slice(0, 8).map(x => [x.id, x.title, x.hue, x.own]);
      if (rest > .05) rows.push([null, 'Everyone else', 240, rest]);
      out.push(sec('Who used the most, last 8 hours', bars(rows), h('p', { class: 'p-note', text: 'About what this would cost at API prices, counted from each reply. A thicker cable means more of it.' })));
    }
    const ses = [...M.nodes.values()].filter(x => x.type === 'session' && x.say);
    if (ses.length) out.push(sec('Last thing each session told you', ...ses.sort((a, b) => b.say.ts - a.say.ts).map(x => h('div', { class: 'p-said' }, go(x.id, x.title, x.hue), h('p', { text: x.say.label })))));
  } else if (d.type === 'place') {
    setText($('#sp-panel-k'), 'Project folder'); setText($('#sp-panel-t'), d.title);
    out.push(h('p', { class: 'p-path', text: d.path }));
    if (d.clash.length) out.push(sec('Two agents changed the same file', ...d.clash.map(f => h('div', { class: 'p-clash' }, h('b', { text: basename(f.path) }), h('p', { text: 'Both edited it in the last 30 minutes. One may undo the other.' }), ...[...f.edits.keys()].map(o => go(o, M.nodes.get(o) ? M.nodes.get(o).title : 'an agent', M.nodes.get(o) ? M.nodes.get(o).hue : 0))))));
    out.push(sec('Who is working here', ...[...d.who].sort((a, b) => b[1] - a[1]).map(([o, ts]) => { const x = M.nodes.get(o); return x && h('div', { class: 'p-who' }, go(o, x.title, x.hue), h('time', { text: fmtAgo(M.t - ts) })); })));
    if (d.files.size) out.push(sec('Files opened or changed', ...[...d.files.values()].sort((a, b) => b.ts - a.ts).slice(0, 20).map(f => h('div', { class: 'p-file', title: f.path }, h('i', { style: 'background:' + hueCss(f.by) }), h('span', { text: basename(f.path) }), h('em', { text: f.act === 'edit' ? 'edited' : 'read' }), h('time', { text: fmtAgo(M.t - f.ts) })))));
    out.push(sec('What happened here', ...d.recent.sort((a, b) => b.e.ts - a.e.ts).slice(0, 25).map(x => evRow(x.e, M.nodes.get(x.o) && M.nodes.get(x.o).title))));
  } else {
    const par = d.type === 'helper' && M.nodes.get(d.parent);
    setText($('#sp-panel-k'), par ? 'Sub-Agent' : 'Master Agent'); setText($('#sp-panel-t'), d.title);
    if (d.state === 'needs') out.push(h('p', { class: 'p-need', text: d.needs.text }));
    if (d.trouble) out.push(h('div', { class: 'p-clash' }, h('b', { text: d.trouble.word }), h('p', { text: d.trouble.text }), h('p', { text: stuckFor(d) }), d.trouble.what && h('p', { class: 'p-why', text: doText(d.trouble.what) }), d.trouble.why && h('p', { class: 'p-why', text: d.trouble.why })));
    const ck = clockOf(d), facts = [[n.r.pill.textContent, 'state'], [ck && ck[0].replace(/^[a-z]+ /, ''), d.state === 'needs' ? 'waiting for you' : d.took ? 'took' : d.type === 'session' ? 'since your message' : 'on this job'], [d.step && span(M.t - d.step), 'on this step'], [modelName(d.model), 'model']];
    if (R.t == null && d.usage) { if (typeof d.usage.percent === 'number') facts.push([d.usage.percent + '%', 'memory used']); }
    facts.push([usd(d.type === 'session' ? Math.max(d.all || 0, (R.t == null && d.usage && d.usage.costUsd) || 0) : d.used), 'at API prices']);
    out.push(h('div', { class: 'p-facts' }, ...facts.filter(f => f[0]).map(f => h('div', null, h('b', { text: f[0] }), h('span', { text: f[1] })))));
    const acts = h('div', { class: 'p-acts' });
    if (R.t == null) acts.append(h('button', { type: 'button', text: 'Open in Focus', onclick: () => { const m = S.sessions.get(d.key); if (m) { m.selHelper = d.hid || null; const c = S.cards.get(d.key); if (c) c.dirty(63); AT.setView('focus', d.key); } } }));
    acts.append(h('button', { type: 'button', text: par ? 'Read the handoff' : 'Read your messages', onclick: () => pickCable(d.parent + '>' + d.id) }));
    acts.append(h('button', { type: 'button', text: 'Zoom in', onclick: () => flyTo(N.get(d.id)) }));
    out.push(acts);
    if (par) out.push(sec('Started by', go(par.id, par.title, par.hue)));
    if (d.type === 'session' && kidsOf(d.key).length) {
      const rows = [[null, 'The session itself', d.hue, d.used], ...kidsOf(d.key).map(o => [N.has(o) && !N.get(o).dead ? o : null, (T.owners[o] && T.owners[o].title) || 'An older helper', d.hue, usedAt(o, M.t)])].filter(r => r[3] >= .01).sort((a, b) => b[3] - a[3]);
      const more = rows.splice(9), told = (R.t == null && d.usage && d.usage.costUsd) || 0;
      if (more.length) rows.push([null, more.length + ' more', d.hue, more.reduce((s, r) => s + r[3], 0)]);
      if (told > d.all * 1.03) rows.push([null, 'Not tied to one agent', 240, told - d.all]);
      if (rows.length) out.push(sec('Where it went', bars(rows)));
    }
    if (d.say) out.push(sec('Last said', h('p', { class: 'p-quote', text: d.say.label })));
    const kids = [...M.nodes.values()].filter(x => x.type === 'helper' && x.parent === d.id);
    if (kids.length) out.push(sec('Sub-Agents', ...kids.map(x => { const c = clockOf(x); return h('div', { class: 'p-who' }, go(x.id, x.title, x.hue), c && h('time', { text: c[0] })); })));
    const md = readyMedia(d);
    if (md.length) out.push(sec('Pictures, video and sound', h('div', { class: 'p-media' }, ...md.slice(-12).reverse().map(it => h('button', { type: 'button', title: it.name, onclick: () => AT.openLightbox(it, md) }, ...(it.kind === 'audio' ? [icon('audio')] : [h('img', { alt: '', loading: 'lazy', src: it.thumb || it.url.replace('/file?', '/thumb?') })]))))));
    const b = T.by.get(d.id), cnt = {};
    if (b) for (let i = at(b.ev, M.t); i >= 0; i--) if (b.ev[i].kind === 'tool') cnt[b.ev[i].family] = (cnt[b.ev[i].family] || 0) + 1;
    const tot = Object.values(cnt).reduce((x, y) => x + y, 0);
    if (tot) { const c = Object.entries(cnt).sort((x, y) => y[1] - x[1]); out.push(sec('How it has worked: ' + tot + (tot === 1 ? ' action' : ' actions'), h('div', { class: 'p-mix' }, ...c.map(([f, v]) => h('i', { style: `flex:${v};background:${famColor(f)}` }))), h('div', { class: 'p-key' }, ...c.slice(0, 6).map(([f, v]) => h('span', null, h('i', { style: 'background:' + famColor(f) }), (FAM_WORD[f] || 'Other') + ' ' + v))))); }
    const pl = [...M.nodes.values()].filter(x => x.type === 'place' && x.who.has(d.id));
    if (pl.length) out.push(sec('Works in', ...pl.map(x => go(x.id, x.title, 38))));
    if (d.events && d.events.length) { const res = new Map((b ? b.ev : []).filter(e => e.c && e.x && e.end <= M.t).map(e => [e.c, e.x])); out.push(sec('Step by step', ...d.events.slice(-40).reverse().map(e => evRow({ ...e, x: res.get(e.c) })))); }
  }
  panelBody.replaceChildren(...out.filter(Boolean)); panelBody.scrollTop = keep;
}
$('#sp-panel-x').addEventListener('click', () => select(null));

/* ================================================================== find anything */
let hits = [], hit = 0;
function openFind() { findBox.hidden = false; findQ.value = ''; fillFind(); findQ.focus(); }
function closeFind() { findBox.hidden = true; findQ.blur(); }
function fillFind() {
  const q = findQ.value.trim().toLowerCase(), word = { session: 'Master Agent', helper: 'Sub-Agent', place: 'Folder', maker: 'Everything it made', pic: 'Picture' };
  const score = d => d.state === 'needs' ? 9 : d.state === 'working' ? 5 : d.type === 'session' ? 3 : 1;
  hits = [];
  for (const d of M.nodes.values()) {
    if (d.type === 'you' || d.more || d.later) continue;
    const file = q && d.files && [...d.files.keys()].find(f => basename(f).toLowerCase().includes(q));
    if (!q || (d.title || '').toLowerCase().includes(q) || file) hits.push({ d, sub: file ? 'has ' + basename(file) : d.type === 'place' ? word.place : word[d.type] + (d.act ? ' · ' + doText(d.act) : '') });
  }
  hits.sort((a, b) => score(b.d) - score(a.d)); hits = hits.slice(0, 9); hit = 0;
  findList.replaceChildren(...(hits.length ? hits.map((x, i) => h('button', { type: 'button', class: i === hit ? 'on' : '', style: '--h:' + x.d.hue, onclick: () => pickHit(i) }, h('i'), h('b', { text: x.d.title }), h('span', { text: x.sub }))) : [h('p', { text: 'Nothing on the map has that name.' })]));
}
function pickHit(i) { const x = hits[i]; if (!x) return; closeFind(); directorOff(); select(x.d.id); flyTo(N.get(x.d.id)); }
findQ.addEventListener('input', fillFind);
findQ.addEventListener('keydown', e => {
  if (e.key === 'Escape') { e.stopPropagation(); closeFind(); }
  else if (e.key === 'Enter') { e.preventDefault(); pickHit(hit); }
  else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); if (hits.length) { hit = (hit + (e.key === 'ArrowDown' ? 1 : hits.length - 1)) % hits.length; [...findList.children].forEach((b, j) => b.classList.toggle('on', j === hit)); } }
});

/* ================================================================== buttons and keys */
function syncBar() {
  for (const b of document.querySelectorAll('#sp-layout button')) b.setAttribute('aria-pressed', String(b.dataset.l === P.layout));
  for (const b of document.querySelectorAll('#sp-span button')) b.setAttribute('aria-pressed', String(+b.dataset.s === P.span));
  for (const b of document.querySelectorAll('#sp-speed button')) b.setAttribute('aria-pressed', String(+b.dataset.x === P.speed));
  $('#sp-director').setAttribute('aria-pressed', String(dir.on));
  $('#sp-tidy').hidden = !Object.keys(P.pos).some(k => [...M.nodes.values()].some(d => d.pid === k));
  $('#sp-live').setAttribute('aria-pressed', String(R.t == null));
  const p = $('#sp-play'); if (p._s !== R.play) { p._s = R.play; p.replaceChildren(icon(R.play ? 'pause' : 'play')); p.title = R.play ? 'Pause (Space)' : 'Replay what happened (Space)'; p.setAttribute('aria-label', p.title); }
  root.classList.toggle('no-dock', !P.dock);
  $('#sp-dockt').setAttribute('aria-pressed', String(P.dock));
}
function setLayout(l) {
  const over = onWall() !== (l === 'wall');
  if (over) { select(null); directorOff(); hoverX = null; }
  P.layout = l; if (l !== 'wall') P.map = l;
  root.dataset.layout = l; save(); layoutSig = '';
  if (over) { reconcile(); for (const n of alive()) { n.x = n.tx; n.y = n.ty; } } else { layout(); reconcile(); }
  fitAll(over); syncBar();
}
const toMap = () => { if (onWall()) setLayout(P.map); };      // what is asked for is on the map, not on the wall
function tidy() { P.pos = {}; save(); layout(); fitAll(); syncBar(); }
function toggleDock() { P.dock = !P.dock; save(); syncBar(); resize(); if (!userMoved) fitAll(); }
function cinema(v) { root.classList.toggle('cinema', v); document.body.classList.toggle('sp-cinema', v); requestAnimationFrame(resize); }
for (const b of document.querySelectorAll('#sp-layout button')) b.addEventListener('click', () => setLayout(b.dataset.l));
for (const b of document.querySelectorAll('#sp-span button')) b.addEventListener('click', () => { P.span = +b.dataset.s; if (R.t != null && R.t < now() - P.span) goLive(); save(); syncBar(); laneDirty = true; touch(); wake(); });
for (const b of document.querySelectorAll('#sp-speed button')) b.addEventListener('click', () => { P.speed = +b.dataset.x; save(); syncBar(); });
$('#sp-fit').addEventListener('click', () => { directorOff(); fitAll(); });
$('#sp-tidy').addEventListener('click', tidy);
$('#sp-director').addEventListener('click', () => director(!dir.on));
$('#sp-findb').addEventListener('click', openFind);
for (const id of ['#sp-dockt', '#sp-dockx', '#sp-docko']) $(id).addEventListener('click', toggleDock);
$('#sp-hide').addEventListener('click', () => cinema(true));
$('#sp-live').addEventListener('click', goLive);
$('#sp-play').addEventListener('click', playPause);
$('#sp-clash').addEventListener('click', () => { toMap(); const d = [...M.nodes.values()].find(x => x.clash && x.clash.length); if (d) { directorOff(); select(d.id); flyTo(N.get(d.id)); } });
$('#sp-trouble').addEventListener('click', () => { toMap(); const l = M.troubles; if (!l.length) return; const d = l[(l.findIndex(x => x.id === sel) + 1) % l.length]; directorOff(); select(d.id); flyTo(N.get(d.id)); });
let stop = -1;
function cycle(step) {
  if (onWall()) { const l = alive().filter(n => n.d.type === 'maker' && !n.d.later); if (l.length) { stop = stop < 0 && step < 0 ? l.length - 1 : (stop + step + l.length) % l.length; directorOff(); flyTo(l[stop]); } return; }
  const l = [...M.nodes.values()].filter(d => d.type === 'session' || d.type === 'helper'); if (!l.length) return;
  const i = l.findIndex(d => d.id === sel), d = l[i < 0 ? (step > 0 ? 0 : l.length - 1) : (i + step + l.length) % l.length];
  directorOff(); select(d.id); flyTo(N.get(d.id));
}
window.addEventListener('keydown', e => {
  if (!active() || !$('#lightbox').hidden || e.altKey || e.metaKey) return;
  if (/^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName || '') && e.target.type !== 'range') return;
  const k = e.key.toLowerCase();
  if (e.ctrlKey && k !== 'k') return;
  const r = { k: () => openFind(), '/': openFind, f: () => { directorOff(); fitAll(); }, d: () => director(!dir.on), t: tidy, w: () => setLayout(onWall() ? P.map : 'wall'), h: () => cinema(!root.classList.contains('cinema')), l: goLive, b: toggleDock,
    ' ': playPause, arrowright: () => cycle(1), arrowleft: () => cycle(-1), '+': () => zoomAt(1.25, W / 2, H / 2), '=': () => zoomAt(1.25, W / 2, H / 2), '-': () => zoomAt(.8, W / 2, H / 2) }[k];
  if (!r) return;
  if (k === ' ' && e.target.tagName === 'BUTTON') e.target.blur();
  e.preventDefault(); r();
});
document.addEventListener('visibilitychange', () => { for (const v of world.querySelectorAll('video')) gateVideo(v); if (!document.hidden && active()) { touch(); wake(); } });
setInterval(() => { if (active() && !document.hidden) touch(); }, 5000);   // ages, fading cables, helpers going quiet

/* ================================================================== what app.js calls */
window.AgentSpace = {
  onView(v) {
    if (v !== 'space') { cinema(false); if (dir.on) director(false); for (const x of world.querySelectorAll('video')) x.pause(); return; }
    resize(); syncBar(); loadTape(); touch(); wake();
    for (const x of world.querySelectorAll('video')) gateVideo(x);
  },
  onSnapshot() { if (active()) { loadTape(); touch(); } },
  onMessage(msg) {
    const t = msg.type, d = msg.data || {};
    if (msg.key == null || msg.key === 'studio') { if (t === 'plan') touch(); return; }
    const o = msg.helperId ? oH(msg.key, msg.helperId) : oS(msg.key);
    if (T.loaded && (t === 'event' || t === 'media')) {
      if (!T.owners[o]) { const m = S.sessions.get(msg.key), hp = msg.helperId && m && m.helpers.get(msg.helperId); T.owners[o] = { key: msg.key, sid: m && m.sessionId, start: m && m.startedAt, hid: msg.helperId, title: hp ? hp.description : m && m.title, parentId: hp ? hp.parentId : '', model: hp ? hp.model : '' }; }
      if (t === 'event') insert(lane(o).ev, { ...d, o }); else if (d.state === 'ready') insert(lane(o).md, { ...d, o });
    }
    if (t === 'result') { const b = T.by.get(o); if (b) for (let i = b.ev.length - 1; i >= 0 && i > b.ev.length - 200; i--) if (b.ev[i].c === d.c) { b.ev[i].end = d.end; if (d.x) { b.ev[i].x = d.x; laneDirty = true; } break; } }
    if (t === 'turn') (T.ends[o] || (T.ends[o] = [])).push(d.end);
    if (t === 'used' && d.p) { let l = T.used.get(o); if (!l) T.used.set(o, l = []); const z = l[l.length - 1]; if (z && z[0] >= d.p[0]) z[1] = d.p[1]; else l.push(d.p); }
    if (t === 'used' && d.run && T.runs) { const l = T.runs.get(o) || []; if (l[l.length - 1] !== d.run) T.runs.set(o, [...l, d.run]); }
    if (t === 'session' || t === 'helper') {     // names and models change; a cleared window starts over
      const own = T.owners[o]; if (own) { if (t === 'session' && own.sid && d.sessionId && d.sessionId !== own.sid) loadTape(); if (d.title) own.title = d.title; if (d.description) own.title = d.description; if (t === 'helper' && d.finished) own.end = d.lastActivity; }
    }
    if (!active()) return;
    touch();
    if (R.t == null && t === 'result' && d.x) ring(o, '#ff5f6d', true);
    if (R.t == null && (t === 'event' || t === 'media')) {
      heatUp(o, t === 'media' ? 3 : 1);
      if (t === 'event') setTimeout(() => show(o, d), 140);      // after the new place, if any, is on the map
      else if (d.state === 'ready' && d.role === 'made') ring(o, FAM.image, true);
    }
  },
  jump(key) { toMap(); const n = N.get(oS(key)); if (n) { directorOff(); if (R.t != null) goLive(); select(n.d.id); flyTo(n); } },
  escape() {
    if (!findBox.hidden) closeFind(); else if (root.classList.contains('cinema')) cinema(false); else if (dir.on) director(false); else if (sel || cable) select(null); else if (R.t != null) goLive(); else fitAll();
  },
  _t: { N, T, R, P, cam, goal, dir, pulses, rings, get M() { return M; }, get sel() { return sel; }, get cable() { return cable; }, cableAt, pickCable, on, select, fitAll, flyTo, usedAt, scrub, goLive, playPause, setLayout, tidy, director, cinema, openFind, reconcile, loadTape, curve },
};
root.dataset.layout = P.layout; syncBar();
window.AgentSpace.onView(document.body.dataset.view);
})();
