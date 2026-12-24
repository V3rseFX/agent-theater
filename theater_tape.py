# -*- coding: utf-8 -*-
"""The tape: a compact record of what every session and helper did, for the Space view.

The cards keep only the last 60 events per agent. The tape keeps hours of them for all agents, so the Space view can
draw who works where and rewind. Each event is also given a *place* (the project folder it touched) and, for file tools,
the *file* and whether it was read or edited. Actions live in memory only and are refilled from the transcripts at start.
Pictures are also saved to a small file: most were found by the folder watch, and no transcript mentions those.
A burst of numbered pictures (the frames of an animation) is a *stack*: every one of them carries its mark `g`, and a long
one is thinned out evenly, so one animation cannot push everything else off the wall.
"""
from __future__ import annotations

import collections
import hashlib
import json
import os
import re
import tempfile
import threading
import time

TAPE_CAP = 30000
TAPE_MEDIA_CAP = 3000
TAPE_MS = 8 * 3600 * 1000.0
STACK_GAP = 20000.0       # ms: numbered pictures this close together are one stack
STACK_KEEP = 120          # pictures kept of one stack
_NUMBERED = re.compile(r"^(.*?)\d+(\D*)$")

_QUOTED = re.compile(
    r'"((?:[A-Za-z]:|/[A-Za-z])[\\/][^"\n]+)"|\'((?:[A-Za-z]:|/[A-Za-z])[\\/][^\'\n]+)\'|'
    r'(?<![A-Za-z0-9_.:/\\\-$}])((?:[A-Za-z]:|/[A-Za-z])[\\/][^\s"\'`;|&<>()]+)')
_SKIP = ("\\windows\\", "\\program files", "\\programdata\\", "\\appdata\\", "\\node_modules\\", "\\$recycle.bin\\")
# waiting is not looping: these repeat on purpose
_WAITS = re.compile(r"\b(?:sleep|until|while|Start-Sleep|Wait-\w+|tail\s+-f)\b")
_WAIT_TOOLS = frozenset({"TaskOutput", "BashOutput", "Monitor", "ScheduleWakeup", "ToolSearch", "SendMessage", "Agent", "Task"})
_STOPPED = re.compile(r"^\s*(?:\[Tool call (?:skipped|not completed)|\[Request interrupted|The user doesn't want|User rejected)", re.I)
_EDITS = {"Write": "edit", "Edit": "edit", "MultiEdit": "edit", "NotebookEdit": "edit", "Read": "read"}


class Places:
    """Turns a path into the project folder it belongs to."""

    def __init__(self):
        self.home = os.path.expanduser("~")
        self.desktop = os.path.join(self.home, "Desktop")
        self.tmp = os.path.normcase(tempfile.gettempdir())
        self.cache: dict[str, tuple | None] = {}

    def of(self, path: str) -> dict | None:
        if not path or not re.match(r"^[A-Za-z]:[\\/]", path):
            return None
        d = os.path.normpath(path)
        key = os.path.normcase(d)
        if key not in self.cache:
            if len(self.cache) > 6000:
                self.cache.clear()
            try:
                hit = self._find(d)      # only folders that are really there: a made-up path in a command is not a place
                self.cache[key] = hit if hit and (os.path.isdir(hit[1]) or hit[0].startswith("Claude ")) else None
            except (OSError, ValueError):
                self.cache[key] = None
        hit = self.cache[key]
        return {"id": os.path.normcase(hit[1]), "name": hit[0], "path": hit[1]} if hit else None

    def _find(self, d: str):
        low = os.path.normcase(d) + "\\"
        claude = os.path.join(self.home, ".claude")
        if low.startswith(os.path.normcase(claude) + "\\"):
            return ("Claude memory", claude) if "\\memory\\" in low else ("Claude settings", claude + "\\settings")
        if low.startswith(self.tmp) or any(x in low for x in _SKIP):
            return None
        cur = d
        for _ in range(24):
            if os.path.exists(os.path.join(cur, ".git")):
                return self._inside(cur, d)
            up = os.path.dirname(cur)
            if up == cur or os.path.normcase(up) in (os.path.normcase(self.desktop), os.path.normcase(self.home)):
                break
            cur = up
        parts = d.split("\\")
        desk = self.desktop.split("\\")
        if os.path.normcase(d).startswith(os.path.normcase(self.desktop) + "\\"):
            return parts[len(desk)], "\\".join(parts[:len(desk) + 1])
        if low.startswith(os.path.normcase(self.home) + "\\") or len(parts) < 2 or not parts[1]:
            return None
        return parts[1], "\\".join(parts[:2])

    @staticmethod
    def _inside(root: str, d: str):
        """A big repo that holds many projects is split by project, so agents in different ones do not look related."""
        rel = [] if os.path.normcase(root) == os.path.normcase(d) else os.path.relpath(d, root).split("\\")
        if len(rel) >= 3 and rel[0].lower() == "projects" and rel[1].lower() in ("active", "completed", "ideas"):
            return rel[2], os.path.join(root, *rel[:3])
        if len(rel) >= 2 and rel[0].lower() == "skills":
            return "skill: " + rel[1], os.path.join(root, *rel[:2])
        return os.path.basename(root) or root, root


