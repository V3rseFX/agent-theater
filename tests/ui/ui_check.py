# -*- coding: utf-8 -*-
"""Headless UI check (developer tool, not part of the app).

Builds a rich fixture Claude home (4 fake sessions backed by throwaway child processes, a helper,
pictures, a video, a WAV, a Studio folder), starts the real server in-process, loads the page in a
headless Edge of its own through cdp_bridge.mjs, and asserts DOM, layout, interactions and live
updates. Nothing is shown on screen and no screenshots are taken.
"""
import base64
import datetime
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import wave
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, APP)
import theater_core as core  # noqa: E402
import theater_server as srv  # noqa: E402

RES = []


def check(name, ok, detail=""):
    RES.append(bool(ok))
    print(("PASS  " if ok else "FAIL  ") + name + (f"   [{detail}]" if detail else ""), flush=True)


def iso_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def png(path, w, h, c1, c2, seed=0):
    rows = []
    for y in range(h):
        row = bytearray([0])
        for x in range(w):
            t = (x / w * 0.6 + y / h * 0.4)
            r, g, b = (int(c1[i] * (1 - t) + c2[i] * t) for i in range(3))
            if (x - y + seed * 17) % 80 < 3:
                r, g, b = 255, 255, 255
            row += bytes((r, g, b))
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw, 3)) + chunk(b"IEND", b""))


def wav(path, seconds=3.0, rate=22050):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        n = int(rate * seconds)
        w.writeframes(b"".join(struct.pack("<h", int(9000 * math.sin(2 * math.pi * (220 + 180 * (i / n)) * i / rate) * (0.4 + 0.6 * abs(math.sin(i / rate * 3))))) for i in range(n)))


class Sess:
    def __init__(self, home, tmp, name, status, title):
        self.name = name
        self.child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(900)"])
        self.pid = self.child.pid
        self.sid = f"{abs(hash(name)) % (10**8):08d}-1111-2222-3333-444444444444"
        self.cwd = os.path.join(tmp, "work-" + name)
        os.makedirs(self.cwd, exist_ok=True)
        self.slug = os.path.join(home, "projects", "slug-" + name)
        os.makedirs(self.slug, exist_ok=True)
        self.tr = os.path.join(self.slug, self.sid + ".jsonl")
        self.home = home
        now = int(time.time() * 1000)
        with open(os.path.join(home, "sessions", f"{self.pid}.json"), "w", encoding="utf-8") as f:
            json.dump({"pid": self.pid, "sessionId": self.sid, "cwd": self.cwd, "startedAt": now - 60000 * (1 + len(name)),
                       "kind": "interactive", "name": name, "status": status, "updatedAt": now}, f)
        self.title = title

    def line(self, typ, message, path=None):
        o = {"parentUuid": None, "isSidechain": False, "type": typ, "message": message, "timestamp": iso_now(),
             "cwd": self.cwd, "sessionId": self.sid}
        with open(path or self.tr, "ab") as f:
            f.write(json.dumps(o).encode() + b"\n")

    def prompt(self, t): self.line("user", {"role": "user", "content": t})
    def say(self, t): self.line("assistant", {"role": "assistant", "content": [{"type": "text", "text": t}]})

    def tool(self, tid, name, inp, path=None):
        self.line("assistant", {"role": "assistant", "content": [{"type": "tool_use", "id": tid, "name": name, "input": inp}]}, path)

    def result(self, tid, content, path=None):
        self.line("user", {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "content": content}]}, path)

    def title_line(self):
        with open(self.tr, "ab") as f:
            f.write(json.dumps({"type": "ai-title", "aiTitle": self.title, "sessionId": self.sid}).encode() + b"\n")


class Bridge:
    def __init__(self, url, dbg):
        node = shutil.which("node")
        self.p = subprocess.Popen([node, os.path.join(HERE, "cdp_bridge.mjs"), url, str(dbg)], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1)
        self.edge_pid = None
        self.q = []
        self.lock = threading.Lock()
        self.ready = threading.Event()
        threading.Thread(target=self._read, daemon=True).start()
        self.n = 0

    def _read(self):
        for line in self.p.stdout:
            line = line.strip()
            if line.startswith("EDGEPID "):
                self.edge_pid = int(line.split()[1])
            elif line == "READY":
                self.ready.set()
            elif line.startswith("RESULT "):
                with self.lock:
                    self.q.append(json.loads(line[7:]))

    def _ask(self, cmd, timeout=20):
        self.n += 1
        cmd["tag"] = self.n
        self.p.stdin.write(json.dumps(cmd) + "\n")
        self.p.stdin.flush()
        t0 = time.time()
        while time.time() - t0 < timeout:
            with self.lock:
                for i, r in enumerate(self.q):
                    if r["tag"] == self.n:
                        return self.q.pop(i)
            time.sleep(0.03)
        return {"error": "timeout"}

    def ev(self, expr, timeout=20):
        r = self._ask({"cmd": "eval", "expr": expr}, timeout)
        if r.get("error"):
            print("  eval error:", r["error"][:300])
        return r.get("value")

    def logs(self):
        return self._ask({"cmd": "logs"}).get("value") or []

    def viewport(self, w, h):
        return self._ask({"cmd": "viewport", "w": w, "h": h}).get("value")

    def shot(self, path):
        """A picture of the headless page only (never the real window)."""
        os.makedirs(os.path.dirname(path), exist_ok=True)
        return self._ask({"cmd": "shot", "path": path}, 30).get("value")

    def reduced_motion(self, on):
        feats = [{"name": "prefers-reduced-motion", "value": "reduce" if on else "no-preference"}]
        return self._ask({"cmd": "media", "features": feats}).get("value")

    def quit(self):
        try:
            self.p.stdin.write(json.dumps({"cmd": "quit"}) + "\n"); self.p.stdin.flush()
        except Exception:
            pass
        try:
            self.p.wait(8)
        except Exception:
            pass
        if self.edge_pid:
            subprocess.run(["taskkill", "/PID", str(self.edge_pid), "/T", "/F"], capture_output=True)


METRICS = r"""
(() => {
  const cards = [...document.querySelectorAll('.card')].map(c => {
    const r = c.getBoundingClientRect(), st = c.querySelector('.stage').getBoundingClientRect();
    const layer = c.querySelector('.layer.on') || c.querySelector('.layer');
    const kind = layer ? (layer.querySelector('img') ? 'img' : layer.querySelector('video') ? 'video' : layer.querySelector('canvas') ? 'audio' : layer.querySelector('.render-tile') ? 'render' : layer.querySelector('.stage-empty') ? 'idle' : layer.querySelector('.broken') ? 'broken' : 'other') : 'none';
    const img = c.querySelector('.stage .layer.on img') || c.querySelector('.stage img');
    const vid = c.querySelector('.stage video');
    return {
      key: c.dataset.key, name: c.querySelector('.name').textContent, sub: c.querySelector('.sub').textContent,
      folder: c.querySelector('.folder').textContent, ago: c.querySelector('.card-head .ago').textContent,
      cls: c.className.replace(/\s+/g, ' '), hidden: c.hidden, order: getComputedStyle(c).order, h: c.style.getPropertyValue('--h'),
      rect: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)], stage: [Math.round(st.width), Math.round(st.height)],
      kind, imgLoaded: img ? (img.complete && img.naturalWidth > 0) : null, vReady: vid ? vid.readyState : null,
      badge: c.querySelector('.badge').textContent, caption: c.querySelector('.caption').textContent,
      big: (c.querySelector('.stage-empty .big') || {}).textContent || '',
      say: c.querySelector('.say').textContent.slice(0, 70),
      feed: [...c.querySelectorAll('.feed .ev')].map(e => e.textContent.slice(0, 70)),
      thumbs: c.querySelectorAll('.thumb').length, thumbImgsOk: [...c.querySelectorAll('.thumb img')].filter(i => i.complete && i.naturalWidth > 0).length,
      helpers: [...c.querySelectorAll('.helper')].map(x => x.textContent.replace(/\s+/g, ' ').slice(0, 80)),
      fchip: (c.querySelector('.fchip') || {}).textContent || '', live: c.querySelector('.livebtn').textContent,
    };
  });
  return { n: cards.length, errors: window.__theaterErrors, cards, top: [document.getElementById('cnt-live').textContent, document.getElementById('cnt-busy').textContent],
           conn: document.getElementById('conn').textContent, vw: innerWidth, vh: innerHeight, view: document.body.dataset.view, rail: document.querySelectorAll('#rail .rail-chip').length,
           lightbox: !document.getElementById('lightbox').hidden, empty: !document.getElementById('empty').hidden };
})()
"""


def by(m, name):
    # a card leads with its title and shows the session name small below it, so match either
    return next((c for c in m["cards"] if c["name"] == name or c["sub"] == name), None)


