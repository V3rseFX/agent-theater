# -*- coding: utf-8 -*-
"""Agent Theater self-test.

Starts the real server in-process against a throwaway Claude home (a fake session file for
this very process plus a fake transcript), appends transcript lines in stages, and asserts
over HTTP that the right things show up, each within 6 seconds. Prints PASS/FAIL per check
and exits non-zero if any fail.

  python selftest.py
"""
import base64
import datetime
import http.client
import json
import logging
import os
import random
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import wave
import zlib
from urllib.parse import quote

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import theater_apps as apps_mod  # noqa: E402
import theater_core as core  # noqa: E402
import theater_server as srv  # noqa: E402

RESULTS = []
LIMIT = 6.0


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print(("PASS  " if ok else "FAIL  ") + name + (f"   [{detail}]" if detail else ""), flush=True)
    return bool(ok)


def wait_for(fn, timeout=LIMIT, step=0.1):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            v = fn()
        except Exception:
            v = None
        if v:
            return v, time.time() - t0
        time.sleep(step)
    return None, time.time() - t0


# ------------------------------------------------------------------ fixtures

def make_png(path, w=24, h=24, seed=1):
    rnd = random.Random(seed)
    raw = b"".join(b"\x00" + bytes(rnd.randrange(256) for _ in range(w * 3)) for _ in range(h))

    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(png)
    return png