class Tape:
    def __init__(self, to_native, cd_re):
        self.to_native = to_native
        self.cd_re = cd_re
        self.places = Places()
        self.lock = threading.Lock()
        self.events: collections.deque = collections.deque(maxlen=TAPE_CAP)
        self.media: collections.deque = collections.deque(maxlen=TAPE_MEDIA_CAP)
        self.stacks: dict[tuple, dict] = {}        # (owner, folder, name without its number) -> the stack it is filling now
        self.kept: set[tuple] = set()              # (owner, picture key) that came back from the file
        self.changed = False
        self.owners: dict[str, dict] = {}
        self.open: dict[tuple, dict] = {}          # (owner, call id) -> its event, until the result comes
        self.ends: dict[str, list] = {}            # owner -> when it finished a turn (so silence after it is not trouble)
        self.used: dict[str, list] = {}            # owner -> [time, dollars so far] points
        self.runs: dict[str, list] = {}            # owner -> when it was given each job

    # -- what an action touched ----------------------------------------------
    def tag(self, name: str, inp: dict, cwd: str) -> dict:
        """{"place": {...}, "file": path, "act": "edit"|"read"} for a tool call; keys are left out when unknown."""
        out: dict = {}
        fp = inp.get("file_path") or inp.get("notebook_path")
        if isinstance(fp, str) and name in _EDITS:
            p = self.to_native(fp, cwd)
            if p:
                out["file"], out["act"] = p, _EDITS[name]
                pl = self.places.of(os.path.dirname(p))
                if pl:
                    out["place"] = pl
            return out
        cands: list[str] = []
        cmd = inp.get("command")
        if isinstance(cmd, str):
            cmd = cmd[:20000]
            m = self.cd_re.search(cmd)
            if m:
                cands.append(m.group(1).strip("\"'"))
            for i, m in enumerate(_QUOTED.finditer(cmd)):
                if i >= 12:
                    break
                cands.append(m.group(1) or m.group(2) or m.group(3))
        elif isinstance(inp.get("path"), str):
            cands.append(inp["path"])
        for c in cands:
            if "$" in c:
                c = c.split("$")[0].rstrip("\\/")
            p = self.to_native(c, cwd) if len(c) > 3 else None
            pl = self.places.of(p) if p else None
            if pl:
                out["place"] = pl
                break
        return out

    @staticmethod
    def sign(name: str, inp: dict) -> str:
        """The same call gives the same mark, so a repeat can be seen. Empty for calls that repeat on purpose."""
        cmd = inp.get("command")
        if name in _WAIT_TOOLS or (isinstance(cmd, str) and _WAITS.search(cmd)) or inp.get("action") in ("screenshot", "wait"):
            return ""
        return hashlib.md5((name + json.dumps(inp, sort_keys=True, default=str)).encode("utf-8", "replace")).hexdigest()[:10]

    def result(self, okey: str, call: str, ts: float, error: str | None) -> dict | None:
        """A call came back: note when, and what went wrong if it failed. A call the person stopped is no failure."""
        out: dict = {"c": call, "end": ts}
        if error is not None and not _STOPPED.search(error):
            text = re.sub(r"</?tool_use_error>", "", error)
            lines = [x.strip() for x in text.splitlines() if x.strip()]
            if len(lines) > 1 and re.match(r"^Exit code \d+$", lines[0]):
                lines = [x for x in lines[1:] if re.search(r"error|fail|not found|cannot|denied", x, re.I)][-1:] or lines[-1:]
            out["x"] = (lines[0] if lines else "It failed without saying why")[:200]
        with self.lock:
            e = self.open.pop((okey, call), None)
            if e is None:
                return None
            e.update({k: v for k, v in out.items() if k != "c"})
        return out

    def turn_end(self, okey: str, ts: float):
        if self._too_old(ts):
            return
        with self.lock:
            ends = self.ends.setdefault(okey, [])
            ends.append(ts)
            ends.sort()
            del ends[:-600]

    # -- recording --------------------------------------------------------------
    @staticmethod
    def _too_old(ts) -> bool:
        return not ts or ts < time.time() * 1000.0 - TAPE_MS

    def note_owner(self, okey: str, **meta):
        with self.lock:
            self.owners.setdefault(okey, {}).update(meta)

    def add_event(self, okey: str, ev: dict):
        if self._too_old(ev.get("ts")):
            return
        e = {"o": okey, "ts": ev["ts"], "kind": ev.get("kind"), "family": ev.get("family"), "tool": ev.get("tool"),
             "label": (ev.get("label") or "")[:140]}
        for k in ("place", "file", "act", "c", "k"):
            if ev.get(k):
                e[k] = ev[k]
        with self.lock:
            self.events.append(e)
            if e.get("c"):
                self.open[(okey, e["c"])] = e
                while len(self.open) > 4000:
                    del self.open[next(iter(self.open))]

    def add_media(self, okey: str, item: dict):
        if item.get("state") != "ready" or self._too_old(item.get("ts")):
            return
        with self.lock:
            if (okey, item.get("key")) in self.kept:
                return
            self.changed = True
            if not self._stack(okey, item):
                self.media.append((okey, dict(item)))

    def _stack(self, okey: str, item: dict) -> bool:
        """Mark a picture of a stack ("g" = which stack, "gn" = how many so far). True: enough of it is kept already."""
        m = _NUMBERED.match(item.get("name") or "")
        if not m or item.get("kind") != "image" or item.get("src") == "result":
            return False
        k = (okey, os.path.normcase(item.get("dir") or ""), m.group(1), m.group(2))
        st = self.stacks.get(k)
        if st is None or not -STACK_GAP < item["ts"] - st["last"] < STACK_GAP:
            if len(self.stacks) > 2000:
                self.stacks.clear()
            g = hashlib.md5("|".join(k[1:]).encode("utf-8", "replace")).hexdigest()[:8] + "-" + str(int(item["ts"]))
            st = self.stacks[k] = {"g": g, "n": 0, "kept": 0, "step": 1, "last": item["ts"]}
        st["last"] = max(st["last"], item["ts"])
        st["n"] += 1
        item["g"], item["gn"] = st["g"], st["n"]
        if (st["n"] - 1) % st["step"]:
            return True
        st["kept"] += 1
        if st["kept"] > STACK_KEEP:       # every second one goes, and from now on only half as many come in
            st["step"] *= 2
            mine = [x for x in self.media if x[0] == okey and x[1].get("g") == st["g"]]
            drop = {id(x) for x in mine[1::2]}
            self.media = collections.deque((x for x in self.media if id(x) not in drop), maxlen=TAPE_MEDIA_CAP)
            st["kept"] = len(mine) - len(drop) + 1
            return bool((st["n"] - 1) % st["step"])
        return False

    # -- the pictures, kept over a restart ----------------------------------------
    def save(self, path: str):
        with self.lock:
            if not self.changed:
                return
            self.changed = False
            media = list(self.media)
        media = [x for x in media if not self._too_old(x[1]["ts"]) and os.path.isfile(x[1]["path"])]
        used = {o for o, _ in media}
        with self.lock:
            owners = {o: dict(v) for o, v in self.owners.items() if o in used or any(u.startswith("h" + o[1:] + ":") for u in used)}
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".part", "w", encoding="utf-8") as f:
            json.dump({"owners": owners, "media": media}, f)
        os.replace(path + ".part", path)

    def load(self, path: str, live: dict[str, str]) -> list[str]:
        """Put saved pictures back; returns their paths. `live` = open sessions, owner -> conversation id. A saved owner
        whose window now holds another conversation gets a name of its own, so its pictures never land on a stranger."""
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            owners, media = d["owners"], d["media"]
        except (OSError, ValueError, KeyError, TypeError):
            return []
        def name(o):
            ses, _, hid = o[1:].partition(":")
            sid = (owners.get(o) or {}).get("sid") or ""
            if live.get("s" + ses, sid) == sid:
                return o
            return f"{o[0]}{ses}~{sid[:8]}" + (":" + hid if hid else "")
        back = [(name(o), it) for o, it in media if not self._too_old(it.get("ts")) and os.path.isfile(it.get("path") or "")]
        with self.lock:
            have = {(o, it.get("key")) for o, it in self.media}
            back = [x for x in back if (x[0], x[1].get("key")) not in have]
            for _o, it in back:
                it["id"] = "k" + hashlib.md5(f"{_o}|{it.get('key')}".encode("utf-8", "replace")).hexdigest()[:12]      # ids start over with the app: these must not meet new ones
            self.kept.update((o, it.get("key")) for o, it in back)
            self.media = collections.deque(sorted([*back, *self.media], key=lambda x: x[1]["ts"]), maxlen=TAPE_MEDIA_CAP)
            for o, v in owners.items():
                n = name(o)
                if n != o:
                    v["key"] = n[1:].partition(":")[0]
                    v.setdefault("end", None)
                self.owners.setdefault(n, v)
        return [it["path"] for _o, it in back]

    def forget(self, prefix_session: str, prefix_helper: str):
        """A cleared conversation: nothing of it stays."""
        def mine(o):
            return o == prefix_session or o.startswith(prefix_helper)
        with self.lock:
            self.events = collections.deque((e for e in self.events if not mine(e["o"])), maxlen=TAPE_CAP)
            self.media = collections.deque((x for x in self.media if not mine(x[0])), maxlen=TAPE_MEDIA_CAP)
            self.kept = {k for k in self.kept if not mine(k[0])}
            self.changed = True
            for o in [o for o in self.owners if mine(o)]:
                del self.owners[o]
            for d in (self.ends, self.used, self.runs):
                for o in [o for o in d if mine(o)]:
                    del d[o]
            for k in [k for k in self.open if mine(k[0])]:
                del self.open[k]

    def snapshot(self) -> dict:
        cut = time.time() * 1000.0 - TAPE_MS
        with self.lock:
            ev = [dict(e) for e in self.events if e["ts"] >= cut]
            md = [{"o": o, **it} for o, it in self.media if it["ts"] >= cut]
            owners = {k: dict(v) for k, v in self.owners.items()}
            ends = {k: [t for t in v if t >= cut] for k, v in self.ends.items()}
            runs = {k: list(v) for k, v in self.runs.items() if v}
            money = {}
            for k, v in self.used.items():
                i = next((i for i, p in enumerate(v) if p[0] >= cut), len(v))
                money[k] = v[max(0, i - 1):]        # one older point too: what it had used before
        used = {e["o"] for e in ev} | {m["o"] for m in md}
        ev.sort(key=lambda e: e["ts"])
        md.sort(key=lambda m: m["ts"])
        return {"now": time.time() * 1000.0, "owners": {k: v for k, v in owners.items() if k in used}, "events": ev, "media": md,
                "ends": ends, "used": money, "runs": runs}