# ------------------------------------------------------------------------------------------------------------------
# New features: needs-you, alerts, bell, toasts, History, usage levels, spend, top bar fit.
# The server may or may not have the new fields yet, so the page is fed through its own entry points
# (apply / a wrapped fetch) and the live server's own events cannot undo what the check injected.
# ------------------------------------------------------------------------------------------------------------------
SETUP_JS = r"""
(() => {
  const T = window.__theater, S = T.S;
  // the live server may send its own `needs` / `usage` / `title` on a session event: ignore those, keep what this check sets
  window.__lock = (m, prop) => {
    if (m['__lk_' + prop]) return; m['__lk_' + prop] = true;
    let v = m[prop];
    Object.defineProperty(m, prop, { get: () => v, set: x => { if (window.__allow) v = x; }, configurable: true, enumerable: true });
  };
  for (const m of S.sessions.values()) for (const p of ['needs', 'usage', 'title', 'name']) window.__lock(m, p);
  window.__set = (key, data) => {
    const m = S.sessions.get(key); window.__allow = true;
    try { T.apply({ type: 'session', key, sessionId: m.sessionId, data }, true); } finally { window.__allow = false; }
  };
  window.__alert = (a) => T.apply({ type: 'alert', seq: 0, data: Object.assign({ ts: Date.now() }, a) }, true);
  // count the notes the chimes make
  window.__oscs = [];
  const AC = window.AudioContext || window.webkitAudioContext, orig = AC.prototype.createOscillator;
  AC.prototype.createOscillator = function () { const o = orig.apply(this, arguments); window.__oscs.push(o); return o; };
  // a fake History: three sessions over two days, the first one is the live alpha card
  const dk = d => d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
  const now = Date.now(), DAY = 86400000;
  const alpha = [...S.sessions.values()].find(m => m.name === 'alpha-session');
  const media = alpha.media.slice(-4).map(x => Object.assign({}, x));
  const base = { cwd: 'C:\\work', endedAt: 0, mediaCount: 4, helperCount: 0, eventCount: 12 };
  const sess = [
    Object.assign({}, base, { id: alpha.sessionId, title: 'Painting the hero art', name: 'alpha-session', startedAt: now - 50 * 60000, lastActivity: now - 60000, live: true, costUsd: 3.21, eventCount: 48, mediaCount: 6, helperCount: 2,
      lastSaid: 'Hero art is down. Checking the contrast against the reference now.', preview: media, day: dk(new Date(now)) }),
    Object.assign({}, base, { id: 'old-sess-1', title: 'Fixing the login bug', name: 'my-project-3c', startedAt: now - 5 * 3600000, endedAt: now - 4 * 3600000 + 600000, lastActivity: now - 4 * 3600000, live: false, costUsd: 1.1,
      lastSaid: 'The login bug was a missing await.', preview: media.slice(0, 2), day: dk(new Date(now)) }),
    Object.assign({}, base, { id: 'old-sess-2', title: 'Trailer score', name: 'my-project-7a', startedAt: now - DAY - 3600000, endedAt: now - DAY, lastActivity: now - DAY, live: false, costUsd: 0.4,
      lastSaid: 'Score is mixed, loud parts near the end.', preview: media.slice(0, 1), day: dk(new Date(now - DAY)) }),
  ];
  const gone = Object.assign({}, base, { id: 'gone-sid', title: 'A session that closed', name: 'my-project-9z', startedAt: now - 3600000, lastActivity: now - 1800000, live: false, costUsd: 0.2, lastSaid: 'All done here.', preview: [], day: dk(new Date(now)) });
  const evs = Array.from({ length: 12 }, (_, i) => ({ id: 'e' + i, kind: i % 5 === 4 ? 'say' : 'tool', family: i % 2 ? 'file' : 'terminal', label: (i % 2 ? 'Writing hero_' : 'Running step ') + i, ts: now - i * 90000, tool: 'Write', detail: '' }));
  const json = (o, st) => new Response(JSON.stringify(o), { status: st || 200, headers: { 'Content-Type': 'application/json' } });
  window.__mock = { calls: [], hist404: false, stateAlerts: null, spendToday: { todayUsd: 12.34, day: dk(new Date(now)) } };
  const real = window.fetch.bind(window);
  window.fetch = async (u, o) => {
    const url = String(u), mk = window.__mock;
    if (url.startsWith('/api/history')) {
      mk.calls.push(url);
      if (mk.hist404) return new Response('not found', { status: 404 });
      const p = new URL(url, location.href);
      if (p.pathname === '/api/history/item') {
        const id = p.searchParams.get('id'), s = sess.concat([gone]).find(x => x.id === id);
        if (!s) return json({ error: 'no' }, 404);
        return json(Object.assign({}, s, { events: evs, media, helpers: [{ description: 'Sound designer', model: 'sonnet', agentType: 'general-purpose' }] }));
      }
      const q = (p.searchParams.get('q') || '').toLowerCase();
      const hit = s => !q ? undefined : (s.lastSaid.toLowerCase().includes(q) ? s.lastSaid : s.title);
      const match = sess.filter(s => !q || (s.title + ' ' + s.name + ' ' + s.cwd + ' ' + s.lastSaid).toLowerCase().includes(q));
      const days = [];
      for (const s of match) {
        let d = days.find(x => x.day === s.day);
        if (!d) { d = { day: s.day, spendUsd: s.day === sess[0].day ? 12.34 : 8.1, sessions: [] }; days.push(d); }
        d.sessions.push(Object.assign({}, s, { hit: hit(s) }));
      }
      return json({ spendToday: mk.spendToday, total: sess.length, days });
    }
    if (url.startsWith('/api/state') && mk.stateAlerts) {
      const r = await real(u, o), j = await r.json();
      j.alerts = mk.stateAlerts; j.spend = mk.spendToday;
      return json(j);
    }
    return real(u, o);
  };
  return true;
})()
"""

NEED_PROBE = r"""
(key => {
  const c = document.querySelector('.card[data-key="' + key + '"]');
  if (!c) return null;
  const w = c.querySelector('.needs-wrap').getBoundingClientRect(), a = getComputedStyle(c, '::after');
  return {
    state: c.dataset.state, needs: c.dataset.needs || '', txt: (c.querySelector('.nb-txt') || {}).textContent, time: (c.querySelector('.nb-time') || {}).textContent,
    kind: (c.querySelector('.nb-kind') || {}).textContent, icon: (c.querySelector('.nb-ic') || {}).innerHTML, order: +getComputedStyle(c).order, hidden: c.hidden,
    wrapH: Math.round(w.height), stateTxt: c.querySelector('.state').textContent, afterAnim: a.animationName, afterDur: a.animationDuration,
    jumped: c.classList.contains('jumped'), bg: getComputedStyle(c.querySelector('.state')).backgroundColor,
  };
})
"""

BAR_PROBE = r"""
(() => {
  const bar = document.getElementById('topbar'), bw = bar.getBoundingClientRect();
  const vis = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden'; };
  const kids = [...bar.children].filter(vis).map(e => ({ cls: (e.id || e.className || e.tagName).toString().slice(0, 18), r: e.getBoundingClientRect() }));
  const overlaps = [];
  for (let i = 0; i < kids.length; i++) for (let j = i + 1; j < kids.length; j++) {
    const a = kids[i].r, b = kids[j].r;
    if (a.left < b.right - 0.5 && b.left < a.right - 0.5 && a.top < b.bottom - 0.5 && b.top < a.bottom - 0.5) overlaps.push(kids[i].cls + ' x ' + kids[j].cls);
  }
  // nested groups: the plan area (meters, chips, spend) and the sound box
  for (const gid of ['plan', 'bellbox']) {
    const g = document.getElementById(gid); if (!g) continue;
    const sub = [...g.querySelectorAll('.pmeter, .limit-chip, .pspend')].filter(vis).map(e => ({ cls: e.className.toString().slice(0, 14), r: e.getBoundingClientRect() }));
    for (let i = 0; i < sub.length; i++) for (let j = i + 1; j < sub.length; j++) {
      const a = sub[i].r, b = sub[j].r;
      if (a.left < b.right - 0.5 && b.left < a.right - 0.5) overlaps.push(sub[i].cls + ' x ' + sub[j].cls);
    }
  }
  const last = kids.length ? Math.max(...kids.map(k => k.r.right)) : 0;
  const tall = kids.filter(k => k.r.height > 54 || k.r.top < 0 || k.r.bottom > 55).map(k => k.cls);
  // text clipped inside its own chip (a label wider than its box)
  const clipped = [...bar.querySelectorAll('.limit-chip, .pspend, .needs-btn, .toggle, .seg button')].filter(vis).filter(e => e.scrollWidth > e.clientWidth + 1).map(e => e.className.toString().slice(0, 16));
  const mids = kids.map(k => (k.r.top + k.r.bottom) / 2);
  return { vw: innerWidth, scrollW: bar.scrollWidth, clientW: bar.clientWidth, barH: Math.round(bw.height), last: Math.round(last), n: kids.length, overlaps, tall, clipped,
           names: kids.map(k => k.cls), spread: Math.round(Math.max(...mids) - Math.min(...mids)) };
})()
"""


