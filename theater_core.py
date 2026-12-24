# -*- coding: utf-8 -*-
"""Agent Theater engine.

Finds every open Claude Code session on this PC, tails its transcript (and the transcripts
of its helpers), turns them into a plain-words activity feed plus the MEDIA each agent
touches (pictures seen or made, video, audio), watches the folders those agents work in,
and publishes everything as a state snapshot plus a live message stream.

Pure standard library. Windows is the target; the process check falls back to os.kill
on other systems so the self-test can run anywhere.
"""
from __future__ import annotations

import base64
import collections
import datetime
import glob
import hashlib
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
from urllib.parse import quote, unquote, urlsplit

log = logging.getLogger("theater")

try:   # the History module is optional: without it the Theater just keeps no past
    from theater_history import History
except Exception:  # pragma: no cover
    History = None
import theater_attention
import theater_cost
import theater_handoff
import theater_tape
from theater_attention import level_of

APP_DIR = os.path.dirname(os.path.abspath(__file__))

# --------------------------------------------------------------------------- constants

IMG_EXT = ("png", "jpg", "jpeg", "webp", "gif", "bmp", "svg", "avif")
VID_EXT = ("mp4", "webm", "mov", "m4v", "mkv", "avi")
AUD_EXT = ("wav", "mp3", "ogg", "flac", "m4a", "aac", "opus")
KIND_OF = {}
for _kind, _exts in (("image", IMG_EXT), ("video", VID_EXT), ("audio", AUD_EXT)):
    for _e in _exts:
        KIND_OF[_e] = _kind
MEDIA_EXT = frozenset(KIND_OF)

EVENT_CAP = 60            # events kept per session / helper
MEDIA_CAP = 30            # media kept per session / helper
HOT_CAP_OWNER = 30        # hot dirs per session / helper
HOT_CAP_TOTAL = 300       # hot dirs overall
BUSY_WINDOW = 15.0        # transcript written within this many seconds = busy
ENDED_KEEP = 300.0        # keep an ended session card this long
FINISHED_SHOW = 600.0     # show a finished helper this long, then fold into a chip
HELPER_STUCK_SHOW = 2700.0     # one that is silent in the middle of its work stays in sight this long: it may be stuck
HELPER_ACTIVE_WINDOW = 900.0   # an unfinished helper with a jsonl older than this is stale
MADE_WINDOW = 900.0       # file mtime within this of the entry time counts as "made"
PENDING_TTL = 1200.0      # how long we wait for a mentioned-but-missing path to appear
LOCK_GRACE = 900.0        # a file a writer holds open is "rendering" for at most this long
TOOL_MAP_CAP = 400
PROBE_TIMEOUT = 8.0       # seconds ffprobe gets to say whether a video has an audio track
PROBE_CACHE_CAP = 4000
GONE_CHECK_EVERY = 8.0    # seconds between looks for media files that were deleted
THUMB_BOX = (288, 176)    # filmstrip thumbnails are made no bigger than this
THUMB_MIN_BYTES = 48 * 1024   # smaller pictures are sent as they are
THUMB_EXT = frozenset(("png", "jpg", "jpeg", "webp", "bmp", "gif"))
ASK_TOOLS = {"AskUserQuestion": "question", "ExitPlanMode": "plan"}
NEEDS_STALE = 6 * 3600.0      # a hook file or an unanswered question older than this is forgotten
HIST_EVERY = 60.0             # seconds between history saves of one live session
GC_EVERY = 6 * 3600.0         # cache clean-up interval while running
CACHE_CAP_BYTES = 300 * 1024 * 1024

try:  # PIL makes the small filmstrip pictures; without it the page just loads the originals
    from PIL import Image as _PILImage
    _PILImage.MAX_IMAGE_PIXELS = 200_000_000
except Exception:  # pragma: no cover
    _PILImage = None

# tools whose result text is file/page content, not something the agent touched
NO_SCAN_RESULT_TOOLS = frozenset({
    "Read", "Grep", "Glob", "WebFetch", "WebSearch", "TodoWrite", "ToolSearch",
    "AskUserQuestion", "Edit", "MultiEdit", "NotebookEdit", "Write",
})
# tool_use input keys that hold a file body: scanned only to learn folders, never emitted
BODY_KEYS = frozenset({"content", "new_string", "old_string", "new_source", "old_source", "text"})

CACHE_MEDIA_EXT = {"image/jpeg": "jpg", "image/jpg": "jpg", "image/png": "png",
                   "image/webp": "webp", "image/gif": "gif"}


# --------------------------------------------------------------------------- sound probe

def probe_has_audio(ffprobe: str | None, path: str, timeout: float = PROBE_TIMEOUT) -> bool | None:
    """True / False when ffprobe can read the file's streams, None when it cannot say
    (no ffprobe, unreadable file, timeout). Never raises."""
    if not ffprobe:
        return None
    try:
        r = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "a", "-show_entries", "stream=codec_type",
             "-of", "csv=p=0", path],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    return b"audio" in r.stdout


# --------------------------------------------------------------------------- config

def default_config() -> dict:
    return {
        "port": 8765,
        "claude_home": os.path.join(os.path.expanduser("~"), ".claude"),
        "extra_watch_dirs": [],
        "backfill_bytes": 3 * 1024 * 1024,
        "poll_seconds": 2.0,
    }


