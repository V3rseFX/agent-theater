# -*- coding: utf-8 -*-
"""Agent Theater alerts: the moments a person should look up.

The engine calls `Attention.update()` once per tick with a small summary of every live session and the plan
windows. This class remembers what it saw last time and returns one alert per TRANSITION:

  needs  a session started needing you (a permission, a question, a plan to approve)
  done   a session went from working to idle after working at least `done_min_seconds`
  plan   a plan window crossed 80 or 95 percent

Nothing fires on the first call (a start-up scan must not ring). A state that holds never repeats.

Each alert is also pushed out of the app: a Windows toast and, if `ntfy_topic` is set, a phone push through ntfy.
Both run on one worker thread, each with a 10 second limit, so a slow PowerShell or a dead network can never
slow down or crash the engine tick. Standard library only.
"""
from __future__ import annotations

import base64
import collections
import logging
import os
import queue
import re
import shutil
import subprocess
import threading
import urllib.request

log = logging.getLogger("theater")

DEFAULTS = {
    "sound": True,
    "toast": True,
    "done_min_seconds": 60,
    "ntfy_topic": "",
    "ntfy_server": "https://ntfy.sh",
    "ntfy_detail": False,
}
KEEP = 30                 # alerts kept for the snapshot
WORKER_LIMIT = 10.0       # seconds a toast or a push gets
WARN_AT, HIGH_AT = 80.0, 95.0
TOPIC_RE = re.compile(r"^[A-Za-z0-9_\-]{1,100}$")
WINDOW_NAMES = {"five_hour": "5-hour limit", "seven_day": "Weekly limit"}

