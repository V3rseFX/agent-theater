# -*- coding: utf-8 -*-
"""Agent Theater phone view self-test.

Part 1 (HTTP): a real TheaterServer on a fake Claude home plus a PhoneServer, checked over HTTP: routes, security
               (methods, Host, allow-list, path tricks, media rules), SSE, HEAD.
Part 2 (layout): the phone page in headless Edge at 390x844 against a fixture state (needs-you session, alerts, history),
               driven through tests/phone/cdp_bridge.mjs (Node 22+). Screenshots go to tests/phone/shots/.

  python phone_selftest.py [--no-layout]
"""
import http.client
import json
import os
import queue
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zlib
import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import theater_core as core  # noqa: E402
import theater_phone as phone  # noqa: E402
import theater_server as srv  # noqa: E402

CHECK_DIR = os.path.join(HERE, "tests", "phone")
SHOTS = os.path.join(CHECK_DIR, "shots")
TAILNET = "my-pc.tail0000.ts.net"
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append(bool(ok))
    print(("PASS  " if ok else "FAIL  ") + name + (f"   [{detail}]" if detail else ""), flush=True)
    return bool(ok)


def wait_for(fn, timeout=6.0, step=0.1):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            v = fn()
        except Exception:
            v = None
        if v:
            return v
        time.sleep(step)
    return None


def free_port(taken=()):
    for p in range(8790, 8800):
        if p in taken:
            continue
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", p))
            return p
        except OSError:
            continue
        finally:
            s.close()
    raise RuntimeError("no free port in 8790-8799")