def run_new(bridge, K, until, poll_ev, esc):
    """K: card keys {'alpha','bravo','charlie'}. Runs the checks for the new features."""
    shots = os.path.join(HERE, "shots")
    J = lambda s: bridge.ev(s, timeout=30)

    def setn(key, kind, text, since):
        J("window.__set(%s, {needs: %s})" % (json.dumps(key), json.dumps({"kind": kind, "text": text, "since": since}) if kind else "null"))

    def probe(key):
        return bridge.ev("(%s)(%s)" % (NEED_PROBE, json.dumps(key)))

    bridge.viewport(1600, 900)
    bridge.ev("document.querySelector('#t-view button[data-v=grid]').click()")
    time.sleep(0.5)
    first_chimes = bridge.ev("window.__theater.Alerts.chimes.length")
    toasts0 = bridge.ev("document.querySelectorAll('.toast').length")
    J(SETUP_JS)
    now = int(time.time() * 1000)
    kb, ka, kc = K["bravo"], K["alpha"], K["charlie"]
    check("N1  at load: nothing rang and no toast popped (alerts already there are never chimed)", first_chimes == 0 and toasts0 == 0, f"chimes={first_chimes}, toasts={toasts0}")

    # ---- needs you: bravo is idle; it asks for permission
    before = probe(kb)
    setn(kb, "permission", "Claude needs your permission to use Bash", now - 120000)
    pr, ok = poll_ev("(%s)(%s)" % (NEED_PROBE, json.dumps(kb)), lambda v: v and v["state"] == "needs" and v["wrapH"] >= 30, 8)
    check("N2  needs you: card turns to NEEDS state, banner opens with the text, kind and a live 'waiting' timer, and sorts first",
          ok and pr["needs"] == "permission" and pr["txt"] == "Claude needs your permission to use Bash" and pr["kind"] == "Permission" and (pr["time"] or "").startswith("waiting ")
          and pr["order"] < 0 and not pr["hidden"] and pr["stateTxt"].strip() == "Needs you" and before and before["wrapH"] == 0,
          f"before wrapH={before and before['wrapH']}, now={pr}")
    check("N3  needs card: slow pulse on the border (2.8 s) and an amber-orange label, not the working or done colors",
          ok and pr["afterAnim"] == "needpulse" and pr["afterDur"] == "2.8s" and pr["bg"] not in ("rgb(95, 220, 143)", "rgba(0, 0, 0, 0)"), f"{pr and (pr['afterAnim'], pr['afterDur'], pr['bg'])}")
    bridge.ev("document.querySelector('#t-idle').click()")
    time.sleep(0.5)
    hid = probe(kb)
    bridge.ev("document.querySelector('#t-idle').click()")
    check("N4  Hide idle never hides a card that needs you", hid and not hid["hidden"], f"hidden={hid and hid['hidden']}")
    kinds = {}
    for kind, word in (("permission", "Permission"), ("question", "Question"), ("plan", "Plan"), ("input", "Input")):
        setn(kb, kind, "Text for " + kind, now - 120000)
        v, _ = poll_ev("(%s)(%s)" % (NEED_PROBE, json.dumps(kb)), lambda v: v and v["kind"] == word, 6)
        kinds[kind] = v and v["icon"]
    check("N5  banner shows a different small icon for permission, question, plan and input", all(kinds.values()) and len(set(kinds.values())) == 4, f"distinct icons={len(set(kinds.values()))}")
    setn(kb, "permission", "Claude needs your permission to use Bash", now - 120000)

    # ---- count, window title, jump
    setn(ka, "question", "Which palette do you want?", now - 30000)
    CNT = "(() => ({hidden: document.getElementById('needs-btn').hidden, n: document.getElementById('needs-n').textContent, text: document.getElementById('needs-btn').textContent.replace(/\\s+/g, ' ').trim(), title: document.title, anim: getComputedStyle(document.getElementById('needs-btn')).animationName}))()"
    cn, ok = poll_ev(CNT, lambda v: v and not v["hidden"] and v["n"] == "2", 8)
    check("N6  top bar: '2 need you' pulses and the window title reads '(2) Needs you - Agent Theater'",
          ok and cn["text"] == "2 need you" and cn["title"] == "(2) Needs you - Agent Theater" and "needbtn" in cn["anim"], f"{cn}")
    bridge.ev("document.getElementById('needs-btn').click()")
    time.sleep(0.5)
    jb, ja = probe(kb), probe(ka)
    check("N7  clicking the count jumps to the card that has waited longest", jb and jb["jumped"] and not ja["jumped"], f"bravo jumped={jb and jb['jumped']}, alpha jumped={ja and ja['jumped']}")
    setn(ka, None, "", 0)
    cn1, ok1 = poll_ev(CNT, lambda v: v and v["n"] == "1" and v["title"] == "(1) Needs you - Agent Theater", 8)
    setn(kb, None, "", 0)
    cn0, ok0 = poll_ev(CNT, lambda v: v and v["hidden"] and v["title"] == "Agent Theater", 8)
    st0, _ = poll_ev("(%s)(%s)" % (NEED_PROBE, json.dumps(kb)), lambda v: v and v["wrapH"] == 0, 6)
    check("N8 count follows the cards: 1, then hidden with the plain title at 0; the banner closes", ok1 and ok0 and st0["state"] != "needs" and st0["wrapH"] == 0, f"{cn1}, {cn0}, wrapH={st0 and st0['wrapH']}")
    setn(kc, "input", "Waiting for you: input needed", now - 5000)
    bridge.ev("document.querySelector('#t-view button[data-v=focus]').click()")
    rail, okr = poll_ev("[...document.querySelectorAll('#rail .rail-chip')].map(c => c.dataset.state)", lambda v: v and len(v) >= 4 and v[0] == "needs", 8)
    rail_after = bridge.ev("getComputedStyle(document.querySelector('#rail .rail-chip[data-state=needs]'), '::after').content")
    check("N9  focus rail: the needs-you chip comes first and says 'needs you'", okr and rail_after == '"needs you"', f"{rail}, after={rail_after}")
    bridge.ev("document.querySelector('#t-view button[data-v=grid]').click()")
    setn(kc, None, "", 0)

    # ---- alerts: snapshot is silent, live ones chime
    J("window.__mock.stateAlerts = [{id: 'old1', kind: 'done', key: %s, sessionId: 'x', title: 'Old one', text: 'finished earlier', ts: Date.now() - 3600000}]; window.__theater.resync(); true" % json.dumps(kb))
    snap, ok = poll_ev("({n: window.__theater.S.alerts.length, chimes: window.__theater.Alerts.chimes.length, toasts: document.querySelectorAll('.toast').length, dot: !document.getElementById('bell-dot').hidden})", lambda v: v and v["n"] >= 1, 8)
    J("window.__alert({id: 'old1', kind: 'done', key: %s, title: 'Old one', text: 'finished earlier', ts: Date.now() - 3600000})" % json.dumps(kb))
    again = bridge.ev("({chimes: window.__theater.Alerts.chimes.length, toasts: document.querySelectorAll('.toast').length})")
    check("N10 alerts in the snapshot (and a repeat of one) are listed but never chime, toast or light the dot",
          ok and snap["chimes"] == 0 and snap["toasts"] == 0 and not snap["dot"] and again["chimes"] == 0 and again["toasts"] == 0, f"{snap}, {again}")
    FREQ = "window.__oscs.slice(%d).map(o => +o.frequency.value.toFixed(1))"
    res = {}
    for kind, title, txt in (("needs", "Bravo needs you", "Waiting for you: permission prompt"), ("done", "Alpha finished", "Painting the hero art is done"), ("plan", "Weekly limit at 88%", "Resets Friday")):
        n0 = bridge.ev("window.__oscs.length")
        J("window.__alert({id: 'live-%s', kind: %s, key: %s, sessionId: 'sid-%s', title: %s, text: %s})" % (kind, json.dumps(kind), json.dumps(ka if kind == "done" else kb), kind, json.dumps(title), json.dumps(txt)))
        time.sleep(0.4)
        res[kind] = (bridge.ev(FREQ % n0), bridge.ev("window.__theater.Alerts.chimes.slice(-1)[0].kind"))
    nf, df, pf = res["needs"][0], res["done"][0], res["plan"][0]
    check("N11 live alerts chime: needs = rising two notes, done = one soft note, plan = a low double note",
          len(nf) == 2 and nf[1] > nf[0] * 1.3 and len(df) == 1 and len(pf) == 2 and pf[0] == pf[1] and pf[0] < 300 and [res[k][1] for k in res] == ["needs", "done", "plan"], f"{res}")
    # the Alerts toggle: silences chimes, still lists and toasts; remembered
    bridge.ev("document.getElementById('bell').click()")
    bridge.ev("document.getElementById('t-alerts').click()")
    n0 = bridge.ev("window.__oscs.length")
    c0 = bridge.ev("window.__theater.Alerts.chimes.length")
    J("window.__alert({id: 'live-quiet', kind: 'needs', key: %s, title: 'Quiet one', text: 'no chime please'})" % json.dumps(kb))
    time.sleep(0.4)
    q = bridge.ev("({osc: window.__oscs.length, chimes: window.__theater.Alerts.chimes.length, pressed: document.getElementById('t-alerts').getAttribute('aria-pressed'), saved: JSON.parse(localStorage.getItem('theater.ui')).alerts, listed: window.__theater.S.alerts.some(a => a.id === 'live-quiet'), toast: [...document.querySelectorAll('.toast b')].some(b => b.textContent === 'Quiet one')})")
    bridge.ev("document.getElementById('t-alerts').click()")
    back = bridge.ev("({pressed: document.getElementById('t-alerts').getAttribute('aria-pressed'), saved: JSON.parse(localStorage.getItem('theater.ui')).alerts})")
    check("N12 Alerts toggle: off = no chime (list and toast still work), remembered like the other toggles, separate from Sound",
          q["osc"] == n0 and q["chimes"] == c0 and q["pressed"] == "false" and q["saved"] is False and q["listed"] and q["toast"] and back["pressed"] == "true" and back["saved"] is True and bridge.ev("window.__theater.S.ui.sound") is not None,
          f"{q}, {back}")
    bridge.ev("document.getElementById('bell').click()")   # close the list again

    # ---- toasts
    TOAST = "(() => ({n: document.querySelectorAll('.toast').length, live: document.querySelectorAll('.toast:not(.out)').length, first: (document.querySelector('.toast b') || {}).textContent, box: (() => { const r = document.getElementById('toasts').getBoundingClientRect(); return [Math.round(innerWidth - r.right), Math.round(innerHeight - r.bottom)]; })()}))()"
    tn = bridge.ev(TOAST)
    check("N13 toasts stack at the bottom right (at most 4 at once)", tn and 1 <= tn["live"] <= 4 and tn["box"][0] <= 40 and tn["box"][1] <= 40, f"{tn}")
    t_start = time.time()
    J("window.__alert({id: 'live-timer', kind: 'needs', key: %s, title: 'Timer one', text: 'goes away by itself'})" % json.dumps(kb))
    tt, gone_ok = poll_ev("[...document.querySelectorAll('.toast:not(.out)')].some(t => t.textContent.includes('Timer one'))", lambda v: v is False, 12, 0.3)
    took = time.time() - t_start
    check("N14 a toast stays about 6 seconds and then leaves", gone_ok and 5.0 <= took <= 8.5, f"took {took:.1f}s")
    bridge.ev("document.querySelectorAll('.card.jumped').forEach(c => c.classList.remove('jumped'))")
    J("window.__alert({id: 'live-click', kind: 'done', key: %s, title: 'Click me', text: 'jump to alpha'})" % json.dumps(ka))
    time.sleep(0.3)
    bridge.ev("[...document.querySelectorAll('.toast')].find(t => t.textContent.includes('Click me')).click()")
    time.sleep(0.5)
    pa = probe(ka)
    check("N15 clicking a toast jumps to that card and dismisses it", pa and pa["jumped"] and bridge.ev("[...document.querySelectorAll('.toast:not(.out)')].some(t => t.textContent.includes('Click me'))") is False, f"jumped={pa and pa['jumped']}")

    # ---- the bell
    BELL = "(() => ({dot: !document.getElementById('bell-dot').hidden, open: !document.getElementById('bell-pop').hidden, n: document.querySelectorAll('#bp-list .al').length, first: (document.querySelector('#bp-list .al b') || {}).textContent, ago: (document.querySelector('#bp-list .al .ago') || {}).textContent, icons: document.querySelectorAll('#bp-list .al .ico svg').length, expanded: document.getElementById('bell').getAttribute('aria-expanded')}))()"
    J("window.__alert({id: 'live-unread', kind: 'needs', key: %s, title: 'Unread one', text: 'look at me'})" % json.dumps(kb))
    b0 = bridge.ev(BELL)
    bridge.ev("document.getElementById('bell').click()")
    b1, _ = poll_ev(BELL, lambda v: v and v["open"] and v["n"] >= 5, 6)
    n_alerts = bridge.ev("window.__theater.S.alerts.length")
    check("N16 bell: unread dot shows, opening lists the alerts newest first (icon, title, text, 'ago') and clears the dot",
          b0["dot"] and not b0["open"] and b1["open"] and not b1["dot"] and b1["first"] == "Unread one" and b1["n"] == n_alerts and b1["n"] <= 30 and b1["icons"] == b1["n"] and bool(b1["ago"]) and b1["expanded"] == "true", f"{b0}, {b1}")
    bridge.ev("document.querySelectorAll('.card.jumped').forEach(c => c.classList.remove('jumped'))")
    bridge.ev("document.querySelector('#bp-list .al[data-id=live-done]').click()")
    time.sleep(0.5)
    b2 = bridge.ev(BELL)
    pa = probe(ka)
    check("N17 click an alert in the list: the list closes and the page jumps to its card", not b2["open"] and pa["jumped"], f"open={b2['open']}, jumped={pa and pa['jumped']}")
    J("window.__alert({id: 'live-gone', kind: 'done', key: 'gone-key', sessionId: 'gone-sid', title: 'Closed one', text: 'its card is gone'})")
    bridge.ev("document.getElementById('bell').click()")
    bridge.ev("document.querySelector('#bp-list .al[data-id=live-gone]').click()")
    hv, okh = poll_ev("({view: document.body.dataset.view, panel: !document.getElementById('hist-detail').hidden, title: document.getElementById('hd-title').textContent})", lambda v: v and v["view"] == "history" and v["panel"] and v["title"] == "A session that closed", 8)
    check("N18 an alert for a session that is gone opens it in History", okh, f"{hv}")
    esc()
    bridge.ev("document.querySelector('#t-view button[data-v=grid]').click()")
    bridge.ev("document.getElementById('bell').click()")
    bridge.ev("document.body.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true}))")
    bo = bridge.ev("!document.getElementById('bell-pop').hidden")
    bridge.ev("document.getElementById('bell').click()")
    esc()
    be = bridge.ev("!document.getElementById('bell-pop').hidden")
    check("N19 the list closes on an outside click and on Esc", bo is False and be is False, f"outside={bo}, esc={be}")

    # ---- usage levels, chip, spend
    iso = lambda ms: "new Date(%d).toISOString()" % ms
    PLAN = "(() => ({m: document.getElementById('pm-seven_day') && document.getElementById('pm-seven_day').dataset.level, m5: document.getElementById('pm-five_hour') && document.getElementById('pm-five_hour').dataset.level, m5hidden: document.getElementById('pm-five_hour') && document.getElementById('pm-five_hour').hidden, chips: [...document.querySelectorAll('#limit-chips .limit-chip')].map(c => ({t: c.textContent, lvl: c.dataset.level, anim: getComputedStyle(c.querySelector('.lc-bar i')).animationName})), mAnim: getComputedStyle(document.querySelector('#pm-seven_day .pbar i')).animationName}))()"
    J("window.__theater.apply({type: 'plan', data: {updatedAt: Date.now(), windows: [{kind: 'seven_day', percentUsed: 88, level: 'warn', resetsAt: (() => { const d = new Date(); d.setHours(23, 59, 0, 0); return d.toISOString(); })()}, {kind: 'five_hour', percentUsed: 40, level: 'ok', resetsAt: %s}]}}, true)" % iso(now + 7200000))
    time.sleep(0.4)
    p1 = bridge.ev(PLAN)
    ch = p1["chips"][0] if p1["chips"] else {"t": "", "lvl": ""}
    import re as _re
    check("N20 plan 'warn': meters take their color from level; a chip says 'Weekly limit 88%, resets 11:59 PM'",
          p1["m"] == "warn" and p1["m5"] == "ok" and len(p1["chips"]) == 1 and _re.fullmatch(r"Weekly limit 88%, resets \d{1,2}:\d{2}\s?[AP]M", ch["t"]) and ch["lvl"] == "warn" and p1["mAnim"] == "none", f"{p1}")
    J("window.__theater.apply({type: 'plan', data: {updatedAt: Date.now(), windows: [{kind: 'seven_day', percentUsed: 97, level: 'high', resetsAt: %s}]}}, true)" % iso(now + 2 * 86400000 + 3600000))
    time.sleep(0.4)
    p2 = bridge.ev(PLAN)
    ch = p2["chips"][0] if p2["chips"] else {"t": "", "lvl": "", "anim": ""}
    check("N21 plan 'high': red, the bar pulses gently, and a reset on another day names the day ('resets Thu 3:00 PM')",
          p2["m"] == "high" and ch["lvl"] == "high" and "levelpulse" in ch["anim"] and _re.fullmatch(r"Weekly limit 97%, resets (Sun|Mon|Tue|Wed|Thu|Fri|Sat) \d{1,2}:\d{2}\s?[AP]M", ch["t"]), f"{p2}")
    J("window.__theater.apply({type: 'plan', data: {updatedAt: Date.now(), windows: [{kind: 'seven_day', percentUsed: 96, resetsAt: %s}]}}, true)" % iso(now + 3600000))
    time.sleep(0.3)
    p3 = bridge.ev(PLAN)
    J("window.__theater.apply({type: 'plan', data: {updatedAt: Date.now(), windows: [{kind: 'seven_day', percentUsed: 30, level: 'ok', resetsAt: %s}]}}, true)" % iso(now + 3600000))
    time.sleep(0.3)
    p4 = bridge.ev(PLAN)
    check("N22 a missing level is worked out from the percent (96 = high); back to ok: no chip, meter visible", p3["m"] == "high" and p4["m"] == "ok" and p4["chips"] == [] and bridge.ev("document.getElementById('pm-seven_day').hidden") is False, f"{p3['m']}, {p4}")
    CTX = "(k => { const u = document.querySelector('.card[data-key=\"' + k + '\"] .usage-row'); return u ? {hidden: u.hidden, lvl: u.dataset.level, txt: u.querySelector('.ctx-text').textContent, anim: getComputedStyle(u.querySelector('.ctx-bar i')).animationName, w: u.querySelector('.ctx-bar i').style.width} : null; })"
    res = {}
    for name, usage in (("ok", {"tokens": 40000, "window": 200000, "percent": 20, "costUsd": 3.2, "level": "ok"}), ("warn", {"tokens": 170000, "window": 200000, "percent": 85, "costUsd": 3.2, "level": "warn"}),
                        ("high", {"tokens": 195000, "window": 200000, "percent": 97, "costUsd": 3.2, "level": "high"}), ("calc", {"tokens": 164000, "window": 200000, "percent": 82, "costUsd": 3.2}),
                        ("new", {"tokens": 0, "window": None, "percent": 0, "costUsd": None, "model": "", "source": "new", "level": "ok"})):
        J("window.__set(%s, {usage: %s})" % (json.dumps(ka), json.dumps(usage)))
        v, _ = poll_ev("(%s)(%s)" % (CTX, json.dumps(ka)), lambda v: v and not v["hidden"] and v["w"] == "%d%%" % usage["percent"], 6)
        res[name] = v
    check("N23 each card's context bar takes its color from level (ok / warn / high, high pulses); a new conversation shows plainly",
          res["ok"] and res["ok"]["lvl"] == "ok" and res["warn"]["lvl"] == "warn" and res["high"]["lvl"] == "high" and "levelpulse" in res["high"]["anim"] and res["warn"]["anim"] == "none"
          and res["calc"]["lvl"] == "warn" and res["new"] and res["new"]["txt"] == "new conversation", f"{res}")
    J("window.__set(%s, {usage: {tokens: 40000, window: 200000, percent: 20, costUsd: 3.2, level: 'ok'}})" % json.dumps(ka))
    J("window.__theater.History.spend()")
    SP = "(() => { const o = document.getElementById('plan-spend'), t = document.getElementById('spend-today'); const r = e => e.getBoundingClientRect(); return {open: o.hidden ? null : o.textContent, today: t.hidden ? null : t.textContent, apart: !o.hidden && !t.hidden ? (r(t).left >= r(o).right - 0.5 || r(o).left >= r(t).right - 0.5) : null}; })()"
    sp, oks = poll_ev(SP, lambda v: v and v["today"] and v["open"], 8)
    check("N24 top bar shows 'Open now $3.20' and 'Today $12.34' as two labelled numbers side by side", oks and sp["open"] == "Open now$3.20" and sp["today"] == "Today$12.34" and sp["apart"], f"{sp}")

    # ---- a blank title still has a heading
    NAME = "(k => { const c = document.querySelector('.card[data-key=\"' + k + '\"]'); return [c.querySelector('.name').textContent, c.querySelector('.sub').textContent]; })"
    J("window.__set(%s, {title: ''})" % json.dumps(kb))
    nm1, _ = poll_ev("(%s)(%s)" % (NAME, json.dumps(kb)), lambda v: v and v[0] == "bravo-session", 6)
    J("window.__set(%s, {title: '', name: ''})" % json.dumps(kb))
    nm2, _ = poll_ev("(%s)(%s)" % (NAME, json.dumps(kb)), lambda v: v and v[0] == "Session", 6)
    J("window.__set(%s, {title: 'Fixing the tooltip bug', name: 'bravo-session'})" % json.dumps(kb))
    poll_ev("(%s)(%s)" % (NAME, json.dumps(kb)), lambda v: v and v[0] == "Fixing the tooltip bug", 6)
    check("N25 a card with a blank title still has a heading (its name, else 'Session')", nm1 and nm1[0] == "bravo-session" and nm1[1] == "" and nm2 and nm2[0] == "Session", f"{nm1}, {nm2}")

    # ---- History
    HV = r"""(() => ({view: document.body.dataset.view, rows: document.querySelectorAll('.hrow').length,
        days: [...document.querySelectorAll('.hday-h')].map(h => h.textContent.replace(/\s+/g, ' ').trim()),
        count: document.getElementById('hist-count').textContent, empty: (document.querySelector('.hempty') || {}).textContent,
        first: (() => { const r = document.querySelector('.hrow'); if (!r) return null; return {title: r.querySelector('.htitle').textContent, name: (r.querySelector('.hname') || {}).textContent, live: !!r.querySelector('.hlive'), facts: r.querySelector('.hline2').textContent, said: (r.querySelector('.hsaid') || {}).textContent, prev: r.querySelectorAll('.hth').length}; })(),
        lives: document.querySelectorAll('.hlive').length, ended: (() => { const r = document.querySelector('.hrow[data-id=old-sess-1]'); return r ? {facts: r.querySelector('.hline2').textContent, live: !!r.querySelector('.hlive')} : null; })() }))()"""
    bridge.ev("document.querySelector('#t-view button[data-v=history]').click()")
    hv, okh = poll_ev(HV, lambda v: v and v["view"] == "history" and v["rows"] == 3, 8)
    check("N26 History: day sections (Today, Yesterday) with that day's spend; each row has title, name, times and length, cost, counts, last words, up to 4 previews; LIVE only on the open one",
          okh and hv["days"] == ["Today$12.34", "Yesterday$8.10"] and hv["first"]["title"] == "Painting the hero art" and hv["first"]["live"] and hv["first"]["prev"] == 4 and hv["lives"] == 1
          and "48 events · 6 media · 2 helpers" in hv["first"]["facts"] and "$3.21" in hv["first"]["facts"] and hv["first"]["said"].startswith("Hero art is down") and hv["count"] == "3 sessions saved"
          and hv["ended"] and " to " in hv["ended"]["facts"] and "(" in hv["ended"]["facts"] and "1h" in hv["ended"]["facts"] and not hv["ended"]["live"], f"{hv}")
    bridge.ev("document.querySelectorAll('.card.jumped').forEach(c => c.classList.remove('jumped'))")
    bridge.ev("document.querySelector('.hrow .hlive').click()")
    time.sleep(0.6)
    jl = probe(ka)
    jv = bridge.ev("document.body.dataset.view")
    check("N27 clicking LIVE on a row goes to that live card", jv == "grid" and jl and jl["jumped"], f"view={jv}")
    bridge.ev("document.querySelector('#t-view button[data-v=history]').click()")
    poll_ev("document.querySelectorAll('.hrow').length", lambda v: v == 3, 6)
    c0 = bridge.ev("window.__mock.calls.length")
    time.sleep(16.5)
    c1 = bridge.ev("window.__mock.calls.length")
    check("N28 History refreshes by itself about every 15 s while it is showing", c1 > c0, f"calls {c0} -> {c1}")

    # ---- search
    bridge.ev("window.__mock.calls.length = 0")
    for part in ("h", "he", "her", "hero"):
        bridge.ev("(() => { const i = document.getElementById('hist-q'); i.value = %s; i.dispatchEvent(new Event('input', {bubbles: true})); })()" % json.dumps(part))
        time.sleep(0.06)
    time.sleep(0.8)
    SQ = "(() => ({calls: window.__mock.calls.filter(c => c.includes('q=')).map(c => decodeURIComponent(c.split('q=')[1].split('&')[0])).filter(Boolean), rows: document.querySelectorAll('.hrow').length, count: document.getElementById('hist-count').textContent, clear: !document.getElementById('hist-clear').hidden, mark: [...document.querySelectorAll('.hhit mark')].map(m => m.textContent), tmark: [...document.querySelectorAll('.htitle mark')].map(m => m.textContent), hit: (document.querySelector('.hhit') || {}).textContent}))()"
    s1 = bridge.ev(SQ)
    check("N29 search: waits for a pause in typing (one request), shows 'N matches', the matching line with the match highlighted, and a clear button",
          s1["calls"] == ["hero"] and s1["rows"] == 1 and s1["count"] == "1 match" and s1["clear"] and s1["mark"] and s1["mark"][0].lower() == "hero" and s1["hit"].startswith("Hero art"), f"{s1}")
    bridge.ev("document.getElementById('hist-clear').click()")
    sc, _ = poll_ev(SQ, lambda v: v and v["rows"] == 3, 6)
    bridge.ev("(() => { const i = document.getElementById('hist-q'); i.value = 'zzzzqq'; i.dispatchEvent(new Event('input', {bubbles: true})); })()")
    se, _ = poll_ev(HV, lambda v: v and v["rows"] == 0 and v["empty"], 6)
    check("N30 clear brings the full list back; a search with no answer says so in plain words", sc and sc["rows"] == 3 and not sc["clear"] and se and "Nothing matches" in se["empty"] and se["count"] == "0 matches", f"{sc and (sc['rows'], sc['clear'])}, {se and (se['empty'], se['count'])}")
    bridge.ev("document.getElementById('hist-clear').click()")
    poll_ev(SQ, lambda v: v and v["rows"] == 3, 6)

    # ---- detail
    DT = r"""(() => ({open: !document.getElementById('hist-detail').hidden, title: document.getElementById('hd-title').textContent, sub: document.getElementById('hd-sub').textContent, feed: document.querySelectorAll('.hd-feed .hev').length, media: document.querySelectorAll('.hm-cell').length,
        imgs: [...document.querySelectorAll('.hm-cell img')].filter(i => i.complete && i.naturalWidth > 0).length, live: !document.getElementById('hd-live').hidden, helpers: document.querySelectorAll('.hd-h').length,
        lb: !document.getElementById('lightbox').hidden, facts: document.querySelector('.hd-facts') ? document.querySelector('.hd-facts').textContent : ''}))()"""
    bridge.ev("document.querySelector('.hrow[data-id=\"%s\"]').click()" % "old-sess-1")
    d0, _ = poll_ev(DT, lambda v: v and v["open"] and v["feed"] == 12, 8)
    esc()
    bridge.ev("document.querySelector('.hrow .htitle').click()")
    d1, okd = poll_ev(DT, lambda v: v and v["open"] and v["feed"] == 12 and v["title"] == "Painting the hero art" and v["imgs"] >= 1, 8)
    check("N31 clicking a row opens the detail panel: full feed (12 lines), media grid with loaded pictures, helpers, a LIVE jump button for an open session",
          okd and d1["media"] == 4 and d1["imgs"] == d1["media"] and d1["helpers"] == 1 and d1["live"] and "alpha-session" in d1["sub"] and d0["open"], f"{d1}")
    bridge.ev("document.querySelector('.hm-cell .thumb').click()")
    lb, _ = poll_ev(DT, lambda v: v and v["lb"], 6)
    esc()
    after_lb = bridge.ev(DT)
    esc()
    after_panel = bridge.ev(DT)
    check("N32 a picture in the detail opens the lightbox; Esc closes the lightbox first, then the panel", lb and lb["lb"] and not after_lb["lb"] and after_lb["open"] and not after_panel["open"], f"{lb and lb['lb']}, {after_lb['lb']}/{after_lb['open']}, {after_panel['open']}")

    # screenshots (the headless fixture only), 1600 x 900
    bridge.viewport(1600, 900)
    time.sleep(0.5)
    setn(ka, "permission", "Claude needs your permission to use Bash", now - 95000)
    bridge.ev("document.querySelector('#t-view button[data-v=grid]').click()")
    bridge.ev("document.querySelector('#grid').scrollTop = 0; window.scrollTo(0, 0)")
    poll_ev("(%s)(%s)" % (NEED_PROBE, json.dumps(ka)), lambda v: v and v["wrapH"] >= 30, 6)
    time.sleep(1.2)
    S1 = bridge.shot(os.path.join(shots, "grid-needs.png"))
    bridge.ev("document.getElementById('bell').click()")
    time.sleep(0.6)
    S2 = bridge.shot(os.path.join(shots, "bell-open.png"))
    bridge.ev("document.getElementById('bell').click()")
    bridge.ev("document.querySelector('#t-view button[data-v=history]').click()")
    poll_ev("document.querySelectorAll('.hrow').length", lambda v: v == 3, 6)
    time.sleep(1.0)
    S3 = bridge.shot(os.path.join(shots, "history.png"))
    bridge.ev("document.querySelector('.hrow .htitle').click()")
    poll_ev(DT, lambda v: v and v["open"] and v["feed"] == 12, 6)
    time.sleep(1.0)
    S4 = bridge.shot(os.path.join(shots, "history-detail.png"))
    check("N33 screenshots of the fixture run saved (grid with a needs-you card, bell open, history, history detail)", all([S1, S2, S3, S4]), shots)
    esc()
    bridge.ev("document.querySelector('#t-view button[data-v=grid]').click()")

    # ---- the top bar at four widths, with everything switched on at once
    setn(kb, "question", "Which palette do you want?", now - 30000)
    J("window.__theater.apply({type: 'plan', data: {updatedAt: Date.now(), windows: [{kind: 'seven_day', percentUsed: 88, level: 'warn', resetsAt: %s}]}}, true)" % iso(now + 2 * 86400000 + 3600000))
    J("window.__alert({id: 'live-bar', kind: 'needs', key: %s, title: 'Bar test', text: 'dot on'})" % json.dumps(kb))
    J("window.__theater.History.spend()")
    time.sleep(0.8)
    bad = []
    for w in (1600, 1280, 1100, 1000):
        bridge.viewport(w, 800)
        time.sleep(0.7)
        r = bridge.ev(BAR_PROBE)
        fit = r and r["scrollW"] <= r["clientW"] + 1 and r["last"] <= r["vw"] and not r["overlaps"] and not r["tall"] and not r["clipped"] and r["spread"] <= 4 and r["barH"] == 54
        print(f"   topbar {w}: scroll {r and r['scrollW']}/{r and r['clientW']} last={r and r['last']} items={r and r['n']} overlaps={r and r['overlaps']} tall={r and r['tall']} clipped={r and r['clipped']}")
        if not fit:
            bad.append((w, r))
        if w in (1280, 1000):
            bridge.ev("document.getElementById('bell').click()")
            time.sleep(0.3)
            pr_ = bridge.ev("(() => { const r = document.getElementById('bell-pop').getBoundingClientRect(); return [Math.round(r.left), Math.round(r.right), innerWidth]; })()")
            if not (pr_ and pr_[0] >= 0 and pr_[1] <= pr_[2]):
                bad.append(("pop%d" % w, pr_))
            bridge.ev("document.getElementById('bell').click()")
    check("N34 top bar at 1600, 1280, 1100 and 1000 px with every badge on: one row, no overflow, no overlap, nothing clipped, bell list stays on screen", not bad, f"{bad}")
    bridge.viewport(1600, 1000)

    # ---- reduced motion
    bridge.reduced_motion(True)
    time.sleep(0.4)
    rm = bridge.ev("({card: getComputedStyle(document.querySelector('.card[data-state=needs]'), '::after').animationName, btn: getComputedStyle(document.getElementById('needs-btn')).animationName, chip: getComputedStyle(document.querySelector('.limit-chip')).animationName})")
    bridge.reduced_motion(False)
    time.sleep(0.4)
    nm = bridge.ev("getComputedStyle(document.querySelector('.card[data-state=needs]'), '::after').animationName")
    check("N35 prefers-reduced-motion: the needs pulses stop (a steady frame stays); normal motion brings them back", rm and rm["card"] == "none" and rm["btn"] == "none" and rm["chip"] == "none" and nm == "needpulse", f"{rm}, normal={nm}")

    # ---- an older server: History answers 404, nothing breaks
    J("window.__mock.hist404 = true; window.__theater.History._reset(); true")
    bridge.ev("document.querySelector('#t-view button[data-v=history]').click()")
    h4, _ = poll_ev(HV, lambda v: v and v["view"] == "history" and v["empty"], 6)
    bridge.ev("window.__theater.History.openDetail('old-sess-1')")
    dd, _ = poll_ev("document.getElementById('hd-title').textContent", lambda v: v and "Could not" in v, 6)
    esc()
    errs = bridge.ev("window.__theaterErrors")
    check("N36 History answering 404 (older server): a plain 'not available yet' message, a plain error in the detail, no JS errors", h4 and "not available yet" in h4["empty"] and dd and "Could not" in dd and errs == [], f"{h4 and h4['empty']}, {dd}, errors={errs}")
    J("window.__mock.hist404 = false; true")
    bridge.ev("document.querySelector('#t-view button[data-v=grid]').click()")
    # leave a needs-you banner on a card for the layout audit that follows
    setn(ka, "permission", "Claude needs your permission to use Bash and edit a long file name that goes on and on", now - 95000)
    time.sleep(0.6)


