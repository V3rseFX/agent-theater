/* The picture wall: a third layout of the Space view. Every picture and video the agents made hangs on a line that starts
   at whoever made it, oldest first, so you can follow one thing from its first sketch to the final.
   space.js owns the camera, the nodes and the clock; this file says which pictures hang where. */
(() => {
'use strict';
const AT = window.AT; if (!AT) return;
const { h, fmtHM, hueOf } = AT;
const TH = 220, CAP = 36, GAP = 34, PLAQUE = 320, ROW = TH + CAP + 58;      // sizes on the wall
const STACK = 6, MOST = 24, MAKERS = 40, FRESH = 90000, DAY = 8 * 3600e3;
const ratios = new Map(), broken = new Set();        // path -> width / height, and files that will not load

const mtimeOk = it => it.mtime && it.mtime <= it.ts + 1000 && it.mtime > it.ts - DAY;
/* made by an agent: it was written while they worked. Not on the wall: screenshots of a web page, and old files somebody only looked at */
const wanted = it => it.state === 'ready' && (it.kind === 'image' || it.kind === 'video') && it.src !== 'result' && !/^\/cache\//.test(it.url) && !broken.has(it.path) && (it.role === 'made' || mtimeOk(it));
const whenOf = it => mtimeOk(it) ? Math.min(it.mtime, it.ts) : it.ts;
const fileKey = p => String(p).toLowerCase();

/* a frame is only a number: its folder says what it is */
const folder = it => String(it.dir || '').split(/[\\/]/).filter(x => x && !/^(new|out|frames?|tmp|temp|png)$/i.test(x)).pop() || it.name;
/* T = the tape, from = oldest time shown, t = the moment looked at, names = the live map's nodes (for the newest titles) */
function model(T, from, t, names) {
  const size = new Map(), at = new Map();
  for (const [, b] of T.by) for (const it of b.md) if (it.g) size.set(it.g, Math.max(size.get(it.g) || 0, it.gn || 0));
  for (const [o, b] of T.by) {
    if (o === 'studio') continue;
    for (const it of b.md) {
      const when = whenOf(it); if (when < from || !wanted(it)) continue;
      const stack = it.g && size.get(it.g) >= STACK, key = stack ? 'g:' + it.g : 'f:' + fileKey(it.path);
      const sure = (it.tool !== 'folder watch' ? 2 : 0) + (o[0] === 'h' ? 1 : 0);       // two agents by one folder: the one that named the file made it
      let p = at.get(key); if (!p) at.set(key, p = { key, o, sure, stack, items: new Map(), when: 0, first: Infinity });
      if (sure > p.sure) { p.sure = sure; p.o = o; }
      const old = p.items.get(it.path); if (!old || old.ts <= it.ts) p.items.set(it.path, it);
      p.when = Math.max(p.when, when); p.first = Math.min(p.first, when); if (stack) p.n = size.get(it.g);
    }
  }
  const by = new Map();
  for (const p of at.values()) { let l = by.get(p.o); if (!l) by.set(p.o, l = []); l.push(p); }
  let makers = [...by].map(([o, l]) => { l.sort((a, b) => a.when - b.when || (a.key < b.key ? -1 : 1)); return { o, l, own: T.owners[o] || {} }; });
  makers.sort((a, b) => b.l[b.l.length - 1].when - a.l[a.l.length - 1].when); makers = makers.slice(0, MAKERS);
  const start = new Map(); for (const m of makers) { const k = m.own.sid || m.own.key || m.o; start.set(k, Math.min(start.get(k) || Infinity, m.l[0].first)); m.k = k; }
  makers.sort((a, b) => start.get(a.k) - start.get(b.k) || (a.k < b.k ? -1 : a.k > b.k ? 1 : 0) || a.l[0].first - b.l[0].first);
  const nodes = new Map();
  for (const m of makers) {
    const live = names.get(m.o), key = m.own.key || m.o.slice(1).split(':')[0], ses = names.get('s' + key), hue = live ? live.hue : hueOf(m.own.sid || key);
    const up = m.l.filter(p => p.when <= t), helper = m.o[0] === 'h', id = 'w:' + m.o;
    const vids = up.filter(p => itemOf(p).kind === 'video').length, pics = up.length - vids, say = (n, w) => n ? n + ' ' + w + (n === 1 ? '' : 's') : '';
    const d = { id, pid: id, type: 'maker', o: m.o, key, hue, title: (live && live.title) || m.own.title || 'An agent', later: !up.length, list: m.l, last: m.l[m.l.length - 1].when,
      by: helper ? 'Helper for ' + ((ses && ses.title) || (T.owners['s' + key] || {}).title || 'a session') : 'Session',
      count: [say(pics, 'picture'), say(vids, 'video')].filter(Boolean).join(', '), from: up.length ? fmtHM(up[0].when) + (up.length > 1 ? ' to ' + fmtHM(up[up.length - 1].when) : '') : '' };
    nodes.set(id, d);
    const l = m.l, fold = l.length > MOST ? l.length - (MOST - 2) : 0;       // a long line keeps its first picture and its newest ones
    l.forEach((p, i) => {
      if (fold && i === 1) { const more = l.slice(1, fold); nodes.set('i:more:' + m.o, { id: 'i:more:' + m.o, pid: '', type: 'pic', more: more.length, title: '', hue, parent: id, o: m.o, w: 170, later: more[0].when > t, p: more[0] }); }
      if (i && i < fold) return;
      const it = itemOf(p), r = ratios.get(it.path) || 1.5;
      nodes.set('i:' + p.key, { id: 'i:' + p.key, pid: '', type: 'pic', p, it, title: p.stack || /^\d+\.\w+$/.test(it.name) ? folder(it) : it.name, hue, parent: id, o: m.o, w: Math.round(TH * Math.min(2.6, Math.max(.5, r))), when: p.when, later: p.when > t, fresh: t - p.when < FRESH && p.when <= t });
    });
  }
  return nodes;
}
/* a stack is shown by a picture from its middle: the first frame of an animation is often empty */
function itemOf(p) { const l = [...p.items.values()]; return l[p.stack ? l.length >> 1 : l.length - 1]; }
const sizeOf = d => d.type === 'maker' ? [PLAQUE, TH + CAP] : [d.w, TH + CAP];

/* ---- lines of pictures, in as many columns and as wide as makes everything biggest on this screen ---- */
let kept = null;
function layout(N, nodes, ratio) {
  const lines = []; let cur = null;
  for (const [id, d] of nodes) { const n = N.get(id); if (!n || n.dead) continue; if (d.type === 'maker') lines.push(cur = { n, pics: [] }); else if (cur) cur.pics.push(n); }
  if (!lines.length) return;
  const wrap = (pics, wide) => { const rows = [[]]; let x = 0; for (const p of pics) { if (x && x + p.w > wide) { rows.push([]); x = 0; } rows[rows.length - 1].push([p, x]); x += p.w + GAP; } return rows; };
  const tryIt = (cols, wide) => {
    const hs = Array(cols).fill(0), out = []; let right = 0;
    for (const l of lines) { const rows = wrap(l.pics, wide), c = hs.indexOf(Math.min(...hs)); out.push([l, rows, c, hs[c]]); hs[c] += rows.length * ROW + 70; if (c === cols - 1) for (const r of rows) { const e = r[r.length - 1]; if (e) right = Math.max(right, e[1] + e[0].w); } }
    const w = (cols - 1) * (PLAQUE + wide + 190) + PLAQUE + 60 + right, hh = Math.max(...hs) - 70;
    return { out, k: Math.min(ratio * 1000 / w, 1000 / hh), cols, wide };
  };
  let best = null, same = null;
  for (let c = 1; c <= Math.min(5, lines.length); c++) for (const w of [900, 1150, 1400, 1700, 2000, 2400, 2800, 3300, 3800, 4500, 5200]) { const q = tryIt(c, w); if (!best || q.k > best.k) best = q; if (kept && kept[0] === c && kept[1] === w) same = q; }
  if (same && same.k * 1.2 > best.k) best = same;         // a new picture must not turn the whole wall around
  kept = [best.cols, best.wide];
  for (const [l, rows, c, y] of best.out) {
    const x = c * (PLAQUE + best.wide + 190); l.n.tx = x; l.n.ty = y;
    rows.forEach((r, i) => { for (const [p, px] of r) { p.tx = x + PLAQUE + 60 + px; p.ty = y + i * ROW; p.row = i; } });
  }
}

/* ---- the lines they hang on ---- */
function ropes(g, N, nodes, px) {
  let m = null, prev = null, row = -1;
  g.lineCap = 'round';
  for (const [id, d] of nodes) {
    const n = N.get(id); if (!n || n.dead) continue;
    if (d.type === 'maker') { m = n; prev = null; row = -1; continue; }
    if (d.later || !m) continue;
    const x = n.x + n.w / 2, y = n.y - 7;
    let ax, ay; if (n.row !== row) { row = n.row; ax = m.x + m.w; ay = row ? y - 10 : m.y + 24; if (row) { g.beginPath(); g.moveTo(ax - 14, m.y + m.h); g.lineTo(ax - 14, ay - 16); g.quadraticCurveTo(ax - 14, ay, ax + 6, ay); line(g, d.hue, px); } } else [ax, ay] = prev;
    g.beginPath(); g.moveTo(ax, ay); g.quadraticCurveTo((ax + x) / 2, (ay + y) / 2 + Math.min(26, (x - ax) * .07), x, y); line(g, d.hue, px);
    g.fillStyle = `hsl(${d.hue} 90% 76%)`; g.beginPath(); g.arc(x, y, Math.max(5, 1.6 * px), 0, 7); g.fill();
    prev = [x, y];
  }
  g.lineCap = 'butt';
}
function line(g, hue, px) { g.lineWidth = Math.max(9, 4 * px); g.strokeStyle = `hsla(${hue},85%,55%,.16)`; g.stroke(); g.lineWidth = Math.max(2.5, 1.2 * px); g.strokeStyle = `hsla(${hue},75%,66%,.85)`; g.stroke(); }

/* ---- pictures load a few at a time, newest first, so a full wall never holds up the live view ---- */
const wait = []; let busy = 0;
function pump() {
  while (busy < 3 && wait.length) {
    let b = 0; for (let i = 1; i < wait.length; i++) if (wait[i].when > wait[b].when) b = i;
    const { img, src } = wait.splice(b, 1)[0]; if (!img.isConnected) continue;
    busy++; const done = () => { busy--; pump(); };
    img.addEventListener('load', done, { once: true }); img.addEventListener('error', done, { once: true }); img.src = src;
  }
}
const small = it => it.thumb || (it.kind === 'video' ? it.url.replace('/file?', '/thumb?') : it.url);

function make(d, el, r) {
  if (d.type === 'maker') { el.append(r.by = h('span', { class: 'wm-by' }), r.title = h('b', { class: 'wm-t' }), r.count = h('span', { class: 'wm-n' }), r.from = h('span', { class: 'wm-f' })); return; }
  r.pic = h('div', { class: 'wp' }); r.name = h('span'); r.time = h('time');
  el.append(r.pic, h('div', { class: 'wp-cap' }, r.name, r.time));
  el.style.setProperty('--r', ((AT.hashStr(d.id) % 24) / 10 - 1.2).toFixed(1) + 'deg');
}
function patch(n, d, again) {
  const { r, el } = n, set = AT.setText;
  el.classList.toggle('later', !!d.later);
  if (d.type === 'maker') { set(r.by, d.by); set(r.title, d.title); set(r.count, d.count); set(r.from, d.from); return; }
  if (d.more) { el.classList.add('more'); set(r.pic, '+' + d.more); set(r.name, 'more in between'); return; }
  el.classList.toggle('fresh', d.fresh); el.classList.toggle('stack', !!d.p.stack); el.classList.toggle('clip', d.it.kind === 'video');
  set(r.name, d.title.replace(/\.[a-z0-9]+$/i, '').replace(/[_-]+/g, ' ')); set(r.time, fmtHM(d.when)); el.title = d.it.path;
  const mk = d.it.url;
  if (n.mk !== mk) {
    n.mk = mk; const it = d.it, img = h('img', { alt: '', draggable: 'false', decoding: 'async' });
    img.addEventListener('load', () => { if (n.mk !== mk) { img.remove(); return; } for (const c of [...r.pic.querySelectorAll('img')]) if (c !== img) c.remove(); img.classList.add('in'); const q = img.naturalWidth / img.naturalHeight; if (q && !ratios.has(it.path)) { ratios.set(it.path, q); again(); } });
    img.addEventListener('error', () => { if (img._big) { img._big = false; img.src = small(it); return; } img.remove(); for (const x of d.p.stack ? d.p.items.values() : [it]) broken.add(x.path); again(); });
    r.pic.append(img); wait.push({ img, src: small(it), when: d.when }); pump();
  }
  if (d.p.stack) { if (!r.badge) r.pic.append(r.badge = h('em')); set(r.badge, d.p.n + ' frames'); }
}
/* zoomed in: the real picture; out of sight again: back to the small copy, so a wall of huge files never fills the memory */
function sharpen(N, cam, W, H, dpr) {
  for (const n of N.values()) {
    const d = n.d; if (d.type !== 'pic' || !d.it || d.it.kind !== 'image' || !d.it.thumb || n.dead) continue;
    const img = n.r.pic.querySelector('img.in'); if (!img) continue;
    const x = (n.x - cam.x) * cam.k + W / 2, y = (n.y - cam.y) * cam.k + H / 2, sees = x < W && y < H && x + n.w * cam.k > 0 && y + n.h * cam.k > 0;
    const big = sees && !d.later && n.w * cam.k * dpr > 330;
    if (big && !img._big) { const url = d.it.url, pre = new Image(); img._big = true; pre.onload = () => { if (img._big && img.isConnected) img.src = url; }; pre.src = url; }
    else if (!big && img._big) { img._big = false; img.src = small(d.it); }
  }
}
/* a video plays while the pointer is on it */
function hover(n, on) {
  const d = n.d; if (d.type !== 'pic' || !d.it || d.it.kind !== 'video') return;
  clearTimeout(n.hv);
  if (on) n.hv = setTimeout(() => { if (n.vid) return; const v = n.vid = h('video', { loop: true, playsinline: true }); v.muted = true; v.src = d.it.url; v.addEventListener('playing', () => v.classList.add('in'), { once: true }); n.r.pic.append(v); const p = v.play(); if (p) p.catch(() => {}); }, 180);
  else if (n.vid) { n.vid.pause(); n.vid.removeAttribute('src'); n.vid.load(); n.vid.remove(); n.vid = null; }
}
function open(d, line) {
  if (d.p.stack && !d.more) { const l = [...d.p.items.values()].sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true })); AT.openLightbox(l[0], l, { flip: l.length >= 12 }); return; }
  AT.openLightbox(itemOf(d.p), line.list.map(itemOf));
}
window.AgentWall = { model, layout, sizeOf, ropes, make, patch, sharpen, hover, open, _t: { ratios, broken } };
})();