def png_bytes(w=24, h=24, seed=1, gradient=False):
    rows = []
    for y in range(h):
        row = bytearray()
        for x in range(w):
            if gradient:
                row += bytes(((x * 255 // w + seed * 50) % 256, (y * 255 // h + seed * 30) % 256, (160 + seed * 20) % 256))
            else:
                row += bytes(((x * 7 + seed * 31) % 256, (y * 11 + seed * 17) % 256, (x * y + seed) % 256))
        rows.append(b"\x00" + bytes(row))

    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b""))


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def req(port, path, method="GET", headers=None, host=None, timeout=4.0, body=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        c.putheader("Host", host if host is not None else f"127.0.0.1:{port}")
        for k, v in (headers or {}).items():
            c.putheader(k, v)
        if body is not None:
            c.putheader("Content-Length", str(len(body)))
        c.endheaders(body)
        r = c.getresponse()
        data = r.read() if method != "HEAD" else b""
        return r.status, {k.lower(): v for k, v in r.getheaders()}, data
    finally:
        c.close()


def iso_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


# =============================================================================== part 1: HTTP

def http_part():
    tmp = tempfile.mkdtemp(prefix="agent-theater-phone-")
    home = os.path.join(tmp, "claude")
    work = os.path.join(tmp, "work")
    other = os.path.join(tmp, "other")
    sid = "aaaaaaaa-bbbb-cccc-dddd-111111111111"
    slug = os.path.join(home, "projects", "phone-test-slug")
    os.makedirs(os.path.join(home, "sessions"), exist_ok=True)
    os.makedirs(slug, exist_ok=True)
    os.makedirs(work, exist_ok=True)
    os.makedirs(other, exist_ok=True)
    now = int(time.time() * 1000)
    with open(os.path.join(home, "sessions", f"{os.getpid()}.json"), "w", encoding="utf-8") as f:
        json.dump({"pid": os.getpid(), "sessionId": sid, "cwd": work, "startedAt": now - 5000, "kind": "interactive",
                   "entrypoint": "cli", "name": "phone-test-session", "status": "busy", "updatedAt": now}, f)
    tr = os.path.join(slug, sid + ".jsonl")
    pic = os.path.join(work, "emitted.png")
    never = os.path.join(other, "never.png")
    pic_data = png_bytes(40, 40, 3)
    write(pic, pic_data)
    write(never, png_bytes(40, 40, 9))

    def line(obj):
        with open(tr, "ab") as f:
            f.write(json.dumps(obj).encode() + b"\n")

    base = {"parentUuid": None, "isSidechain": False, "timestamp": iso_now(), "cwd": work, "sessionId": sid}
    line(dict(base, type="user", message={"role": "user", "content": "phone test"}))
    line(dict(base, type="assistant", message={"role": "assistant", "content": [
        {"type": "tool_use", "id": "t1", "name": "Write", "input": {"file_path": pic, "content": "x"}}]}))

    app = ps = None
    try:
        port_a = free_port()
        args = srv.parse_args(["--claude-home", home, "--port", str(port_a)])
        cfg = srv.build_config(args)
        cfg.update(cache_dir=os.path.join(tmp, "cache"), extra_watch_dirs=[], apps_tmp=os.path.join(tmp, "apps-state"),
                   poll_seconds=0.4, app_cards=[])
        cfg["alerts"] = {"sound": False, "toast": False, "ntfy_topic": ""}
        app = srv.TheaterServer(cfg).start()
        port_p = free_port({app.port})
        ps = phone.PhoneServer(app, {"phone": {"enabled": True, "port": port_p, "hosts": [TAILNET]}}).start()
        P = ps.port
        print(f"desktop on {app.port}, phone on {P}", flush=True)

        check("server binds 127.0.0.1 only", ps.ok and ps.httpd.server_address[0] == "127.0.0.1", str(ps.httpd.server_address))

        st, hd, body = req(P, "/")
        check("page loads (html, viewport-fit=cover, CSP)", st == 200 and b"viewport-fit=cover" in body and "text/html" in hd.get("content-type", "")
              and "script-src 'self'" in hd.get("content-security-policy", ""), f"{st} {len(body)}b")
        st, hd, body = req(P, "/static/phone.js")
        check("phone.js loads", st == 200 and "javascript" in hd.get("content-type", "") and len(body) > 1000, f"{st} {len(body)}b")
        st, hd, body = req(P, "/static/phone.css")
        check("phone.css loads", st == 200 and "text/css" in hd.get("content-type", "") and len(body) > 1000, f"{st} {len(body)}b")
        page = req(P, "/")[2].decode("utf-8") + req(P, "/static/phone.js")[2].decode("utf-8") + req(P, "/static/phone.css")[2].decode("utf-8")
        import re
        outside = re.findall(r"(?:https?:)?//[a-z0-9.\-]+\.[a-z]{2,}", re.sub(r"http://www\.w3\.org/2000/svg", "", page))
        check("page makes no outside requests (no http(s) hosts in the three files)", not outside, str(outside[:3]))

        st, hd, body = req(P, "/api/ping")
        check("/api/ping", st == 200 and body == b"agent-theater-phone", f"{st} {body!r}")
        wait_for(lambda: req(P, "/api/state")[2] and json.loads(req(P, "/api/state")[2]).get("sessions"))
        st, hd, body = req(P, "/api/state")
        sj = json.loads(body) if st == 200 else {}
        check("/api/state returns the sessions", st == 200 and any(s.get("name") == "phone-test-session" for s in sj.get("sessions", [])), f"{st}")

        # SSE
        c = http.client.HTTPConnection("127.0.0.1", P, timeout=5)
        c.request("GET", "/api/stream", headers={"Host": f"127.0.0.1:{P}"})
        r = c.getresponse()
        first = r.fp.readline() + r.fp.readline()
        check("SSE connects", r.status == 200 and "text/event-stream" in r.getheader("Content-Type", "") and b"retry" in first, f"{r.status} {first[:30]!r}")
        c.close()

        bad = []
        for m in ("POST", "PUT", "DELETE", "PATCH"):
            for p in ("/", "/api/state", "/api/open", "/api/apps/start", "/nope"):
                s_, _h, _b = req(P, p, m, body=b"{}", headers={"Content-Type": "application/json"})
                if s_ != 405:
                    bad.append((m, p, s_))
        check("POST (and PUT/DELETE/PATCH) to any path is 405", not bad, str(bad[:3]))
        s_, hd, _b = req(P, "/", "POST", body=b"x")
        check("405 names the allowed methods", hd.get("allow") == "GET, HEAD", hd.get("allow", ""))

        s1 = req(P, "/api/ping", host="evil.example.com")[0]
        s2 = req(P, "/api/ping", host=f"127.0.0.1:{P + 1}")[0]
        s3 = req(P, "/api/ping", host="")[0]
        s4 = req(P, "/api/ping", host=f"{TAILNET}.evil.com")[0]
        s5 = req(P, "/api/ping", host=f"evil.com@{TAILNET}")[0]
        check("wrong Host is 403 (other name, wrong port, empty, look-alikes)", (s1, s2, s3, s4, s5) == (403,) * 5, str((s1, s2, s3, s4, s5)))
        a1 = req(P, "/api/ping", host=TAILNET)[0]
        a2 = req(P, "/api/ping", host=TAILNET + ":8445")[0]
        a3 = req(P, "/api/ping", host=f"localhost:{P}")[0]
        a4 = req(P, "/api/ping", host=TAILNET.upper())[0]
        check("tailnet Host (with and without a port), localhost and 127.0.0.1 are accepted", (a1, a2, a3, a4) == (200,) * 4, str((a1, a2, a3, a4)))
        st, _h, body = req(P, "/", host=TAILNET)
        check("the page loads under the tailnet Host", st == 200 and b"<title>" in body)

        refused = {}
        py = os.path.join(HERE, "theater_core.py")
        tests = ["/api/apps", "/api/apps/start", "/api/open?p=" + pic, "/api/reveal?p=" + pic, "/static/app.js", "/static/app.css",
                 "/static/..%2Ftheater_core.py", "/static/../theater_core.py", "/%2e%2e/theater_core.py", "/static/phone.js/../../theater_core.py",
                 "/static/theater_core.py", "/index.html", "/theater_core.py", "/config.json", "/favicon.ico", "/cache/../theater_core.py",
                 "/cache/0000000000000000.png", "/api/history/../apps", "/file?p=" + py, "/file?p=" + other, "/file", "/thumb?p=" + py,
                 "/file?p=" + never, "/thumb?p=" + never, "/file?p=" + never.replace("\\", "/"), "/file?p=" + os.path.join(work, "..", "other", "never.png"),
                 "/static/", "/static", "//etc/passwd", "/api/stream/x", "/api/state/", "/file/x"]
        for p in tests:
            s_, _h, b_ = req(P, p.replace(" ", "%20").replace("\\", "%5C"))
            if s_ == 200 or b"import " in b_[:4000] or b"agent-theater" == b_:
                refused[p] = s_
        check("everything off the allow-list is refused (apps, open, reveal, app.js, path tricks, .py, never-emitted media)", not refused, str(refused))
        st_, _h, b_ = req(P, "/api/history/item?id=does-not-exist")
        check("/api/history/item with an unknown id is 404", st_ == 404, str(st_))
        st_, _h, b_ = req(P, "/api/history?q=zzz&limit=abc")
        hj = json.loads(b_) if st_ == 200 else {}
        check("/api/history answers a list shape", st_ == 200 and "days" in hj, f"{st_} {list(hj)[:4]}")

        # an emitted picture is served
        med = wait_for(lambda: next((m for s in json.loads(req(P, "/api/state")[2]).get("sessions", []) for m in s.get("media", [])
                                     if m.get("name") == "emitted.png"), None))
        ok = False
        detail = "no media item"
        if med:
            st_, hd, b_ = req(P, med["url"])
            ok = st_ == 200 and b_ == pic_data and hd.get("content-type") == "image/png"
            detail = f"{st_} {hd.get('content-type')} {len(b_)}b"
            if med.get("thumb"):
                st2, hd2, b2 = req(P, med["thumb"])
                ok = ok and st2 == 200 and b2[:4] == b"\x89PNG" or (st2 == 200 and b2[:2] == b"\xff\xd8")
                detail += f", thumb {st2}"
        check("a picture the engine emitted is served over /file (and /thumb when there is one)", ok, detail)

        if med:
            st_, hd, b_ = req(P, med["url"], "HEAD")
            check("HEAD works (headers, no body)", st_ == 200 and b_ == b"" and hd.get("content-length") == str(len(pic_data)), f"{st_} len={hd.get('content-length')}")
            st_, hd, b_ = req(P, med["url"], headers={"Range": "bytes=0-9"})
            check("Range request gives 206 (video scrubbing on the phone)", st_ == 206 and len(b_) == 10, f"{st_}")
        st_, hd, b_ = req(P, "/", "HEAD")
        st2, hd2, _b = req(P, "/api/state", "HEAD")
        check("HEAD on the page and on /api/state", st_ == 200 and st2 == 200 and int(hd.get("content-length", 0)) > 500, f"{st_} {st2}")
        st_, hd, b_ = req(P, "/api/stream", "HEAD")
        check("HEAD on /api/stream returns at once", st_ == 200, str(st_))

        # many streams cannot exhaust the server
        conns = []
        got503 = False
        try:
            for _ in range(phone.MAX_SSE + 2):
                cc = http.client.HTTPConnection("127.0.0.1", P, timeout=5)
                cc.request("GET", "/api/stream", headers={"Host": f"127.0.0.1:{P}"})
                rr = cc.getresponse()
                conns.append(cc)
                if rr.status == 503:
                    got503 = True
                    break
        finally:
            for cc in conns:
                cc.close()
        check("the number of open streams is capped (503 beyond it)", got503)
        time.sleep(0.5)
        check("the server still answers after the stream flood", req(P, "/api/ping")[0] == 200)
    finally:
        if ps:
            ps.stop()
        if app:
            app.stop()
        shutil.rmtree(tmp, ignore_errors=True)


# =============================================================================== part 2: layout

class StubEngine:
    """Just enough of Engine for the phone handler, serving a fixed fixture."""

    def __init__(self, tmp):
        self.cache_dir = os.path.join(tmp, "cache")
        os.makedirs(self.cache_dir, exist_ok=True)
        self.subs = []
        self.files = set()
        self.state = {}
        self.hist = {"days": [], "total": 0}
        self.recs = {}

    def snapshot(self):
        st = dict(self.state)
        st["serverNow"] = time.time() * 1000
        return st

    def registered_path(self, p):
        return p if p in self.files else None

    def thumb_for(self, p):
        return None

    def subscribe(self):
        q = queue.Queue()
        self.subs.append(q)
        return q

    def unsubscribe(self, q):
        if q in self.subs:
            self.subs.remove(q)

    def client_connected(self):
        pass

    def client_gone(self):
        pass

    def push(self, msg):
        for q in list(self.subs):
            q.put(json.dumps(msg))

    def history_list(self, q="", day="", limit=200):
        q = (q or "").lower()
        days = []
        for d in self.hist.get("days", []):
            ss = [s for s in d["sessions"] if not q or q in (s["title"] + s["name"]).lower()]
            if ss:
                days.append(dict(d, sessions=[dict(s, hit=("matched: " + q) if q else None) if q else s for s in ss]))
        return {"spendToday": {"todayUsd": 12.34, "day": "x"}, "total": sum(len(d["sessions"]) for d in days), "days": days}

    def history_item(self, rid):
        return self.recs.get(rid)

    def history_allows(self, p):
        return p in self.files


class StubApp:
    def __init__(self, engine):
        self.engine = engine
        self.stopping = False
        self.port = 0


def media_item(path, name, kind, ts, role="made", i=0):
    return {"id": f"m{i}-{name}", "kind": kind, "role": role, "tool": "Write", "name": name, "path": path, "dir": os.path.dirname(path),
            "url": "/file?p=" + __import__("urllib.parse", fromlist=["quote"]).quote(path, safe="") + "&v=1-1", "size": 1000, "mtime": ts, "ts": ts,
            "state": "ready", "src": "tool"}


def build_fixture(eng, tmp, minimal=False):
    t = int(time.time() * 1000)
    imgs = []
    for i in range(5):
        p = os.path.join(tmp, "media", f"frame-{i}.png")
        write(p, png_bytes(320, 200, i, gradient=True))
        eng.files.add(p)
        imgs.append(p)
    vid = os.path.join(tmp, "media", "clip.mp4")
    write(vid, b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + os.urandom(500))
    eng.files.add(vid)

    def ev(kind, label, ago_s, tool=""):
        return {"kind": kind, "tool": tool, "family": kind, "ts": t - ago_s * 1000, "label": label}

    def sess(key, name, title, status, **kw):
        d = {"key": key, "sessionId": "sid-" + key, "pid": int(key), "name": name, "title": title, "cwd": "C:\\work\\" + name,
             "status": status, "busy": status == "busy", "alive": status != "ended", "startedAt": t - 3600000, "lastActivity": t - 20000, "endedAt": None,
             "finishedHelpers": 0, "usage": {"tokens": 90000, "window": 200000, "percent": 45, "costUsd": 1.23, "model": "x", "source": "t", "level": "ok"},
             "idleSince": None, "events": [], "media": [], "helpers": []}
        d.update(kw)
        return d

    s1 = sess("101", "my-project-3c", "Robot game mockups", "waiting", lastActivity=t - 134000,
              needs={"kind": "permission", "text": "Claude needs your permission to use Bash", "since": t - 134000},
              usage={"tokens": 150000, "window": 200000, "percent": 76, "costUsd": 3.4, "model": "x", "source": "t", "level": "ok"},
              events=[ev("prompt", "Make the span mockups with three palettes", 900), ev("say", "I built three palettes and now I need to render them with ffmpeg. Can I run it?", 134, ),
                      ev("tool", "ffmpeg -y -i frames/%03d.png span.mp4", 140, "Bash")],
              media=[media_item(imgs[i], f"frame-{i}.png", "image", t - (i + 1) * 60000, i=i) for i in range(4)] + [media_item(vid, "clip.mp4", "video", t - 30000, i=9)])
    s1["media"][0]["thumb"] = s1["media"][0]["url"].replace("/file", "/thumb")
    s2 = sess("102", "agent-theater", "Agent Theater phone view with a very long title that has to wrap onto the second line without breaking the page", "busy", busy=True,
              usage={"tokens": 180000, "window": 200000, "percent": 88, "costUsd": 7.9, "model": "x", "source": "t", "level": "warn"},
              events=[ev("say", "Writing the phone page now. The layout is one column, with big cards and a sticky top strip for the plan meters and the spend.", 8)],
              media=[media_item(imgs[4], "shot.png", "image", t - 5000, i=20)],
              helpers=[{"id": "h1", "description": "Check the CSS on a narrow screen", "agentType": "general-purpose", "model": "sonnet", "finished": False, "active": True, "depth": 1,
                        "lastActivity": t - 3000, "events": [], "media": [], "full": True}])
    s3 = sess("103", "stock-app", "Stock app", "idle", idleSince=t - 120000, lastActivity=t - 120000,
              events=[ev("say", "All done. The stock chart now loads in under a second.", 125)])
    s4 = sess("104", "budget-app", "", "idle", idleSince=t - 3 * 3600000, lastActivity=t - 3 * 3600000, events=[ev("say", "Idle for a while.", 3 * 3600)])
    s5 = sess("105", "old-run", "Old finished run", "ended", alive=False, endedAt=t - 86400000, lastActivity=t - 86400000, events=[ev("say", "Finished.", 86400)])
    st = {"serverNow": t, "seq": 5, "ready": True, "sessions": [s4, s5, s2, s3, s1], "studio": {"enabled": False, "dirs": [], "media": []},
          "plan": {"windows": [{"kind": "seven_day", "percentUsed": 88, "level": "warn", "resetsAt": "2026-11-27T00:00:00Z"},
                               {"kind": "five_hour", "percentUsed": 31, "level": "ok", "resetsAt": "2026-11-23T20:00:00Z"}], "updatedAt": t},
          "spend": {"todayUsd": 12.34, "day": "2026-11-23"},
          "alerts": [{"id": "a1", "kind": "done", "key": "103", "sessionId": "sid-103", "title": "Stock app", "text": "Finished working", "ts": t - 125000},
                     {"id": "a2", "kind": "plan", "key": "seven_day", "sessionId": "", "title": "Weekly limit at 88%", "text": "Plan usage is getting high", "ts": t - 600000},
                     {"id": "a3", "kind": "needs", "key": "101", "sessionId": "sid-101", "title": "Robot game mockups", "text": "Claude needs your permission to use Bash", "ts": t - 134000}],
          "alertConfig": {"sound": True, "toast": True}}
    if minimal:   # no needs, alerts, spend, level, history: the page must still work
        for s in st["sessions"]:
            s.pop("needs", None)
            s.pop("level", None)
            if s.get("usage"):
                s["usage"].pop("level", None)
        for k in ("alerts", "alertConfig", "spend"):
            st.pop(k)
        for w in st["plan"]["windows"]:
            w.pop("level")
        eng.hist = {"days": [], "total": 0}
    eng.state = st
    if not minimal:
        def hs(i, title, name, cost, ago_d):
            return {"id": f"rec{i}", "title": title, "name": name, "cwd": "C:\\x\\" + name, "startedAt": t - 7200000, "endedAt": t - 3600000 - ago_d * 86400000,
                    "lastActivity": t - 3600000 - ago_d * 86400000, "live": False, "costUsd": cost, "eventCount": 12, "mediaCount": 2, "helperCount": 1,
                    "lastSaid": "Shipped the build and checked it on the phone.",
                    "preview": [media_item(imgs[1], "frame-1.png", "image", t, i=30), media_item(imgs[2], "frame-2.png", "image", t, i=31)]}
        a, b, c = hs(1, "Robot game rigs", "robot-game", 4.5, 0), hs(2, "Budget app fixes", "budget-app", 0.8, 0), hs(3, "Vault cleanup", "vault", 2.1, 1)
        eng.hist = {"spendToday": {"todayUsd": 12.34, "day": "x"}, "total": 3, "days": [
            {"day": time.strftime("%Y-%m-%d"), "spendUsd": 5.3, "sessions": [a, b]},
            {"day": time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400)), "spendUsd": 2.1, "sessions": [c]}]}
        for r in (a, b, c):
            eng.recs[r["id"]] = dict(r, events=[ev("say", "Shipped the build and checked it on the phone.", 100), ev("tool", "git commit -m ship", 120, "Bash")],
                                     media=[media_item(imgs[1], "frame-1.png", "image", t, i=30), media_item(imgs[2], "frame-2.png", "image", t, i=31)],
                                     helpers=[{"description": "Check the diff", "model": "sonnet", "agentType": "general-purpose"}])