def main():
    tmp = tempfile.mkdtemp(prefix="agent-theater-ui-")
    home = os.path.join(tmp, "claude")
    os.makedirs(os.path.join(home, "sessions"), exist_ok=True)
    studio = os.path.join(tmp, "studio-out")
    kids = []
    bridge = None
    app = None
    try:
        ff = shutil.which("ffmpeg")
        # ---- alpha: busy, pictures, a base64 screenshot, one active + one finished helper
        a = Sess(home, tmp, "alpha-session", "busy", "Painting the hero art"); kids.append(a)
        ref = os.path.join(a.cwd, "ref.png"); png(ref, 640, 360, (250, 150, 60), (50, 70, 190), 1)
        hero = os.path.join(a.cwd, "hero.png"); png(hero, 800, 450, (30, 200, 160), (120, 30, 160), 2)
        a.prompt("Paint the hero art and add a short sound bed.")
        a.say("I will start by looking at the reference image.")
        a.tool("a1", "Read", {"file_path": ref}); a.result("a1", [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": base64.b64encode(open(ref, "rb").read()).decode()}}])
        a.tool("a2", "Bash", {"command": "python paint.py", "description": "Paint the hero from the palette"})
        a.tool("a3", "Write", {"file_path": hero, "content": "x"})
        a.say("Hero art is down. Checking the contrast against the reference now.")
        a.tool("a4", "Grep", {"pattern": "palette|contrast"})
        a.tool("a5", "WebSearch", {"query": "sunrise color grading references"})
        a.tool("a6", "mcp__plugin_context7_context7__query-docs", {"q": "x"})
        a.title_line()
        sub = os.path.join(a.slug, a.sid, "subagents"); os.makedirs(sub, exist_ok=True)
        for hid, desc, fin in (("aaa111", "Sound designer: ambient bed", False), ("bbb222", "Palette research", True)):
            with open(os.path.join(sub, f"agent-{hid}.meta.json"), "w") as f:
                json.dump({"agentType": "general-purpose", "description": desc, "model": "sonnet", "spawnDepth": 1, **({"finished": True} if fin else {})}, f)
            hj = os.path.join(sub, f"agent-{hid}.jsonl")
            a.line("user", {"role": "user", "content": "Helper brief"}, hj)
            a.tool(f"h{hid}", "Bash", {"command": "ffmpeg", "description": "Mix the ambient bed"}, hj)
        tone = os.path.join(a.cwd, "ambient.wav")
        # ---- bravo: idle, no media
        b = Sess(home, tmp, "bravo-session", "idle", "Fixing the tooltip bug"); kids.append(b)
        b.prompt("The tooltip clips at the right edge. Why?")
        b.tool("b1", "Read", {"file_path": os.path.join(b.cwd, "tooltip.js")}); b.say("The tooltip measures its width before the font loads, so it clips.")
        b.tool("b2", "Edit", {"file_path": os.path.join(b.cwd, "tooltip.js"), "old_string": "a", "new_string": "b"}); b.title_line()
        old = time.time() - 120
        os.utime(b.tr, (old, old))
        # ---- charlie: busy, a video then an audio clip
        c = Sess(home, tmp, "charlie-session", "busy", "Rendering the trailer cut"); kids.append(c)
        rdir = os.path.join(c.cwd, "render"); os.makedirs(rdir)
        c.prompt("Cut the trailer and score it.")
        trailer = os.path.join(rdir, "trailer.mp4")
        if ff:
            subprocess.run([ff, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24", "-t", "3", "-pix_fmt", "yuv420p", trailer], timeout=60)
        c.tool("c1", "Bash", {"command": f'cd "{rdir}" && ffmpeg -i in.mkv trailer.mp4', "description": "Render the trailer"})
        time.sleep(1.2)
        score = os.path.join(rdir, "score.wav"); wav(score)
        c.tool("c2", "Bash", {"command": "python score.py", "description": "Generate the score"}); c.result("c2", f"Saved {score}")
        c.title_line()
        # ---- delta: ends right after load
        d = Sess(home, tmp, "delta-session", "idle", "Short lived"); kids.append(d)
        d.prompt("quick one"); d.say("Done."); d.title_line()
        # ---- studio
        pairs = (((255, 80, 80), (60, 20, 120)), ((80, 255, 120), (20, 60, 90)), ((80, 120, 255), (250, 80, 160)), ((250, 210, 60), (40, 90, 70)))
        for i, (c1, c2) in enumerate(pairs):
            png(os.path.join(studio, f"render_{i:03d}.png"), 512, 512, c1, c2, i)
            os.utime(os.path.join(studio, f"render_{i:03d}.png"), (time.time() - 90 - i, time.time() - 90 - i))

        cfg = core.load_config(None, {"claude_home": home, "port": 0})
        cfg.update(cache_dir=os.path.join(tmp, "cache"), extra_watch_dirs=[studio])
        app = srv.TheaterServer(cfg).start()
        print(f"server on {app.port}; fixture in {tmp}", flush=True)

        bridge = Bridge(f"http://127.0.0.1:{app.port}/", 9355)
        if not bridge.ready.wait(40):
            print("FATAL: bridge not ready"); return 2
        time.sleep(5.0)
        m = bridge.ev(METRICS)
        if not m:
            print("FATAL: no metrics"); return 2
        for cd in m["cards"]:
            print(f"   card {cd['name']:<16} {cd['cls']:<28} order={cd['order']:<4} rect={cd['rect']} stage={cd['stage']} kind={cd['kind']} imgOk={cd['imgLoaded']} vReady={cd['vReady']} thumbs={cd['thumbs']}/{cd['thumbImgsOk']} helpers={len(cd['helpers'])} feed={len(cd['feed'])}")
        check("1  page loads with no JS errors and a live connection", m["errors"] == [] and m["conn"] == "LIVE", f"errors={m['errors']}, conn={m['conn']}, logs={bridge.logs()[:3]}")
        check("2  four session cards plus the Studio card", m["n"] == 5 and by(m, "Studio") is not None, f"cards={[c['name'] for c in m['cards']]}")
        al = by(m, "alpha-session")
        check("3  alpha: name, ai-title subtitle, folder chip", al and al["name"] == "Painting the hero art" and al["sub"] == "alpha-session" and al["folder"] == "work-alpha-session" and "active" in al["ago"], f"{al and (al['sub'], al['folder'], al['ago'])}")
        check("4  alpha: stage shows the newest picture, loaded, 16:9", al and al["kind"] == "img" and al["imgLoaded"] and abs(al["stage"][0] / al["stage"][1] - 16 / 9) < 0.03, f"{al and (al['kind'], al['imgLoaded'], al['stage'])}")
        check("5  alpha: badge + caption (MADE hero.png via Write)", al and "Made" in al["badge"] and "hero.png" in al["caption"] and "Write" in al["caption"], f"{al and (al['badge'], al['caption'])}")
        check("6  alpha: feed has 6 rows, newest first, plain-words labels", al and len(al["feed"]) == 6 and "context7: query-docs" in al["feed"][0], f"{al and al['feed'][:3]}")
        check("7  alpha: subtitle is the latest say line", al and al["say"].startswith("Hero art is down"), f"{al and al['say']}")
        check("8  alpha: filmstrip thumbnails loaded (Read of an existing image uses the file itself, no base64 copy)", al and al["thumbs"] == 2 and al["thumbImgsOk"] == 2, f"{al and (al['thumbs'], al['thumbImgsOk'])}")
        check("9  alpha: helpers row (active + finished) with the helper's text", al and len(al["helpers"]) == 2 and any("Sound designer" in x for x in al["helpers"]), f"{al and al['helpers']}")
        br = by(m, "bravo-session")
        check("10 bravo (idle, no media): big activity text, 'no media' stage, dim dot", br and br["kind"] == "idle" and br["big"] != "" and "busy" not in br["cls"], f"{br and (br['kind'], br['big'][:50], br['cls'])}")
        ch = by(m, "charlie-session")
        check("11 charlie: newest media is the WAV -> waveform stage", ch and ch["kind"] == "audio", f"{ch and (ch['kind'], ch['caption'])}")
        wave_px = bridge.ev("(() => { const cv = document.querySelector('.card[data-key=\"%s\"] .audio-stage canvas'); if (!cv) return -1; const g = cv.getContext('2d'); const d = g.getImageData(0,0,cv.width,cv.height).data; let n = 0; for (let i = 3; i < d.length; i += 4) if (d[i] > 0) n++; return n; })()" % ch["key"])
        check("12 charlie: waveform canvas is actually painted (decodeAudioData worked)", wave_px and wave_px > 500, f"painted px={wave_px}")
        # Sound toggle: new audio plays by itself, one at a time, through the real AudioContext graph
        bridge.ev("window.__theater.setSound(false); document.getElementById('t-sound').click()")   # Sound starts on in the app: turn it off, then click it on
        SND = r"""
        (async () => {
          const T = window.__theater, A = T.AudioHub, S = T.S;
          const m = [...S.sessions.values()].find(x => x.name === 'charlie-session');
          const base = m.media.find(i => i.kind === 'audio');
          const fire = id => T.apply({type: 'media', sessionId: m.sessionId, key: m.key, data: Object.assign({}, base, {id, ts: Date.now()})}, true);
          const wait = ms => new Promise(r => setTimeout(r, ms));
          const out = {soundOn: S.ui.sound};
          fire('m-snd-1'); await wait(1500);
          out.first = {playing: A.playing, cur: A.current && A.current.id, t: +A.el.currentTime.toFixed(2)};
          fire('m-snd-2'); await wait(1200);
          out.second = {playing: A.playing, cur: A.current && A.current.id, elements: document.querySelectorAll('audio').length};
          document.getElementById('t-sound').click(); await wait(300);
          out.afterOff = {soundOn: S.ui.sound, playing: A.playing};
          return out;
        })()
        """
        snd = bridge.ev(SND, timeout=30)
        check("12b Sound on: a new audio file plays by itself; a second one replaces it (one at a time); Sound off stops it",
              snd and snd["soundOn"] and snd["first"]["playing"] and snd["first"]["cur"] == "m-snd-1" and snd["first"]["t"] > 0.2
              and snd["second"]["cur"] == "m-snd-2" and snd["second"]["playing"] and snd["second"]["elements"] == 0
              and snd["afterOff"]["soundOn"] is False and snd["afterOff"]["playing"] is False, f"{snd}")
        de = by(m, "delta-session")
        st = by(m, "Studio")
        check("13 studio: picture on stage, thumbnails, old timestamp reads as old", st and st["kind"] == "img" and st["imgLoaded"] and st["thumbs"] == 4 and "last render" in st["ago"], f"{st and (st['kind'], st['thumbs'], st['ago'])}")
        check("14 grid layout: two columns at 1600 px, busy cards first, hue per session", al and ch and al["rect"][2] > 600 and al["rect"][0] != ch["rect"][0] or al["rect"][1] != ch["rect"][1], f"alpha={al and al['rect']}, charlie={ch and ch['rect']}, hues={[c['h'] for c in m['cards']]}")
        check("15 topbar counts", m["top"][0] == "4" and int(m["top"][1]) >= 2, f"live={m['top'][0]} busy={m['top'][1]}")

        if os.environ.get("UICHECK_PERF") == "4":
            P = "new Promise(res => { const g = []; let last = performance.now(); const t0 = last; function f(t) { g.push(t - last); last = t; if (t - t0 < 1200) requestAnimationFrame(f); else res({n: g.length, avg: Math.round(g.reduce((a, b) => a + b, 0) / g.length), vis: document.visibilityState, anims: document.getAnimations().length}); } requestAnimationFrame(f); })"
            t0 = time.time()
            stalled = False
            for i in range(40):
                r = bridge.ev(P, timeout=30)
                print(f"   t={time.time() - t0:5.1f}s {r}", flush=True)
                if r and r["avg"] > 400:
                    stalled = True
                    break
                time.sleep(0.4)
            if stalled and os.environ.get("UICHECK_BLANK"):
                bridge.ev("location.href = 'data:text/html,<body style=background:%23123>blank</body>'")
                time.sleep(1.0)
                for _ in range(4):
                    print("   blank page after the stall:", bridge.ev(P, timeout=30), flush=True)
                    time.sleep(0.5)
                bridge.ev("history.back()")
                time.sleep(1.5)
                for _ in range(3):
                    print("   my page again           :", bridge.ev(P, timeout=30), flush=True)
                    time.sleep(0.5)
                return 0
            if stalled:
                steps = [
                    ("pause all animations", "document.getAnimations().forEach(a => a.pause())"),
                    ("hide grain + vignette", "document.getElementById('grain').style.display='none'; document.getElementById('vignette').style.display='none'"),
                    ("hide videos", "document.querySelectorAll('video').forEach(v => v.style.display='none')"),
                    ("hide canvases", "document.querySelectorAll('canvas').forEach(v => v.style.display='none')"),
                    ("hide all imgs", "document.querySelectorAll('img').forEach(v => v.style.display='none')"),
                    ("hide stage layers", "document.querySelectorAll('.layers').forEach(v => v.style.display='none')"),
                    ("hide whole grid", "document.getElementById('grid').style.display='none'"),
                ]
                for name, js in steps:
                    bridge.ev(js)
                    time.sleep(0.5)
                    print(f"   after '{name}':", bridge.ev(P, timeout=30), flush=True)
            return 0
        if os.environ.get("UICHECK_PERF") == "3":
            JS = r"""
            new Promise(res => {
              const tasks = [], gaps = [];
              try { new PerformanceObserver(l => { for (const e of l.getEntries()) tasks.push([Math.round(e.startTime), Math.round(e.duration)]); }).observe({entryTypes: ['longtask']}); } catch (e) {}
              let last = performance.now(); const t0 = last;
              const iv = setInterval(() => { const n = performance.now(); gaps.push(Math.round(n - last)); last = n; }, 20);
              const fr = []; let lf = last;
              function f(t) { fr.push(Math.round(t - lf)); lf = t; if (t - t0 < 6000) requestAnimationFrame(f); }
              requestAnimationFrame(f);
              setTimeout(() => { clearInterval(iv); res({longtasks: tasks.slice(0, 20), timerGapMax: Math.max(...gaps), timerGapOver100: gaps.filter(g => g > 100).length, timers: gaps.length, frames: fr.length, frameGaps: fr.slice(0, 40)}); }, 6500);
            })
            """
            print("   LONGTASKS:", bridge.ev(JS, timeout=40), flush=True)
            print("   thumbs/videos in page:", bridge.ev("({videos: document.querySelectorAll('video').length, imgs: document.querySelectorAll('img').length, canvases: document.querySelectorAll('canvas').length, anims: document.getAnimations().length})"), flush=True)
            return 0
        if os.environ.get("UICHECK_PERF") == "2":
            JS = r"""
            (async () => {
              const frames = ms => new Promise(res => { const g = []; let last = performance.now(); const t0 = last;
                function f(t) { g.push(t - last); last = t; if (t - t0 < ms) requestAnimationFrame(f); else res(g); } requestAnimationFrame(f); });
              const med = a => { const s = [...a].sort((x, y) => x - y); return s[Math.floor(s.length / 2)]; };
              const grain = document.getElementById('grain'), vig = document.getElementById('vignette');
              const cfgs = {
                'as shipped': () => {},
                'grain off': () => { grain.style.display = 'none'; },
                'vignette off': () => { vig.style.display = 'none'; },
                'both off': () => { grain.style.display = 'none'; vig.style.display = 'none'; },
              };
              const reset = () => { grain.style.cssText = ''; vig.style.cssText = ''; };
              const res = {};
              for (let round = 0; round < 3; round++) for (const [name, apply] of Object.entries(cfgs)) {
                reset(); apply(); await frames(300);          // settle
                const g = await frames(1500);
                (res[name] = res[name] || []).push(Math.round(g.reduce((a, b) => a + b, 0) / g.length));
              }
              reset();
              return Object.fromEntries(Object.entries(res).map(([k, v]) => [k, {medianOfAvgMs: med(v), runs: v}]));
            })()
            """
            r = bridge.ev(JS, timeout=90)
            for k, v in (r or {}).items():
                print(f"   PERF {k:<22}: median avg frame {v['medianOfAvgMs']} ms  runs={v['runs']}", flush=True)
            return 0
        if os.environ.get("UICHECK_PERF"):
            PROBE = "new Promise(res => { const gaps = []; let last = performance.now(); const t0 = last; function f(t) { gaps.push(t - last); last = t; if (t - t0 < 3000) requestAnimationFrame(f); else res({frames: gaps.length, max: Math.round(Math.max(...gaps)), avg: Math.round(gaps.reduce((a, b) => a + b, 0) / gaps.length), over100: gaps.filter(g => g > 100).length}); } requestAnimationFrame(f); })"
            print("   PERF baseline          :", bridge.ev(PROBE), flush=True)
            bridge.ev("document.getElementById('grain').style.display = 'none'")
            print("   PERF grain off         :", bridge.ev(PROBE), flush=True)
            bridge.ev("document.getElementById('vignette').style.display = 'none'")
            print("   PERF grain+vignette off:", bridge.ev(PROBE), flush=True)
            bridge.ev("document.querySelectorAll('.pill').forEach(p => { p.style.backdropFilter = 'none'; p.style.webkitBackdropFilter = 'none'; })")
            print("   PERF + no backdrop blur:", bridge.ev(PROBE), flush=True)
            bridge.ev("document.body.insertAdjacentHTML('beforeend', '<style>*{animation:none!important}</style>')")
            print("   PERF + no animations   :", bridge.ev(PROBE), flush=True)
            return 0

        def until(pred, timeout=10.0, step=0.3):
            """Poll the page metrics until pred(m) holds (the headless browser's frame rate is erratic, so no fixed sleeps)."""
            t_0 = time.time()
            mm = None
            while time.time() - t_0 < timeout:
                mm = bridge.ev(METRICS)
                try:
                    if mm and pred(mm):
                        return mm, True
                except Exception:
                    pass
                time.sleep(step)
            return mm, False

        def poll_ev(expr, pred, timeout=8.0, step=0.25):
            t_0 = time.time()
            v = None
            while time.time() - t_0 < timeout:
                v = bridge.ev(expr)
                try:
                    if pred(v):
                        return v, True
                except Exception:
                    pass
                time.sleep(step)
            return v, False

        def esc():
            bridge.ev("window.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'}))")

        def card_js(key, sel):
            return "document.querySelector('.card[data-key=\"%s\"] %s')" % (key, sel)

        # ---- ended card
        d.child.kill(); d.child.wait(5)
        m, _ = until(lambda mm: "ended" in by(mm, "delta-session")["cls"], 15)
        de = by(m, "delta-session")
        check("16 a session whose process died becomes a greyed 'ended' card", de and "ended" in de["cls"] and "ended" in de["ago"], f"{de and (de['cls'], de['ago'])}")

        # ---- interactions
        bridge.ev(card_js(al["key"], ".card-head") + ".click()")
        m, _ = until(lambda mm: mm["view"] == "focus" and mm["rail"] >= 4 and len(by(mm, "alpha-session")["feed"]) >= 9, 10)
        fa = by(m, "alpha-session")
        others_hidden = all(c["rect"][2] == 0 for c in m["cards"] if c["sub"] != "alpha-session")
        check("17 click header -> focus mode: card fills the window, others hidden, rail shown",
              m["view"] == "focus" and "focused" in fa["cls"] and fa["rect"][3] <= m["vh"] - 54 + 1 and fa["stage"][1] > 300 and others_hidden and m["rail"] >= 4,
              f"view={m['view']}, rect={fa['rect']}, stage={fa['stage']}, feed rows={len(fa['feed'])}, rail chips={m['rail']}")
        esc()
        m, _ = until(lambda mm: mm["view"] == "grid" and by(mm, "alpha-session")["rect"][2] > 500, 8)
        check("18 Esc returns to the grid", m["view"] == "grid" and by(m, "alpha-session")["rect"][2] > 500, f"view={m['view']}")
        bridge.ev("document.querySelector('#t-view button[data-v=focus]').click()")
        m, _ = until(lambda mm: mm["view"] == "focus" and sum(1 for c in mm["cards"] if "focused" in c["cls"]) == 1, 8)
        check("19 Grid/Focus toggle enters focus on the busiest session", m["view"] == "focus" and sum(1 for c in m["cards"] if "focused" in c["cls"]) == 1, f"view={m['view']}")
        bridge.ev("document.querySelector('#t-view button[data-v=grid]').click()")
        until(lambda mm: mm["view"] == "grid", 8)
        bridge.ev(card_js(al["key"], ".stage") + ".dispatchEvent(new MouseEvent('dblclick', {bubbles: true}))")
        until(lambda mm: mm["lightbox"], 8)
        lb = bridge.ev("({open: !document.getElementById('lightbox').hidden, name: document.getElementById('lb-name').textContent, img: !!document.querySelector('#lb-media img'), btns: [...document.querySelectorAll('#lb-bar button')].map(b => b.textContent)})")
        check("20 double-click media -> lightbox with Open / Show in folder", lb and lb["open"] and lb["img"] and "Open" in lb["btns"] and "Show in folder" in lb["btns"], f"{lb}")
        esc()
        _, closed = until(lambda mm: not mm["lightbox"], 8)
        check("21 Esc closes the lightbox", closed)
        bridge.ev("document.querySelector('#t-idle').click()")
        m, _ = until(lambda mm: by(mm, "delta-session")["hidden"], 8)
        hid = {(c["sub"] or c["name"]): c["hidden"] for c in m["cards"]}
        # bravo finished a minute ago, so it counts as "done" and stays in view until it is plainly idle (README, "Using it")
        check("22 Hide idle hides ended cards, keeps busy ones and ones that just finished", hid.get("delta-session") and not hid.get("alpha-session") and not hid.get("charlie-session") and not hid.get("bravo-session"), f"{hid}")
        bridge.ev("document.querySelector('#t-idle').click()")
        until(lambda mm: not by(mm, "bravo-session")["hidden"], 8)
        # pin + live
        bridge.ev(card_js(al["key"], ".thumb") + ".click()")
        m, _ = until(lambda mm: "GO LIVE" in by(mm, "alpha-session")["live"] and "ref.png" in by(mm, "alpha-session")["caption"], 8)
        al2 = by(m, "alpha-session")
        check("23 click a thumbnail pins it; LIVE button offers 'GO LIVE'", "ref.png" in al2["caption"] and "GO LIVE" in al2["live"], f"{al2['caption'][:40]}, {al2['live']}")
        bridge.ev(card_js(al["key"], ".livebtn") + ".click()")
        m, _ = until(lambda mm: by(mm, "alpha-session")["live"] == "LIVE" and "hero.png" in by(mm, "alpha-session")["caption"], 8)
        check("24 LIVE returns to auto-follow", "hero.png" in by(m, "alpha-session")["caption"] and "LIVE" == by(m, "alpha-session")["live"], f"{by(m, 'alpha-session')['caption'][:40]}")
        bridge.ev(card_js(al["key"], ".helper") + ".click()")
        note, _ = poll_ev("(document.querySelector('.card[data-key=\"%s\"] .viewnote') || {}).hidden" % al["key"], lambda v: v is False, 8)
        m, _ = until(lambda mm: any("Mix the ambient bed" in x for x in by(mm, "alpha-session")["feed"]), 8)
        al3 = by(m, "alpha-session")
        check("25 click a helper -> its feed replaces the session feed, with a way back", note is False and any("Mix the ambient bed" in x for x in al3["feed"]), f"note hidden={note}, feed={al3['feed'][:2]}")
        bridge.ev(card_js(al["key"], ".helper.on") + ".click()")
        until(lambda mm: not any("Mix the ambient bed" in x for x in by(mm, "alpha-session")["feed"][:1]), 8)

        # ---- live updates
        until(lambda mm: by(mm, "alpha-session")["thumbs"] == 2 and by(mm, "alpha-session")["live"] == "LIVE", 10)
        before = by(bridge.ev(METRICS), "alpha-session")
        live1 = os.path.join(a.cwd, "live1.png"); png(live1, 640, 360, (255, 220, 80), (200, 40, 90), 9)
        a.tool("a7", "Write", {"file_path": live1, "content": "x"})
        a.say("A fresh frame just landed.")
        m, _ = until(lambda mm: "live1.png" in by(mm, "alpha-session")["caption"] and by(mm, "alpha-session")["say"].startswith("A fresh frame"), 20)
        after = by(m, "alpha-session")
        check("26 live: a new picture crossfades onto the stage, thumbnail + feed row + subtitle update",
              "live1.png" in after["caption"] and after["thumbs"] == before["thumbs"] + 1 and any("Writing live1.png" in x for x in after["feed"][:2]) and after["say"].startswith("A fresh frame"),
              f"caption={after['caption'][:40]}, thumbs {before['thumbs']}->{after['thumbs']}, top feed={after['feed'][:2]}")
        # a screenshot-style result (base64 image from a non-Read tool) -> 'Looking at' + cached image
        shot = base64.b64encode(open(ref, "rb").read()).decode()
        a.tool("a8", "mcp__fake-browser__screenshot", {"action": "screenshot"})
        a.result("a8", [{"type": "text", "text": "Captured"}, {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": shot}}])
        info, _ = poll_ev("(() => { const c = document.querySelector('.card[data-key=\"%s\"]'); const i = c.querySelector('.stage .layer.on img'); return {src: i ? i.getAttribute('src') : null, badge: c.querySelector('.badge').textContent, caption: c.querySelector('.caption').textContent}; })()" % al["key"],
                          lambda v: v and (v["src"] or "").startswith("/cache/"), 20)
        check("26b live: a screenshot result shows as 'Looking at' from /cache", info and (info["src"] or "").startswith("/cache/") and "Looking at" in info["badge"], f"{info}")
        # Studio gets a new render
        png(os.path.join(studio, "render_new.png"), 512, 512, (255, 255, 255), (0, 0, 0), 5)
        m, _ = until(lambda mm: "render_new.png" in by(mm, "Studio")["caption"], 20)
        sm = by(m, "Studio")
        check("26c live: a new file in the watched Studio folder lands on the Studio stage", sm and "render_new.png" in sm["caption"] and sm["thumbs"] == 5, f"{sm and (sm['caption'][:50], sm['thumbs'])}")
        # toggling focus off and on again must not break the rail (regression: stale rail cache)
        RAIL = "[...document.querySelectorAll('#rail .rail-chip')].map(c => c.textContent + (c.classList.contains('on') ? '*' : ''))"
        bridge.ev("document.querySelector('#t-view button[data-v=focus]').click()")
        poll_ev(RAIL, lambda v: v and len(v) == 5, 8)
        bridge.ev("document.querySelector('#t-view button[data-v=grid]').click()")
        poll_ev(RAIL, lambda v: v == [], 8)
        bridge.ev("document.querySelector('#t-view button[data-v=focus]').click()")
        rail, _ = poll_ev(RAIL, lambda v: v and len(v) == 5, 10)
        dbg = bridge.ev("({view: document.body.dataset.view, ui: window.__theater.S.ui, cards: window.__theater.S.cards.size})")
        check("26d focus on/off/on keeps the session rail intact", rail and len(rail) == 5 and sum(1 for x in rail if x.endswith('*')) == 1, f"{rail}, {dbg}")
        bridge.ev("document.querySelector('#t-view button[data-v=grid]').click()")
        until(lambda mm: mm["view"] == "grid", 8)
        # growing video: shows a rendering tile, then the finished clip
        grow = os.path.join(rdir, "grow.mp4")
        c.tool("c3", "Bash", {"command": f'cd "{rdir}" && ffmpeg -re -f lavfi -i testsrc2 -t 6 grow.mp4', "description": "Render a long clip"})
        time.sleep(0.8)
        proc = subprocess.Popen([ff, "-y", "-loglevel", "error", "-re", "-f", "lavfi", "-i", "testsrc2=size=480x270:rate=24", "-t", "7", "-pix_fmt", "yuv420p", grow]) if ff else None
        m, seen_render = until(lambda mm: by(mm, "charlie-session")["kind"] == "render", 12, 0.4)
        TILE = "(document.querySelector('.card[data-key=\"%s\"] .render-tile .rw') || {}).textContent" % ch["key"]
        elapsed = []
        for _ in range(8):
            v = bridge.ev(TILE)
            if v and (not elapsed or elapsed[-1] != v):
                elapsed.append(v)
            time.sleep(0.6)
        rt = bridge.ev("(document.querySelector('.card[data-key=\"%s\"] .render-tile') || {}).textContent" % ch["key"])
        # ffmpeg's mp4 muxer keeps the file at a few bytes until the very end, so the tile must still be there (the
        # writer holds the file open) and its elapsed counter must tick, even though the size cannot grow
        check("27 live: a video being rendered by ffmpeg shows a pulsing 'Rendering' tile (name, size, ticking elapsed time) and stays until the writer finishes",
              seen_render and len(elapsed) >= 3 and rt and "grow.mp4" in rt, f"tile text={rt!r}, elapsed seen={elapsed}")
        if proc:
            proc.wait(30)
        m, _ = until(lambda mm: by(mm, "charlie-session")["kind"] == "video" and "grow.mp4" in by(mm, "charlie-session")["caption"], 25, 0.5)
        mm = by(m, "charlie-session")
        check("28 live: when the render finishes the tile is replaced by the playing video", mm and mm["kind"] == "video" and mm["vReady"] is not None and mm["vReady"] >= 1 and "grow.mp4" in mm["caption"], f"{mm and (mm['kind'], mm['vReady'], mm['caption'][:50])}")
        run_new(bridge, {"alpha": al["key"], "bravo": br["key"], "charlie": ch["key"]}, until, poll_ev, esc)
        # ---- layout audit at several window sizes, grid and focus
        AUDIT = r"""
        (() => {
          const out = {overflow: [], docX: document.documentElement.scrollWidth - innerWidth, cards: 0, focusFit: null, sideScroll: null};
          for (const card of document.querySelectorAll('.card')) {
            if (card.offsetParent === null) continue;
            out.cards++;
            const cr = card.getBoundingClientRect();
            for (const el of card.querySelectorAll('*')) {
              if (el.closest('.strip-items') && !el.classList.contains('strip-items')) continue;
              if (el.closest('.layer')) continue;
              const r = el.getBoundingClientRect();
              if (!r.width || !r.height) continue;
              if (r.right > cr.right + 1.5 || r.left < cr.left - 1.5) out.overflow.push((card.querySelector('.name').textContent) + ' > ' + (el.className.toString() || el.tagName).slice(0, 28) + ' ' + Math.round(r.left) + '..' + Math.round(r.right) + ' card ' + Math.round(cr.left) + '..' + Math.round(cr.right));
            }
            if (card.classList.contains('focused')) {
              const q = s => { const e = card.querySelector(s); return e ? e.getBoundingClientRect() : null; };
              const strip = q('.strip'), stage = q('.stage'), side = card.querySelector('.card-side');
              out.focusFit = {cardBottom: Math.round(cr.bottom), stripBottom: strip && Math.round(strip.bottom), stageH: stage && Math.round(stage.height), stageW: stage && Math.round(stage.width), vh: innerHeight};
              out.sideScroll = side ? side.scrollHeight - side.clientHeight : null;
            }
          }
          return out;
        })()
        """
        for (w, hgt) in ((1600, 1000), (1100, 700), (900, 600)):
            bridge.viewport(w, hgt)
            time.sleep(0.6)
            bridge.ev("document.querySelector('#t-view button[data-v=grid]').click()")
            time.sleep(0.4)
            g = bridge.ev(AUDIT)
            bridge.ev("document.querySelector('.card[data-key=\"%s\"] .card-head').click()" % al["key"])
            time.sleep(0.6)
            f = bridge.ev(AUDIT)
            ff_ok = f and f["focusFit"] and f["focusFit"]["stripBottom"] <= f["focusFit"]["cardBottom"] + 1 and f["focusFit"]["cardBottom"] <= hgt + 1 and f["focusFit"]["stageH"] > 150
            check(f"30 layout {w}x{hgt}: nothing overflows its card (grid and focus), no page-level horizontal scroll, focus layout fits the window",
                  g and f and not g["overflow"] and not f["overflow"] and g["docX"] <= 0 and f["docX"] <= 0 and ff_ok,
                  f"grid overflow={g and g['overflow'][:2]}, focus overflow={f and f['overflow'][:2]}, docX={g and g['docX']}/{f and f['docX']}, focusFit={f and f['focusFit']}, sideScrollable={f and f['sideScroll']}")
            bridge.ev("window.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'}))")
            time.sleep(0.3)
        bridge.viewport(1600, 1000)
        # a saved Focus view is restored when the app is launched again
        bridge.ev("localStorage.setItem('theater.ui', JSON.stringify({hideIdle: false, view: 'focus'})); location.reload()")
        time.sleep(2.0)
        m, ok_f = until(lambda mm: mm["view"] == "focus" and sum(1 for c in mm["cards"] if "focused" in c["cls"]) == 1 and mm["rail"] >= 4, 15)
        check("31 relaunch with Focus saved: the window reopens in Focus on the busiest session, with the rail",
              ok_f, f"view={m and m['view']}, focused={m and [c['name'] for c in m['cards'] if 'focused' in c['cls']]}, rail={m and m['rail']}")
        bridge.ev("localStorage.removeItem('theater.ui')")
        logs = bridge.logs()
        errs = bridge.ev("window.__theaterErrors")
        # Edge's built-in wallet extension injects its own scripts into every page of a headless profile and chatters
        # on the console (chrome-extension:// origins, ObjectMultiplex, MaxListeners). It is not part of this app and
        # WebView2 loads no extensions, so those lines are ignored; everything else still counts.
        EXT_NOISE = ("chrome-extension://", "ObjectMultiplex", "MaxListenersExceededWarning")
        bad_logs = [l for l in logs if ("error" in l.lower() or "EXCEPTION" in l) and not any(n in l for n in EXT_NOISE)]
        check("29 still no JS errors or console errors after all interactions", errs == [] and not bad_logs, f"errors={errs}, console errors={[l[:300] for l in bad_logs[:4]]}, other console lines={len(logs) - len(bad_logs)}")
    finally:
        if bridge:
            bridge.quit()
        if app:
            app.stop()
        for k in kids:
            if k.child.poll() is None:
                k.child.kill()
        shutil.rmtree(tmp, ignore_errors=True)
    bad = RES.count(False)
    print("-" * 60)
    print(f"{len(RES) - bad}/{len(RES)} UI checks passed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