# a toast the way Windows PowerShell does it: no extra modules. The words arrive through the environment, so no
# quoting or escaping of a session title can break (or inject into) the script.
TOAST_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]
$x = New-Object Windows.Data.Xml.Dom.XmlDocument
$x.LoadXml('<toast><visual><binding template="ToastGeneric"><text></text><text></text></binding></visual></toast>')
$t = $x.GetElementsByTagName('text')
$t.Item(0).InnerText = $env:AT_TITLE
$t.Item(1).InnerText = $env:AT_TEXT
$n = [Windows.UI.Notifications.ToastNotification]::new($x)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe').Show($n)
"""


def level_of(percent) -> str:
    """ok under 80, warn from 80 to 94, high from 95."""
    try:
        p = float(percent)
    except (TypeError, ValueError):
        return "ok"
    return "high" if p >= HIGH_AT else ("warn" if p >= WARN_AT else "ok")


_RANK = {"ok": 0, "warn": 1, "high": 2}


def window_name(kind: str) -> str:
    if kind in WINDOW_NAMES:
        return WINDOW_NAMES[kind]
    s = str(kind or "plan").replace("_", " ").strip()
    return (s[:1].upper() + s[1:] + " limit") if s else "Plan limit"


def _how_long(seconds: float) -> str:
    s = int(max(0, seconds))
    if s < 90:
        return f"{s} seconds"
    m = round(s / 60.0)
    if m < 90:
        return f"{m} minutes"
    h = s / 3600.0
    return f"{h:.1f} hours"


def toast_command(title: str, text: str):
    """(argv, env) that shows one toast through a hidden Windows PowerShell."""
    exe = shutil.which("powershell.exe") or shutil.which("powershell") or "powershell.exe"
    enc = base64.b64encode(TOAST_SCRIPT.encode("utf-16-le")).decode("ascii")
    argv = [exe, "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-ExecutionPolicy", "Bypass",
            "-EncodedCommand", enc]
    env = dict(os.environ)
    env["AT_TITLE"] = str(title or "")[:120]
    env["AT_TEXT"] = str(text or "")[:240]
    return argv, env


class Attention:
    def __init__(self, cfg: dict | None = None):
        c = dict(DEFAULTS)
        if isinstance(cfg, dict):
            for k, v in cfg.items():
                if k in DEFAULTS and v is not None:
                    c[k] = v
        try:
            c["done_min_seconds"] = max(0.0, float(c["done_min_seconds"]))
        except (TypeError, ValueError):
            c["done_min_seconds"] = float(DEFAULTS["done_min_seconds"])
        c["ntfy_topic"] = str(c["ntfy_topic"] or "").strip()
        c["ntfy_server"] = str(c["ntfy_server"] or DEFAULTS["ntfy_server"]).rstrip("/")
        self.cfg = c
        self.alerts: collections.deque = collections.deque(maxlen=KEEP)
        self._n = 0
        self._primed = False
        self._sess: dict[str, dict] = {}       # key -> {"needs": bool, "working": bool, "since": ms}
        self._plan: dict[str, str] = {}        # window kind -> last level
        self._q: queue.Queue = queue.Queue(maxsize=50)
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._warned: set[str] = set()

    # ---- views for the snapshot ------------------------------------------

    def config_view(self) -> dict:
        return {"sound": bool(self.cfg["sound"]), "toast": bool(self.cfg["toast"])}

    def recent(self) -> list[dict]:
        with self._lock:
            return [dict(a) for a in self.alerts]

    # ---- the transitions ---------------------------------------------------

    def _make(self, kind: str, key: str, session_id: str, title: str, text: str, now_ms: float) -> dict:
        self._n += 1
        a = {"id": f"a{self._n}", "kind": kind, "key": key, "sessionId": session_id,
             "title": title, "text": text, "ts": now_ms}
        with self._lock:
            self.alerts.append(a)
        return a

    def update(self, sessions: list[dict], windows: list[dict], now_ms: float) -> list[dict]:
        """sessions: [{key, sessionId, title, busy, needs}] for every LIVE session (needs is None or a dict).
        windows: the plan windows ([{kind, percentUsed}]). Returns the alerts this call created."""
        first = not self._primed
        self._primed = True
        out: list[dict] = []
        seen: set[str] = set()
        for it in sessions:
            key = str(it.get("key"))
            seen.add(key)
            needs = it.get("needs")
            has_needs = bool(needs)
            working = bool(it.get("busy")) or has_needs
            title = (it.get("title") or "A session")[:120]
            prev = self._sess.get(key)
            if prev is None:
                # first sight of this session: it sets the baseline, it never rings
                self._sess[key] = {"needs": has_needs, "working": working, "since": now_ms}
                continue
            if has_needs and not prev["needs"] and not first:
                out.append(self._make("needs", key, str(it.get("sessionId") or ""), title,
                                      str((needs or {}).get("text") or "Waiting for you"), now_ms))
            if working and not prev["working"]:
                prev["since"] = now_ms
            elif prev["working"] and not working and not first:
                worked = (now_ms - prev["since"]) / 1000.0
                if worked >= self.cfg["done_min_seconds"]:
                    out.append(self._make("done", key, str(it.get("sessionId") or ""), title,
                                          f"Finished. It worked for {_how_long(worked)}.", now_ms))
            prev["needs"], prev["working"] = has_needs, working
        for key in [k for k in self._sess if k not in seen]:
            self._sess.pop(key, None)
        # plan windows
        kinds = set()
        for w in windows or []:
            kind = str(w.get("kind") or "")
            try:
                pct = float(w.get("percentUsed"))
            except (TypeError, ValueError):
                continue
            kinds.add(kind)
            lvl = level_of(pct)
            old = self._plan.get(kind)
            self._plan[kind] = lvl
            if first:
                continue
            if _RANK[lvl] > _RANK.get(old or "ok", 0):
                name = f"{window_name(kind)} at {int(pct)}%"
                text = ("Almost used up. Plan around the reset." if lvl == "high"
                        else "Getting close. Slow down to make it last.")
                out.append(self._make("plan", kind, "", name, text, now_ms))
        for kind in [k for k in self._plan if k not in kinds]:
            self._plan.pop(kind, None)    # that window reset or went quiet: it can ring again later
        for a in out:
            self._dispatch(a)
        return out

    # ---- out of the app ----------------------------------------------------

    def _dispatch(self, alert: dict) -> None:
        if not (self.cfg["toast"] or self.cfg["ntfy_topic"]):
            return
        try:
            self._q.put_nowait(alert)
        except queue.Full:
            return
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._work, name="theater-alerts", daemon=True)
                self._thread.start()

    def _work(self):
        while True:
            try:
                a = self._q.get(timeout=30)
            except queue.Empty:
                return
            if self.cfg["toast"]:
                self._toast(a)
            if self.cfg["ntfy_topic"]:
                self._push(a)

    def _warn_once(self, what: str, exc) -> None:
        if what not in self._warned:
            self._warned.add(what)
            log.warning("alert %s failed: %s", what, exc)

    def _toast(self, a: dict) -> None:
        try:
            argv, env = toast_command(a["title"], a["text"])
            subprocess.run(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=WORKER_LIMIT,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception as exc:
            self._warn_once("toast", exc)

    def push_text(self, a: dict) -> str:
        """What goes to the phone. Generic unless ntfy_detail is on: no titles, paths or names."""
        if self.cfg["ntfy_detail"]:
            return f"{a['title']}: {a['text']}"[:400]
        if a["kind"] == "needs":
            return "A session needs you"
        if a["kind"] == "done":
            return "A session finished"
        return a["title"]    # "Weekly limit at 88%": no session names in it

    def _push(self, a: dict) -> None:
        topic = self.cfg["ntfy_topic"]
        server = self.cfg["ntfy_server"]
        try:
            if not TOPIC_RE.match(topic) or not server.lower().startswith(("http://", "https://")):
                raise ValueError("ntfy_topic or ntfy_server is not usable")
            req = urllib.request.Request(f"{server}/{topic}", data=self.push_text(a).encode("utf-8"), method="POST",
                                         headers={"Title": "Agent Theater", "Content-Type": "text/plain; charset=utf-8"})
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}) if server.startswith("http://127.") else
                                                 urllib.request.ProxyHandler())
            with opener.open(req, timeout=WORKER_LIMIT) as r:
                r.read(256)
        except Exception as exc:
            self._warn_once("push", exc)