def load_config(path: str | None = None, overrides: dict | None = None) -> dict:
    cfg = default_config()
    path = path or os.path.join(APP_DIR, "config.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            user = json.load(f)
        if isinstance(user, dict):
            for k, v in user.items():
                if v is not None and not k.startswith("_"):
                    cfg[k] = v
    except FileNotFoundError:
        pass
    except Exception as exc:  # bad json: keep defaults, say so in the log
        log.warning("config.json ignored: %s", exc)
    for k, v in (overrides or {}).items():
        if v is not None:
            cfg[k] = v
    cfg["claude_home"] = os.path.expandvars(os.path.expanduser(str(cfg["claude_home"])))
    dirs = cfg.get("extra_watch_dirs") or []
    if isinstance(dirs, str):
        dirs = [dirs]
    cfg["extra_watch_dirs"] = [os.path.expandvars(os.path.expanduser(str(d))) for d in dirs if d]
    try:
        cfg["port"] = int(cfg.get("port", 8765))
    except (TypeError, ValueError):
        cfg["port"] = 8765
    return cfg


# --------------------------------------------------------------------------- small helpers

def now_ms() -> float:
    return time.time() * 1000.0


def parse_ts(s) -> float | None:
    if not s or not isinstance(s, str):
        return None
    try:
        return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() * 1000.0
    except Exception:
        return None


def ext_of(path: str) -> str:
    return os.path.splitext(path)[1].lower().lstrip(".")


def norm_key(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _basename(p) -> str:
    s = str(p or "").replace("\\", "/").rstrip("/")
    return s.rsplit("/", 1)[-1] or s


def _one_line(s, n: int) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()[:n]


def is_excluded_path(path: str) -> bool:
    parts = re.split(r"[\\/]+", path.lower())
    return "node_modules" in parts or ".git" in parts


# --------------------------------------------------------------------------- process liveness

_k32 = None
if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.GetExitCodeProcess.restype = wintypes.BOOL
    _k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _k32.GetProcessTimes.restype = wintypes.BOOL
    _k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    _k32.CloseHandle.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CreateFileW.restype = wintypes.HANDLE
    _k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                 wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    _INVALID_HANDLE = ctypes.c_void_p(-1).value


def file_open_for_write_elsewhere(path: str) -> bool:
    """True while another process still has `path` open for writing.

    Many tools (ffmpeg's mp4 muxer among them) keep a render at a few bytes until the very end, so
    "the size stopped changing" is not proof that it is finished. Opening the file with a share mode
    that refuses writers fails with a sharing violation exactly while a writer exists. The handle is
    held for microseconds and only ever asks to read."""
    if _k32 is None:
        return False
    h = _k32.CreateFileW(path, 0x80000000, 0x1, None, 3, 0x80, None)   # GENERIC_READ, SHARE_READ, OPEN_EXISTING
    if h is None or h == _INVALID_HANDLE:
        return ctypes.get_last_error() == 32   # ERROR_SHARING_VIOLATION
    _k32.CloseHandle(h)
    return False


def pid_alive(pid, proc_start=None) -> bool:
    """True when the process exists AND (if given) was created at `proc_start`
    (a FILETIME from the session file). The creation check stops a stale session
    file from matching an unrelated process that reused the PID after a crash or reboot."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if _k32 is None:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    h = _k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ctypes.get_last_error() == 5  # access denied: it exists, we just can't ask
    try:
        code = wintypes.DWORD()
        if not _k32.GetExitCodeProcess(h, ctypes.byref(code)) or code.value != 259:
            return False
        if proc_start:
            try:
                want = int(proc_start)
            except (TypeError, ValueError):
                want = 0
            if want:
                c, e, k, u = (wintypes.FILETIME() for _ in range(4))
                if _k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)):
                    created = (c.dwHighDateTime << 32) | c.dwLowDateTime
                    if abs(created - want) > 20_000_000:  # 2 s in 100 ns units
                        return False
        return True
    finally:
        _k32.CloseHandle(h)


# --------------------------------------------------------------------------- tool labels

def _server_name(raw: str) -> str:
    s = raw[7:] if raw.startswith("plugin_") else raw
    half = len(s) // 2
    if len(s) > 2 and len(s) % 2 == 1 and s[half] == "_" and s[:half] == s[half + 1:]:
        s = s[:half]
    return s


def tool_label(name: str, inp: dict) -> tuple[str, str]:
    """(plain-words label, icon family) for one tool call."""
    n = name or ""
    get = inp.get if isinstance(inp, dict) else (lambda k, d=None: d)
    if n in ("Bash", "PowerShell"):
        d = get("description")
        label = d.strip() if isinstance(d, str) and d.strip() else _one_line(get("command", ""), 80)
        return (label or n), "terminal"
    if n == "Monitor":
        d = get("description")
        return (d.strip() if isinstance(d, str) and d.strip() else "Watching a background process"), "terminal"
    if n == "Read":
        fp = get("file_path") or ""
        fam = "image" if ext_of(str(fp)) in MEDIA_EXT else "file"
        return f"Reading {_basename(fp)}", fam
    if n == "Write":
        return f"Writing {_basename(get('file_path'))}", "file"
    if n in ("Edit", "MultiEdit", "NotebookEdit"):
        return f"Editing {_basename(get('file_path') or get('notebook_path'))}", "file"
    if n in ("Agent", "Task"):
        return f"Started helper: {_one_line(get('description') or get('subagent_type') or '', 90)}", "helper"
    if n == "Grep":
        return f"Searching for {_one_line(get('pattern'), 70)}", "search"
    if n == "Glob":
        return f"Searching for {_one_line(get('pattern'), 70)}", "search"
    if n == "WebSearch":
        return f"Searching the web: {_one_line(get('query'), 90)}", "web"
    if n == "WebFetch":
        url = str(get("url") or "")
        try:
            dom = urlsplit(url).netloc or url
        except ValueError:
            dom = url
        return f"Reading {dom[:80]}", "web"
    if n == "Skill":
        return f"Running /{get('skill') or ''}", "skill"
    if n == "SendUserFile":
        files = get("files") or []
        first = files[0] if isinstance(files, list) and files else ""
        return f"Sending {_basename(first)} to you", "image" if ext_of(str(first)) in MEDIA_EXT else "file"
    if n == "SendMessage":
        return f"Messaging a helper: {_one_line(get('summary') or get('message') or '', 80)}", "helper"
    if n == "TodoWrite":
        return "Updating the plan", "other"
    if n == "ToolSearch":
        return "Loading tools", "other"
    if n == "AskUserQuestion":
        return "Asking you a question", "other"
    if n == "TaskStop":
        return "Stopping a background task", "terminal"
    if n.startswith("mcp__"):
        parts = n.split("__")
        server = _server_name(parts[1]) if len(parts) > 1 else "mcp"
        tool = "__".join(parts[2:]) if len(parts) > 2 else (parts[1] if len(parts) > 1 else n)
        low = (server + " " + tool).lower()
        if any(w in low for w in ("screenshot", "image", "generate", "render", "comfy")):
            fam = "image"
        elif any(w in low for w in ("chrome", "playwright", "browser", "navigate", "web")):
            fam = "web"
        else:
            fam = "mcp"
        return f"{server}: {tool}", fam
    return f"Using {n}" if n else "Working", "other"


def tool_detail(name: str, inp: dict) -> str:
    """Longer text for a tooltip."""
    if not isinstance(inp, dict):
        return ""
    for key in ("command", "file_path", "pattern", "query", "url", "prompt", "skill", "description"):
        v = inp.get(key)
        if isinstance(v, str) and v.strip():
            return _one_line(v, 300)
    return ""


# --------------------------------------------------------------------------- media path finder

_EXT_ALT = "|".join(sorted(MEDIA_EXT, key=len, reverse=True))
EXT_RE = re.compile(r"\.(?:%s)(?![A-Za-z0-9_\-]|\.[A-Za-z0-9])" % _EXT_ALT, re.I)
DRIVE_RE = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/]")
GITBASH_RE = re.compile(r"(?<![A-Za-z0-9_.:/\\\-])/[A-Za-z]/(?=[^\s/])")
DELIMS = frozenset(" \t\r\n\"'`<>|*?,;=()[]{}")
_BAD_CHARS = frozenset('*?<>|"\n\r\t\0${}')
_DRIVE_ABS = re.compile(r"^[A-Za-z]:[\\/]")
_GITBASH = re.compile(r"^/([A-Za-z])(?:/(.*))?$", re.S)
_MNT = re.compile(r"^/mnt/([A-Za-z])(?:/(.*))?$", re.S)
CD_RE = re.compile(
    r"(?:^|[;&|\n(])\s*(?:cd|pushd|chdir|Set-Location|sl|Push-Location)\s+(?:/[dD]\s+)?"
    r"(?:-(?:Path|LiteralPath)\s+)?(\"[^\"\n]*\"|'[^'\n]*'|[^\s;&|)]+)", re.I)


def to_native(c: str, base: str) -> str | None:
    """Turn a path-looking string into a normalized native Windows path, or None."""
    c = (c or "").strip()
    if not c:
        return None
    if c[:8].lower() == "file:///":
        c = unquote(c[8:])
    elif c[:7].lower() == "file://":
        return None
    if c.startswith("\\\\") or c.startswith("//"):
        return None  # UNC / protocol-relative: never touch the network
    if "%" in c:
        c2 = os.path.expandvars(c)
        if "%" in c2:
            return None
        c = c2
    m = _MNT.match(c) or _GITBASH.match(c)
    if m:
        c = "%s:/%s" % (m.group(1).upper(), m.group(2) or "")
    elif c.startswith("/tmp/") or c == "/tmp":
        c = os.path.join(tempfile.gettempdir(), c[5:])
    if c.startswith("~"):
        c = os.path.expanduser(c)
    if _DRIVE_ABS.match(c):
        p = c
    elif c[:1] in ("/", "\\"):
        drive = os.path.splitdrive(base)[0] if base else ""
        if not drive:
            return None
        p = drive + c
    elif re.match(r"^[A-Za-z]:", c):
        return None
    else:
        if not base:
            return None
        p = os.path.join(base, c)
    return os.path.normpath(p)


def _parse_cds(text: str, base: str):
    out = []
    cur = base
    for m in CD_RE.finditer(text):
        tgt = m.group(1).strip().strip("\"'")
        if not tgt or tgt in ("-", "~") or "$" in tgt:
            continue
        nb = to_native(tgt, cur)
        if nb:
            cur = nb
            out.append((m.end(), nb))
    return out


def _base_at(cds, pos: int, base: str) -> str:
    cur = base
    for end, b in cds:
        if end <= pos:
            cur = b
        else:
            break
    return cur


def _cand_ok(c: str) -> bool:
    if len(c) < 3 or len(c) > 520:
        return False
    for ch in c:
        if ch in _BAD_CHARS:
            return False
    if "://" in c and not c[:7].lower() == "file://":
        return False
    return True


def find_media_paths(text: str, base: str, is_cmd: bool = False, limit: int = 60):
    """Find media file paths mentioned in `text`.

    Returns (hits, dirs). hits = [(native_path, exists)], text order, deduplicated.
    dirs = folders worth watching that came from glob patterns like  out/*.png  or  cd targets.
    Relative paths resolve against `base`, or against the target of a preceding
    `cd X &&` (also pushd / Set-Location) when `is_cmd`.
    """
    hits: list[tuple[str, bool]] = []
    dirs: list[str] = []
    if not text:
        return hits, dirs
    seen: set[str] = set()
    cds = _parse_cds(text, base) if is_cmd else []
    for _end, d in cds:
        if d not in dirs:
            dirs.append(d)
    for m in EXT_RE.finditer(text):
        if len(hits) >= limit:
            break
        s0, e0 = m.start(), m.end()
        win = max(0, s0 - 420)
        nl = text.rfind("\n", win, s0)
        ls = nl + 1 if nl >= 0 else win
        cur_base = _base_at(cds, s0, base) if cds else base
        cands: list[tuple[str, str]] = []
        # A: quoted
        q = max(text.rfind('"', ls, s0), text.rfind("'", ls, s0), text.rfind("`", ls, s0))
        if q >= 0 and text[e0:e0 + 1] == text[q] and text[q] not in text[q + 1:s0]:
            cands.append((text[q + 1:e0], "A"))
        # B: anchored on a drive letter or a git-bash /c/ prefix (may contain spaces; must exist)
        seg = text[ls:e0]
        sb = -1
        for dm in DRIVE_RE.finditer(seg):
            sb = max(sb, dm.start())
        for gm in GITBASH_RE.finditer(seg):
            sb = max(sb, gm.start())
        if sb >= 0:
            cb = seg[sb:]
            if not any(ch in cb for ch in "\"'`<>|*?\n"):
                cands.append((cb, "B"))
        # C: plain walk back to a delimiter
        i = s0
        while i > ls and text[i - 1] not in DELIMS:
            i -= 1
        cands.append((text[i:e0], "C"))
        # glob like  out/*.png : remember the folder, no media
        if i > ls and text[i - 1] in "*?":
            k = i - 1
            while k > ls and text[k - 1] not in DELIMS and text[k - 1] not in "*?":
                k -= 1
            prefix = text[k:i - 1]
            cut = max(prefix.rfind("/"), prefix.rfind("\\"))
            if cut > 0:
                g = to_native(prefix[:cut], cur_base)
                if g and g not in dirs:
                    dirs.append(g)
        chosen = None
        fallback = None
        tried = set()
        for c, kind in cands:
            if c in tried or not _cand_ok(c):
                continue
            tried.add(c)
            p = to_native(c, cur_base)
            if not p:
                continue
            leaf = os.path.basename(p)
            dot = leaf.rfind(".")
            if dot <= 0 or not leaf[:dot].strip(". "):
                continue  # ".png" alone is an extension list or a glob, not a file
            try:
                ex = os.path.isfile(p)
            except (OSError, ValueError):
                ex = False
            if ex:
                chosen = (p, True)
                break
            if fallback is None and kind in ("A", "C"):
                fallback = (p, False)
        res = chosen or fallback
        if res:
            k = os.path.normcase(res[0])
            if k not in seen:
                seen.add(k)
                hits.append(res)
    return hits, dirs


# --------------------------------------------------------------------------- tailing

class Tail:
    """Reads a JSONL file that another process appends to, line by line."""

    def __init__(self, path: str):
        self.path = path
        self.pos: int | None = None
        self.buf = b""
        self.mtime = 0.0
        self.size = 0

    def poll(self, backfill: int, chunk: int = 8 * 1024 * 1024):
        st = os.stat(self.path)
        self.mtime = st.st_mtime
        size = st.st_size
        self.size = size
        first = False
        drop_first = False
        if self.pos is None or size < self.pos:
            first = True
            start = max(0, size - backfill) if backfill else 0
            want = size - start
            drop_first = start > 0
            self.buf = b""
        else:
            if size == self.pos:
                return [], False
            start = self.pos
            want = min(size - self.pos, chunk)
        with open(self.path, "rb") as f:
            f.seek(start)
            data = f.read(want)
        self.pos = start + len(data)
        if drop_first:
            i = data.find(b"\n")
            data = data[i + 1:] if i >= 0 else b""
        data = self.buf + data
        parts = data.split(b"\n")
        self.buf = parts.pop()
        return parts, first


# --------------------------------------------------------------------------- owners

class Owner:
    """Common state of a session, a helper, or the Studio lane."""

    def __init__(self, okey: str, kind: str):
        self.okey = okey
        self.kind = kind
        self.events = collections.deque(maxlen=EVENT_CAP)
        self.media: list[dict] = []
        self.media_by_id: dict[str, dict] = {}
        self.media_keys: dict[str, str] = {}
        self.tools: collections.OrderedDict[str, dict] = collections.OrderedDict()
        self.hot: collections.OrderedDict[str, float] = collections.OrderedDict()
        self.pending: collections.OrderedDict[str, dict] = collections.OrderedDict()
        self.tail: Tail | None = None
        self.cwd = ""
        self.cwd_norm: str | None = None
        self.last_event_ms = 0.0
        self.turn_open = False     # in the middle of its work: silence now is worth a look
        self.last_write = 0.0  # transcript mtime, seconds


class Session(Owner):
    def __init__(self, pid: int):
        super().__init__(f"s{pid}", "session")
        self.pid = pid
        self.key = str(pid)
        self.session_id = ""
        self.name = ""
        self.ai_title = ""
        self.custom_title = ""
        self.user_name = ""      # a name set by hand (sessions json nameSource != "derived")
        self.last_prompt = ""
        self.status_json = "idle"
        self.status_at = 0.0     # when Claude Code last changed the status (ms)
        self.idle_since: float | None = None   # when the session last stopped working (ms); None while it works
        self.updated_at = 0.0
        self.started_at = 0.0
        self.proc_start = None
        self.alive = True
        self.ended_at: float | None = None
        self.transcript: str | None = None
        self.helpers: dict[str, Helper] = {}
        self.finished_ids: set[str] = set()
        self.busy = False
        self.sig = None
        self.announced = False
        self.custom_mtime: float | None = None
        self.next_resolve = 0.0
        self.tx_ctx: dict | None = None   # last main-thread reply's input tokens + model, from the transcript
        self.usage: dict | None = None    # what the card shows: context fill + cost (see Engine._refresh_usage)
        self.turned_at = 0.0              # when Claude Code last changed that status (0: it did not say)
        self.waited = None                # its last "waiting" as (start, end), once it is over: the person answered
        self.waiting_for = ""             # the sessions json's waitingFor ("permission prompt", ...)
        self.asks: collections.OrderedDict[str, dict] = collections.OrderedDict()   # unanswered AskUserQuestion / ExitPlanMode
        self.needs: dict | None = None    # {"kind", "text", "since"} while the session waits for the person
        self.conv_started = False         # a /clear started a new conversation in this window
        self.conv_start = 0.0             # ms: events and media older than this belong to an earlier conversation
        self.last_model = ""              # the last model seen in this window (survives /clear)
        self.cost_noted: float | None = None
        self.hist_at = 0.0

    @property
    def title(self) -> str:
        return (self.user_name or self.custom_title or self.ai_title or self.last_prompt
                or ("New conversation" if self.conv_started else self.name))

    @property
    def session_dir(self) -> str | None:
        return os.path.join(os.path.dirname(self.transcript), self.session_id) if self.transcript else None


class Helper(Owner):
    def __init__(self, parent: Session, hid: str, path: str):
        super().__init__(f"h{parent.pid}:{hid}", "helper")
        self.parent = parent
        self.hid = hid
        self.path = path
        self.meta_path = path[:-len(".jsonl")] + ".meta.json"
        self.meta_mtime: float | None = None
        self.description = ""
        self.agent_type = ""
        self.model = ""
        self.depth = 1
        self.parent_id = ""
        self.finished = False
        self.active = True
        self.first_prompt = ""
        self.sig = None
        self.is_new = True

    @property
    def busy(self) -> bool:
        return (time.time() - self.last_write) < BUSY_WINDOW


class Studio(Owner):
    def __init__(self, dirs):
        super().__init__("studio", "studio")
        self.dirs = list(dirs)
        self.session_id = "studio"
        self.key = "studio"


class Track:
    __slots__ = ("size", "mtime_ns", "stable", "gid", "state", "kind", "rendering", "born")

    def __init__(self, size, mtime_ns, kind):
        self.size = size
        self.mtime_ns = mtime_ns
        self.stable = 0
        self.gid = ""
        self.state = "quiet"   # quiet (old) | unstable (new or changing) | ready (emitted)
        self.kind = kind
        self.rendering = False
        self.born = 0.0        # ms epoch when this version of the file was first seen


class DirState:
    __slots__ = ("path", "norm", "owners", "files", "scanned", "base_ts", "skip_until", "missing", "extra")

    def __init__(self, path: str, norm: str, base_ts: float, extra: bool = False):
        self.path = path
        self.norm = norm
        self.owners: dict[str, float] = {}
        self.files: dict[str, Track] = {}
        self.scanned = False
        self.base_ts = base_ts
        self.skip_until = 0.0
        self.missing = 0
        self.extra = extra


# --------------------------------------------------------------------------- the engine

class Engine:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.home = cfg["claude_home"]
        self.cache_dir = cfg.get("cache_dir") or os.path.join(APP_DIR, "cache")
        os.makedirs(self.cache_dir, exist_ok=True)
        self.cache_norm = norm_key(self.cache_dir)
        # the theater's own scratch folder: pictures of this window must not take over a stage
        self.own_tmp_norm = norm_key(os.path.join(APP_DIR, ".tmp")) + os.sep
        self.backfill = int(cfg.get("backfill_bytes") or 3 * 1024 * 1024)
        self.poll = max(0.1, float(cfg.get("poll_seconds") or 2.0))
        self.lock = threading.RLock()
        self.sessions: dict[int, Session] = {}
        self.owners: dict[str, Owner] = {}
        self.dirs: dict[str, DirState] = {}
        self.registry: collections.OrderedDict[str, str] = collections.OrderedDict()
        self.extra_dirs = [d for d in cfg.get("extra_watch_dirs", []) if os.path.isdir(d)]
        self.studio = Studio(self.extra_dirs) if self.extra_dirs else None
        if self.studio:
            self.owners[self.studio.okey] = self.studio
        self.seq = 0
        self._n = 0
        self.subs: set[queue.Queue] = set()
        self.ready = False
        self.start_ts = time.time()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.sse_count = 0
        self.sse_last = time.time()
        self._extra_scan_at = 0.0
        # usage: per-session files the agent-theater-usage mod writes, plus the model catalog's windows
        self.usage_dir = os.path.join(self.home, "agent-theater", "usage")
        self.usage_files: dict[str, tuple[float, dict]] = {}   # path -> (mtime, last good record)
        self.usage_gc_at = 0.0
        self.model_windows: dict[str, int] = {}
        self.catalog_at = 0.0
        self.plan: dict | None = None
        self.plan_key = ""
        self.thumb_dir = os.path.join(self.cache_dir, "thumbs")
        self._thumb_gate = threading.BoundedSemaphore(3)
        self._gone_at = 0.0
        # sound: does a video have an audio track? asked of ffprobe once per file version, on its own thread
        self.ffprobe = cfg.get("ffprobe") or shutil.which("ffprobe")
        self.audio_cache: collections.OrderedDict[tuple, bool | None] = collections.OrderedDict()
        self._probe_pending: set[tuple] = set()
        self._probe_q: queue.Queue = queue.Queue()
        self._probe_thread: threading.Thread | None = None
        # attention: what needs the person, and the alerts for it
        self.attention_dir = os.path.join(self.home, "agent-theater", "attention")
        self.hook_cache: dict[str, tuple[float, dict | None]] = {}
        self.attention = theater_attention.Attention(cfg.get("alerts") if isinstance(cfg.get("alerts"), dict) else None)
        # history: the past, kept on disk. Any failure in it is logged once and never reaches a tick or a request.
        self.history = None
        self._hist_warned: set[str] = set()
        if History is not None:
            try:
                self.history = History(os.path.join(self.home, "agent-theater", "history"),
                                       int(cfg.get("history_days") or 30))
            except Exception as exc:
                log.warning("history is off: %s", exc)
        self.cache_cap = int(float(cfg.get("cache_max_mb") or 300) * 1024 * 1024)
        self._gc_at = time.time()
        self._hist_flush_at = 0.0
        # the tape: hours of actions with the project each one touched, for the Space view
        self.tape = theater_tape.Tape(to_native, CD_RE)
        self.wall_file = cfg.get("wall_file", os.path.join(self.home, "agent-theater", "wall.json"))   # its pictures, kept over a restart
        self.wall_loaded = False
        self._ledger = theater_cost.Ledger(parse_ts)
        self._tape_jobs: queue.Queue = queue.Queue()
        self._tape_thread: threading.Thread | None = None

    # ---- lifecycle -------------------------------------------------------

    def start(self):
        self._gc_cache()
        if self.studio:
            self._studio_backfill()
        self._thread = threading.Thread(target=self._run, name="theater-engine", daemon=True)
        self._thread.start()
        threading.Thread(target=self._ledger_run, name="theater-ledger", daemon=True).start()

    def stop(self):
        self._stop.set()
        self._probe_q.put(None)
        if self._thread:
            self._thread.join(timeout=3)
        self._save_wall()
        if self.history is not None and hasattr(self.history, "flush"):
            self._hist("flush")

    def _save_wall(self):
        if self.wall_file and self.wall_loaded:
            try:
                self.tape_owners()
                self.tape.save(self.wall_file)
            except Exception:
                log.exception("could not save the picture wall")

    def _load_wall(self):
        """Once, after the first look at the open sessions, so a picture goes back to the right one."""
        self.wall_loaded = True
        if self.wall_file:
            try:
                for path in self.tape.load(self.wall_file, {s.okey: s.session_id for s in self.sessions.values()}):
                    self.register(path)
            except Exception:
                log.exception("could not read the picture wall")

    def _run(self):
        while not self._stop.is_set():
            t0 = time.time()
            try:
                self.tick()
            except Exception:
                log.exception("tick failed")
            if not self.wall_loaded:
                self._load_wall()
            self.ready = True
            self._stop.wait(max(0.05, self.poll - (time.time() - t0)))

    # ---- ids / registry / publishing ------------------------------------

    def _nid(self, prefix: str = "e") -> str:
        self._n += 1
        return f"{prefix}{self._n}"

    def register(self, path: str):
        k = norm_key(path)
        with self.lock:
            self.registry.pop(k, None)
            self.registry[k] = path
            while len(self.registry) > 60000:
                self.registry.popitem(last=False)

    def registered_path(self, path: str) -> str | None:
        """The registered real path for `path`, or None."""
        if not path:
            return None
        try:
            k = norm_key(path)
        except (ValueError, OSError):
            return None
        with self.lock:
            return self.registry.get(k)

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=4000)
        with self.lock:
            self.subs.add(q)
        return q

    def unsubscribe(self, q) -> None:
        with self.lock:
            self.subs.discard(q)

    def client_connected(self):
        with self.lock:
            self.sse_count += 1

    def client_gone(self):
        with self.lock:
            self.sse_count = max(0, self.sse_count - 1)
            self.sse_last = time.time()

    def _pub(self, typ: str, owner: Owner, data: dict):
        if owner.kind == "helper":
            s = owner.parent
            msg = {"type": typ, "sessionId": s.session_id, "key": s.key, "helperId": owner.hid, "data": data}
        elif owner.kind == "studio":
            msg = {"type": typ, "sessionId": "studio", "key": "studio", "data": data}
        else:
            msg = {"type": typ, "sessionId": owner.session_id, "key": owner.key, "data": data}
        self._broadcast(msg)

    def _broadcast(self, msg: dict):
        with self.lock:
            self.seq += 1
            msg["seq"] = self.seq
            payload = json.dumps(msg, separators=(",", ":"), ensure_ascii=False)
            dead = []
            for q in self.subs:
                try:
                    q.put_nowait(payload)
                except queue.Full:
                    dead.append(q)
            for q in dead:  # a client that cannot keep up is cut loose; it reconnects and resyncs
                self.subs.discard(q)
                try:
                    q.put_nowait("__drop__")
                except queue.Full:
                    pass

    # ---- snapshot --------------------------------------------------------

    def _helper_dict(self, h: Helper, full: bool = True) -> dict:
        d = {
            "id": h.hid, "description": h.description, "agentType": h.agent_type, "model": h.model,
            "finished": h.finished, "active": h.active, "depth": h.depth, "parentId": h.parent_id,
            "lastActivity": self._helper_last(h), "full": full,
        }
        if full:
            d["events"] = list(h.events)
            d["media"] = list(h.media)
        return d

    def _helper_last(self, h: Helper) -> float:
        return max(h.last_event_ms, h.last_write * 1000.0)

    def _session_last(self, s: Session) -> float:
        return max(s.last_event_ms, s.last_write * 1000.0, s.updated_at)

    def _session_meta(self, s: Session) -> dict:
        needs = s.needs if s.alive else None
        status = "ended" if not s.alive else ("waiting" if needs else ("busy" if s.busy else "idle"))
        return {
            "key": s.key, "sessionId": s.session_id, "pid": s.pid, "name": s.name, "title": s.title,
            "cwd": s.cwd, "status": status, "busy": bool(s.busy and s.alive and not needs), "alive": s.alive,
            "startedAt": s.started_at, "lastActivity": self._session_last(s), "endedAt": s.ended_at,
            "finishedHelpers": len(s.finished_ids), "usage": s.usage, "needs": dict(needs) if needs else None,
            "idleSince": s.idle_since if (s.alive and not s.busy and not needs) else None,
        }

    def _session_dict(self, s: Session) -> dict:
        d = self._session_meta(s)
        d["events"] = list(s.events)
        d["media"] = list(s.media)
        d["helpers"] = [self._helper_dict(h) for h in s.helpers.values()]
        return d

    # ---- history (every call is guarded: a history error never reaches a tick or a request) ----

    def _hist(self, name: str, *args, **kw):
        h = self.history
        if h is None:
            return None
        try:
            return getattr(h, name)(*args, **kw)
        except Exception as exc:
            if name not in self._hist_warned:
                self._hist_warned.add(name)
                log.warning("history.%s failed (logged once): %s", name, exc)
            return None

    def _hist_record(self, s: Session, final: bool = False) -> bool:
        """Save this session's conversation. Only what belongs to the CURRENT conversation goes in (a /clear empties
        the card after saving the older conversation; the conv_start filter is a second guard)."""
        if self.history is None or not s.session_id:
            return False
        with self.lock:
            d = self._session_dict(s)
        c0 = s.conv_start
        d["events"] = [e for e in d["events"] if e.get("ts", 0) >= c0]
        d["media"] = [m for m in d["media"] if m.get("ts", 0) >= c0]
        if not d["events"]:
            return False
        self._hist("record", d, final=final)
        return True

    def _history_tick(self, now: float, force: bool = False):
        if self.history is None:
            return
        for s in list(self.sessions.values()):
            if s.alive and s.session_id and (force or now - s.hist_at >= HIST_EVERY):
                s.hist_at = now
                self._hist_record(s)
        if hasattr(self.history, "flush") and now - self._hist_flush_at >= HIST_EVERY:
            self._hist_flush_at = now    # an extra of the real History: writes the spend file when it changed
            self._hist("flush")

    def history_flush(self):
        """Save every live session now (the self-test uses this; a tick does it every 60 s)."""
        self._history_tick(time.time(), force=True)

    def history_list(self, q: str = "", day: str = "", limit: int = 200) -> dict:
        r = self._hist("list", q, day, limit)
        return r if isinstance(r, dict) else {"days": [], "total": 0}

    def history_item(self, rid: str):
        r = self._hist("get", rid)
        return r if isinstance(r, dict) else None

    def history_allows(self, path: str) -> bool:
        return bool(self._hist("allows", path))

    def snapshot(self) -> dict:
        with self.lock:
            sessions = [self._session_dict(s) for s in sorted(self.sessions.values(), key=lambda x: x.started_at)]
            studio = None
            if self.studio:
                studio = {"enabled": True, "dirs": list(self.studio.dirs), "media": list(self.studio.media),
                          "lastActivity": max([m.get("ts", 0) for m in self.studio.media] or [0])}
            return {"serverNow": now_ms(), "seq": self.seq, "ready": self.ready, "sessions": sessions,
                    "studio": studio or {"enabled": False, "dirs": [], "media": []},
                    "plan": self.plan, "alerts": self.attention.recent(),
                    "alertConfig": self.attention.config_view(), "spend": self._spend(),
                    "config": {"extraDirs": list(self.extra_dirs), "pollSeconds": self.poll}}

    def _spend(self):
        r = self._hist("spend_today")
        return r if isinstance(r, dict) else None

    # ---- the tick --------------------------------------------------------

    def tick(self):
        now = time.time()
        self._scan_sessions(now)
        for s in list(self.sessions.values()):
            if not s.alive:
                continue
            try:
                self._tick_session(s, now)
            except Exception:
                log.exception("session %s failed", s.pid)
        for o in list(self.owners.values()):
            if o.pending:
                self._resolve_pending(o, now)
        self._watch_dirs(now)
        self._housekeeping(now)
        self._drop_gone(now)
        try:
            self._refresh_usage(now)
        except Exception:
            log.exception("usage refresh failed")
        self._refresh_status(now)
        try:
            self._attention_tick(now)
        except Exception:
            log.exception("attention failed")
        try:
            self._history_tick(now)
            if now - self._gc_at >= GC_EVERY:
                self._gc_cache()
        except Exception:
            log.exception("history or clean-up failed")

    def _attention_tick(self, now: float):
        items = [{"key": s.key, "sessionId": s.session_id, "title": s.title, "busy": s.busy, "needs": s.needs}
                 for s in list(self.sessions.values()) if s.alive]
        windows = (self.plan or {}).get("windows") or []
        for a in self.attention.update(items, windows, now * 1000.0):
            self._broadcast({"type": "alert", "data": a})

    # ---- sessions --------------------------------------------------------

    def _scan_sessions(self, now: float):
        sdir = os.path.join(self.home, "sessions")
        seen: set[int] = set()
        try:
            entries = list(os.scandir(sdir))
        except OSError:
            entries = []
        for e in entries:
            if not e.name.endswith(".json"):
                continue
            try:
                with open(e.path, "r", encoding="utf-8") as f:
                    d = json.load(f)
            except (OSError, ValueError):
                s = None
                try:
                    pid = int(e.name[:-5])
                    s = self.sessions.get(pid)
                except ValueError:
                    pass
                if s is not None and s.alive:
                    seen.add(s.pid)  # half-written file: keep what we have
                continue
            if not isinstance(d, dict):
                continue
            try:
                pid = int(d.get("pid"))
            except (TypeError, ValueError):
                continue
            sid = d.get("sessionId")
            if not sid:
                continue
            if not pid_alive(pid, d.get("procStart")):
                continue
            seen.add(pid)
            s = self.sessions.get(pid)
            if s is not None and not s.alive:
                self._drop_session(s)  # the PID was reused by a new session while the old card lingered
                s = None
            if s is None:
                if (d.get("entrypoint") or "cli") != "cli":
                    # A headless SDK run (e.g. `claude -p` spawned by another tool) that keeps no transcript has
                    # nothing to show, and a group of them would be a wall of empty cards. Show it once it has one.
                    probe = Session(pid)
                    probe.session_id = sid
                    probe.cwd = d.get("cwd") or ""
                    if not self._find_transcript(probe):
                        continue
                s = Session(pid)
                s.proc_start = d.get("procStart")
                s.started_at = float(d.get("startedAt") or now_ms())
                s.session_id = sid
                s.cwd = d.get("cwd") or ""
                with self.lock:
                    self.sessions[pid] = s
                    self.owners[s.okey] = s
                if s.cwd:
                    s.cwd_norm = norm_key(s.cwd)
                    self._add_hot(s, s.cwd, now, self.ready)
            elif s.session_id != sid:
                self._new_conversation(s, sid, now)
            s.name = d.get("name") or s.name or f"session-{pid}"
            src = d.get("nameSource")
            s.user_name = (d.get("name") or "").strip() if src and src != "derived" else ""
            was, s.status_json = (s.status_json, s.turned_at), d.get("status") or "idle"
            s.waiting_for = str(d.get("waitingFor") or "").strip()
            try:
                s.updated_at = float(d.get("updatedAt") or s.updated_at)
                s.status_at = float(d.get("statusUpdatedAt") or s.updated_at or 0.0)
                s.turned_at = float(d.get("statusUpdatedAt") or 0.0)
            except (TypeError, ValueError):
                pass
            if was[0] == "waiting" and s.status_json != "waiting" and was[1] and s.turned_at:
                s.waited = (was[1], s.turned_at)
            if d.get("cwd") and d["cwd"] != s.cwd:
                s.cwd = d["cwd"]
                s.cwd_norm = norm_key(s.cwd)
                self._add_hot(s, s.cwd, now, True)
        for pid, s in list(self.sessions.items()):
            if s.alive and pid not in seen:
                self._end_session(s, now)

    def _new_conversation(self, s: Session, sid: str, now: float):
        self._hist_record(s, final=True)   # the old conversation is saved while its helpers and events are still here
        s.conv_started = True
        s.conv_start = now * 1000.0
        self.tape.forget(s.okey, f"h{s.pid}:")
        s.asks.clear()
        s.needs = None
        s.cost_noted = None
        for h in list(s.helpers.values()):
            self._release_owner(h)
        with self.lock:
            s.helpers.clear()
            s.finished_ids.clear()
            # the card starts clean: the old feed, subtitle and pictures were just saved to History above
            s.events.clear()
            s.media.clear()
            s.media_by_id.clear()
            s.media_keys.clear()
        # folders the old conversation worked in stop feeding this card; the window's own folder stays watched
        for norm in list(s.hot):
            if norm != s.cwd_norm:
                s.hot.pop(norm, None)
                self._unref(norm, s)
        s.session_id = sid
        s.transcript = None
        s.tail = None
        s.ai_title = ""
        s.custom_title = ""
        s.custom_mtime = None
        s.last_prompt = ""
        s.tx_ctx = None
        s.tools.clear()
        s.pending.clear()
        s.announced = False  # re-send the full card so clients drop the old helpers
        self._add_event(s, s, {"kind": "system", "tool": "", "family": "other", "ts": now * 1000.0,
                               "label": "New conversation started in this window"}, True)

    def _end_session(self, s: Session, now: float):
        self._hist_record(s, final=True)
        s.alive = False
        s.busy = False
        s.needs = None
        s.ended_at = now * 1000.0
        self._pub("session_end", s, {"endedAt": s.ended_at, "name": s.name})
        self._pub("session", s, self._session_meta(s))

    def _drop_session(self, s: Session):
        for h in list(s.helpers.values()):
            self._release_owner(h)
        self._release_owner(s)
        with self.lock:
            self.sessions.pop(s.pid, None)
        self._pub("session_drop", s, {})

    def _release_owner(self, o: Owner):
        for norm in list(o.hot):
            self._unref(norm, o)
        o.hot.clear()
        with self.lock:
            self.owners.pop(o.okey, None)

    def _tick_session(self, s: Session, now: float):
        if s.transcript is None or not os.path.isfile(s.transcript):
            if now >= s.next_resolve:
                s.next_resolve = now + 2.0
                p = self._find_transcript(s)
                if p:
                    s.transcript = p
                    s.tail = Tail(p)
        if s.tail is not None:
            try:
                lines, first = s.tail.poll(self.backfill)
            except OSError:
                lines, first = [], False
            s.last_write = s.tail.mtime
            for raw in lines:
                try:
                    self._process_line(s, s, raw, not first)
                except Exception:
                    log.exception("bad line in session %s", s.pid)
            self._read_custom_title(s)
            self._scan_helpers(s, now)
            for h in list(s.helpers.values()):
                self._tick_helper(s, h, now)
        if not s.announced:
            try:
                self._restore_media(s)
            except Exception:
                log.exception("could not bring back saved media for session %s", s.pid)
            s.announced = True
            self._pub("session", s, dict(self._session_dict(s), full=True))

    def _restore_media(self, s: Session):
        """After a restart the transcript tail brings back only what it mentions, and files the folder watch found
        (rendered clips, mostly) are not found again. History kept them: put back the ones whose file is still there."""
        if self.history is None or not s.session_id:
            return
        rec = self.history_item(s.session_id)
        saved = (rec or {}).get("media") or []
        if not saved:
            return
        with self.lock:
            have = set(s.media_keys) | {m.get("key") for m in s.media}
            add = []
            for m in saved:
                if not isinstance(m, dict) or not m.get("path") or not m.get("key") or m["key"] in have:
                    continue
                if m.get("state") not in (None, "ready") or not os.path.isfile(m["path"]):
                    continue
                item = dict(m)
                item["id"] = self._nid("w" if item.get("src") == "watch" else "m")
                item["state"] = "ready"
                have.add(item["key"])
                add.append(item)
            if not add:
                return
            merged = sorted(list(s.media) + add, key=lambda x: x.get("ts") or 0)[-MEDIA_CAP:]
            s.media[:] = merged
            s.media_by_id.clear()
            s.media_keys.clear()
            for it in merged:
                s.media_by_id[it["id"]] = it
                s.media_keys[it["key"]] = it["id"]
        for it in add:
            if it["id"] in s.media_by_id:
                self.register(it["path"])

    def _find_transcript(self, s: Session) -> str | None:
        proj = os.path.join(self.home, "projects")
        sid = s.session_id
        if s.cwd:
            p = os.path.join(proj, re.sub(r"[^A-Za-z0-9]", "-", s.cwd), sid + ".jsonl")
            if os.path.isfile(p):
                return p
        try:
            for e in os.scandir(proj):
                if e.is_dir():
                    p = os.path.join(e.path, sid + ".jsonl")
                    if os.path.isfile(p):
                        return p
        except OSError:
            pass
        return None

    def _read_custom_title(self, s: Session):
        sd = s.session_dir
        if not sd:
            return
        p = os.path.join(sd, "custom-title.json")
        try:
            mt = os.stat(p).st_mtime
        except OSError:
            return
        if s.custom_mtime == mt:
            return
        s.custom_mtime = mt
        try:
            with open(p, "r", encoding="utf-8") as f:
                t = json.load(f).get("customTitle")
            if isinstance(t, str):
                s.custom_title = t.strip()
        except (OSError, ValueError, AttributeError):
            pass

    # ---- helpers ---------------------------------------------------------

    def _read_meta(self, h: Helper | None, meta_path: str) -> dict | None:
        try:
            mt = os.stat(meta_path).st_mtime
        except OSError:
            return {} if h is None else None
        if h is not None and h.meta_mtime == mt:
            return None  # unchanged
        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                d = json.load(f)
            if h is not None:
                h.meta_mtime = mt
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {} if h is None else None

    def _scan_helpers(self, s: Session, now: float):
        sd = s.session_dir
        if not sd:
            return
        sub = os.path.join(sd, "subagents")
        try:
            entries = list(os.scandir(sub))
        except OSError:
            return
        for e in entries:
            n = e.name
            if not (n.startswith("agent-") and n.endswith(".jsonl")):
                continue
            hid = n[6:-6]
            try:
                mtime = e.stat().st_mtime
            except OSError:
                continue
            age = now - mtime
            h = s.helpers.get(hid)
            if hid in s.finished_ids:
                if age < 30 and h is None:
                    s.finished_ids.discard(hid)  # woke up again
                else:
                    continue
            if h is None:
                meta = self._read_meta(None, e.path[:-len(".jsonl")] + ".meta.json") or {}
                fin = bool(meta.get("finished")) or bool(meta.get("stoppedByUser"))
                if age > (HELPER_ACTIVE_WINDOW if fin or mtime * 1000.0 < (s.started_at or 0) else HELPER_STUCK_SHOW):
                    with self.lock:
                        s.finished_ids.add(hid)
                    if age * 1000.0 < theater_tape.TAPE_MS:
                        self._tape_old_helper(s, hid, e.path)
                    continue
                if fin and age > FINISHED_SHOW:
                    with self.lock:
                        s.finished_ids.add(hid)
                    self._tape_old_helper(s, hid, e.path)
                    continue
                h = Helper(s, hid, e.path)
                h.tail = Tail(e.path)
                h.last_write = mtime
                self._apply_meta(h, meta)
                with self.lock:
                    s.helpers[hid] = h
                    self.owners[h.okey] = h
            else:
                h.last_write = max(h.last_write, mtime)

    def _apply_meta(self, h: Helper, meta: dict):
        h.description = str(meta.get("description") or h.description or "")
        h.agent_type = str(meta.get("agentType") or h.agent_type or "")
        h.model = str(meta.get("model") or h.model or "")
        try:
            h.depth = int(meta.get("spawnDepth") or h.depth or 1)
        except (TypeError, ValueError):
            pass
        h.parent_id = str(meta.get("parentAgentId") or h.parent_id or "")
        h.finished = bool(meta.get("finished")) or bool(meta.get("stoppedByUser"))

    def _tick_helper(self, s: Session, h: Helper, now: float):
        created = h.is_new
        h.is_new = False
        meta = self._read_meta(h, h.meta_path)
        if meta is not None:
            self._apply_meta(h, meta)
        if h.tail is not None:
            try:
                lines, first = h.tail.poll(self.backfill)
            except OSError:
                lines, first = [], False
            h.last_write = h.tail.mtime
            for raw in lines:
                try:
                    self._process_line(s, h, raw, not first)
                except Exception:
                    log.exception("bad line in helper %s", h.hid)
        age = now - h.last_write
        # a helper from before this window was started again cannot still be at work
        stuck = h.turn_open and h.last_write * 1000.0 > (s.started_at or 0)
        h.active = (not h.finished) and age < (HELPER_STUCK_SHOW if stuck else HELPER_ACTIVE_WINDOW)
        if not h.description:
            h.description = h.first_prompt or f"helper {h.hid[:6]}"
        sig = (h.description, h.model, h.finished, h.active, h.agent_type, h.depth)
        if created and s.announced:
            self._pub("helper", h, self._helper_dict(h, True))
            h.sig = sig
        elif sig != h.sig:
            h.sig = sig
            if s.announced:
                self._pub("helper", h, self._helper_dict(h, False))
        # fold old finished/stale helpers into the chip
        if (h.finished or not h.active) and age > FINISHED_SHOW:
            with self.lock:
                s.finished_ids.add(h.hid)
                s.helpers.pop(h.hid, None)
            self._release_owner(h)
            self._pub("helper", h, {"id": h.hid, "removed": True})

    # ---- housekeeping / status ------------------------------------------

    def _housekeeping(self, now: float):
        for s in list(self.sessions.values()):
            if not s.alive and s.ended_at and now * 1000.0 - s.ended_at > ENDED_KEEP * 1000.0:
                self._drop_session(s)
        for norm, ds in list(self.dirs.items()):
            if not ds.owners:
                self.dirs.pop(norm, None)

    def _refresh_status(self, now: float):
        for s in list(self.sessions.values()):
            if s.alive:
                s.busy = (s.status_json == "busy") or (now - s.last_write < BUSY_WINDOW)
                try:
                    s.needs = self._compute_needs(s, now)
                except Exception:
                    log.exception("needs check failed for session %s", s.pid)
                    s.needs = None
                if s.busy or s.needs:   # a session waiting for you is not idle
                    s.idle_since = None
                elif s.idle_since is None:
                    # the later of "Claude Code said idle" and "the transcript went quiet"
                    s.idle_since = min(now * 1000.0, max(s.status_at, s.last_write * 1000.0)) or now * 1000.0
            sig = (s.session_id, s.name, s.title, s.alive, s.busy, s.cwd, len(s.finished_ids),
                   json.dumps(s.usage, sort_keys=True) if s.usage else "",
                   (s.needs["kind"], s.needs["text"]) if s.needs else None)
            if sig != s.sig:
                first = s.sig is None
                s.sig = sig
                if not first and s.announced:
                    self._pub("session", s, self._session_meta(s))

    # ---- needs you: the session is stuck until the person answers -------------

    def _compute_needs(self, s: Session, now: float) -> dict | None:
        """{"kind", "text", "since"} or None. First hit wins: the sessions json, an unanswered question or plan in
        the transcript, then the file the attention hook wrote."""
        now_ms_ = now * 1000.0
        if s.status_json == "waiting":
            wf = s.waiting_for
            kind = "permission" if wf.lower() in ("permission prompt", "sandbox request") else "input"
            return {"kind": kind, "text": _one_line("Waiting for you: " + wf if wf else "Waiting for you", 200),
                    "since": s.status_at or now_ms_}
        if s.asks:
            a = max(s.asks.values(), key=lambda x: x["ts"])
            if now_ms_ - a["ts"] < NEEDS_STALE * 1000.0:
                return {"kind": a["kind"], "text": a["text"], "since": a["ts"]}
        rec = self._read_hook(s)
        if rec:
            since = rec["since"]
            # Claude Code says it moved on: answered. A helper's prompt leaves no line in the main transcript, so this is
            # the only sign. The note is written 6 s after its prompt, so a quick answer comes before the note: then the note
            # belongs to the wait that began about 6 s earlier, and not to a new prompt.
            quick = s.waited and 0.0 <= since - s.waited[0] <= 9000.0
            answered = s.status_json != "waiting" and (s.turned_at > since or quick)
            if (not answered and now_ms_ - since < NEEDS_STALE * 1000.0
                    and not s.last_event_ms > since + 500.0          # the transcript moved on: it was answered
                    and not (s.status_json == "idle" and now_ms_ - since > 5000.0)):
                return {"kind": rec["kind"], "text": rec["text"], "since": since}
        return None

    def _read_hook(self, s: Session) -> dict | None:
        if not s.session_id:
            return None
        path = os.path.join(self.attention_dir, s.session_id + ".json")
        try:
            mt = os.stat(path).st_mtime
        except OSError:
            self.hook_cache.pop(path, None)
            return None
        old = self.hook_cache.get(path)
        if old and old[0] == mt:
            return old[1]
        rec = None
        try:
            with open(path, "r", encoding="utf-8") as f:
                d = json.load(f)
            if (isinstance(d, dict) and d.get("kind") in ("permission", "question", "plan", "input")
                    and isinstance(d.get("since"), (int, float))):
                rec = {"kind": d["kind"], "text": _one_line(d.get("text") or "Waiting for you", 200), "since": float(d["since"])}
        except (OSError, ValueError):
            return old[1] if old else None   # mid-write: keep what we had
        self.hook_cache[path] = (mt, rec)
        return rec

    # ---- usage: context fill, cost, plan limits -------------------------

    def _load_catalog(self, now: float):
        """Context window per model id, from Claude Code's cached model catalog."""
        self.catalog_at = now
        wins: dict[str, int] = {}
        for p in glob.glob(os.path.join(self.home, "cache", "model-catalog", "*.json")):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    d = json.load(f)
                for m in (((d.get("catalog") or {}).get("config") or {}).get("models") or []):
                    mid, rt = m.get("id"), (m.get("runtime") or {})
                    if isinstance(mid, str) and isinstance(rt.get("max_input_tokens"), int):
                        wins[mid] = max(wins.get(mid, 0), rt["max_input_tokens"])
            except (OSError, ValueError, AttributeError):
                continue
        if wins:
            self.model_windows = wins

    def _model_window(self, model: str, now: float) -> int:
        if now - self.catalog_at > 600:
            self._load_catalog(now)
        base = model.split("[")[0]
        if base in self.model_windows:
            return self.model_windows[base]
        for mid in sorted(self.model_windows, key=len, reverse=True):   # dated ids: claude-x-5-5-2026...
            if base.startswith(mid):
                return self.model_windows[mid]
        return 1_000_000 if "[1m]" in model else 200_000

    def _read_usage_files(self, now: float) -> dict[str, dict]:
        """sessionId -> the newest good record the mod wrote. A half-written file keeps the last good one."""
        seen = set()
        try:
            entries = list(os.scandir(self.usage_dir))
        except OSError:
            entries = []
        for de in entries:
            if not de.name.endswith(".json"):
                continue
            try:
                mt = de.stat().st_mtime
            except OSError:
                continue
            seen.add(de.path)
            old = self.usage_files.get(de.path)
            if old and old[0] == mt:
                continue
            try:
                with open(de.path, "r", encoding="utf-8") as f:
                    rec = json.loads(f.read())
                if isinstance(rec, dict) and isinstance(rec.get("sessionId"), str):
                    self.usage_files[de.path] = (mt, rec)
            except (OSError, ValueError):
                pass   # mid-write; try again next tick
            if now - mt > 7 * 86400 and now - self.usage_gc_at > 3600:
                live = {s.session_id for s in self.sessions.values() if s.alive}
                rec = (self.usage_files.get(de.path) or (0, {}))[1]
                if rec.get("sessionId") not in live:
                    try:
                        os.remove(de.path)
                    except OSError:
                        pass
        if now - self.usage_gc_at > 3600:
            self.usage_gc_at = now
        for p in [p for p in self.usage_files if p not in seen]:
            self.usage_files.pop(p, None)
        out: dict[str, dict] = {}
        for _mt, rec in self.usage_files.values():
            sid = rec["sessionId"]
            if sid not in out or (rec.get("updatedAt") or 0) > (out[sid].get("updatedAt") or 0):
                out[sid] = rec
        return out

    def _refresh_usage(self, now: float):
        recs = self._read_usage_files(now)
        for s in self.sessions.values():
            rec = recs.get(s.session_id) if s.session_id else None
            ctx = (rec or {}).get("context") or {}
            tx = s.tx_ctx
            tokens = ctx.get("tokens") if isinstance(ctx.get("tokens"), (int, float)) else (tx["tokens"] if tx else None)
            window = ctx.get("window") if isinstance(ctx.get("window"), (int, float)) and ctx.get("window") else None
            if window is None and tx:
                window = self._model_window(tx["model"], now)
            cost = (rec or {}).get("cost") or {}
            cost_usd = round(float(cost["usd"]), 2) if isinstance(cost.get("usd"), (int, float)) else None
            if tokens is None or not window:
                # a new conversation with no reply yet: a quiet, empty reading, never null
                u = {"tokens": 0, "window": self._model_window(s.last_model, now) if s.last_model else None,
                     "percent": 0, "costUsd": cost_usd, "model": "", "source": "new", "level": "ok"}
            else:
                pct = ctx.get("percent") if isinstance(ctx.get("percent"), (int, float)) and isinstance(ctx.get("tokens"), (int, float)) \
                    else round(tokens * 100.0 / window)
                pct = max(0, min(100, int(round(pct))))
                u = {"tokens": int(tokens), "window": int(window), "percent": pct, "costUsd": cost_usd,
                     "model": tx["model"] if tx else None, "source": "live" if rec else "transcript",
                     "level": level_of(pct)}
            s.usage = u
            if cost_usd is not None and cost_usd != s.cost_noted and s.session_id:
                s.cost_noted = cost_usd
                self._hist("note_cost", s.session_id, cost_usd)
        # plan limits are account-wide: per window kind, the freshest reading from any session wins
        # (a reply may report only one window, so one session's file can lack the other)
        best: dict[str, tuple[float, dict]] = {}
        for rec in recs.values():
            at = rec.get("updatedAt") or 0
            for w in rec.get("rateLimits") or []:
                if isinstance(w, dict) and isinstance(w.get("kind"), str) and isinstance(w.get("percentUsed"), (int, float)):
                    resets = parse_ts(w.get("resetsAt"))
                    if resets and resets < now * 1000.0:
                        continue   # that window has already reset; its old percentage no longer holds
                    if w["kind"] not in best or at > best[w["kind"]][0]:
                        best[w["kind"]] = (at, w)
        plan = None
        if best:
            plan = {"windows": [{"kind": k, "percentUsed": w["percentUsed"], "resetsAt": w.get("resetsAt"),
                                 "level": level_of(w["percentUsed"])} for k, (_at, w) in sorted(best.items())],
                    "updatedAt": max(at for at, _w in best.values())}
        key = json.dumps(plan, sort_keys=True) if plan else ""
        if key != self.plan_key:
            self.plan_key = key
            self.plan = plan
            self._broadcast({"type": "plan", "sessionId": "plan", "key": "plan", "data": plan})

    # ---- transcript lines ------------------------------------------------

    def _process_line(self, s: Session, o: Owner, raw: bytes, live: bool):
        raw = raw.strip()
        if not raw:
            return
        if raw.startswith(b'{"type":"') and not raw.startswith((b'{"type":"ai-title"', b'{"type":"user"', b'{"type":"assistant"')):
            return  # api-request, mode, attachment bookkeeping...: not part of the story
        try:
            d = json.loads(raw)
        except ValueError:
            return
        if not isinstance(d, dict):
            return
        t = d.get("type")
        if t == "ai-title":
            if o is s and isinstance(d.get("aiTitle"), str):
                s.ai_title = d["aiTitle"].strip()
            return
        if t not in ("assistant", "user"):
            return
        msg = d.get("message")
        if not isinstance(msg, dict):
            return
        content = msg.get("content")
        ts = parse_ts(d.get("timestamp")) or now_ms()
        cwd = d.get("cwd") or o.cwd or s.cwd or ""
        if d.get("cwd"):
            if d["cwd"] != o.cwd:
                o.cwd = d["cwd"]
                if o is s and not s.cwd:
                    s.cwd = o.cwd
                    s.cwd_norm = norm_key(o.cwd)
            self._touch_dir(o, o.cwd, ts / 1000.0, live)
        if ts > o.last_event_ms:
            o.last_event_ms = ts
        if t == "assistant" and o is s and not d.get("isSidechain"):
            u = msg.get("usage")
            mdl = str(msg.get("model") or "")
            if mdl and not mdl.startswith("<"):
                s.last_model = mdl
            if isinstance(u, dict) and mdl and not mdl.startswith("<"):
                try:
                    tok = sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
                except (TypeError, ValueError):
                    tok = 0
                if tok > 0 and (s.tx_ctx is None or ts >= s.tx_ctx["ts"]):
                    s.tx_ctx = {"tokens": tok, "model": mdl, "ts": ts}
        over = (t == "assistant" and self._turn_over(msg)) or (
            t == "user" and b"[Request interrupted by user" in raw[:4000])
        if not d.get("isMeta"):
            o.turn_open = not over
        if over:
            self.tape.turn_end(o.okey, ts)
            if live:
                self._pub("turn", o, {"end": ts})
        if t == "assistant":
            if isinstance(content, str):
                self._add_say(s, o, content, ts, live)
            elif isinstance(content, list):
                for b in content:
                    if not isinstance(b, dict):
                        continue
                    bt = b.get("type")
                    if bt == "text":
                        self._add_say(s, o, b.get("text") or "", ts, live)
                    elif bt == "tool_use":
                        self._on_tool_use(s, o, b, ts, cwd, live)
            return
        if d.get("isMeta"):
            return
        if isinstance(content, str):
            self._add_prompt(s, o, content, ts, live)
        elif isinstance(content, list):
            has_result = any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content)
            for b in content:
                if not isinstance(b, dict):
                    continue
                bt = b.get("type")
                if bt == "tool_result":
                    self._on_tool_result(s, o, b, ts, cwd, live)
                elif bt == "text" and not has_result:
                    self._add_prompt(s, o, b.get("text") or "", ts, live)

    def _add_event(self, s: Session, o: Owner, ev: dict, live: bool, tag: dict | None = None):
        ev["id"] = self._nid("e")
        with self.lock:
            o.events.append(ev)
        tagged = {**ev, **tag} if tag else ev
        self.tape.add_event(o.okey, tagged)
        if live:
            self._pub("event", o, tagged)

    # ---- the tape (Space view) ----------------------------------------------

    def _ledger_run(self):
        """What each agent has used. Its own thread: the first read goes through every open transcript.
        It also saves the wall's pictures once a minute."""
        saved = time.time()
        while not self._stop.wait(3.0 if not self._ledger.meters else 5.0 if self.subs else 20.0):
            try:
                with self.lock:
                    todo = [(s.pid, s.transcript) for s in self.sessions.values() if s.alive and s.transcript]
                for okey, points in self._ledger.sweep(todo, lambda: self._stop.wait(0.02)).items():
                    with self.tape.lock:
                        self.tape.used[okey] = [list(p) for p in points]
                        self.tape.runs[okey] = runs = self._ledger.runs.get(okey) or []
                    pid, _, hid = okey[1:].partition(":")
                    s = self.sessions.get(int(pid))
                    if s is None or not (points or runs):
                        continue
                    msg = {"type": "used", "sessionId": s.session_id, "key": s.key, "data": {"p": points[-1] if points else None, "run": runs[-1] if runs else None}}
                    if hid:
                        msg["helperId"] = hid
                    self._broadcast(msg)
            except Exception:
                log.exception("ledger failed")
            if time.time() - saved > 60.0:
                saved = time.time()
                self._save_wall()

    def _tape_result(self, okey: str, b: dict, ts: float) -> dict | None:
        c = b.get("content")
        err = None
        if b.get("is_error"):
            err = c if isinstance(c, str) else "\n".join(str(x.get("text") or "") for x in c or [] if isinstance(x, dict))
        return self.tape.result(okey, str(b.get("tool_use_id") or "")[-14:], ts, err)

    @staticmethod
    def _turn_over(msg: dict) -> bool:
        return msg.get("stop_reason") not in (None, "tool_use", "pause_turn")

    def _tape_tag(self, name: str, inp: dict, cwd: str) -> dict:
        try:
            return {"k": self.tape.sign(name, inp), **self.tape.tag(name, inp, cwd)}
        except Exception as exc:   # a strange path must never cost the event itself
            log.debug("tape tag failed: %s", exc)
            return {}

    def tape_owners(self):
        with self.lock:
            for s in self.sessions.values():
                self.tape.note_owner(s.okey, key=s.key, sid=s.session_id, title=s.title, start=s.started_at,
                                     end=s.ended_at, model=(s.usage or {}).get("model") or "")
                for h in s.helpers.values():
                    self.tape.note_owner(h.okey, key=s.key, sid=s.session_id, hid=h.hid, title=h.description or h.first_prompt or "helper",
                                         model=h.model, role=h.agent_type, parentId=h.parent_id, end=self._helper_last(h) if h.finished else None)

    def tape_snapshot(self) -> dict:
        self.tape_owners()
        return self.tape.snapshot()

    def _handoff_path(self, okey: str) -> str | None:
        """The transcript of one agent on the map ("s<pid>" or "h<pid>:<id>"); only agents of a session shown here."""
        m = re.fullmatch(r"s(\d+)|h(\d+):([A-Za-z0-9_-]+)", okey or "")
        if not m:
            return None
        with self.lock:
            s = self.sessions.get(int(m[1] or m[2]))
            if s is None or m[1]:
                return s.transcript if s else None
            h = s.helpers.get(m[3])
            sd = s.session_dir
        return h.path if h else os.path.join(sd, "subagents", f"agent-{m[3]}.jsonl") if sd else None

    def handoff(self, okey: str) -> dict | None:
        p = self._handoff_path(okey)
        try:
            return theater_handoff.read(p, parse_ts) if p else None
        except OSError:
            return None

    def _tape_old_helper(self, s: Session, hid: str, path: str):
        """A helper that finished before the app started: it gets no card, but the rewind should know it."""
        self._tape_jobs.put((s.pid, s.session_id, hid, path))
        if self._tape_thread is None or not self._tape_thread.is_alive():
            self._tape_thread = threading.Thread(target=self._tape_run, name="tape-backfill", daemon=True)
            self._tape_thread.start()

    def _tape_run(self):
        while not self._stop.is_set():
            try:
                pid, sid, hid, path = self._tape_jobs.get(timeout=5)
            except queue.Empty:
                return
            try:
                self._tape_read(pid, sid, hid, path)
            except Exception as exc:
                log.info("tape: could not read helper %s: %s", hid, exc)

    def _tape_read(self, pid: int, sid: str, hid: str, path: str):
        s = self.sessions.get(pid)
        meta = self._read_meta(None, path[:-len(".jsonl")] + ".meta.json") or {}
        okey = f"h{pid}:{hid}"
        with open(path, "rb") as f:
            size = os.fstat(f.fileno()).st_size
            if size > 4 * 1024 * 1024:
                f.seek(size - 4 * 1024 * 1024)
                f.readline()
            lines = f.read().split(b"\n")
        last = 0.0
        for raw in lines:
            if b'"tool_use"' not in raw and b'"tool_result"' not in raw and b'"end_turn"' not in raw:
                continue
            try:
                d = json.loads(raw)
                ts = parse_ts(d.get("timestamp"))
                content = (d.get("message") or {}).get("content")
            except (ValueError, AttributeError):
                continue
            if s is None or s.session_id != sid:
                return   # the window was cleared or closed meanwhile
            if ts and d.get("type") == "assistant" and self._turn_over(d["message"]):
                self.tape.turn_end(okey, ts)
            for b in content if isinstance(content, list) else []:
                if isinstance(b, dict) and b.get("type") == "tool_result" and ts:
                    self._tape_result(okey, b, ts)
                if not isinstance(b, dict) or b.get("type") != "tool_use" or not ts:
                    continue
                inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                label, fam = tool_label(b.get("name") or "", inp)
                self.tape.add_event(okey, {"kind": "tool", "tool": b.get("name") or "", "family": fam, "ts": ts, "label": label,
                                           "c": str(b.get("id") or "")[-14:], **self._tape_tag(b.get("name") or "", inp, d.get("cwd") or "")})
                last = max(last, ts)
        if last:
            self.tape.note_owner(okey, key=str(pid), sid=sid, hid=hid, title=str(meta.get("description") or "helper"),
                                 model=str(meta.get("model") or ""), parentId=str(meta.get("parentAgentId") or ""), role=str(meta.get("agentType") or ""), end=last)

    def _add_say(self, s, o, text: str, ts: float, live: bool):
        text = re.sub(r"\s+", " ", (text or "").replace("**", "").replace("`", "")).strip()
        text = re.sub(r"^[#>\-\*\s]+", "", text)
        if not text:
            return
        self._add_event(s, o, {"kind": "say", "tool": "", "family": "say", "ts": ts, "label": text[:220]}, live)

    def _add_prompt(self, s, o, text: str, ts: float, live: bool):
        text = (text or "").strip()
        if not text or text.startswith("<"):
            return
        text = re.sub(r"\s+", " ", text)
        if o is s:
            s.last_prompt = text[:80]
            s.asks.clear()    # a new prompt means any question still open was dismissed
        elif isinstance(o, Helper) and not o.first_prompt:
            o.first_prompt = text[:70]
        self._add_event(s, o, {"kind": "prompt", "tool": "", "family": "prompt", "ts": ts, "label": text[:160]}, live)

    def _on_tool_use(self, s: Session, o: Owner, b: dict, ts: float, cwd: str, live: bool):
        name = b.get("name") or ""
        inp = b.get("input") if isinstance(b.get("input"), dict) else {}
        label, fam = tool_label(name, inp)
        self._add_event(s, o, {"kind": "tool", "tool": name, "family": fam, "ts": ts, "label": label,
                               "detail": tool_detail(name, inp), "c": str(b.get("id") or "")[-14:]}, live, self._tape_tag(name, inp, cwd))
        info = {"name": name, "read_img": False}
        tid = b.get("id")
        if o is s and tid and name in ASK_TOOLS:
            # waits for the person until its tool_result shows up (see _on_tool_result)
            kind = ASK_TOOLS[name]
            text = "Has a plan ready for you to approve"
            if kind == "question":
                qs = inp.get("questions")
                first = qs[0] if isinstance(qs, list) and qs and isinstance(qs[0], dict) else {}
                text = _one_line(first.get("question") or "Has a question for you", 200)
            s.asks[tid] = {"kind": kind, "text": text, "ts": ts}
            while len(s.asks) > 20:
                s.asks.popitem(last=False)
        if tid:
            o.tools[tid] = info
            while len(o.tools) > TOOL_MAP_CAP:
                o.tools.popitem(last=False)
        is_cmd_tool = name in ("Bash", "PowerShell", "Monitor")
        found = self._scan_inputs(s, o, name, inp, cwd, ts, live, is_cmd_tool)
        if name == "Read" and any(KIND_OF.get(ext_of(p)) == "image" for p in found):
            info["read_img"] = True
        # folders where files get written
        if name in ("Write", "Edit", "MultiEdit"):
            fp = inp.get("file_path")
            if isinstance(fp, str):
                p = to_native(fp, cwd)
                if p:
                    self._add_hot(o, os.path.dirname(p), ts / 1000.0, live)

    def _scan_inputs(self, s, o, tool, inp, cwd, ts, live, is_cmd_tool) -> list[str]:
        pieces: list[tuple[str, str]] = []

        def walk(v, key, depth):
            if depth > 4:
                return
            if isinstance(v, str):
                pieces.append((key, v))
            elif isinstance(v, dict):
                for k, x in v.items():
                    walk(x, k, depth + 1)
            elif isinstance(v, list):
                for x in v[:100]:
                    walk(x, key, depth + 1)

        walk(inp, "", 0)
        found: list[str] = []
        for key, text in pieces:
            if len(text) < 5:
                continue
            body = key in BODY_KEYS
            hits, dirs = find_media_paths(text[:200000], cwd, is_cmd_tool and key == "command")
            self._apply_hits(s, o, hits, dirs, tool, ts, live, emit=not body, allow_pending=not body, found=found)
        return found

    def _apply_hits(self, s, o, hits, dirs, tool, ts, live, emit, allow_pending, found=None):
        for d in dirs:
            self._add_hot(o, d, ts / 1000.0, live)
        for path, exists in hits:
            if is_excluded_path(path) or norm_key(path).startswith((self.cache_norm, self.own_tmp_norm)):
                continue
            parent = os.path.dirname(path)
            if exists:
                self._add_hot(o, parent, ts / 1000.0, live)
                if emit:
                    self._add_file_media(s, o, path, tool, ts, live)
                    if found is not None:
                        found.append(path)
            else:
                if os.path.isdir(parent):
                    self._add_hot(o, parent, ts / 1000.0, live)
                elif allow_pending and live:
                    o.pending[norm_key(path)] = {"path": path, "ts": ts, "expires": time.time() + PENDING_TTL}
                    while len(o.pending) > 40:
                        o.pending.popitem(last=False)

    def _on_tool_result(self, s: Session, o: Owner, b: dict, ts: float, cwd: str, live: bool):
        if o is s:
            s.asks.pop(b.get("tool_use_id"), None)   # answered (or dismissed)
        came = self._tape_result(o.okey, b, ts)
        if came and live:
            self._pub("result", o, came)
        info = o.tools.get(b.get("tool_use_id")) or {}
        tool = info.get("name") or ""
        content = b.get("content")
        texts: list[str] = []
        images: list[dict] = []
        if isinstance(content, str):
            texts.append(content)
        elif isinstance(content, list):
            for x in content:
                if not isinstance(x, dict):
                    continue
                if x.get("type") == "text" and isinstance(x.get("text"), str):
                    texts.append(x["text"])
                elif x.get("type") == "image" and isinstance(x.get("source"), dict):
                    images.append(x["source"])
        if images and not (tool == "Read" and info.get("read_img")):
            for src in images[:4]:
                if src.get("type") == "base64" and isinstance(src.get("data"), str) and src["data"]:
                    self._add_cache_image(s, o, src, tool, ts, live)
        if tool in NO_SCAN_RESULT_TOOLS or not texts:
            return
        joined = "\n".join(texts)[:20000]
        hits, dirs = find_media_paths(joined, cwd, False, limit=40)
        if len(hits) > 6:
            hits = hits[-6:]  # a directory listing is not six dozen touches
        self._apply_hits(s, o, hits, dirs, tool, ts, live, emit=True, allow_pending=False)

    # ---- media -----------------------------------------------------------

    def _role_for(self, tool: str, mtime_ms: float, ts: float) -> str:
        if tool == "Read":
            return "seen"
        return "made" if abs(mtime_ms - ts) <= MADE_WINDOW * 1000.0 else "seen"

    def _file_item(self, path, size, mtime_ns, role, tool, ts, state="ready", iid=None, src="tool"):
        kind = KIND_OF.get(ext_of(path), "image")
        v = f"{size}-{int(mtime_ns // 1_000_000)}"
        item = {
            "id": iid or self._nid("m"), "kind": kind, "role": role, "tool": tool,
            "name": os.path.basename(path), "path": path, "dir": os.path.dirname(path),
            "url": "/file?p=" + quote(path, safe="") + "&v=" + v, "size": size,
            "mtime": mtime_ns / 1e6, "ts": ts, "state": state, "src": src,
        }
        if kind == "video" and state == "ready":
            self._tag_audio(item)
        elif kind == "image" and _PILImage is not None and size >= THUMB_MIN_BYTES and ext_of(path) in THUMB_EXT:
            item["thumb"] = "/thumb?p=" + quote(path, safe="") + "&v=" + v   # a small copy for the filmstrip
        return item

    # ---- small pictures for the filmstrip ----------------------------------

    def _video_poster(self, path: str) -> str | None:
        """One small still frame of a video, so a phone on a slow link can show a clip without loading it."""
        ffmpeg = self.cfg.get("ffmpeg") or shutil.which("ffmpeg")
        if not ffmpeg:
            return None
        try:
            st = os.stat(path)
        except (OSError, ValueError):
            return None
        name = hashlib.sha1(f"poster|{norm_key(path)}|{st.st_size}|{st.st_mtime_ns}".encode("utf-8", "replace")).hexdigest()[:20]
        out = os.path.join(self.thumb_dir, name + ".webp")
        if os.path.isfile(out):
            return out
        with self._thumb_gate:
            if os.path.isfile(out):
                return out
            tmp = f"{out}.{threading.get_ident()}.part.webp"
            try:
                os.makedirs(self.thumb_dir, exist_ok=True)
                flags = 0
                if os.name == "nt":
                    flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
                for seek in ("0.5", "0"):   # half a second in; a very short clip gets its first frame
                    subprocess.run(
                        [ffmpeg, "-nostdin", "-v", "error", "-y", "-ss", seek, "-i", path, "-frames:v", "1", "-an",
                         "-vf", "scale=480:480:force_original_aspect_ratio=decrease", "-threads", "1",
                         "-c:v", "libwebp", "-quality", "72", tmp],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        timeout=15, creationflags=flags)
                    if os.path.isfile(tmp) and os.path.getsize(tmp) > 0:
                        break
                else:
                    return None
                try:
                    os.replace(tmp, out)
                except OSError:
                    if not os.path.isfile(out):
                        raise
                return out
            except Exception as e:
                log.info("no poster for %s: %s", path, e)
                return None
            finally:
                try:
                    if os.path.isfile(tmp):
                        os.remove(tmp)
                except OSError:
                    pass

    def thumb_for(self, path: str) -> str | None:
        """Path of a small cached copy of the picture at `path`, made on first use. None when it cannot be made."""
        if ext_of(path) in VID_EXT:
            return self._video_poster(path)
        if _PILImage is None or ext_of(path) not in THUMB_EXT:
            return None
        try:
            st = os.stat(path)
        except (OSError, ValueError):
            return None
        name = hashlib.sha1(f"{norm_key(path)}|{st.st_size}|{st.st_mtime_ns}".encode("utf-8", "replace")).hexdigest()[:20]
        out = os.path.join(self.thumb_dir, name + ".webp")
        if os.path.isfile(out):
            return out
        with self._thumb_gate:   # a few at a time: a wall of big PNGs must not eat every core
            if os.path.isfile(out):
                return out
            tmp = f"{out}.{threading.get_ident()}.part"
            try:
                os.makedirs(self.thumb_dir, exist_ok=True)
                with _PILImage.open(path) as im:
                    im.draft("RGB", THUMB_BOX)   # lets the JPEG decoder shrink while it reads
                    im.seek(0)
                    keep_alpha = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
                    im = im.convert("RGBA" if keep_alpha else "RGB")
                    im.thumbnail(THUMB_BOX)
                    im.save(tmp, "WEBP", quality=78, method=2)
                try:
                    os.replace(tmp, out)
                except OSError:
                    if not os.path.isfile(out):
                        raise
                    # another thread (or a reader) got there first: the file is already good, use it quietly
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
                return out
            except Exception as e:   # a broken or huge picture: the page gets the original instead
                log.info("no thumbnail for %s: %s", path, e)
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                return None

    # ---- files that went away ----------------------------------------------

    def _drop_gone(self, now: float):
        """A media file that was deleted (or its drive unplugged) leaves the cards instead of a broken tile."""
        if now < self._gone_at:
            return
        self._gone_at = now + GONE_CHECK_EVERY
        with self.lock:
            todo = [(o, it["id"], it["path"]) for o in self.owners.values() for it in o.media
                    if it.get("state") == "ready"]
        seen: dict[str, bool] = {}
        t0 = time.time()
        for o, mid, path in todo:
            if time.time() - t0 > 0.5:    # a slow drive: carry on next time
                break
            ok = seen.get(path)
            if ok is None:
                try:
                    ok = os.path.isfile(path)
                except (OSError, ValueError):
                    ok = False
                seen[path] = ok
            if not ok:
                self._remove_media(o, mid, True)

    # ---- sound probe -----------------------------------------------------

    def _tag_audio(self, item: dict):
        """Set item["hasAudio"] from the cache, or queue one ffprobe for this file version.
        The field stays absent while the answer is unknown; the answer arrives as a re-sent media item."""
        if not self.ffprobe:
            return
        try:
            key = (norm_key(item["path"]), item["size"], item["mtime"])
        except (OSError, ValueError):
            return
        with self.lock:
            if key in self.audio_cache:
                known = self.audio_cache[key]
                if known is not None:
                    item["hasAudio"] = known
                return
            if key in self._probe_pending:
                return
            self._probe_pending.add(key)
            if self._probe_thread is None:
                self._probe_thread = threading.Thread(target=self._probe_run, name="theater-probe", daemon=True)
                self._probe_thread.start()
        self._probe_q.put((key, item["path"]))

    def _probe_run(self):
        while not self._stop.is_set():
            job = self._probe_q.get()
            if job is None:
                return
            key, path = job
            try:
                known = probe_has_audio(self.ffprobe, path)
            except Exception:
                log.exception("sound probe failed: %s", path)
                known = None
            try:
                self._probe_done(key, known)
            except Exception:
                log.exception("sound probe publish failed: %s", path)

    def _probe_done(self, key: tuple, known: bool | None):
        with self.lock:
            self.audio_cache[key] = known
            self._probe_pending.discard(key)
            while len(self.audio_cache) > PROBE_CACHE_CAP:
                self.audio_cache.popitem(last=False)
            if known is None:
                return
            for o in list(self.owners.values()):
                for it in o.media:
                    if (it.get("kind") == "video" and it.get("state") == "ready" and "hasAudio" not in it
                            and it["size"] == key[1] and it["mtime"] == key[2] and norm_key(it["path"]) == key[0]):
                        it["hasAudio"] = known
                        self._pub("media", o, it)

    def _add_file_media(self, s, o, path, tool, ts, live):
        try:
            st = os.stat(path)
        except (OSError, ValueError):
            return None
        role = self._role_for(tool, st.st_mtime * 1000.0, ts)
        item = self._file_item(path, st.st_size, st.st_mtime_ns, role, tool, ts)
        return self._push_media(s, o, item, live)

    def _add_cache_image(self, s, o, src: dict, tool: str, ts: float, live: bool):
        data = src.get("data") or ""
        mt = str(src.get("media_type") or "").lower()
        h = hashlib.sha1(data.encode("ascii", "ignore")).hexdigest()[:16]
        ext = CACHE_MEDIA_EXT.get(mt)
        path = None
        if ext:
            p = os.path.join(self.cache_dir, f"{h}.{ext}")
            if os.path.isfile(p):
                path = p
        if path is None:
            try:
                raw = base64.b64decode(data, validate=False)
            except Exception:
                return None
            if not ext:
                ext = ("png" if raw[:4] == b"\x89PNG" else "jpg" if raw[:2] == b"\xff\xd8" else
                       "gif" if raw[:4] == b"GIF8" else "webp" if raw[8:12] == b"WEBP" else "png")
            path = os.path.join(self.cache_dir, f"{h}.{ext}")
            if not os.path.isfile(path):
                tmp = path + ".part"
                try:
                    with open(tmp, "wb") as f:
                        f.write(raw)
                    os.replace(tmp, path)
                except OSError:
                    return None
        try:
            st = os.stat(path)
        except OSError:
            return None
        short = tool.split("__")[-1] if tool else "image"
        item = self._file_item(path, st.st_size, st.st_mtime_ns, "seen", tool, ts, src="result")
        item["url"] = "/cache/" + os.path.basename(path)
        item["name"] = f"{short}.{ext}"
        item["key"] = f"cache:{h}"
        return self._push_media(s, o, item, live)

    def _push_media(self, s, o: Owner, item: dict, live: bool):
        key = item.get("key") or f"{norm_key(item['path'])}|{item['size']}|{int(item['mtime'] * 1e6)}|{item['role']}"
        item["key"] = key
        with self.lock:
            if item["state"] == "ready" and key in o.media_keys and item["id"] not in o.media_by_id:
                return None
            old = o.media_by_id.get(item["id"])
            if old is not None:
                try:
                    o.media[o.media.index(old)] = item
                except ValueError:
                    o.media.append(item)
                o.media_keys.pop(old.get("key"), None)
            else:
                o.media.append(item)
                while len(o.media) > MEDIA_CAP:
                    ev = o.media.pop(0)
                    o.media_by_id.pop(ev["id"], None)
                    o.media_keys.pop(ev.get("key"), None)
            o.media_by_id[item["id"]] = item
            if item["state"] == "ready":
                o.media_keys[key] = item["id"]
            if item["ts"] > o.last_event_ms:
                o.last_event_ms = item["ts"]
        self.register(item["path"])
        self.tape.add_media(o.okey, item)
        if live:
            self._pub("media", o, item)
        return item

    def _remove_media(self, o: Owner, mid: str, live: bool):
        with self.lock:
            old = o.media_by_id.pop(mid, None)
            if old is None:
                return
            try:
                o.media.remove(old)
            except ValueError:
                pass
            o.media_keys.pop(old.get("key"), None)
        if live:
            self._pub("media", o, {"id": mid, "state": "gone"})

    # ---- hot directories + pending paths --------------------------------

    def _touch_dir(self, o: Owner, path: str, ref_ts: float, live: bool):
        """Refresh 'this owner is working here' for a folder it already has, else register it."""
        try:
            norm = norm_key(path)
        except (OSError, ValueError):
            return
        ds = self.dirs.get(norm)
        if ds is not None and o.okey in ds.owners:
            if ref_ts > ds.owners[o.okey]:
                ds.owners[o.okey] = ref_ts
                o.hot[norm] = ref_ts
                o.hot.move_to_end(norm)
            return
        self._add_hot(o, path, ref_ts, live)

    def _add_hot(self, o: Owner, path: str, ref_ts: float, live: bool):
        try:
            if not path or not os.path.isdir(path):
                return False
            norm = norm_key(path)
        except (OSError, ValueError):
            return False
        if norm.startswith(self.cache_norm) or (norm + os.sep).startswith(self.own_tmp_norm) or is_excluded_path(norm):
            return False
        ds = self.dirs.get(norm)
        if ds is None:
            # base_ts is the exact line on the first scan: only files modified after it count as "new".
            # A live reference reaches back to the entry's time (1 s of slack for clock/mtime granularity) but
            # never more than 2 minutes, so replayed old lines cannot flood the cards. A silent (backfilled)
            # reference counts only what appears from now on, however long the app has been running.
            base = max(ref_ts, time.time() - 120.0) - 1.0 if live else time.time()
            ds = DirState(path, norm, base)
            self.dirs[norm] = ds
        ds.owners[o.okey] = max(ds.owners.get(o.okey, 0.0), ref_ts)
        o.hot.pop(norm, None)
        o.hot[norm] = ref_ts
        if len(o.hot) > HOT_CAP_OWNER:
            for k in list(o.hot):
                if k != o.cwd_norm and k != norm:
                    o.hot.pop(k, None)
                    self._unref(k, o)
                    break
        if len(self.dirs) > HOT_CAP_TOTAL:
            self._evict_dirs()
        return True

    def _unref(self, norm: str, o: Owner):
        ds = self.dirs.get(norm)
        if ds is None:
            return
        ds.owners.pop(o.okey, None)
        if not ds.owners and not ds.extra:
            self.dirs.pop(norm, None)

    def _evict_dirs(self):
        cand = sorted((d for d in self.dirs.values() if not d.extra), key=lambda d: max(d.owners.values() or [0]))
        for ds in cand:
            if len(self.dirs) <= HOT_CAP_TOTAL:
                break
            for okey in list(ds.owners):
                o = self.owners.get(okey)
                if o is not None:
                    o.hot.pop(ds.norm, None)
            self.dirs.pop(ds.norm, None)

    def _resolve_pending(self, o: Owner, now: float):
        for k, p in list(o.pending.items()):
            if now > p["expires"]:
                o.pending.pop(k, None)
                continue
            path = p["path"]
            if os.path.isfile(path) or os.path.isdir(os.path.dirname(path)):
                o.pending.pop(k, None)
                # hand the folder to the watcher, which applies the "stable for 2 polls" rule
                self._add_hot(o, os.path.dirname(path), p["ts"] / 1000.0 - 1.0, True)

    # ---- the folder watcher ---------------------------------------------

    def _attribute(self, ds: DirState) -> list[Owner]:
        targets: list[Owner] = []
        best = None
        best_score = None
        now = time.time()
        for okey, ref in ds.owners.items():
            if okey == "studio":
                if self.studio:
                    targets.append(self.studio)
                continue
            o = self.owners.get(okey)
            if o is None:
                continue
            if isinstance(o, Session):
                if not o.alive:
                    continue
                busy = 1 if o.busy else 0
            else:
                busy = 1 if (now - o.last_write) < BUSY_WINDOW else 0
            score = (busy, ref, o.last_write)
            if best is None or score > best_score:
                best, best_score = o, score
        if best is not None:
            targets.append(best)
        return targets

    def _refresh_extra_dirs(self, now: float):
        if not self.studio or now - self._extra_scan_at < 10.0:
            return
        first = self._extra_scan_at == 0.0
        self._extra_scan_at = now
        wanted: dict[str, str] = {}
        for top in self.extra_dirs:
            wanted[norm_key(top)] = top
            try:
                subs = []
                for e in os.scandir(top):
                    if e.is_dir():
                        try:
                            mt = e.stat().st_mtime
                        except OSError:
                            continue
                        if now - mt < 86400:
                            subs.append((mt, e.path))
                subs.sort(reverse=True)
                for _mt, p in subs[:6]:
                    wanted[norm_key(p)] = p
            except OSError:
                continue
        for norm, path in wanted.items():
            ds = self.dirs.get(norm)
            if ds is None:
                ds = DirState(path, norm, self.start_ts if first else now - 90.0, extra=True)
                self.dirs[norm] = ds
            ds.extra = True
            ds.owners["studio"] = now
        for norm, ds in list(self.dirs.items()):
            if ds.extra and norm not in wanted:
                ds.owners.pop("studio", None)
                if not ds.owners:
                    self.dirs.pop(norm, None)

    def _watch_dirs(self, now: float):
        self._refresh_extra_dirs(now)
        for norm, ds in list(self.dirs.items()):
            if ds.skip_until > now:
                continue
            if not ds.owners:
                continue
            try:
                self._scan_dir(ds, now)
            except Exception:
                log.exception("scan %s failed", ds.path)

    def _scan_dir(self, ds: DirState, now: float):
        t0 = time.time()
        try:
            it = os.scandir(ds.path)
        except OSError:
            ds.missing += 1
            if ds.missing > 5:
                for okey in list(ds.owners):
                    o = self.owners.get(okey)
                    if o is not None:
                        o.hot.pop(ds.norm, None)
                self.dirs.pop(ds.norm, None)
            return
        ds.missing = 0
        names: set[str] = set()
        with it:
            for e in it:
                name = e.name
                i = name.rfind(".")
                if i < 0:
                    continue
                kind = KIND_OF.get(name[i + 1:].lower())
                if kind is None:
                    continue
                names.add(name)
                try:
                    if not e.is_file():
                        continue
                    tr = ds.files.get(name)
                    if tr is None:
                        st = os.stat(e.path)  # fresh: a directory listing can lag for files still being written
                        tr = Track(st.st_size, st.st_mtime_ns, kind)
                        ds.files[name] = tr
                        is_new = ds.scanned or (st.st_mtime >= ds.base_ts)
                        if is_new:
                            tr.state = "unstable"
                            tr.gid = self._nid("w")
                            tr.born = now_ms()
                            if kind == "video" and st.st_size > 0:
                                self._emit_watch(ds, e.path, tr, "rendering")
                        continue
                    if tr.state == "unstable":
                        st = os.stat(e.path)
                    else:
                        st = e.stat()
                    if (st.st_size, st.st_mtime_ns) != (tr.size, tr.mtime_ns):
                        if tr.state != "unstable":
                            st = os.stat(e.path)  # confirm: the cached listing may be stale
                            if (st.st_size, st.st_mtime_ns) == (tr.size, tr.mtime_ns):
                                continue
                            tr.gid = self._nid("w")
                            tr.born = now_ms()
                        tr.size, tr.mtime_ns = st.st_size, st.st_mtime_ns
                        tr.state = "unstable"
                        tr.stable = 0
                        if kind == "video" and st.st_size > 0:
                            self._emit_watch(ds, e.path, tr, "rendering")
                    elif tr.state == "unstable":
                        tr.stable += 1
                        if tr.stable >= 1 and tr.size > 0:
                            # Same size for two polls. Still not done if a writer holds the file open
                            # (a muxer that buffers its output looks idle until the very end).
                            if now_ms() - tr.born < LOCK_GRACE * 1000.0 and file_open_for_write_elsewhere(e.path):
                                continue
                            tr.state = "ready"
                            self._emit_watch(ds, e.path, tr, "ready")
                except OSError:
                    continue
        for name in list(ds.files):
            if name not in names:
                tr = ds.files.pop(name)
                if tr.rendering:  # a placeholder was shown and the file vanished (aborted render)
                    for o in self._attribute(ds):
                        self._remove_media(o, tr.gid, True)
        ds.scanned = True
        if time.time() - t0 > 0.25:
            ds.skip_until = now + self.poll * 4

    def _emit_watch(self, ds: DirState, path: str, tr: Track, state: str):
        ts = now_ms()
        for o in self._attribute(ds):
            s = o.parent if isinstance(o, Helper) else o
            if state == "rendering":
                tr.rendering = True
                item = self._file_item(path, tr.size, tr.mtime_ns, "made", "folder watch", ts,
                                       state="rendering", iid=tr.gid, src="watch")
                item["key"] = f"render:{tr.gid}"
            else:
                tr.rendering = False
                item = self._file_item(path, tr.size, tr.mtime_ns, "made", "folder watch", ts,
                                       state="ready", iid=tr.gid, src="watch")
            item["born"] = tr.born or ts   # when the file first showed up: drives the tile's elapsed counter
            self._push_media(s, o, item, True)

    def _studio_backfill(self):
        """Show the newest files of the extra folders at start so the Studio card is not empty.
        Their real timestamps are kept, so an old render reads "3 months ago", never "just now"."""
        found = []
        for top in self.extra_dirs:
            try:
                for e in os.scandir(top):
                    if e.is_file() and KIND_OF.get(ext_of(e.name)):
                        st = e.stat()
                        found.append((st.st_mtime_ns, e.path, st))
            except OSError:
                continue
        found.sort()
        for mt_ns, p, st in found[-14:]:
            item = self._file_item(p, st.st_size, mt_ns, "made", "folder watch", mt_ns / 1e6, src="watch")
            self._push_media(self.studio, self.studio, item, False)

    # ---- cache -----------------------------------------------------------

    def _gc_cache(self):
        """Clean the picture cache: files older than 7 days go, then the oldest go until the cache is under its cap
        (300 MB). A file a live card or a kept history record points at is never deleted. Runs at start and every 6 h."""
        now = time.time()
        self._gc_at = now
        self._hist("prune")
        names = self._hist("cache_names")
        if self.history is not None and names is None:
            return   # History could not say which files it needs: delete nothing this round
        keep = set(names or ())
        with self.lock:
            for o in self.owners.values():
                for it in o.media:
                    u = it.get("url") or ""
                    if u.startswith("/cache/"):
                        keep.add(u[len("/cache/"):])
        cutoff = now - 7 * 86400
        files = []   # (mtime, size, path, protected)
        for d in (self.cache_dir, self.thumb_dir):
            try:
                entries = list(os.scandir(d))
            except OSError:
                continue
            for e in entries:
                try:
                    if not e.is_file():
                        continue
                    st = e.stat()
                    protected = d == self.cache_dir and e.name in keep
                    if st.st_mtime < cutoff and not protected:
                        os.remove(e.path)
                        continue
                    files.append((st.st_mtime, st.st_size, e.path, protected))
                except OSError:
                    pass
        total = sum(f[1] for f in files)
        if total > self.cache_cap:
            for _mt, size, path, protected in sorted(files):
                if total <= self.cache_cap:
                    break
                if protected:
                    continue
                try:
                    os.remove(path)
                    total -= size
                except OSError:
                    pass