class Cdp:
    def __init__(self, url, dbg_port):
        bridge = os.path.join(CHECK_DIR, "cdp_bridge.mjs")
        self.p = subprocess.Popen(["node", bridge, url, str(dbg_port), "390", "844"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True, bufsize=1, cwd=CHECK_DIR)
        self.q = queue.Queue()
        self.edge_pid = None
        threading.Thread(target=self._read, daemon=True).start()
        self.n = 0
        deadline = time.time() + 40
        while time.time() < deadline:
            try:
                ln = self.q.get(timeout=1)
            except queue.Empty:
                continue
            if ln.startswith("EDGEPID"):
                self.edge_pid = ln.split()[1]
            if ln.startswith("READY"):
                return
            if ln.startswith("FATAL"):
                raise RuntimeError(ln)
        raise RuntimeError("Edge did not become ready")

    def _read(self):
        for ln in self.p.stdout:
            self.q.put(ln.strip())

    def _ask(self, obj, timeout=15):
        self.n += 1
        tag = f"t{self.n}"
        obj["tag"] = tag
        self.p.stdin.write(json.dumps(obj) + "\n")
        self.p.stdin.flush()
        end = time.time() + timeout
        while time.time() < end:
            try:
                ln = self.q.get(timeout=0.5)
            except queue.Empty:
                continue
            if ln.startswith("RESULT "):
                r = json.loads(ln[7:])
                if r.get("tag") == tag:
                    if r.get("error"):
                        raise RuntimeError(r["error"])
                    return r.get("value")
        raise TimeoutError(obj)

    def ev(self, expr):
        return self._ask({"cmd": "eval", "expr": expr})

    def shot(self, path):
        return self._ask({"cmd": "shot", "path": path})

    def logs(self):
        return self._ask({"cmd": "logs"})

    def until(self, expr, timeout=8.0):
        end = time.time() + timeout
        while time.time() < end:
            try:
                v = self.ev("!!(" + expr + ")")
                if v:
                    return v
            except Exception:
                pass
            time.sleep(0.15)
        return None

    def quit(self):
        try:
            self.p.stdin.write(json.dumps({"cmd": "quit"}) + "\n")
            self.p.stdin.flush()
            self.p.wait(timeout=12)
        except Exception:
            pass
        if self.edge_pid:
            subprocess.run(["taskkill", "/F", "/T", "/PID", self.edge_pid], capture_output=True)
        try:
            self.p.kill()
        except Exception:
            pass


OVERFLOW_JS = """(() => {
  const W = innerWidth, bad = [];
  if (document.documentElement.scrollWidth > W) bad.push('page scrollWidth ' + document.documentElement.scrollWidth);
  for (const el of document.querySelectorAll('body *')) {
    if (!el.getClientRects().length || el.closest('svg')) continue;
    const r = el.getBoundingClientRect();
    if (r.width && (r.right > W + 0.5 || r.left < -0.5)) bad.push((el.className || el.tagName) + ' ' + Math.round(r.left) + '..' + Math.round(r.right));
  }
  return bad.slice(0, 5).join('; ');
})()"""
FONT_JS = """(() => {
  const bad = [];
  for (const el of document.querySelectorAll('body *')) {
    if (!el.getClientRects().length || el.closest('svg') || el.tagName === 'SCRIPT') continue;
    const own = Array.from(el.childNodes).some(n => n.nodeType === 3 && n.textContent.trim());
    if (!own) continue;
    const fs = parseFloat(getComputedStyle(el).fontSize);
    if (fs < 15) bad.push((el.className || el.tagName) + ' ' + fs + 'px');
  }
  return bad.slice(0, 5).join('; ');
})()"""
TAP_JS = """(() => {
  const bad = [];
  for (const el of document.querySelectorAll('button, input, a, [role=button]')) {
    if (!el.getClientRects().length) continue;
    const r = el.getBoundingClientRect();
    if (r.height < 43.5 || r.width < 43.5) bad.push((el.id || el.className || el.tagName) + ' ' + Math.round(r.width) + 'x' + Math.round(r.height));
  }
  return bad.slice(0, 5).join('; ');
})()"""


def layout_part():
    if not shutil.which("node"):
        check("layout: node is installed", False)
        return
    tmp = tempfile.mkdtemp(prefix="agent-theater-phone-ui-")
    eng = StubEngine(tmp)
    app = StubApp(eng)
    build_fixture(eng, tmp)
    port = free_port()
    ps = phone.PhoneServer(app, {"phone": {"enabled": True, "port": port, "hosts": [TAILNET]}}).start()
    cdp = None
    os.makedirs(SHOTS, exist_ok=True)
    try:
        cdp = Cdp(f"http://127.0.0.1:{port}/", 9377)
        ok = cdp.until("document.querySelectorAll('#list .card').length >= 5")
        check("layout: the fixture renders 5 session cards", bool(ok), str(cdp.ev("document.querySelectorAll('#list .card').length")))
        cdp.until("document.querySelector('#conn').classList.contains('ok')")
        check("layout: viewport is 390 wide", cdp.ev("innerWidth") == 390, str(cdp.ev("innerWidth")))
        check("layout: connection light turns on (stream connected)", cdp.until("document.querySelector('#conn').classList.contains('ok')"))
        time.sleep(0.5)

        o = cdp.ev(OVERFLOW_JS)
        check("layout: no horizontal overflow on Live", o == "", o)
        first = cdp.ev("document.querySelector('main:not([hidden])').firstElementChild.id")
        info = cdp.ev("(() => { const n = document.querySelector('#needs'); const c = n.querySelector('.need'); return n.hidden ? null : {top: n.getBoundingClientRect().top, listTop: document.querySelector('#list').getBoundingClientRect().top, "
                      "kind: c.querySelector('.kind').textContent, text: c.querySelector('.text').textContent, who: c.querySelector('.who').textContent, wait: c.querySelector('.wait').textContent, n: n.children.length}; })()")
        check("layout: the Needs-you block is first, with kind, text, title and a timer",
              first == "needs" and info and info["top"] < info["listTop"] and "permission" in info["text"] and info["who"] == "Robot game mockups" and info["wait"].startswith("Waiting 2:1"),
              str(info))
        t1 = cdp.ev("document.querySelector('.need .wait').textContent")
        time.sleep(2.2)
        t2 = cdp.ev("document.querySelector('.need .wait').textContent")
        check("layout: the waiting timer counts up live", t1 != t2, f"{t1} -> {t2}")
        order = cdp.ev("Array.from(document.querySelectorAll('#list .card')).map(c => c.dataset.state).join(',')")
        check("layout: sessions sort needs, working, done, idle, ended", order == "needs,working,done,idle,ended", order)
        meters = cdp.ev("Array.from(document.querySelectorAll('#meters .meter')).map(m => m.dataset.level + ':' + m.querySelector('b').textContent).join(',')")
        sp = cdp.ev("document.querySelector('#spend').textContent")
        check("layout: plan meters carry their level and today's spend shows", meters == "warn:88%,ok:31%" and sp == "$12.34 today", f"{meters} {sp}")
        card_ok = cdp.ev("(() => { const c = document.querySelector('#list .card[data-state=working]'); return {t: c.querySelector('.title').textContent.length > 40, say: !!c.querySelector('.say').textContent, th: !!c.querySelector('img.thumb'), ctx: c.querySelector('.ctx').dataset.level}; })()")
        check("layout: card shows title, last said, newest picture, context bar level", card_ok and card_ok["t"] and card_ok["say"] and card_ok["th"] and card_ok["ctx"] == "warn", str(card_ok))
        titles = cdp.ev("Array.from(document.querySelectorAll('#list .card .title')).map(t => t.textContent).join('|')")
        check("layout: a session with no title falls back to its name", "budget-app" in titles.split("|"), titles)
        f = cdp.ev(FONT_JS)
        check("layout: no text under 15 px", f == "", f)
        tp = cdp.ev(TAP_JS)
        check("layout: every tap target is at least 44 px", tp == "", tp)
        meta = cdp.ev("['viewport-fit=cover','apple-mobile-web-app-capable','theme-color'].every(k => document.documentElement.outerHTML.includes(k))")
        check("layout: iPhone meta tags present", meta)
        cdp.shot(os.path.join(SHOTS, "live.png"))

        # sound button
        cdp.ev("document.querySelector('#sound').click()")
        s = cdp.ev("document.querySelector('#sound').getAttribute('aria-pressed') + ':' + document.querySelector('#sound').textContent")
        cdp.ev("document.querySelector('#sound').click()")
        s2 = cdp.ev("document.querySelector('#sound').getAttribute('aria-pressed') + ':' + document.querySelector('#sound').textContent")
        check("layout: Sound button toggles on and off", s == "true:Sound on" and s2 == "false:Sound off", f"{s} / {s2}")
        cdp.ev("document.querySelector('#sound').click()")   # leave it on for the alert test

        # detail sheet
        cdp.ev("document.querySelector('#list .card[data-state=needs]').click()")
        shown = cdp.until("!document.querySelector('#sheet').hidden && document.querySelectorAll('#sheet .tile').length > 0")
        d = cdp.ev("(() => ({title: document.querySelector('#sheet-title').textContent, tiles: document.querySelectorAll('#sheet .tile').length, feed: document.querySelectorAll('#sheet .ev').length, need: !!document.querySelector('#sheet .need'), "
                   "first: document.querySelector('#sheet .ev p').textContent.slice(0, 20), vid: !!document.querySelector('#sheet .tile .play') && !document.querySelector('#sheet .tile video')}))()")
        check("layout: tapping a session opens a sheet with needs, pictures, clips and the feed (newest first)",
              shown and d["title"] == "Robot game mockups" and d["tiles"] == 5 and d["feed"] == 3 and d["need"] and d["vid"] and d["first"].startswith("ffmpeg"), str(d))
        o = cdp.ev(OVERFLOW_JS)
        check("layout: no horizontal overflow in the sheet", o == "", o)
        time.sleep(0.6)
        cdp.shot(os.path.join(SHOTS, "detail.png"))
        cdp.ev("document.querySelectorAll('#sheet .tile')[1].click()")
        lb = cdp.until("!document.querySelector('#lb').hidden && document.querySelector('#lb-stage img')")
        check("layout: tapping a picture opens it full screen", bool(lb))
        cdp.ev("document.querySelector('#lb-close').click()")
        closed = cdp.until("document.querySelector('#lb').hidden && !document.querySelector('#sheet').hidden")
        check("layout: Close returns to the sheet (back gesture stack)", bool(closed))
        cdp.ev("document.querySelectorAll('#sheet .tile')[0].click()")
        vid = cdp.until("document.querySelector('#lb-stage video[controls][playsinline]')")
        check("layout: a clip opens with controls and playsinline", bool(vid))
        cdp.ev("document.querySelector('#lb-close').click()")
        cdp.until("document.querySelector('#lb').hidden")
        cdp.ev("document.querySelector('#sheet-back').click()")
        check("layout: Back closes the sheet", bool(cdp.until("document.querySelector('#sheet').hidden")))

        # live alert over the stream
        before = cdp.ev("document.querySelectorAll('#alert-list .row').length")
        eng.push({"type": "alert", "seq": 6, "data": {"id": "a4", "kind": "needs", "key": "102", "sessionId": "sid-102", "title": "Agent Theater", "text": "Waiting for you: permission prompt", "ts": int(time.time() * 1000)}})
        grew = cdp.until("document.querySelectorAll('#alert-list .row').length === 4")
        badge = cdp.ev("(document.querySelector('#tabs [data-tab=alerts] .badge') || {}).textContent")
        check("layout: a new alert arrives live over the stream and the Alerts tab shows a count", bool(grew) and badge and int(badge) >= 1, f"rows {before}->{cdp.ev('document.querySelectorAll(\"#alert-list .row\").length')}, badge {badge}")

        # tabs
        cdp.ev("document.querySelector('#tabs [data-tab=alerts]').click()")
        a = cdp.ev("(() => ({vis: !document.querySelector('#pane-alerts').hidden, live: document.querySelector('#pane-live').hidden, titles: Array.from(document.querySelectorAll('#alert-list .t')).map(x => x.textContent).join('|')}))()")
        check("layout: Alerts tab lists alerts, newest first", a["vis"] and a["live"] and a["titles"].startswith("Agent Theater|") and a["titles"].endswith("Weekly limit at 88%"), a["titles"])
        o = cdp.ev(OVERFLOW_JS)
        check("layout: no horizontal overflow on Alerts", o == "", o)
        cdp.shot(os.path.join(SHOTS, "alerts.png"))

        cdp.ev("document.querySelector('#tabs [data-tab=history]').click()")
        hdays = cdp.until("document.querySelectorAll('#hist-list .daybar').length === 2")
        rows = cdp.ev("document.querySelectorAll('#hist-list .row').length")
        check("layout: History tab shows day sections with sessions", bool(hdays) and rows == 3, f"rows {rows}")
        cdp.ev("(() => { const q = document.querySelector('#q'); q.value = 'budget-app'; q.dispatchEvent(new Event('input', {bubbles: true})); })()")
        found = cdp.until("document.querySelectorAll('#hist-list .row').length === 1")
        check("layout: the search box narrows the history", bool(found), str(cdp.ev("document.querySelectorAll('#hist-list .row').length")))
        o = cdp.ev(OVERFLOW_JS)
        check("layout: no horizontal overflow on History", o == "", o)
        cdp.ev("(() => { const q = document.querySelector('#q'); q.value = ''; q.dispatchEvent(new Event('input', {bubbles: true})); })()")
        cdp.until("document.querySelectorAll('#hist-list .row').length === 3")
        cdp.shot(os.path.join(SHOTS, "history.png"))
        cdp.ev("document.querySelector('#hist-list .row').click()")
        hs = cdp.until("!document.querySelector('#sheet').hidden && document.querySelectorAll('#sheet .tile').length === 2")
        hd = cdp.ev("document.querySelector('#sheet-title').textContent + '|' + document.querySelectorAll('#sheet .ev').length + '|' + document.querySelectorAll('#sheet .help').length")
        check("layout: a history row opens its detail (pictures, feed, helpers)", bool(hs) and hd == "Robot game rigs|2|1", str(hd))
        cdp.ev("document.querySelector('#sheet-back').click()")
        cdp.until("document.querySelector('#sheet').hidden")

        errs = [x for x in (cdp.logs() or []) if x.startswith("EXCEPTION") or "console.error" in x]
        check("layout: no script errors in the console", not errs, "; ".join(errs[:2])[:200])
        cdp.quit()
        cdp = None

        # optional fields missing: no needs, alerts, spend, level, history
        build_fixture(eng, tmp, minimal=True)
        cdp = Cdp(f"http://127.0.0.1:{port}/", 9378)
        ok = cdp.until("document.querySelectorAll('#list .card').length >= 5")
        nb = cdp.ev("document.querySelector('#needs').hidden")
        sp = cdp.ev("document.querySelector('#spend').hidden")
        cdp.ev("document.querySelector('#tabs [data-tab=alerts]').click()")
        empty_a = cdp.ev("document.querySelectorAll('#alert-list .empty').length")
        cdp.ev("document.querySelector('#tabs [data-tab=history]').click()")
        empty_h = cdp.until("document.querySelector('#hist-list .empty')")
        lv = cdp.ev("document.querySelectorAll('#meters .meter').length")
        errs = [x for x in (cdp.logs() or []) if x.startswith("EXCEPTION") or "console.error" in x]
        check("layout: with needs, alerts, spend, level and history all missing the page still works",
              ok and nb and sp and empty_a == 1 and empty_h and lv == 2 and not errs, f"cards={ok}, needs hidden={nb}, spend hidden={sp}, empty alerts={empty_a}, empty hist={empty_h}, meters={lv}, errs={errs[:1]}")
    except Exception as exc:
        check("layout: the browser run completed", False, repr(exc)[:200])
    finally:
        if cdp:
            cdp.quit()
        ps.stop()
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    os.makedirs(SHOTS, exist_ok=True)
    http_part()
    if "--no-layout" not in sys.argv:
        layout_part()
    n, ok = len(RESULTS), sum(RESULTS)
    print(f"{ok}/{n} passed", flush=True)
    return 0 if ok == n else 1


if __name__ == "__main__":
    sys.exit(main())