def make_wav(path, seconds=0.25, rate=8000):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = b"".join(struct.pack("<h", int(12000 * ((i // 8) % 2 * 2 - 1))) for i in range(int(rate * seconds)))
        w.writeframes(frames)


def iso_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class Fake:
    def __init__(self, tmp):
        self.tmp = tmp
        self.home = os.path.join(tmp, "claude")
        self.work = os.path.join(tmp, "work")
        self.render = os.path.join(self.work, "render")
        self.other = os.path.join(tmp, "other")
        self.sid = "11111111-2222-3333-4444-555555555555"
        self.pid = os.getpid()
        self.slug_dir = os.path.join(self.home, "projects", "some-odd-slug")   # not the cwd's slug on purpose
        self.transcript = os.path.join(self.slug_dir, self.sid + ".jsonl")
        for d in (os.path.join(self.home, "sessions"), self.slug_dir, self.work, self.render, self.other):
            os.makedirs(d, exist_ok=True)

    def session_file(self, status="busy", waiting_for=None):
        now = int(time.time() * 1000)
        d = {"pid": self.pid, "sessionId": self.sid, "cwd": self.work, "startedAt": now - 5000,
             "kind": "interactive", "entrypoint": "cli", "name": "selftest-session",
             "status": status, "updatedAt": now}
        if waiting_for:
            d["waitingFor"] = waiting_for
        with open(os.path.join(self.home, "sessions", f"{self.pid}.json"), "w", encoding="utf-8") as f:
            json.dump(d, f)

    def base(self, typ, message):
        return {"parentUuid": None, "isSidechain": False, "type": typ, "message": message,
                "timestamp": iso_now(), "cwd": self.work, "sessionId": self.sid}

    def append(self, obj, path=None):
        with open(path or self.transcript, "ab") as f:
            f.write(json.dumps(obj).encode("utf-8") + b"\n")

    def prompt(self, text):
        self.append(self.base("user", {"role": "user", "content": text}))

    def say(self, text):
        self.append(self.base("assistant", {"role": "assistant", "content": [{"type": "text", "text": text}]}))

    def tool(self, tid, name, inp, path=None):
        self.append(self.base("assistant", {"role": "assistant", "content": [
            {"type": "tool_use", "id": tid, "name": name, "input": inp}]}), path)

    def result(self, tid, content, path=None):
        self.append(self.base("user", {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": tid, "content": content}]}), path)


def get(port, path, headers=None, timeout=3.0, method="GET"):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        c.request(method, path, headers=headers or {})
        r = c.getresponse()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
    finally:
        c.close()


def state(port):
    st, _h, body = get(port, "/api/state")
    return json.loads(body) if st == 200 else {}


def my_session(port):
    for s in state(port).get("sessions", []):
        if s.get("name") == "selftest-session":
            return s
    return None


class SSE(threading.Thread):
    """Minimal SSE client collecting every data: message."""

    def __init__(self, port):
        super().__init__(daemon=True)
        self.port = port
        self.messages = []
        self.connected = threading.Event()
        self.stop = False
        self.conn = None
        self.sock = None
        self.lock = threading.Lock()

    def close(self):
        """Hang up like a closed window would."""
        self.stop = True
        try:
            if self.sock is not None:
                # shutdown first: close() alone is deferred while a makefile() reader is still open
                self.sock.shutdown(socket.SHUT_RDWR)
                self.sock.close()
        except OSError:
            pass

    def run(self):
        try:
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            self.conn = c
            c.request("GET", "/api/stream")
            r = c.getresponse()
            self.sock = getattr(getattr(r.fp, "raw", None), "_sock", None)   # the response owns the socket now
            self.connected.set()
            buf = b""
            while not self.stop:
                try:
                    chunk = r.fp.readline()
                except Exception:
                    break
                if not chunk:
                    break
                buf = chunk.strip()
                if buf.startswith(b"data: "):
                    try:
                        m = json.loads(buf[6:])
                    except ValueError:
                        continue
                    with self.lock:
                        self.messages.append(m)
            c.close()
        except Exception:
            pass

    def of_type(self, typ):
        with self.lock:
            return [m for m in self.messages if m.get("type") == typ]


# ------------------------------------------------------------------ the Programs view

DUMMY_SERVER = '''import http.server, sys
port = int(sys.argv[1])
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"dummy"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *a):
        pass
http.server.ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
'''
# like a serve_forever.py: runs the server by a RELATIVE name and starts it again whenever it stops
DUMMY_SUPERVISOR = '''import subprocess, sys, time
while True:
    p = subprocess.Popen([sys.executable, "dummy_server.py", sys.argv[1]], cwd=".", creationflags=0x08000000)
    p.wait()
    time.sleep(0.4)
'''


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def write_card(folder, **card):
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "app.card.json"), "w", encoding="utf-8") as f:
        json.dump(card, f)
    return os.path.join(folder, "app.card.json")


def post(port, path, obj=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=40)
    try:
        h = dict(headers or {})
        h["Content-Type"] = "application/json"
        c.request("POST", path, body=json.dumps(obj if obj is not None else {}), headers=h)
        r = c.getresponse()
        raw = r.read()
        try:
            return r.status, json.loads(raw)
        except ValueError:
            return r.status, {"raw": raw[:80].decode("utf-8", "replace")}
    finally:
        c.close()


def programs_checks(app, port, tmp):
    """The Programs view: card discovery, status, Start, Stop and Open, against a throwaway dummy server."""
    A = apps_mod
    apps = app.apps

    class _Cap(logging.Handler):   # catches what the Theater logs, so the reasons for skipped cards can be checked (and nothing prints)
        def __init__(self):
            super().__init__()
            self.lines = []

        def emit(self, rec):
            self.lines.append(rec.getMessage())

    cap = _Cap()
    logging.getLogger("theater").addHandler(cap)
    root = os.path.join(tmp, "apps_root")
    extra = os.path.join(tmp, "extra")
    py = sys.executable
    p_dummy, p_taken, p_detach = free_port(), free_port(), free_port()
    opened = []
    keep_procs = []
    live_cards = []
    saved_cfg = {k: apps.cfg.get(k) for k in ("apps_root", "app_cards")}
    saved_opener = apps.opener
    try:
        for name in ("dummy", "taken", "detach"):
            d = os.path.join(root, name)
            os.makedirs(d, exist_ok=True)
            for fname, src in (("dummy_server.py", DUMMY_SERVER), ("dummy_supervisor.py", DUMMY_SUPERVISOR)):
                with open(os.path.join(d, fname), "w", encoding="utf-8") as f:
                    f.write(src)
        write_card(os.path.join(root, "dummy"), id="dummy-app", name="Dummy App", family="Desk", kind="server",
                   blurb="A throwaway server.", port=p_dummy, open=f"http://127.0.0.1:{p_dummy}/",
                   start={"cmd": [py, "dummy_supervisor.py", str(p_dummy)], "cwd": ".", "env": {}, "window": "hidden"})
        write_card(os.path.join(root, "taken"), id="taken-app", name="Taken App", family="Desk", kind="server", port=p_taken,
                   start={"cmd": [py, "dummy_server.py", str(p_taken)], "cwd": ".", "window": "hidden"})
        write_card(os.path.join(root, "detach"), id="detach-app", name="Detach App", family="Video", kind="server", port=p_detach,
                   start={"cmd": [py, "dummy_supervisor.py", str(p_detach)], "cwd": ".", "window": "hidden"})
        write_card(os.path.join(root, "alpha"), id="alpha-tool", name="Alpha Tool", family="Video", kind="tool", blurb="A tool.",
                   actions=[{"name": "Do it", "how": "run it"}])
        write_card(os.path.join(root, "sneaky"), id="sneaky", name="Sneaky", family="Desk", kind="server",
                   start={"cmd": [py, "C:/x/keepout/run.py"]})
        os.makedirs(os.path.join(root, "danger"), exist_ok=True)
        for fn in ("evil.bat", "page.html"):
            with open(os.path.join(root, "danger", fn), "w") as f:
                f.write("echo hi" if fn.endswith("bat") else "<html></html>")
        write_card(os.path.join(root, "danger"), id="danger-file", name="Danger", family="Desk", kind="file", open="evil.bat")
        write_card(os.path.join(extra, "beta"), id="beta-extra", name="Beta Extra", family="Agents", kind="file", open="page.html")
        with open(os.path.join(extra, "beta", "page.html"), "w") as f:
            f.write("<html></html>")
        # cards that must be skipped, each for its own reason
        os.makedirs(os.path.join(root, "broken-json"), exist_ok=True)
        with open(os.path.join(root, "broken-json", "app.card.json"), "w") as f:
            f.write("{ this is not json")
        write_card(os.path.join(root, "no-id"), name="No id", family="Desk", kind="tool")
        write_card(os.path.join(root, "bad-kind"), id="bad-kind", name="Bad kind", family="Desk", kind="spaceship")
        write_card(os.path.join(root, "dupe"), id="alpha-tool", name="Same id again", family="Desk", kind="tool")
        write_card(os.path.join(root, "keepout"), id="pay", name="Pay", family="Desk", kind="server")
        real_self_card = os.path.join(HERE, "app.card.json")
        apps.cfg["apps_root"] = root
        apps.cfg["apps_off_limits"] = ["keepout"]
        apps.cfg["app_cards"] = [os.path.join(extra, "beta", "app.card.json"), os.path.join(extra, "ghost", "app.card.json"), real_self_card]
        apps.opener = opened.append

        def snap():
            apps.snapshot(force=True)
            st, _h, body = get(port, "/api/apps")
            return st, (json.loads(body) if st == 200 else {})

        def card_row(d, cid):
            return next((a for a in d.get("apps", []) if a["id"] == cid), None)

        # p1/p2 discovery
        st, d = snap()
        ids = {a["id"] for a in d.get("apps", [])}
        check("p1 apps: cards are found in <root>/*/app.card.json and in config app_cards",
              st == 200 and {"dummy-app", "taken-app", "alpha-tool", "beta-extra", "agent-theater"} <= ids,
              f"status={st}, {len(ids)} cards")
        skipped = {os.path.basename(os.path.dirname(s["path"])): s["reason"] for s in d.get("skipped", [])}
        logged = [ln for ln in cap.lines if ln.startswith("programs: skipped")]
        check("p2 apps: bad cards are skipped, each with a logged reason (not valid JSON, no id, bad kind, duplicate id, off limits, missing file), and the rest still load",
              all(k in skipped for k in ("broken-json", "no-id", "bad-kind", "dupe", "keepout", "ghost")) and "bad-kind" not in ids
              and "alpha-tool" in ids and len([a for a in d["apps"] if a["id"] == "alpha-tool"]) == 1
              and len(logged) == 6 and any("not valid JSON" in ln for ln in logged),
              f"skipped={sorted(skipped)}, logged={len(logged)}")

        # p3 status before and after Start; the page answers
        before = card_row(d, "dummy-app")
        code, res = post(port, "/api/apps/start", {"id": "dummy-app"})
        live_cards.append("dummy-app")
        st, d2 = snap()
        after = card_row(d2, "dummy-app")
        pids_after = A.listeners_on(p_dummy) or []
        try:
            body = get(p_dummy, "/")[2]
        except OSError:
            body = b""
        check("p3 apps: dummy is 'stopped' before Start, Start answers ok, then it is 'running' and answers on its port",
              before and before["status"] == "stopped" and code == 200 and res.get("ok") and after and after["status"] == "running"
              and body == b"dummy" and len(pids_after) == 1 and after.get("foreign") is None,
              f"before={before and before['status']}, start={code} {res.get('message')}, after={after and after['status']}, foreign={after and after.get('foreign')}")
        again_code, again = post(port, "/api/apps/start", {"id": "dummy-app"})
        check("p3b apps: Start on a program that is already running starts no second copy",
              again_code == 200 and again.get("ok") and sorted(A.listeners_on(p_dummy) or []) == sorted(pids_after), f"{again_code} {again.get('message')}")

        # p4/p5: Open sends the URL / the folder / the file to the opener, and refuses a program file
        post(port, "/api/apps/open", {"id": "dummy-app"})
        post(port, "/api/apps/open", {"id": "alpha-tool"})
        post(port, "/api/apps/open", {"id": "beta-extra"})
        dcode, dres = post(port, "/api/apps/open", {"id": "danger-file"})
        check("p4 apps: Open gives the opener the URL (server), the folder (tool) and the file (file); a .bat is refused",
              opened == [f"http://127.0.0.1:{p_dummy}/", os.path.join(root, "alpha"), os.path.join(extra, "beta", "page.html")]
              and dcode == 400 and not dres.get("ok"), f"opened={[x[-24:] for x in opened]}, bat={dcode}")

        # p5 Stop ends only the dummy's tree (the supervisor and its server), and a supervisor cannot bring it back
        bystander = subprocess.Popen([py, "-c", "import time; time.sleep(120)"], cwd=tmp)
        keep_procs.append(bystander)
        table = A.process_table()
        server_pid = (A.listeners_on(p_dummy) or [0])[0]
        sup_pid = A.chain_of(server_pid, table)[1]["pid"]
        code, res = post(port, "/api/apps/stop", {"id": "dummy-app"})
        time.sleep(1.5)   # the dummy supervisor would restart its server after 0.4 s
        check("p5 apps: Stop ends the dummy's supervisor and server (no restart), and leaves an unrelated process alone",
              code == 200 and res.get("ok") and not A.listeners_on(p_dummy)
              and A.proc_created(sup_pid) is None and A.proc_created(server_pid) is None and bystander.poll() is None,
              f"stop={code} {res.get('message')}, supervisor dead={A.proc_created(sup_pid) is None}, server dead={A.proc_created(server_pid) is None}, bystander alive={bystander.poll() is None}")

        # p6/p7: something else holds the port: Stop refuses, Start says so in plain words and starts nothing
        foreign_dir = os.path.join(tmp, "foreign")
        os.makedirs(foreign_dir, exist_ok=True)
        with open(os.path.join(foreign_dir, "foreign_server.py"), "w") as f:
            f.write(DUMMY_SERVER)
        foreign = subprocess.Popen([py, "foreign_server.py", str(p_taken)], cwd=foreign_dir, creationflags=0x08000000)
        keep_procs.append(foreign)
        wait_for(lambda: A.listeners_on(p_taken), 6.0)
        st, d3 = snap()
        row = card_row(d3, "taken-app")
        scode, sres = post(port, "/api/apps/stop", {"id": "taken-app"})
        check("p6 apps: the card shows who holds a port that is not its own; Stop refuses it, says why, and the other program keeps running",
              row and row["status"] == "running" and "python.exe" in (row.get("foreign") or "") and scode == 409 and not sres.get("ok") and sres.get("code") == "not_proven"
              and str(p_taken) in sres.get("error", "") and foreign.poll() is None and bool(A.listeners_on(p_taken)),
              f"stop={scode} {sres.get('error', '')[:90]}")
        n_before = len(A.listeners_on(p_taken) or [])
        tcode, tres = post(port, "/api/apps/start", {"id": "taken-app"})
        check("p7 apps: Start on a port that something else holds answers with a plain error naming the port, and starts nothing",
              tcode == 409 and not tres.get("ok") and tres.get("code") == "port_taken" and str(p_taken) in tres.get("error", "")
              and len(A.listeners_on(p_taken) or []) == n_before and "taken-app" not in apps._popen,
              f"start={tcode} {tres.get('error', '')[:100]}")
        foreign.kill()
        foreign.wait(5)

        # p8 the routes keep the Host and Origin checks
        evil_get = get(port, "/api/apps", {"Host": "evil.example"})[0]
        evil_post = post(port, "/api/apps/start", {"id": "dummy-app"}, {"Host": "evil.example"})[0]
        evil_origin = post(port, "/api/apps/start", {"id": "dummy-app"}, {"Origin": "http://evil.example"})[0]
        evil_stop = post(port, "/api/apps/stop", {"id": "dummy-app"}, {"Host": "evil.example"})[0]
        evil_open = post(port, "/api/apps/open", {"id": "alpha-tool"}, {"Origin": "http://evil.example"})[0]
        get_only = [get(port, f"/api/apps/{a}?id=dummy-app")[0] for a in ("start", "stop", "open")]
        check("p8 apps: a wrong Host or Origin is refused (403) on GET /api/apps and on start, stop and open; start, stop and open are POST only (GET is 404); nothing starts",
              (evil_get, evil_post, evil_origin, evil_stop, evil_open) == (403, 403, 403, 403, 403) and get_only == [404, 404, 404]
              and not A.listeners_on(p_dummy) and not opened[3:],
              f"{(evil_get, evil_post, evil_origin, evil_stop, evil_open)}, GET start/stop/open={get_only}")

        # p9 a program started by hand (relative command line, no folder text in it) is still proven by the folder it runs from
        ddir = os.path.join(root, "dummy")
        by_hand = subprocess.Popen([py, "dummy_supervisor.py", str(p_dummy)], cwd=ddir, creationflags=0x08000000)
        keep_procs.append(by_hand)
        wait_for(lambda: A.listeners_on(p_dummy), 8.0)
        cmdline = (A.proc_info(by_hand.pid, A.process_table()) or {}).get("cmdline") or ""
        code, res = post(port, "/api/apps/stop", {"id": "dummy-app"})
        time.sleep(1.2)
        check("p9 apps: Stop adopts a program started by hand (its command line does not name the folder, but it runs from it) and ends the whole tree",
              os.path.normcase(ddir) not in cmdline.lower() and code == 200 and res.get("ok") and not A.listeners_on(p_dummy)
              and by_hand.poll() is not None,
              f"stop={code} {res.get('message') or res.get('error')}, supervisor exited={by_hand.poll() is not None}")

        # p10 a program started from the Programs view keeps running after the process that started it has exited
        cfg_json = json.dumps({"apps_root": root, "apps_tmp": apps.cfg.get("apps_tmp")})
        launcher = ("import sys, json; sys.path.insert(0, sys.argv[1]); import theater_apps as A; "
                    "a = A.Apps(json.loads(sys.argv[2]), sys.argv[1], lambda: 0); c, r = a.start('detach-app'); "
                    "print(json.dumps([c, r.get('ok')]))")
        r = subprocess.run([py, "-c", launcher, HERE, cfg_json], capture_output=True, text=True, timeout=60, cwd=tmp)
        live_cards.append("detach-app")
        time.sleep(1.0)
        alive = bool(A.listeners_on(p_detach))
        try:
            answer = get(p_detach, "/")[2]
        except OSError:
            answer = b""
        fresh = A.Apps(dict(apps.cfg), HERE, lambda: port)   # a Theater that was restarted: it reads what the first one wrote down
        plan = fresh.plan_stop(fresh.find("detach-app"))
        remembered = plan.get("ok") and [t["why"] for t in plan["targets"]] == ["this window started it"]
        code, res = post(port, "/api/apps/stop", {"id": "detach-app"})   # this Theater never started it: adopted by its command line
        check("p10 apps: a program started by Start survives the process that started it; a restarted Theater still knows it, and can stop it",
              r.returncode == 0 and "true" in r.stdout.lower() and alive and answer == b"dummy" and remembered and code == 200 and res.get("ok")
              and not A.listeners_on(p_detach), f"launcher exit={r.returncode} {r.stdout.strip()[:40]}, alive after launcher exit={alive}, remembered={remembered}, stop={code}")

        # p10b a started program holds no handle of the Theater's: the Theater's own port is free the moment the Theater stops
        home2 = os.path.join(tmp, "claude2")
        os.makedirs(os.path.join(home2, "sessions"), exist_ok=True)
        cfg2 = srv.build_config(srv.parse_args(["--claude-home", home2, "--port", "0"]))
        cfg2.update(cache_dir=os.path.join(tmp, "cache2"), extra_watch_dirs=[], apps_tmp=apps.cfg.get("apps_tmp"), apps_root=root, app_cards=[])
        app2 = srv.TheaterServer(cfg2).start()
        port2 = app2.port
        c2, r2 = post(port2, "/api/apps/start", {"id": "dummy-app"})
        live_cards.append("dummy-app")
        app2.stop()
        rebind = socket.socket()
        try:
            rebind.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            rebind.bind(("127.0.0.1", port2))
            freed = True
        except OSError:
            freed = False
        finally:
            rebind.close()
        still_up = bool(A.listeners_on(p_dummy))
        c3, r3 = post(port, "/api/apps/stop", {"id": "dummy-app"})
        check("p10b apps: a program started from a Theater keeps running when that Theater stops, and holds none of its handles (the Theater's port is free again)",
              c2 == 200 and r2.get("ok") and freed and still_up and c3 == 200 and not A.listeners_on(p_dummy),
              f"start={c2}, port {port2} free after the Theater stopped={freed}, program still up={still_up}, stopped later={c3}")

        # p10c a program that stops at once is reported with what it printed; a command that is not there says so; nothing is left running
        p_crash = free_port()
        write_card(os.path.join(root, "crash"), id="crash-app", name="Crash App", family="Desk", kind="server", port=p_crash,
                   start={"cmd": [py, "-c", "import sys; print('boom: no module named xyz', file=sys.stderr); sys.exit(3)"], "window": "hidden"})
        write_card(os.path.join(root, "nothing"), id="nothing-app", name="Nothing App", family="Desk", kind="server", port=free_port(),
                   start={"cmd": ["C:/nope/nothing.exe"], "window": "hidden"})
        ccode, cres = post(port, "/api/apps/start", {"id": "crash-app"})
        ncode, nres = post(port, "/api/apps/start", {"id": "nothing-app"})
        check("p10c apps: a program that stops at once is reported in plain words with what it printed; a command that is not there says so",
              ccode == 500 and cres.get("code") == "exited" and "exit code 3" in cres.get("error", "") and "boom" in cres.get("error", "")
              and not A.listeners_on(p_crash) and ncode == 400 and "cannot find" in nres.get("error", "").lower(),
              f"crash={ccode} {cres.get('error', '')[:100]}, missing={ncode} {nres.get('error', '')[:60]}")

        # p11 the Theater's own card is 'This window'; an off-limits program is never touched
        st, d4 = snap()
        me = card_row(d4, "agent-theater")
        c1, r1 = post(port, "/api/apps/stop", {"id": "agent-theater"})
        c2, r2 = post(port, "/api/apps/start", {"id": "agent-theater"})
        c3, r3 = post(port, "/api/apps/start", {"id": "sneaky"})
        check("p11 apps: the Theater's own card is 'This window' with no Start or Stop (the server refuses both), and a command that names an off-limits word is refused",
              me and me["self"] and me["status"] == "running" and not me["canStart"] and not me["canStop"] and me["port"] == port
              and c1 == 400 and c2 == 400 and c3 == 403 and r3.get("code") == "off_limits", f"self={me and me['self']}, stop={c1}, start={c2}, offlimits={c3}")

        # p12 the page: a Programs button and section, no class or id an ad blocker would hide
        html = open(os.path.join(HERE, "index.html"), encoding="utf-8").read()
        js = open(os.path.join(HERE, "static", "app.js"), encoding="utf-8").read()
        css = open(os.path.join(HERE, "static", "app.css"), encoding="utf-8").read()
        import re
        names = set(re.findall(r"[.#]([A-Za-z_][\w-]*)", re.sub(r"/\*.*?\*/", "", css, flags=re.S)))
        names |= {t for s in re.findall(r"class: '([^']*)'", js) for t in s.split()}
        names |= {t for s in re.findall(r'(?:class|id)="([^"]*)"', html) for t in s.split()}
        hidden_by_blocker = sorted(n for n in names if n.startswith("ad-") or "-ad-" in n)
        check("p12 apps: the page has a Programs button, its section and its /api/apps calls, and no class or id starts with ad- or contains -ad-",
              'data-v="programs"' in html and 'id="programs"' in html and "/api/apps" in js and 'data-view="programs"' in css and not hidden_by_blocker,
              f"blocker-prone names={hidden_by_blocker}")
    finally:
        for cid in live_cards:   # never leave a dummy running
            try:
                apps.stop(cid)
            except Exception:
                pass
        for p in keep_procs:
            if p.poll() is None:
                p.kill()
        apps.cfg["apps_root"], apps.cfg["app_cards"] = saved_cfg["apps_root"], saved_cfg["app_cards"]
        apps.opener = saved_opener
        apps._invalidate()
        logging.getLogger("theater").removeHandler(cap)


def programs_only():
    """python selftest.py --programs : just the Programs checks, on a bare server (a quick loop while editing)."""
    tmp = tempfile.mkdtemp(prefix="agent-theater-apps-")
    app = None
    try:
        os.makedirs(os.path.join(tmp, "claude", "sessions"), exist_ok=True)
        cfg = srv.build_config(srv.parse_args(["--claude-home", os.path.join(tmp, "claude"), "--port", "0"]))
        cfg.update(cache_dir=os.path.join(tmp, "cache"), extra_watch_dirs=[], apps_tmp=os.path.join(tmp, "apps-state"))
        app = srv.TheaterServer(cfg).start()
        programs_checks(app, app.port, tmp)
    finally:
        if app:
            app.stop()
        shutil.rmtree(tmp, ignore_errors=True)
    bad = [r for r in RESULTS if not r[1]]
    print(f"{len(RESULTS) - len(bad)}/{len(RESULTS)} checks passed" + ("" if not bad else "   FAILED: " + ", ".join(r[0].split()[0] for r in bad)))
    return 0 if not bad else 1


# ------------------------------------------------------------------ attention, alerts, history

class StandInHistory:
    """Only used when theater_history.py is missing: the same calls, kept in memory."""

    def __init__(self, root, keep_days=30):
        self.recs, self.cost = {}, {}

    def record(self, sess, final=False):
        self.recs[sess["sessionId"]] = dict(sess)

    def note_cost(self, sid, usd, now=None):
        self.cost[sid] = usd

    def spend_today(self, now=None):
        return {"todayUsd": round(sum(self.cost.values()), 2), "day": datetime.date.today().isoformat()}

    def _entry(self, r):
        return {"id": r["sessionId"], "title": r.get("title", ""), "name": r.get("name", ""), "cwd": r.get("cwd", "")}

    def list(self, q="", day="", limit=200):
        rows = [self._entry(r) for r in self.recs.values() if q.lower() in json.dumps(r).lower()]
        return {"spendToday": self.spend_today(), "total": len(rows),
                "days": [{"day": datetime.date.today().isoformat(), "spendUsd": 0, "sessions": rows}] if rows else []}

    def get(self, rid):
        r = self.recs.get(rid)
        return dict(self._entry(r), events=r["events"], media=r["media"], helpers=[]) if r else None

    def allows(self, path):
        return any(m.get("path") == path for r in self.recs.values() for m in r.get("media", []))

    def cache_names(self):
        return {m["url"][7:] for r in self.recs.values() for m in r.get("media", []) if str(m.get("url", "")).startswith("/cache/")}

    def prune(self, now=None):
        return 0


def run_hook(home, payload=None, raw=None):
    """attention_hook.py as Claude Code runs it: a real process, JSON on stdin, pointed at the fake home."""
    env = dict(os.environ, AGENT_THEATER_HOME=home)
    data = raw if raw is not None else json.dumps(payload).encode("utf-8")
    return subprocess.run([sys.executable, os.path.join(HERE, "attention_hook.py")], input=data,
                          capture_output=True, env=env, timeout=30)


def alerts_of(port, kind=None):
    return [a for a in state(port).get("alerts", []) if kind in (None, a["kind"])]


def needs_of(port):
    return (my_session(port) or {}).get("needs")


def attention_unit_checks():
    """The alert class on its own, against a local stand-in for ntfy (no real network, no real toast)."""
    import http.server
    import theater_attention as att_mod
    got = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            got.append((self.path, self.rfile.read(n).decode("utf-8"), self.headers.get("Title")))
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *a):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    sess = lambda needs=None, busy=True: [{"key": "1", "sessionId": "s1", "title": "Secret client project", "busy": busy, "needs": needs}]
    try:
        a = att_mod.Attention({"toast": False, "ntfy_topic": "my-topic", "ntfy_server": base, "done_min_seconds": 1})
        r0 = a.update(sess(), [{"kind": "seven_day", "percentUsed": 50}], 1000.0)
        r1 = a.update(sess({"kind": "permission", "text": "Waiting for you: permission prompt"}),
                      [{"kind": "seven_day", "percentUsed": 88.4}], 2000.0)
        r2 = a.update(sess({"kind": "permission", "text": "Waiting for you: permission prompt"}),
                      [{"kind": "seven_day", "percentUsed": 90}], 3000.0)
        r3 = a.update(sess(None, busy=False), [{"kind": "seven_day", "percentUsed": 97}], 6000.0)
        ok_engine = (r0 == [] and [x["kind"] for x in r1] == ["needs", "plan"] and r2 == []
                     and [x["kind"] for x in r3] == ["done", "plan"] and r3[1]["title"] == "Weekly limit at 97%")
        wait_for(lambda: len(got) >= 4, 6.0)
        bodies = sorted(b for _p, b, _t in got)
        generic = (bodies == sorted(["A session needs you", "Weekly limit at 88%", "A session finished", "Weekly limit at 97%"])
                   and all(p == "/my-topic" for p, _b, _t in got) and not any("Secret" in b for b in bodies))
        d = att_mod.Attention({"toast": False, "ntfy_topic": "t2", "ntfy_server": base, "ntfy_detail": True})
        d.update(sess(), [], 1.0)
        d.update(sess({"kind": "input", "text": "Which color?"}), [], 2.0)
        wait_for(lambda: any(p == "/t2" for p, _b, _t in got), 6.0)
        detail = [b for p, b, _t in got if p == "/t2"]
        off = att_mod.Attention({"toast": False})
        off.update(sess(), [], 1.0)
        off.update(sess({"kind": "input", "text": "x"}), [], 2.0)
        n_before = len(got)
        time.sleep(0.3)
        argv, env = att_mod.toast_command('Bad "title" $(x)', "line <b>two</b>")
        script = base64.b64decode(argv[-1]).decode("utf-16-le")
        check("al3 alerts class: needs, plan (80/95) and done fire once per transition and never at the first call; the phone push is generic "
              "(no title) unless ntfy_detail is on; with no topic nothing is sent; a toast carries its words in the environment, never in the script",
              ok_engine and generic and detail == ["Secret client project: Which color?"] and len(got) == n_before
              and env["AT_TITLE"] == 'Bad "title" $(x)' and "Bad" not in script and "-EncodedCommand" in argv
              and att_mod.level_of(79.9) == "ok" and att_mod.level_of(80) == "warn" and att_mod.level_of(94.9) == "warn" and att_mod.level_of(95) == "high",
              f"engine={ok_engine}, pushes={len(got)}, bodies={bodies}, detail={detail}")
    finally:
        httpd.shutdown()


def attention_checks(app, port, fk, sse, tmp, poll):
    """NEEDS YOU, the hook file, new conversations, history and the cache clean-up, on the running server."""
    eng = app.engine
    home = fk.home
    hook_dir = os.path.join(home, "agent-theater", "attention")
    hook_file = os.path.join(hook_dir, fk.sid + ".json")
    sid_now = fk.sid

    def idle_now():
        x = my_session(port)
        return x if x and x["status"] == "idle" and not x["busy"] and x["needs"] is None else None

    fk.session_file("idle")
    wait_for(idle_now, 10)
    n0 = len(alerts_of(port, "needs"))

    # n1 the sessions json says waiting
    fk.session_file("waiting", "permission prompt")
    s1, dt = wait_for(needs_of)
    s1 = my_session(port)
    nd = (s1 or {}).get("needs") or {}
    sess_msgs = [m for m in sse.of_type("session") if (m["data"].get("needs") or {}).get("kind") == "permission"]
    check("n1 status 'waiting' in the sessions json -> needs {permission, 'Waiting for you: permission prompt'}, status waiting, not busy, no idleSince, sent over SSE",
          nd.get("kind") == "permission" and nd.get("text") == "Waiting for you: permission prompt" and isinstance(nd.get("since"), (int, float))
          and s1["status"] == "waiting" and s1["busy"] is False and s1["idleSince"] is None and bool(sess_msgs),
          f"{dt:.1f}s, needs={nd}, status={s1 and s1['status']}, busy={s1 and s1['busy']}, session msgs={len(sess_msgs)}")
    time.sleep(poll * 3)
    na = alerts_of(port, "needs")
    last = na[-1] if na else {}
    a_msgs = [m for m in sse.of_type("alert") if m["data"].get("id") == last.get("id")]
    check("n1b one 'needs' alert for the change (key = pid, with title and text), the same alert arrives over SSE, and it does not repeat while the state holds",
          len(na) == n0 + 1 and last.get("key") == str(fk.pid) and last.get("sessionId") == sid_now and last.get("title") == "Selftest title"
          and last.get("text") == "Waiting for you: permission prompt" and len(a_msgs) == 1 and "seq" in a_msgs[0]
          and state(port).get("alertConfig") == {"sound": True, "toast": False},
          f"needs alerts {n0}->{len(na)}, sse copies={len(a_msgs)}, config={state(port).get('alertConfig')}")
    fk.session_file("waiting", "input needed")
    k_in, _ = wait_for(lambda: (needs_of(port) or {}).get("kind") == "input")
    fk.session_file("waiting", "sandbox request")
    k_sb, _ = wait_for(lambda: (needs_of(port) or {}).get("kind") == "permission")
    time.sleep(poll * 2)
    check("n1c waitingFor maps: 'input needed' -> input, 'sandbox request' -> permission; a change of kind while it waits does not ring again",
          bool(k_in) and bool(k_sb) and len(alerts_of(port, "needs")) == n0 + 1, f"needs alerts={len(alerts_of(port, 'needs')) - n0}")
    fk.session_file("busy")
    cleared, _ = wait_for(lambda: (lambda x: x if x and x["needs"] is None and x["status"] == "busy" else None)(my_session(port)))
    check("n1d status back to busy -> needs is null again, status busy", bool(cleared), f"status={(my_session(port) or {}).get('status')}")

    # n2 a question or a plan in the transcript, until its result comes
    n1 = len(alerts_of(port, "needs"))
    fk.tool("t_ask", "AskUserQuestion", {"questions": [{"question": "Which color should the poster be?", "header": "Color",
                                                          "options": [{"label": "Blue"}, {"label": "Red"}]}]})
    q1, dt = wait_for(lambda: (lambda n: n if n and n["kind"] == "question" else None)(needs_of(port)))
    s2 = my_session(port)
    fk.result("t_ask", "User has answered: Blue")
    q2, _ = wait_for(lambda: (lambda x: x if x and x["needs"] is None and x["status"] == "busy" else None)(my_session(port)))
    check("n2 a pending AskUserQuestion -> needs {question, its text}; its tool_result clears it; one alert for it",
          q1 and q1["text"] == "Which color should the poster be?" and s2["status"] == "waiting" and s2["busy"] is False
          and bool(q2) and len(alerts_of(port, "needs")) == n1 + 1 and alerts_of(port, "needs")[-1]["text"] == "Which color should the poster be?",
          f"{dt:.1f}s, needs={q1}, alerts +{len(alerts_of(port, 'needs')) - n1}")
    fk.tool("t_plan", "ExitPlanMode", {"plan": "1. do it"})
    p1, _ = wait_for(lambda: (lambda n: n if n and n["kind"] == "plan" else None)(needs_of(port)))
    fk.result("t_plan", "User approved the plan")
    p2, _ = wait_for(lambda: needs_of(port) is None)
    check("n2b a pending ExitPlanMode -> needs {plan, 'Has a plan ready for you to approve'}; approving clears it",
          p1 and p1["text"] == "Has a plan ready for you to approve" and p2, f"needs={p1}")

    # n3 the hook file, written by the real attention_hook.py
    Notif = lambda t, msg="": {"session_id": sid_now, "hook_event_name": "Notification", "notification_type": t, "message": msg}
    r_idle = run_hook(home, Notif("idle_prompt", "Claude is waiting for your input"))
    idle_wrote = os.path.exists(hook_file)
    r_bad = run_hook(home, raw=b"this is not json at all")
    r_evil = run_hook(home, dict(Notif("permission_prompt", "x"), session_id="../evil"))
    n_before = len(alerts_of(port, "needs"))
    r_perm = run_hook(home, Notif("permission_prompt", "Claude needs your permission to use Bash"))
    h1, dt = wait_for(lambda: (lambda n: n if n and n["text"] == "Claude needs your permission to use Bash" else None)(needs_of(port)))
    try:
        rec = json.load(open(hook_file, encoding="utf-8"))
    except (OSError, ValueError):
        rec = {}
    check("n3 attention_hook.py (real process, JSON on stdin): a permission prompt writes the file and the card says needs {permission}; "
          "other notification types, bad JSON and a path-like session id write nothing and print nothing",
          r_perm.returncode == 0 and r_perm.stdout == b"" and r_perm.stderr == b"" and h1 and h1["kind"] == "permission"
          and rec.get("sessionId") == sid_now and rec.get("kind") == "permission" and rec.get("event") == "permission_prompt"
          and isinstance(rec.get("since"), int) and r_idle.returncode == 0 and r_bad.returncode == 0 and r_bad.stdout == b"" and not idle_wrote
          and r_evil.returncode == 0 and not os.path.exists(os.path.join(home, "agent-theater", "evil.json"))
          and len(alerts_of(port, "needs")) == n_before + 1,
          f"{dt:.1f}s, rc={r_perm.returncode}, needs={h1}, file={bool(rec)}, idle_prompt wrote={idle_wrote}")
    r_clear = run_hook(home, {"session_id": sid_now, "hook_event_name": "UserPromptSubmit"})
    h2, _ = wait_for(lambda: needs_of(port) is None)
    check("n3b the UserPromptSubmit hook deletes the file and the need goes away", r_clear.returncode == 0 and not os.path.exists(hook_file) and h2, "")
    # a hook file is ignored once the transcript moves on (it stays on disk), when it is stale, and when the session has gone idle
    run_hook(home, Notif("elicitation_dialog", "Claude is asking you something"))
    e1, _ = wait_for(lambda: (needs_of(port) or {}).get("kind") == "input")
    time.sleep(0.8)
    ts_say = int(time.time() * 1000)
    fk.say("Thanks, carrying on.")
    e2, _ = wait_for(lambda: needs_of(port) is None)
    still_there = os.path.exists(hook_file)
    time.sleep(max(0.0, 5.6 - (time.time() * 1000 - ts_say) / 1000.0))   # now more than 5 s have passed since that line
    old = {"sessionId": sid_now, "kind": "permission", "text": "stale", "since": ts_say + 1, "event": "permission_prompt"}
    with open(hook_file, "w", encoding="utf-8") as f:
        json.dump(old, f)
    fk.session_file("idle")
    time.sleep(poll * 2.5)
    idle_ignored = needs_of(port) is None
    fk.session_file("busy")
    busy_shown, _ = wait_for(lambda: (needs_of(port) or {}).get("text") == "stale")
    ancient = dict(old, since=int(time.time() * 1000) - 7 * 3600 * 1000)
    with open(hook_file, "w", encoding="utf-8") as f:
        json.dump(ancient, f)
    ancient_gone, _ = wait_for(lambda: needs_of(port) is None)
    # a helper asked, the person said yes: no line in the main transcript, only the sessions json moves on
    def turned(status, at, wf=None):
        fk.session_file(status, wf)
        p = os.path.join(home, "sessions", f"{fk.pid}.json")
        d = dict(json.load(open(p, encoding="utf-8")), statusUpdatedAt=at)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(d, f)
    def note(at):
        with open(hook_file, "w", encoding="utf-8") as f:
            json.dump(dict(old, since=at, text="helper asks"), f)
    asks = lambda: (needs_of(port) or {}).get("text") == "helper asks"
    t9 = int(time.time() * 1000)
    turned("busy", t9 - 60000); note(t9)
    a1, _ = wait_for(asks)
    turned("busy", t9 + 500)
    a2, _ = wait_for(lambda: needs_of(port) is None)
    t9 = int(time.time() * 1000)
    turned("waiting", t9, "permission prompt"); wait_for(lambda: needs_of(port))
    turned("busy", t9 + 3000); wait_for(lambda: needs_of(port) is None)
    note(t9 + 6000)                                                      # the note comes 6 s after the prompt: already answered
    time.sleep(poll * 3)
    a3 = needs_of(port) is None and os.path.exists(hook_file)
    turned("waiting", t9 + 9000, "permission prompt")
    a4, _ = wait_for(lambda: needs_of(port))
    turned("busy", t9 + 9500)
    check("n3d permission given to a helper: the need goes away though its note is still on disk, also when the answer came before the note; a new prompt shows again",
          a1 and a2 and a3 and a4, f"shown={bool(a1)}, cleared={bool(a2)}, quick answer={a3}, next prompt={bool(a4)}")
    run_hook(home, {"session_id": sid_now, "hook_event_name": "Stop"})
    fk.session_file("busy")
    check("n3c a hook file is ignored when the transcript has a newer line, when the session is idle more than 5 s after it, and when it is over 6 hours old",
          e1 and e2 and still_there and idle_ignored and busy_shown and ancient_gone and not os.path.exists(hook_file),
          f"input shown={bool(e1)}, ignored after transcript moved={bool(e2)}, idle ignored={idle_ignored}, shown when busy={bool(busy_shown)}, ancient ignored={bool(ancient_gone)}")

    # new conversation (/clear): the old one is saved first, usage is never null, the title never blank
    calls = []
    real_record = eng.history.record if eng.history is not None else None

    def spy(sess, final=False):
        calls.append((sess["sessionId"], final, len(sess["helpers"]), len(sess["events"])))
        return real_record(sess, final=final)

    if eng.history is not None:
        eng.history.record = spy
    old_sid = fk.sid
    new_sid = "22222222-3333-4444-5555-666666666666"
    fk.sid = new_sid
    fk.transcript = os.path.join(fk.slug_dir, new_sid + ".jsonl")
    fk.session_file("idle")

    def fresh():
        x = my_session(port)
        return x if x and x["sessionId"] == new_sid and (x.get("usage") or {}).get("source") == "new" else None

    nv, dt = wait_for(fresh)
    u = (nv or {}).get("usage") or {}
    check("nc1 new conversation: usage is never null (tokens 0, percent 0, costUsd null, source 'new', level ok, the model's window kept) and the card is titled 'New conversation'",
          bool(nv) and u.get("tokens") == 0 and u.get("percent") == 0 and u.get("costUsd") is None and u.get("level") == "ok"
          and u.get("model") == "" and u.get("window") == 400000 and nv["title"] == "New conversation",
          f"{dt:.1f}s, usage={u}, title={nv and nv['title']!r}")
    nv_labels = [e.get("label", "") for e in (nv or {}).get("events", [])]
    check("nc1b after a /clear the card is empty: no old feed lines, no old pictures, no old helpers, only the 'New conversation started' line",
          bool(nv) and not nv.get("media") and not nv.get("helpers")
          and nv_labels == ["New conversation started in this window"],
          f"events={nv_labels[:4]}, media={len((nv or {}).get('media') or [])}, helpers={len((nv or {}).get('helpers') or [])}")
    first_call = next((c for c in calls if c[0] == old_sid), None)
    saved = get(port, "/api/history/item?id=" + old_sid) if eng.history is not None else (200, {}, b"{}")
    saved_d = json.loads(saved[2]) if saved[0] == 200 else {}
    check("nc2 the old conversation is saved with final=True BEFORE its helpers and data are cleared, and the history route can read it back",
          eng.history is not None and first_call is not None and first_call[1] is True and first_call[2] >= 2 and first_call[3] > 5
          and saved[0] == 200 and len(saved_d.get("events", [])) > 5,
          f"calls={calls[:2]}, item status={saved[0]}")
    fk.prompt("Second conversation: hello again.")
    fk.append(fk.base("assistant", {"role": "assistant", "model": "claude-test-9", "content": [{"type": "text", "text": "hi there"}],
                                    "usage": {"input_tokens": 100, "cache_read_input_tokens": 3900, "output_tokens": 3}}))
    t1, _ = wait_for(lambda: (lambda x: x if x and (x.get("usage") or {}).get("source") == "transcript" and x["title"] == "Second conversation: hello again." else None)(my_session(port)))
    eng.history_flush()
    cur = get(port, "/api/history/item?id=" + new_sid)
    cur_d = json.loads(cur[2]) if cur[0] == 200 else {}
    labels = [e.get("label", "") for e in cur_d.get("events", [])]
    check("nc3 the new conversation's saved record holds only its own events (not the ones before the /clear); a real reply gives real usage again",
          bool(t1) and cur[0] == 200 and any("Second conversation" in x for x in labels) and not any("Selftest: please make some media" in x for x in labels),
          f"item={cur[0]}, labels={labels[:3]}, usage={(t1 or {}).get('usage')}")

    # a session with no transcript is titled by its name; a session that ends is saved with final=True
    kid = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(90)"])
    try:
        sid4 = "44444444-5555-6666-7777-888888888888"
        now = int(time.time() * 1000)
        with open(os.path.join(home, "sessions", f"{kid.pid}.json"), "w", encoding="utf-8") as f:
            json.dump({"pid": kid.pid, "sessionId": sid4, "cwd": fk.other, "startedAt": now, "name": "ender-session",
                       "entrypoint": "cli", "status": "idle", "updatedAt": now}, f)
        find = lambda: next((x for x in state(port).get("sessions", []) if x["name"] == "ender-session"), None)
        up, _ = wait_for(find)
        check("nc4 a session with nothing said yet is titled by its session name (never blank)", up and up["title"] == "ender-session", f"title={up and up['title']!r}")
        slug = os.path.join(home, "projects", "other-slug")
        os.makedirs(slug, exist_ok=True)
        with open(os.path.join(slug, sid4 + ".jsonl"), "wb") as f:
            f.write(json.dumps({"type": "user", "message": {"role": "user", "content": "ender question"}, "timestamp": iso_now(),
                                "cwd": fk.other, "sessionId": sid4}).encode() + b"\n")
        wait_for(lambda: (lambda x: x and x["events"])(find()))
        kid.kill()
        kid.wait(5)
        fin, dt = wait_for(lambda: next((c for c in calls if c[0] == sid4 and c[1] is True), None), 10)
        check("nc5 a session that ends is saved with final=True", eng.history is not None and bool(fin), f"{dt:.1f}s, calls={[c[:2] for c in calls][-3:]}")
    finally:
        if kid.poll() is None:
            kid.kill()
    if eng.history is not None:
        eng.history.__dict__.pop("record", None)

    # history routes, and /file + /thumb for media only a kept record knows
    img = os.path.join(tmp, "hist-media", "hist_only.png")   # a folder no session ever mentioned
    make_png(img, seed=44)
    before_st = get(port, "/file?p=" + quote(img, safe=""))[0]
    cname = "0123456789abcdef.png"
    cpath = os.path.join(eng.cache_dir, cname)
    make_png(cpath, 30, 30, seed=45)
    ten_days = time.time() - 10 * 86400
    os.utime(cpath, (ten_days, ten_days))
    es = eng.sessions[fk.pid]
    now_ms_ = time.time() * 1000.0
    st_img, st_c = os.stat(img), os.stat(cpath)
    it1 = eng._file_item(img, st_img.st_size, st_img.st_mtime_ns, "made", "Write", now_ms_)
    it2 = eng._file_item(cpath, st_c.st_size, st_c.st_mtime_ns, "seen", "tool", now_ms_, src="result")
    it2["url"], it2["name"], it2["key"] = "/cache/" + cname, "shot.png", "cache:0123456789abcdef"
    with eng.lock:
        rec_d = dict(eng._session_dict(es), sessionId="hist-fake-0001", title="Fake past session about posters", media=[it1, it2],
                     alive=False, endedAt=now_ms_, lastActivity=now_ms_)
    eng.history.record(rec_d, final=True)
    st_f, _h, body_f = get(port, "/file?p=" + quote(img, safe=""))
    st_t = get(port, "/thumb?p=" + quote(img, safe=""))[0]
    st_unk = get(port, "/file?p=" + quote(os.path.join(fk.other, "never_seen.png"), safe=""))[0]
    st_l, _h, body_l = get(port, "/api/history")
    lst = json.loads(body_l) if st_l == 200 else {}
    st_q, _h, body_q = get(port, "/api/history?q=" + quote("Fake past session"))
    q_ids = [s["id"] for d in (json.loads(body_q) if st_q == 200 else {}).get("days", []) for s in d.get("sessions", [])]
    st_i, _h, body_i = get(port, "/api/history/item?id=hist-fake-0001")
    item = json.loads(body_i) if st_i == 200 else {}
    st_no = get(port, "/api/history/item?id=no-such-record")[0]
    st_ev = get(port, "/api/history", {"Host": "evil.example"})[0]
    check("h3 history routes: /api/history lists, ?q= finds a record by its title, /api/history/item?id= returns it with events and media (404 for an unknown id), a foreign Host is refused",
          st_l == 200 and isinstance(lst.get("days"), list) and lst.get("total", 0) >= 1 and st_q == 200 and q_ids == ["hist-fake-0001"]
          and st_i == 200 and item.get("id") == "hist-fake-0001" and len(item.get("events", [])) > 0 and len(item.get("media", [])) == 2
          and st_no == 404 and st_ev == 403,
          f"list={st_l} total={lst.get('total')}, q ids={q_ids}, item={st_i}, unknown={st_no}, evil host={st_ev}")
    check("h4 /file and /thumb serve media that only a kept history record knows (403 before it was saved, 403 for any other unseen file)",
          before_st == 403 and st_f == 200 and body_f[:4] == b"\x89PNG" and st_t == 200 and st_unk == 403,
          f"before={before_st}, after={st_f}, thumb={st_t}, unseen={st_unk}")
    sp = state(port).get("spend")
    check("h5 /api/state carries spend (today's cost from History, fed by note_cost) and the alert list", eng.history is not None
          and isinstance(sp, dict) and sp.get("todayUsd", 0) >= 3.4 and isinstance(sp.get("day"), str) and isinstance(state(port).get("alerts"), list),
          f"spend={sp}")

    # a history failure is logged once and never breaks a tick or a request
    def boom(*a, **k):
        raise RuntimeError("history broke")

    saved_fns = {n: getattr(eng.history, n) for n in ("record", "note_cost", "list", "get", "spend_today", "allows", "prune", "cache_names")}
    for n in saved_fns:
        setattr(eng.history, n, boom)
    eng._hist_warned.clear()
    try:
        eng.history_flush()
        eng._gc_cache()
        st_a = get(port, "/api/history")
        st_b = get(port, "/api/history/item?id=x")[0]
        st_c2 = get(port, "/file?p=" + quote(img, safe=""))[0]
        st_d = state(port)
        ok_err = (st_a[0] == 200 and json.loads(st_a[2]).get("days") == [] and st_b == 404 and st_c2 == 403
                  and st_d.get("spend") is None and bool(st_d.get("sessions")) and len(eng._hist_warned) >= 4)
    finally:
        for n, fn in saved_fns.items():
            eng.history.__dict__.pop(n, None)
    check("h6 when every History call raises: history_flush, the cache clean-up and every route still answer sanely (empty list, 404, 403, spend null) and the engine keeps ticking",
          ok_err and (get(port, "/api/ping")[2] == b"agent-theater"), f"warned={sorted(eng._hist_warned)}")

    # cache clean-up: keeps what a live card or a kept record points at, removes the rest by age, then by the size cap
    old_free = os.path.join(eng.cache_dir, "fedcba9876543210.png")
    make_png(old_free, 30, 30, seed=46)
    os.utime(old_free, (ten_days, ten_days))
    # the /clear above emptied the card, so the live card gets a fresh cached picture in its new conversation
    b64_live = base64.b64encode(make_png(os.path.join(fk.tmp, "after-clear.png"), 30, 30, seed=47)).decode()
    fk.tool("t_after_clear", "mcp__fake-browser__screenshot", {"action": "screenshot"})
    fk.result("t_after_clear", [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": b64_live}}])
    live_item, _ = wait_for(lambda: next((m for m in (my_session(port) or {"media": []})["media"] if m["url"].startswith("/cache/")), None))
    live_path = os.path.join(eng.cache_dir, live_item["url"][7:]) if live_item else None
    if live_path and os.path.isfile(live_path):
        os.utime(live_path, (ten_days, ten_days))
    eng._gc_cache()
    check("c1 cache clean-up: an old file a kept record points at stays, an old file a live card shows stays, an old unreferenced file goes",
          os.path.isfile(cpath) and bool(live_path) and os.path.isfile(live_path) and not os.path.exists(old_free),
          f"record-file kept={os.path.isfile(cpath)}, live-card file kept={bool(live_path) and os.path.isfile(live_path)}, unreferenced gone={not os.path.exists(old_free)}")
    names = [os.path.join(eng.cache_dir, n) for n in ("aaaaaaaaaaaaaaa1.png", "aaaaaaaaaaaaaaa2.png", "aaaaaaaaaaaaaaa3.png")]
    for i, p in enumerate(names):
        with open(p, "wb") as f:
            f.write(b"x" * 4000)
        t = time.time() - 6.5 * 86400 + i * 8640   # older than anything else unreferenced, younger than the 7 day rule
        os.utime(p, (t, t))
    total = sum(e.stat().st_size for d in (eng.cache_dir, eng.thumb_dir) if os.path.isdir(d) for e in os.scandir(d) if e.is_file())
    saved_cap = eng.cache_cap
    eng.cache_cap = total - 12000 + 4500
    try:
        eng._gc_cache()
    finally:
        eng.cache_cap = saved_cap
    check("c2 cache clean-up over the size cap: the oldest unreferenced files go first, referenced ones stay, it stops once under the cap",
          not os.path.exists(names[0]) and not os.path.exists(names[1]) and os.path.exists(names[2]) and os.path.isfile(cpath),
          f"oldest gone={not os.path.exists(names[0])}, next gone={not os.path.exists(names[1])}, newest kept={os.path.exists(names[2])}")
    os.remove(names[2])


# ------------------------------------------------------------------ the test

def main():
    tmp = tempfile.mkdtemp(prefix="agent-theater-selftest-")
    fk = Fake(tmp)
    app = None
    sse = None
    try:
        fk.session_file()
        fk.prompt("Selftest: please make some media.")
        fk.append({"type": "ai-title", "aiTitle": "Selftest title", "sessionId": fk.sid})

        args = srv.parse_args(["--claude-home", fk.home, "--port", "0"])
        cfg = srv.build_config(args)
        # toast and phone push are OFF: the test must never show a toast or touch the network
        cfg.update(cache_dir=os.path.join(tmp, "cache"), extra_watch_dirs=[], apps_tmp=os.path.join(tmp, "apps-state"),
                   alerts={"toast": False, "ntfy_topic": "", "sound": True, "done_min_seconds": 1})
        if "--fast" in sys.argv:
            cfg["poll_seconds"] = 0.4          # default run uses the production 2 s poll
        if core.History is None:               # theater_history.py is not there: a stand-in keeps the same calls
            core.History = StandInHistory
        app = srv.TheaterServer(cfg).start()
        port = app.port
        poll = app.engine.poll
        print(f"selftest server on 127.0.0.1:{port}, poll {poll}s, claude home {fk.home}", flush=True)

        # (a) the session appears with its name
        s, dt = wait_for(lambda: my_session(port))
        check("a  session appears in /api/state with its name", s and s["name"] == "selftest-session",
              f"{dt:.1f}s, status={s and s['status']}")
        wait_for(lambda: state(port).get("ready"), 6.0)
        s, _ = wait_for(lambda: (lambda x: x if x and x["title"] == "Selftest title" else None)(my_session(port)))
        check("a2 title comes from the ai-title line", s is not None, f"title={s and s['title']!r}")

        sse = SSE(port)
        sse.start()
        sse.connected.wait(3.0)
        time.sleep(poll * 2.5)
        check("al1 nothing rings at start: no alert in the snapshot or on the stream, alertConfig carries sound and toast, and the card has needs null",
              state(port).get("alerts") == [] and not sse.of_type("alert") and state(port).get("alertConfig") == {"sound": True, "toast": False}
              and (my_session(port) or {}).get("needs", 1) is None,
              f"alerts={state(port).get('alerts')}")

        # (b) Write tool_use on a real PNG -> media 'made'
        png1 = os.path.join(fk.work, "shot1.png")
        png_bytes = make_png(png1, seed=1)
        fk.tool("t_write", "Write", {"file_path": png1, "content": "(binary)"})

        def find_media(name, **want):
            ss = my_session(port)
            if not ss:
                return None
            pool = list(ss["media"]) + [m for h in ss["helpers"] for m in h["media"]]
            for m in pool:
                if m["name"] == name and all(m.get(k) == v for k, v in want.items()):
                    return m
            return None

        m, dt = wait_for(lambda: find_media("shot1.png", role="made"))
        check("b  Write tool_use on a PNG -> media 'made'", m is not None,
              f"{dt:.1f}s" + (f", tool={m['tool']}, kind={m['kind']}" if m else ""))

        # (c) tool_result base64 image -> cached image served from /cache
        b64 = base64.b64encode(make_png(os.path.join(tmp, "scratch.png"), 32, 32, seed=7)).decode()
        fk.tool("t_shot", "mcp__fake-browser__screenshot", {"action": "screenshot"})
        fk.result("t_shot", [{"type": "text", "text": "Captured."},
                             {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": b64}}])
        cm, dt = wait_for(lambda: next((x for x in (my_session(port) or {"media": []})["media"]
                                        if x["url"].startswith("/cache/")), None))
        ok = False
        detail = f"{dt:.1f}s"
        if cm:
            st, hd, body = get(port, cm["url"])
            ok = st == 200 and body[:4] == b"\x89PNG" and hd.get("content-type") == "image/png" and cm["role"] == "seen"
            detail += f", GET {cm['url']} -> {st} {hd.get('content-type')}, role={cm['role']}, tool={cm['tool']}"
        check("c  tool_result base64 image -> cached image served from /cache", ok, detail)

        # (d) Bash 'cd <dir> && ffmpeg ... clip.mp4' (file absent) then create it -> watcher emits it
        clip = os.path.join(fk.render, "clip.mp4")
        fk.tool("t_ff", "Bash", {"command": f'cd "{fk.render}" && ffmpeg -y -i in.png clip.mp4',
                                 "description": "Render the clip"})
        time.sleep(1.2)   # a couple of polls pass with the file still missing
        ffmpeg = shutil.which("ffmpeg")
        made_with = "dummy bytes"
        if ffmpeg:
            r = subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                                "color=c=blue:s=64x64:d=0.5:r=10", "-pix_fmt", "yuv420p", clip],
                               capture_output=True, timeout=60)
            made_with = "real mp4 via ffmpeg" if r.returncode == 0 and os.path.isfile(clip) else "dummy bytes"
        if not os.path.isfile(clip):
            with open(clip, "wb") as f:
                f.write(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + os.urandom(3000))
        m, dt = wait_for(lambda: find_media("clip.mp4", state="ready"))
        check("d  new clip.mp4 in a `cd`-resolved folder -> watcher emits it",
              m is not None and m["kind"] == "video" and m["role"] == "made",
              f"{dt:.1f}s ({made_with})" + (f", kind={m['kind']}, role={m['role']}" if m else ""))

        # (d4) sound: ffprobe says per video whether it has an audio track (hasAudio), off the poll thread
        if ffmpeg and app.engine.ffprobe and made_with.startswith("real"):
            first_id = m and m["id"]
            quiet, dtq = wait_for(lambda: find_media("clip.mp4", state="ready", hasAudio=False))
            talk, hush = os.path.join(fk.render, "talk.mov"), os.path.join(fk.render, "hush.webm")
            tone = ["-f", "lavfi", "-i", "sine=frequency=440:duration=0.5"]
            pic = ["-f", "lavfi", "-i", "color=c=red:s=64x64:d=0.5:r=10"]
            r1 = subprocess.run([ffmpeg, "-y", "-loglevel", "error", *pic, *tone, "-c:v", "libx264", "-pix_fmt", "yuv420p",
                                 "-c:a", "aac", "-shortest", talk], capture_output=True, timeout=60)
            r2 = subprocess.run([ffmpeg, "-y", "-loglevel", "error", *pic, "-c:v", "libvpx", "-b:v", "100k", hush],
                                capture_output=True, timeout=60)
            loud, dtl = wait_for(lambda: find_media("talk.mov", state="ready", hasAudio=True), timeout=12)
            mute, _ = wait_for(lambda: find_media("hush.webm", state="ready", hasAudio=False), timeout=12)
            junk = os.path.join(fk.other, "junk.mp4")
            with open(junk, "wb") as f:
                f.write(os.urandom(2000))
            unknown = core.probe_has_audio(app.engine.ffprobe, junk)
            gone = core.probe_has_audio(os.path.join(fk.other, "no-ffprobe.exe"), talk)
            check("d4 hasAudio: silent mp4 -> false (same id), H.264+AAC .mov -> true, silent webm -> false, unreadable -> unknown",
                  quiet is not None and quiet["id"] == first_id and loud is not None and mute is not None
                  and unknown is None and gone is None and len(app.engine.audio_cache) >= 3,
                  f"mp4 {dtq:.1f}s, mov {dtl:.1f}s, ffmpeg rc {r1.returncode}/{r2.returncode}, junk={unknown}, no ffprobe={gone}")
        else:
            check("d4 hasAudio (skipped: needs ffmpeg + ffprobe on PATH)", True, "skipped")

        # (d2) a video that is still growing shows as a 'rendering' placeholder, then is replaced when stable
        slow = os.path.join(fk.render, "slow.mp4")
        sizes_written = []

        def grow():
            with open(slow, "wb") as f:
                for _ in range(6):
                    f.write(os.urandom(40000))
                    f.flush()
                    sizes_written.append(f.tell())
                    time.sleep(poll * 0.6)

        writer = threading.Thread(target=grow, daemon=True)
        t_start = time.time()
        writer.start()
        rend, dt1 = wait_for(lambda: [m for m in sse.of_type("media") if m["data"].get("name") == "slow.mp4"
                                      and m["data"].get("state") == "rendering"])
        writer.join()
        fin, dt2 = wait_for(lambda: [m for m in sse.of_type("media") if m["data"].get("name") == "slow.mp4"
                                     and m["data"].get("state") == "ready"])
        seq = [(m["data"]["state"], m["data"]["size"]) for m in sse.of_type("media") if m["data"].get("name") == "slow.mp4"]
        ids = {m["data"]["id"] for m in sse.of_type("media") if m["data"].get("name") == "slow.mp4"}
        rsizes = sorted({sz for st_, sz in seq if st_ == "rendering"})
        final_ok = bool(fin) and fin[-1]["data"]["size"] == sizes_written[-1]
        check("d2 growing video: 'rendering' placeholder with growing size, then replaced by 'ready' (same id)",
              bool(rend) and len(rsizes) >= 2 and final_ok and len(ids) == 1,
              f"placeholder after {dt1:.1f}s, ready {dt2:.1f}s after the last write, rendering sizes={rsizes[:4]}..., "
              f"ready size={fin[-1]['data']['size'] if fin else None}, one id={len(ids) == 1}")

        # (d3) a writer that keeps the file open but stops growing (ffmpeg's mp4 muxer does exactly this) is still
        #      'rendering': no premature 'ready' until the writer lets go
        held = os.path.join(fk.render, "held.mp4")
        hold_for = poll * 3.0 + 1.0
        released = threading.Event()

        def hold():
            with open(held, "wb") as f:
                f.write(os.urandom(30000))
                f.flush()
                time.sleep(hold_for)
            released.set()

        threading.Thread(target=hold, daemon=True).start()
        time.sleep(hold_for - 0.5)   # the writer is still holding the file, same size for several polls
        held_msgs = lambda st_: [m for m in sse.of_type("media") if m["data"].get("name") == "held.mp4" and m["data"].get("state") == st_]
        premature = held_msgs("ready")
        saw_render = held_msgs("rendering")
        released.wait(hold_for + 2)
        fin, dt = wait_for(lambda: held_msgs("ready"))
        check("d3 a video still held open by its writer stays 'rendering' (no premature 'ready'); ready once it is closed",
              not premature and bool(saw_render) and bool(fin),
              f"ready too early={bool(premature)}, placeholder shown={bool(saw_render)}, ready {dt:.1f}s after release")

        # (e) WAV mentioned in a tool_result text -> kind audio (folder is NOT watched: only the mention can find it)
        wav = os.path.join(fk.other, "tone.wav")
        make_wav(wav)
        fk.tool("t_tone", "Bash", {"command": "python make_tone.py", "description": "Generate a tone"})
        fk.result("t_tone", f"Saved tone to {wav} (0.25 s)")
        m, dt = wait_for(lambda: find_media("tone.wav"))
        check("e  WAV named in a tool_result text -> media kind audio", m is not None and m["kind"] == "audio",
              f"{dt:.1f}s" + (f", role={m['role']}" if m else ""))

        # (f) helper jsonl + meta.json -> shows under helpers with its description
        sub = os.path.join(fk.slug_dir, fk.sid, "subagents")
        os.makedirs(sub, exist_ok=True)
        hjl = os.path.join(sub, "agent-abc123def456.jsonl")
        with open(os.path.join(sub, "agent-abc123def456.meta.json"), "w", encoding="utf-8") as f:
            json.dump({"agentType": "general-purpose", "description": "Selftest helper", "model": "sonnet",
                       "spawnDepth": 1, "toolUseId": "toolu_x"}, f)
        fk.append({"parentUuid": None, "isSidechain": True, "agentId": "abc123def456", "type": "user",
                   "message": {"role": "user", "content": "Helper brief: read the note."},
                   "timestamp": iso_now(), "cwd": fk.work, "sessionId": fk.sid}, hjl)
        fk.tool("th1", "Read", {"file_path": os.path.join(fk.work, "helper_note.txt")}, hjl)

        def helper_ok():
            ss = my_session(port)
            for h in (ss or {"helpers": []})["helpers"]:
                if h["description"] == "Selftest helper":
                    return h
            return None

        h, dt = wait_for(helper_ok)
        check("f  helper jsonl + meta.json -> listed under helpers with its description",
              h is not None and h["model"] == "sonnet" and any("helper_note.txt" in e["label"] for e in h["events"]),
              f"{dt:.1f}s" + (f", model={h['model']}, events={len(h['events'])}, active={h['active']}" if h else ""))

        # (f2) a helper that shows up late has its transcript backfilled silently: the files already sitting in the
        #      folders it mentions must NOT be reported as new, but a file created afterwards must be
        late = os.path.join(tmp, "late-folder")
        os.makedirs(late)
        for i in range(3):
            make_png(os.path.join(late, f"old{i}.png"), seed=20 + i)
        time.sleep(1.6)   # the files are now older than the "from now on" baseline
        with open(os.path.join(sub, "agent-late000001.meta.json"), "w", encoding="utf-8") as f:
            json.dump({"agentType": "general-purpose", "description": "Late helper", "model": "sonnet", "spawnDepth": 1}, f)
        hj2 = os.path.join(sub, "agent-late000001.jsonl")
        fk.append({"parentUuid": None, "isSidechain": True, "agentId": "late000001", "type": "user",
                   "message": {"role": "user", "content": "Late brief"}, "timestamp": iso_now(), "cwd": late,
                   "sessionId": fk.sid}, hj2)
        fk.tool("tl1", "Bash", {"command": f'cd "{late}" && ls', "description": "Look around the late folder"}, hj2)

        def late_helper():
            ss = my_session(port)
            return next((h for h in (ss or {"helpers": []})["helpers"] if h["description"] == "Late helper"), None)

        lh, _ = wait_for(late_helper)
        time.sleep(poll * 2.5)   # several polls pass over the folder
        lh = late_helper()
        old_seen = [m["name"] for m in (lh["media"] if lh else [])] + [m["name"] for m in (my_session(port) or {"media": []})["media"] if m["name"].startswith("old")]
        make_png(os.path.join(late, "fresh.png"), seed=30)
        got, dt = wait_for(lambda: next((m for m in (late_helper() or {"media": []})["media"] if m["name"] == "fresh.png"), None))
        check("f2 a late helper does not report files that were already in its folders, but does pick up a new one",
              lh is not None and not [n for n in old_seen if n.startswith("old")] and got is not None,
              f"old files reported={[n for n in old_seen if n.startswith('old')]}, new file seen after {dt:.1f}s")

        # (g) Range request on the registered PNG
        url = "/file?p=" + quote(png1, safe="")
        st, hd, body = get(port, url, {"Range": "bytes=0-99"})
        want = f"bytes 0-99/{len(png_bytes)}"
        check("g  /file Range bytes=0-99 -> 206 with correct Content-Range",
              st == 206 and hd.get("content-range") == want and len(body) == 100 and body == png_bytes[:100],
              f"status={st}, Content-Range={hd.get('content-range')!r} want {want!r}, len={len(body)}")
        st2, hd2, body2 = get(port, url, {"Range": "bytes=-20"})
        check("g2 /file suffix Range bytes=-20 and full GET", st2 == 206 and body2 == png_bytes[-20:]
              and get(port, url)[2] == png_bytes, f"status={st2}")

        # (g3) a big picture gets a small cached copy for the filmstrip; small ones and unknown paths do not
        big = os.path.join(fk.work, "big.png")
        big_bytes = make_png(big, w=420, h=300, seed=9)
        own = os.path.join(HERE, ".tmp", "selftest-own-shot.png")   # a picture in the theater's own scratch folder
        make_png(own, w=420, h=300, seed=11)
        fk.tool("t_own", "Write", {"file_path": own, "content": "(binary)"})
        fk.tool("t_big", "Write", {"file_path": big, "content": "(binary)"})
        mb, _ = wait_for(lambda: find_media("big.png"))
        time.sleep(poll + 0.5)
        own_shown = find_media("selftest-own-shot.png") is not None
        os.remove(own)
        check("g5 pictures in the theater's own .tmp folder are not shown (no window-in-window takeover)", mb is not None and not own_shown,
              f"own shot shown={own_shown}")
        small_item = find_media("shot1.png")
        st3, hd3, body3 = get(port, mb["thumb"]) if mb and mb.get("thumb") else (0, {}, b"")
        st4 = get(port, "/thumb?p=" + quote(os.path.join(fk.other, "nope.png"), safe=""))[0]
        st5 = get(port, "/thumb?p=" + quote(os.path.join(HERE, "selftest.py"), safe=""))[0]
        dims = None
        try:
            import io as _io
            from PIL import Image
            dims = Image.open(_io.BytesIO(body3)).size
        except Exception:
            pass
        check("g3 /thumb: a big picture is served as a small cached copy; a tiny one has no thumb; unknown paths -> 403",
              st3 == 200 and hd3.get("content-type") == "image/webp" and 0 < len(body3) < len(big_bytes) / 4
              and dims is not None and max(dims) <= 288 and small_item is not None and "thumb" not in small_item
              and st4 == 403 and st5 == 403 and os.path.isdir(os.path.join(tmp, "cache", "thumbs")),
              f"status={st3}, {hd3.get('content-type')}, {len(body3)} of {len(big_bytes)} bytes, size={dims}, unknown={st4}, .py={st5}")

        # (g4) a media file that is deleted leaves the session instead of staying as a broken tile
        os.remove(big)
        gone, dtg = wait_for(lambda: find_media("big.png") is None and find_media("shot1.png") is not None, timeout=16)
        check("g4 a deleted media file drops out of the session (others stay)", bool(gone), f"{dtg:.1f}s")

        # (h) unregistered media path and a .py path -> 403
        stray = os.path.join(fk.other, "stray.png")
        make_png(stray, seed=3)
        st_a = get(port, "/file?p=" + quote(stray, safe=""))[0]
        st_b = get(port, "/file?p=" + quote(os.path.join(HERE, "selftest.py"), safe=""))[0]
        st_c = get(port, "/file?p=" + quote(os.path.join(HERE, "theater_core.py"), safe=""))[0]
        check("h  /file on an unregistered media path and on .py paths -> 403",
              st_a == 403 and st_b == 403 and st_c == 403, f"unregistered png={st_a}, selftest.py={st_b}, core.py={st_c}")
        st_open = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        st_open.request("POST", "/api/open?p=" + quote(stray, safe=""))
        code_open = st_open.getresponse().status
        st_open.close()
        check("h2 POST /api/open on an unregistered path -> 403 (nothing is opened)", code_open == 403, f"status={code_open}")

        # (i) SSE client gets a 'media' message when a new picture appears
        before = len(sse.of_type("media"))
        png2 = os.path.join(fk.work, "shot2.png")
        make_png(png2, seed=2)
        fk.tool("t_write2", "Write", {"file_path": png2, "content": "(binary)"})
        got, dt = wait_for(lambda: len(sse.of_type("media")) > before)
        msgs = sse.of_type("media")
        shot2 = [m for m in msgs if m["data"].get("name") == "shot2.png"]
        check("i  SSE /api/stream delivers a 'media' message", got and len(shot2) >= 1,
              f"{dt:.1f}s, media msgs={len(msgs)}, event msgs={len(sse.of_type('event'))}, seq={msgs[-1]['seq'] if msgs else None}")

        # (v) context window from the transcript alone: the window comes from the model catalog
        cat_dir = os.path.join(fk.home, "cache", "model-catalog")
        os.makedirs(cat_dir, exist_ok=True)
        with open(os.path.join(cat_dir, "cat.json"), "w", encoding="utf-8") as cf:
            json.dump({"catalog": {"config": {"models": [{"id": "claude-test-9", "runtime": {"max_input_tokens": 400000}}]}}}, cf)
        fk.append(fk.base("assistant", {"role": "assistant", "model": "claude-test-9", "content": [{"type": "text", "text": "counting"}],
                                        "usage": {"input_tokens": 10, "cache_creation_input_tokens": 990, "cache_read_input_tokens": 99000, "output_tokens": 5}}))
        u_tx, dt = wait_for(lambda: (lambda u: u if u and u.get("source") == "transcript" else None)((my_session(port) or {}).get("usage")))
        check("v  context window from the transcript: tokens over the catalog's window for that model (level ok)",
              bool(u_tx) and u_tx["tokens"] == 100000 and u_tx["window"] == 400000 and u_tx["percent"] == 25 and u_tx["source"] == "transcript"
              and u_tx["level"] == "ok",
              f"{dt:.1f}s, usage={u_tx}")

        # (w) the mod's per-session file wins, carries cost, and its rate limits become the plan
        udir = os.path.join(fk.home, "agent-theater", "usage")
        os.makedirs(udir, exist_ok=True)
        rec = {"sessionId": fk.sid, "updatedAt": int(time.time() * 1000),
               "context": {"tokens": 250000, "window": 1000000, "percent": 25},
               "rateLimits": [{"kind": "five_hour", "percentUsed": 23.5, "resetsAt": "2099-01-01T00:00:00Z"},
                              {"kind": "seven_day", "percentUsed": 41, "resetsAt": "2099-01-05T00:00:00Z"}],
               "cost": {"usd": 3.456}}
        with open(os.path.join(udir, fk.sid + ".json"), "w", encoding="utf-8") as uf:
            json.dump(rec, uf)
        u_live, dt = wait_for(lambda: ((my_session(port) or {}).get("usage") or {}).get("source") == "live" and my_session(port)["usage"])
        plan = state(port).get("plan") or {}
        kinds = {w["kind"]: w["percentUsed"] for w in plan.get("windows", [])}
        check("w  the mod's usage file wins (live context + cost) and its limits become the plan, sent over SSE",
              bool(u_live) and u_live["window"] == 1000000 and u_live["costUsd"] == 3.46 and kinds == {"five_hour": 23.5, "seven_day": 41}
              and bool(sse.of_type("plan")),
              f"{dt:.1f}s, usage={u_live}, plan={kinds}, plan msgs={len(sse.of_type('plan'))}")
        with open(os.path.join(udir, fk.sid + ".json"), "w", encoding="utf-8") as uf:
            uf.write('{"sessionId": "half-writ')   # a half-written file must not wipe the last good reading
        time.sleep(2.5)
        u_after = (my_session(port) or {}).get("usage") or {}
        check("w2 a half-written usage file keeps the last good reading",
              u_after.get("costUsd") == 3.46 and u_after.get("source") == "live", f"usage={u_after}")
        plan0 = {w["kind"]: w.get("level") for w in (state(port).get("plan") or {}).get("windows", [])}

        # (w3) warning levels: 80 to 94 is warn, 95 and up is high, on plan windows and on a session's context; one plan alert per crossing
        rec3 = dict(rec, updatedAt=int(time.time() * 1000), context={"tokens": 850000, "window": 1000000, "percent": 85},
                    rateLimits=[{"kind": "five_hour", "percentUsed": 83.2, "resetsAt": "2099-01-01T00:00:00Z"},
                                {"kind": "seven_day", "percentUsed": 96, "resetsAt": "2099-01-05T00:00:00Z"}])
        with open(os.path.join(udir, fk.sid + ".json"), "w", encoding="utf-8") as uf:
            json.dump(rec3, uf)
        lv, dt = wait_for(lambda: (lambda p: p if p and {w["kind"]: w.get("level") for w in p["windows"]} == {"five_hour": "warn", "seven_day": "high"} else None)(state(port).get("plan")))
        u3, _ = wait_for(lambda: (lambda u: u if u and u.get("percent") == 85 else None)((my_session(port) or {}).get("usage")))
        time.sleep(poll * 3)
        pa = alerts_of(port, "plan")
        check("w3 level fields: plan windows 23.5 and 41 are ok, 83.2 is warn, 96 is high; the session's usage at 85 percent is warn; one 'plan' alert per crossing (key = window kind), not repeated",
              plan0 == {"five_hour": "ok", "seven_day": "ok"} and bool(lv) and bool(u3) and u3["level"] == "warn"
              and sorted((a["key"], a["title"]) for a in pa) == [("five_hour", "5-hour limit at 83%"), ("seven_day", "Weekly limit at 96%")]
              and all(a["sessionId"] == "" and a["ts"] > 0 for a in pa) and len([m for m in sse.of_type("alert") if m["data"]["kind"] == "plan"]) == 2,
              f"{dt:.1f}s, before={plan0}, alerts={[(a['key'], a['title']) for a in pa]}")

        # extras ----------------------------------------------------------
        st, _h, body = get(port, "/api/ping")
        check("j  /api/ping answers 'agent-theater'", st == 200 and body == b"agent-theater", body.decode()[:30])
        st, hd, body = get(port, "/")
        check("k  / serves index.html", st == 200 and b"Agent Theater" in body and "text/html" in hd.get("content-type", ""),
              f"status={st}, {len(body)} bytes")
        st, _h, body = get(port, "/api/state", {"Host": "evil.example"})
        check("l  a foreign Host header is refused", st == 403, f"status={st}")
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        c.request("POST", "/api/reveal?p=" + quote(png1, safe=""), headers={"Origin": "http://evil.example"})
        st_o = c.getresponse().status
        c.close()
        check("m  a cross-origin POST is refused", st_o == 403, f"status={st_o}")
        ss = my_session(port)
        labels = [e["label"] for e in ss["events"]]
        check("n  plain-words labels", "Render the clip" in labels and "Writing shot1.png" in labels
              and "Helper brief" not in "".join(labels), f"{labels[-4:]}")

        # a session whose process exits is reported as ended; a stale file reusing a live PID is ignored
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            sid2 = "99999999-aaaa-bbbb-cccc-dddddddddddd"
            slug2 = os.path.join(fk.home, "projects", "other-slug")
            os.makedirs(slug2, exist_ok=True)
            now = int(time.time() * 1000)
            with open(os.path.join(fk.home, "sessions", f"{child.pid}.json"), "w", encoding="utf-8") as f:
                json.dump({"pid": child.pid, "sessionId": sid2, "cwd": fk.other, "startedAt": now, "name": "doomed-session",
                           "status": "idle", "updatedAt": now}, f)
            with open(os.path.join(fk.home, "sessions", "999999.json"), "w", encoding="utf-8") as f:
                json.dump({"pid": os.getpid(), "sessionId": "stale-reused-pid", "cwd": fk.other, "startedAt": now,
                           "name": "ghost-session", "procStart": "134000000000000000", "status": "idle", "updatedAt": now}, f)

            def find(name):
                return next((s for s in state(port).get("sessions", []) if s["name"] == name), None)

            up, _ = wait_for(lambda: find("doomed-session"))
            check("o  a second live session appears (and the PID-reuse ghost does not)",
                  up is not None and up["alive"] and find("ghost-session") is None,
                  f"doomed alive={up and up['alive']}, ghost shown={find('ghost-session') is not None}")
            child.kill()
            child.wait(5)
            ended, dt = wait_for(lambda: (lambda s: s if s and not s["alive"] else None)(find("doomed-session")))
            check("p  a session whose process exits is reported ended (card kept greyed)",
                  ended is not None and ended["status"] == "ended" and bool(sse.of_type("session_end")),
                  f"{dt:.1f}s, status={ended and ended['status']}, session_end msgs={len(sse.of_type('session_end'))}")
        finally:
            if child.poll() is None:
                child.kill()

        # a headless SDK run (entrypoint sdk-cli) with no transcript is not a card; once it has one, it is
        sdk = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            sid3 = "77777777-aaaa-bbbb-cccc-eeeeeeeeeeee"
            now = int(time.time() * 1000)
            with open(os.path.join(fk.home, "sessions", f"{sdk.pid}.json"), "w", encoding="utf-8") as f:
                json.dump({"pid": sdk.pid, "sessionId": sid3, "cwd": fk.other, "startedAt": now, "name": "sdk-worker",
                           "entrypoint": "sdk-cli", "status": "busy", "updatedAt": now}, f)
            time.sleep(poll * 2.5)
            hidden_ok = next((s for s in state(port).get("sessions", []) if s["name"] == "sdk-worker"), None) is None
            tr3 = os.path.join(fk.home, "projects", "other-slug", sid3 + ".jsonl")
            with open(tr3, "wb") as f:
                f.write(json.dumps({"type": "user", "message": {"role": "user", "content": "worker question"},
                                    "timestamp": iso_now(), "cwd": fk.other, "sessionId": sid3}).encode() + b"\n")
            shown, dt = wait_for(lambda: next((s for s in state(port).get("sessions", []) if s["name"] == "sdk-worker"), None))
            check("q  a headless SDK session without a transcript is not shown; it appears once it has one",
                  hidden_ok and shown is not None, f"hidden while empty={hidden_ok}, shown {dt:.1f}s after its transcript appeared")
        finally:
            if sdk.poll() is None:
                sdk.kill()

        # unit checks on the path finder ----------------------------------
        # (y) "done" needs a time: idleSince is empty while the session works and set once it stops
        mine = my_session(port)
        busy_view = (mine or {}).get("busy"), (mine or {}).get("idleSince")
        old_window = core.BUSY_WINDOW
        core.BUSY_WINDOW = 0.5
        try:
            t_idle = time.time() * 1000.0
            fk.session_file("idle")
            idle, dti = wait_for(lambda: (lambda x: x if x and not x["busy"] and x.get("idleSince") else None)(my_session(port)), timeout=10)
        finally:
            core.BUSY_WINDOW = old_window
        check("y  idleSince: empty while busy, a recent time once the session stops working",
              busy_view == (True, None) and idle is not None and abs(idle["idleSince"] - t_idle) < 20000,
              f"busy view={busy_view}, idle after {dti:.1f}s, off by {((idle['idleSince'] - t_idle) / 1000.0) if idle else 0:.1f}s")

        time.sleep(poll * 3)
        done = alerts_of(port, "done")
        check("al2 a 'done' alert: one when the session went from working to idle after working at least done_min_seconds, with title and key, and not repeated while it stays idle",
              len(done) == 1 and done[0]["key"] == str(fk.pid) and done[0]["title"] == "Selftest title" and done[0]["sessionId"] == fk.sid
              and done[0]["text"].startswith("Finished") and len([m for m in sse.of_type("alert") if m["data"]["kind"] == "done"]) == 1,
              f"done alerts={[(a['key'], a['title']) for a in done]}")

        spaced = os.path.join(tmp, "dir with space")
        os.makedirs(spaced, exist_ok=True)
        make_png(os.path.join(spaced, "pic one.png"), seed=5)
        make_png(os.path.join(fk.work, "plain.jpg"), seed=6)
        fwd = fk.work.replace("\\", "/")
        gitbash = "/" + fwd[0].lower() + fwd[2:]
        h1, _ = core.find_media_paths(f'cat "{spaced}\\pic one.png"', fk.work)
        h2, _ = core.find_media_paths(f"Created {spaced}\\pic one.png (2 KB)", fk.work)
        h3, _ = core.find_media_paths(f"ls {gitbash}/plain.jpg", fk.work, True)
        h4, d4 = core.find_media_paths("ls deliver/*.png  # see https://example.com/x.png", fk.work, True)
        h5, d5 = core.find_media_paths(f'cd "{fk.work}" && convert plain.jpg out.png', fk.other, True)
        check("u  path finder: quoted spaces, unquoted spaces, git-bash, glob/URL ignored, cd-relative",
              len(h1) == 1 and h1[0][1] and len(h2) == 1 and h2[0][1] and len(h3) == 1 and h3[0][1]
              and h4 == [] and any(p.endswith("plain.jpg") and e for p, e in h5)
              and os.path.normcase(fk.work) in [os.path.normcase(x) for x in d5],
              f"{[len(x) for x in (h1, h2, h3, h4, h5)]}")

        # needs-you, alerts, the hook, new conversations, history, cache clean-up ----------------
        attention_unit_checks()
        old_window = core.BUSY_WINDOW
        core.BUSY_WINDOW = 0.5
        try:
            attention_checks(app, port, fk, sse, tmp, poll)
        finally:
            core.BUSY_WINDOW = old_window

        # the Programs view: cards, status, Start / Stop / Open (dummy programs only) -------------
        programs_checks(app, port, tmp)
    finally:
        if sse:
            sse.stop = True
        if app:
            app.stop()
        shutil.rmtree(tmp, ignore_errors=True)

    bad = [r for r in RESULTS if not r[1]]
    print("-" * 60)
    print(f"{len(RESULTS) - len(bad)}/{len(RESULTS)} checks passed" + ("" if not bad else "   FAILED: " + ", ".join(r[0].split()[0] for r in bad)))
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(programs_only() if "--programs" in sys.argv else main())
