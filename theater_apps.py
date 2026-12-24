# -*- coding: utf-8 -*-
"""Agent Theater: the Programs view.

Reads small `app.card.json` files (one per program), says whether each program is running, and
starts, stops and opens them. The logic lives here; theater_server.py only adds thin routes.

  GET  /api/apps                       the cards, each with its live status
  POST /api/apps/start|stop|open       {"id": "<card id>"}

Standard library only (ctypes for the Windows process and port tables).

Safety rules, because Stop kills processes:
  * Stop only ever ends a process tree it can PROVE belongs to the card: a process this launcher
    started itself (pid + start time remembered), or the process listening on the card's port when
    that process (or one of its parents) names the card's folder on its command line or runs from
    that folder. The topmost such parent is ended with `taskkill /T /F`, so a supervisor such as
    a serve_forever.py cannot start the server again. No proof means no kill.
  * It never ends Agent Theater itself, a parent of Agent Theater, a Windows system process, a
    terminal or shell it cannot tie to the card by name, or anything named in config "apps_off_limits".
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import re
import shutil
import socket
import struct
import subprocess
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass, field

log = logging.getLogger("theater")

CARD_NAME = "app.card.json"
KINDS = ("server", "window", "file", "tool", "plugin")
STARTABLE = ("server", "window")
WINDOW_MODES = ("hidden", "minimized", "normal")
FAMILIES = ("Video", "Trading", "Agents", "Desk")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
MAX_ACTIONS = 8

STATUS_TTL = 2.0          # seconds a status reading is reused
START_WAIT = 20.0         # how long Start waits for a server to answer on its port
QUICK_WAIT = 2.5          # how long Start watches a program that has no port
STARTING_GRACE = 90.0     # a program we launched shows "starting" this long while its port is still closed
LOG_CAP = 256 * 1024      # a program's output log is started over once it grows past this

CREATE_NEW_CONSOLE = 0x00000010
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
SW_SHOWMINNOACTIVE = 7

# a terminal or shell only counts as "the program's own" when its command line names the folder
SHELLS = frozenset({"cmd.exe", "powershell.exe", "pwsh.exe", "bash.exe", "sh.exe", "wsl.exe", "windowsterminal.exe",
                    "wt.exe", "conhost.exe", "openconsole.exe"})
# never ended, whatever the evidence says
NEVER_KILL = frozenset({"system", "registry", "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe", "services.exe",
                        "lsass.exe", "svchost.exe", "explorer.exe", "dwm.exe", "wmiprvse.exe", "fontdrvhost.exe",
                        "claude.exe"})
EXEC_EXT = frozenset({".exe", ".bat", ".cmd", ".com", ".scr", ".msi", ".ps1", ".psm1", ".vbs", ".vbe", ".js", ".jse",
                      ".wsf", ".wsh", ".lnk", ".hta", ".py", ".pyw", ".pyc", ".jar", ".reg", ".dll"})


# --------------------------------------------------------------------------- cards

class CardError(Exception):
    """A card that cannot be used. The text is the plain-words reason."""


@dataclass
class Card:
    id: str
    name: str
    family: str
    kind: str
    blurb: str
    path: str                       # the card file
    folder: str                     # its folder: every relative path in the card starts here
    port: int | None = None
    open: str | None = None
    start: dict | None = None       # {"cmd": [...], "cwd": absolute, "env": {...}, "window": "..."}
    actions: list = field(default_factory=list)

    @property
    def open_is_url(self) -> bool:
        return bool(self.open) and self.open.lower().startswith(("http://", "https://"))


def _text(v) -> str:
    return v.strip() if isinstance(v, str) else ""


def _norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(p))


def _off_limits(cfg: dict, text: str) -> bool:
    """True for any path or command that contains a word from config "apps_off_limits": never touched from here."""
    words = cfg.get("apps_off_limits") or []
    low = (text or "").lower()
    return any(w.strip().lower() in low for w in ([words] if isinstance(words, str) else words) if isinstance(w, str) and w.strip())


def load_card(path: str, cfg: dict | None = None) -> Card:
    """Read and check one card file. Raises CardError with a plain reason."""
    path = os.path.abspath(path)
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            raw = json.load(f)
    except FileNotFoundError:
        raise CardError("the file is not there") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise CardError(f"it cannot be read ({exc})") from None
    except ValueError as exc:
        raise CardError(f"it is not valid JSON ({exc})") from None
    if not isinstance(raw, dict):
        raise CardError("the top level must be an object")
    cid = _text(raw.get("id"))
    if not ID_RE.match(cid):
        raise CardError('"id" must be lowercase letters, digits, - or _')
    name = _text(raw.get("name"))
    if not name:
        raise CardError('"name" is missing')
    family = _text(raw.get("family"))
    if not family:
        raise CardError('"family" is missing')
    family = next((f for f in FAMILIES if f.lower() == family.lower()), family)
    kind = _text(raw.get("kind")).lower()
    if kind not in KINDS:
        raise CardError('"kind" must be one of ' + ", ".join(KINDS))
    folder = os.path.dirname(path)
    if _off_limits(cfg or {}, folder):
        raise CardError('it is off limits (config "apps_off_limits")')

    port = raw.get("port")
    if port is not None:
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise CardError('"port" must be a number from 1 to 65535')

    start = None
    s = raw.get("start")
    if s is not None:
        if not isinstance(s, dict):
            raise CardError('"start" must be an object')
        cmd = s.get("cmd")
        if not isinstance(cmd, list) or not cmd or not all(isinstance(c, str) and c for c in cmd):
            raise CardError('"start.cmd" must be a list of text pieces')
        cwd = s.get("cwd", ".")
        if not isinstance(cwd, str) or not cwd.strip():
            raise CardError('"start.cwd" must be text')
        env = s.get("env", {})
        if not isinstance(env, dict) or not all(isinstance(k, str) for k in env):
            raise CardError('"start.env" must be an object')
        window = _text(s.get("window", "hidden")).lower() or "hidden"
        if window not in WINDOW_MODES:
            raise CardError('"start.window" must be one of ' + ", ".join(WINDOW_MODES))
        if kind in STARTABLE:
            start = {"cmd": list(cmd), "cwd": os.path.normpath(os.path.join(folder, cwd.strip())),
                     "env": {k: str(v) for k, v in env.items()}, "window": window}
        else:
            log.info("programs: %s is a %s, so its start entry is ignored", cid, kind)

    open_ = raw.get("open")
    if open_ is not None and not isinstance(open_, str):
        raise CardError('"open" must be text')

    actions = []
    for a in raw.get("actions") or []:
        if isinstance(a, dict) and _text(a.get("name")) and _text(a.get("how")):
            actions.append({"name": _text(a["name"]), "how": _text(a["how"])})
    return Card(id=cid, name=name, family=family, kind=kind, blurb=_text(raw.get("blurb")), path=path, folder=folder,
                port=port, open=_text(open_) or None, start=start, actions=actions[:MAX_ACTIONS])


def discover(cfg: dict, app_dir: str) -> tuple[list[Card], list[dict]]:
    """Every card: <root>/*/app.card.json plus the paths in config "app_cards". A card that cannot be
    used is skipped and reported, never raised."""
    root = cfg.get("apps_root") or os.path.dirname(app_dir)
    paths: list[str] = []
    try:
        for name in sorted(os.listdir(root), key=str.lower):
            p = os.path.join(root, name, CARD_NAME)
            if os.path.isfile(p):
                paths.append(p)
    except OSError as exc:
        log.warning("programs: cannot list %s: %s", root, exc)
    extra = cfg.get("app_cards") or []
    if isinstance(extra, str):
        extra = [extra]
    for e in extra:
        if not isinstance(e, str) or not e.strip():
            continue
        p = os.path.expandvars(os.path.expanduser(e.strip()))
        if os.path.isdir(p):
            p = os.path.join(p, CARD_NAME)
        paths.append(p)
    cards: list[Card] = []
    skipped: list[dict] = []
    seen_paths: set[str] = set()
    seen_ids: dict[str, str] = {}
    for p in paths:
        key = _norm(p)
        if key in seen_paths:
            continue
        seen_paths.add(key)
        try:
            card = load_card(p, cfg)
            if card.id in seen_ids:
                raise CardError(f'the id "{card.id}" is already used by {seen_ids[card.id]}')
        except CardError as exc:
            skipped.append({"path": p, "reason": str(exc)})
            continue
        seen_ids[card.id] = p
        cards.append(card)
    return cards, skipped


# --------------------------------------------------------------------------- Windows process and port tables

_WIN = os.name == "nt"
if _WIN:
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _nt = ctypes.WinDLL("ntdll")
    _iph = ctypes.WinDLL("iphlpapi")

    class _ProcessEntry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]

    class _UnicodeString(ctypes.Structure):
        _fields_ = [("Length", ctypes.c_ushort), ("MaximumLength", ctypes.c_ushort), ("Buffer", ctypes.c_void_p)]

    class _BasicInfo(ctypes.Structure):
        _fields_ = [("ExitStatus", ctypes.c_long), ("PebBaseAddress", ctypes.c_void_p), ("AffinityMask", ctypes.c_size_t),
                    ("BasePriority", ctypes.c_long), ("UniqueProcessId", ctypes.c_size_t),
                    ("InheritedFromUniqueProcessId", ctypes.c_size_t)]

    _H = wintypes.HANDLE
    _k32.OpenProcess.restype = _H
    _k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _k32.CloseHandle.argtypes = (_H,)
    _k32.CreateToolhelp32Snapshot.restype = _H
    _k32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    _k32.Process32FirstW.argtypes = (_H, ctypes.POINTER(_ProcessEntry))
    _k32.Process32NextW.argtypes = (_H, ctypes.POINTER(_ProcessEntry))
    _k32.GetProcessTimes.argtypes = (_H,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    _k32.GetExitCodeProcess.argtypes = (_H, ctypes.POINTER(wintypes.DWORD))
    _k32.QueryFullProcessImageNameW.argtypes = (_H, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
    _k32.ReadProcessMemory.argtypes = (_H, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t))
    _nt.NtQueryInformationProcess.restype = ctypes.c_long
    _nt.NtQueryInformationProcess.argtypes = (_H, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong))
    _iph.GetExtendedTcpTable.argtypes = (ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL, wintypes.ULONG,
                                         ctypes.c_int, wintypes.ULONG)

_PROC_LIMITED = 0x1000
_PROC_VM_READ = 0x0010
_STILL_ACTIVE = 259
_INVALID_HANDLE = ctypes.c_void_p(-1).value


def process_table() -> dict:
    """{pid: (parent pid, exe name)} for every running process."""
    out: dict = {}
    if not _WIN:
        return out
    snap = _k32.CreateToolhelp32Snapshot(0x2, 0)
    if not snap or snap == _INVALID_HANDLE:
        return out
    try:
        e = _ProcessEntry()
        e.dwSize = ctypes.sizeof(e)
        ok = _k32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            out[e.th32ProcessID] = (e.th32ParentProcessID, e.szExeFile)
            ok = _k32.Process32NextW(snap, ctypes.byref(e))
    finally:
        _k32.CloseHandle(snap)
    return out


def _open(pid: int, vm_read: bool):
    h = _k32.OpenProcess(_PROC_LIMITED | (_PROC_VM_READ if vm_read else 0), False, pid)
    if not h and vm_read:
        h = _k32.OpenProcess(_PROC_LIMITED, False, pid)
    return h or None


def _created(h) -> int | None:
    c, x, k, u = (wintypes.FILETIME() for _ in range(4))
    if not _k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(x), ctypes.byref(k), ctypes.byref(u)):
        return None
    return (c.dwHighDateTime << 32) | c.dwLowDateTime


def _alive(h) -> bool:
    code = wintypes.DWORD(0)
    return bool(_k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == _STILL_ACTIVE


def _cmdline(h) -> str | None:
    size = 2048
    for _ in range(3):
        buf = ctypes.create_string_buffer(size)
        ret = ctypes.c_ulong(0)
        st = _nt.NtQueryInformationProcess(h, 60, buf, size, ctypes.byref(ret))   # ProcessCommandLineInformation
        if st >= 0:
            us = _UnicodeString.from_buffer(buf)
            if not us.Buffer or not us.Length:
                return ""
            return ctypes.wstring_at(us.Buffer, us.Length // 2)
        if (st & 0xFFFFFFFF) in (0xC0000004, 0xC0000023, 0x80000005) and ret.value > size:
            size = ret.value + 16
            continue
        return None
    return None


def _exe(h) -> str | None:
    n = wintypes.DWORD(1024)
    buf = ctypes.create_unicode_buffer(n.value)
    if _k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
        return buf.value
    return None


def _read(h, addr: int, n: int) -> bytes | None:
    if not addr or n <= 0:
        return None
    buf = ctypes.create_string_buffer(n)
    got = ctypes.c_size_t(0)
    if not _k32.ReadProcessMemory(h, ctypes.c_void_p(addr), buf, n, ctypes.byref(got)) or got.value != n:
        return None
    return buf.raw


def _cwd(h) -> str | None:
    """The folder a process runs in (read from its process block; 64-bit Windows only)."""
    if ctypes.sizeof(ctypes.c_void_p) != 8:
        return None
    pbi = _BasicInfo()
    ret = ctypes.c_ulong(0)
    if _nt.NtQueryInformationProcess(h, 0, ctypes.byref(pbi), ctypes.sizeof(pbi), ctypes.byref(ret)) < 0 or not pbi.PebBaseAddress:
        return None
    ptr = _read(h, pbi.PebBaseAddress + 0x20, 8)               # PEB.ProcessParameters
    if not ptr:
        return None
    cur = _read(h, int.from_bytes(ptr, "little") + 0x38, 16)   # CurrentDirectory.DosPath (a UNICODE_STRING)
    if not cur:
        return None
    length, buf_ptr = int.from_bytes(cur[0:2], "little"), int.from_bytes(cur[8:16], "little")
    raw = _read(h, buf_ptr, length)
    return raw.decode("utf-16-le", "replace") if raw else None


def proc_info(pid: int, table: dict, want_cwd: bool = True) -> dict | None:
    """What can be read about one running process, or None when it is gone. Missing details are None."""
    if not _WIN or pid not in table:
        return None
    ppid, name = table[pid]
    h = _open(pid, want_cwd)
    info = {"pid": pid, "ppid": ppid, "name": name, "exe": None, "cmdline": None, "cwd": None, "created": None}
    if h:
        try:
            if not _alive(h):
                return None
            info["created"] = _created(h)
            info["cmdline"] = _cmdline(h)
            info["exe"] = _exe(h)
            if want_cwd:
                info["cwd"] = _cwd(h)
        finally:
            _k32.CloseHandle(h)
    return info


def proc_created(pid: int) -> int | None:
    """Start time of a live process (Windows file time), or None."""
    h = _open(pid, False) if _WIN else None
    if not h:
        return None
    try:
        return _created(h) if _alive(h) else None
    finally:
        _k32.CloseHandle(h)


def tcp_listeners() -> list | None:
    """[(local address, port, pid)] for every IPv4 listener, or None when the table cannot be read."""
    if not _WIN:
        return None
    size = wintypes.DWORD(0)
    _iph.GetExtendedTcpTable(None, ctypes.byref(size), False, 2, 3, 0)      # AF_INET, TCP_TABLE_OWNER_PID_LISTENER
    for _ in range(4):
        buf = ctypes.create_string_buffer(size.value + 8192)
        size = wintypes.DWORD(len(buf))
        rc = _iph.GetExtendedTcpTable(buf, ctypes.byref(size), False, 2, 3, 0)
        if rc == 0:
            n = struct.unpack_from("<I", buf, 0)[0]
            rows = []
            for i in range(n):
                _state, laddr, lport, _raddr, _rport, pid = struct.unpack_from("<6I", buf, 4 + i * 24)
                rows.append((socket.inet_ntoa(struct.pack("<I", laddr)), socket.ntohs(lport & 0xFFFF), pid))
            return rows
        if rc != 122:   # ERROR_INSUFFICIENT_BUFFER: ask again with the size it gave back
            return None
    return None


def listeners_on(port: int) -> list | None:
    """PIDs of the processes listening on 127.0.0.1:port (or on every address), or None when unknown."""
    rows = tcp_listeners()
    if rows is None:
        return None
    return sorted({pid for addr, p, pid in rows if p == port and addr in ("127.0.0.1", "0.0.0.0")})


def tcp_connect(port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def port_open(port: int) -> bool:
    """Is something answering on 127.0.0.1:port? The Windows port table says so at once; a connect
    to a CLOSED port waits about 2 seconds on this PC, so the connect is only the fallback."""
    pids = listeners_on(port)
    return bool(pids) if pids is not None else tcp_connect(port)


# --------------------------------------------------------------------------- evidence

def _folder_in(text: str, folder: str) -> bool:
    """Does the text name this folder (not a sibling that merely starts with the same letters)?"""
    t = (text or "").lower().replace("/", "\\")
    f = _norm(folder)
    return bool(re.search(re.escape(f) + r"(?=$|[\\\"'\s;])", t))


def evidence(info: dict, card: Card) -> str | None:
    """Why a process counts as this card's own, in plain words, or None."""
    if (info.get("name") or "").lower() in NEVER_KILL:
        return None
    if _folder_in(info.get("cmdline") or "", card.folder):
        return "its command line names the program's folder"
    cwd = info.get("cwd")
    if cwd and _norm(cwd) == _norm(card.folder) and (info.get("name") or "").lower() not in SHELLS:
        return "it runs from the program's folder"
    exe = info.get("exe")
    if exe and _norm(exe).startswith(_norm(card.folder) + os.sep):
        return "its program file is inside the folder"
    return None


def signatures(card: Card) -> list[str]:
    """Lowercase absolute paths of the files the start command runs (a script is the program's fingerprint)."""
    out = []
    if card.start:
        for a in card.start["cmd"][1:]:
            if not a.startswith("-"):
                p = a if os.path.isabs(a) else os.path.join(card.start["cwd"], a)
                if os.path.isfile(p):
                    out.append(_norm(p))
    return out


def program_match(info: dict, card: Card, sigs: list[str]) -> bool:
    """For a program with no port: a process started from the card's own files."""
    cl = (info.get("cmdline") or "")
    if not _folder_in(cl, card.folder) or (info.get("name") or "").lower() in NEVER_KILL:
        return False
    exe = info.get("exe")
    if exe and _norm(exe).startswith(_norm(card.folder) + os.sep):
        return True
    low = cl.lower().replace("/", "\\")
    return any(s in low for s in sigs)


def chain_of(pid: int, table: dict) -> list[dict]:
    """The process and its parents, nearest first. Stops where a parent is gone or is really a reused pid."""
    out: list[dict] = []
    seen: set = set()
    cur, child_made = pid, None
    while cur and cur not in seen and len(out) < 16:
        seen.add(cur)
        info = proc_info(cur, table, want_cwd=True)
        if not info:
            break
        if child_made is not None and info["created"] and info["created"] > child_made:
            break   # a parent is older than its child; this one only shares the number
        out.append(info)
        child_made, cur = info["created"], info["ppid"]
    return out


def _who(info: dict) -> str:
    return f'{info.get("name") or "a program"} (process {info["pid"]})'


# --------------------------------------------------------------------------- launching

def _shell_open(target: str):
    os.startfile(target)   # type: ignore[attr-defined]


def _spawn(argv: list, cwd: str, env: dict, window: str, log_path: str | None):
    """Start a program detached from this server: its own console (or none), outside any job it can leave,
    no inherited handles. A hidden program writes its output to a log file. (A program in a window of its own
    keeps Ctrl+C, so it is not put in a new process group, which would switch Ctrl+C off.)"""
    flags = 0
    kw: dict = {"cwd": cwd, "env": env, "close_fds": True}
    log_fh = None
    if window == "hidden":
        flags |= CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
        kw["stdin"] = subprocess.DEVNULL
        if log_path:
            try:
                os.makedirs(os.path.dirname(log_path), exist_ok=True)
                mode = "wb" if os.path.isfile(log_path) and os.path.getsize(log_path) > LOG_CAP else "ab"
                log_fh = open(log_path, mode)
                kw["stdout"], kw["stderr"] = log_fh, subprocess.STDOUT
            except OSError:
                log_fh = None
        if log_fh is None:
            kw["stdout"] = kw["stderr"] = subprocess.DEVNULL
    else:
        flags |= CREATE_NEW_CONSOLE
        if window == "minimized":
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = SW_SHOWMINNOACTIVE
            kw["startupinfo"] = si
    last: Exception | None = None
    try:
        for extra in (CREATE_BREAKAWAY_FROM_JOB, 0):   # a job that forbids leaving it refuses the first try
            try:
                return subprocess.Popen(argv, creationflags=flags | extra, **kw)
            except OSError as exc:
                last = exc
    finally:
        if log_fh:
            log_fh.close()
    raise last or OSError("could not start it")


def _tail(path: str | None, lines: int = 3, width: int = 240) -> str:
    if not path:
        return ""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 4096))
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return ""
    got = [ln.strip() for ln in text.splitlines() if ln.strip()][-lines:]
    return " | ".join(got)[-width:]


def _kill_tree(pid: int) -> bool:
    try:
        r = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], stdin=subprocess.DEVNULL, capture_output=True,
                           creationflags=CREATE_NO_WINDOW, timeout=25)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


# --------------------------------------------------------------------------- state we keep between restarts

class _State:
    """The programs this launcher started: {card id: {"pid", "created"}}. pid + start time is a proof of identity."""

    def __init__(self, path: str):
        self.path = path
        self._lock = threading.Lock()

    def _load(self) -> dict:
        """Read the file every time (it is tiny), so a second or restarted Theater sees what the first one wrote."""
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            return {}
        if not isinstance(d, dict):
            return {}
        return {k: v for k, v in d.items() if isinstance(v, dict) and isinstance(v.get("pid"), int)}

    def get(self, cid: str) -> dict | None:
        with self._lock:
            return self._load().get(cid)

    def set(self, cid: str, pid: int, created: int | None):
        with self._lock:
            d = self._load()
            d[cid] = {"pid": pid, "created": created}
            self._save(d)

    def drop(self, cid: str):
        with self._lock:
            d = self._load()
            if d.pop(cid, None) is not None:
                self._save(d)

    def _save(self, data: dict):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f)
            os.replace(tmp, self.path)
        except OSError:
            log.debug("programs: could not save state", exc_info=True)


def _err(message: str, code: str = "error", **extra) -> dict:
    return {"ok": False, "error": message, "code": code, **extra}


def _ok(message: str, **extra) -> dict:
    return {"ok": True, "message": message, **extra}


# --------------------------------------------------------------------------- the service

class Apps:
    """Cards, live status, and Start / Stop / Open. One instance per Theater server."""

    def __init__(self, cfg: dict, app_dir: str, port_fn=lambda: 0):
        self.cfg = cfg
        self.app_dir = app_dir
        self._port_fn = port_fn
        tmp = cfg.get("apps_tmp") or os.path.join(app_dir, ".tmp")
        self.log_dir = os.path.join(tmp, "programs")
        self.state = _State(os.path.join(tmp, "programs-state.json"))
        self.opener = _shell_open          # swapped for a recorder in the self-test
        self._lock = threading.RLock()
        self._cache: dict | None = None
        self._cache_at = 0.0
        self._busy: dict = {}
        self._starting: dict = {}
        self._popen: dict = {}
        self._warned: set = set()
        self._owner_cache: dict = {}

    # -- reading ------------------------------------------------------------

    def cards(self) -> tuple[list[Card], list[dict]]:
        cards, skipped = discover(self.cfg, self.app_dir)
        for s in skipped:
            key = (s["path"], s["reason"])
            if key not in self._warned:
                self._warned.add(key)
                log.warning("programs: skipped %s: %s", s["path"], s["reason"])
        return cards, skipped

    def find(self, cid: str) -> Card | None:
        return next((c for c in self.cards()[0] if c.id == cid), None)

    def is_self(self, card: Card) -> bool:
        return _norm(card.folder) == _norm(self.app_dir)

    def _invalidate(self):
        with self._lock:
            self._cache = None

    def status_of(self, card: Card, table: dict | None = None) -> str:
        """running / stopped / n/a for one card, read now."""
        if self.is_self(card):
            return "running"
        if card.port:
            return "running" if port_open(card.port) else "stopped"
        if card.start and card.kind in STARTABLE:
            return "running" if self._scan(card, table) else "stopped"
        return "n/a"

    def _scan(self, card: Card, table: dict | None = None) -> list[dict]:
        """Processes started from a no-port card's own files."""
        table = table if table is not None else process_table()
        sigs = signatures(card)
        mine = self._self_tree(table)
        out = []
        for pid in table:
            if pid in mine or pid <= 4:
                continue
            info = proc_info(pid, table, want_cwd=False)
            if info and program_match(info, card, sigs):
                out.append(info)
        return out

    def snapshot(self, force: bool = False) -> dict:
        """The cards and their statuses, reused for STATUS_TTL seconds."""
        with self._lock:
            now = time.time()
            if not force and self._cache is not None and now - self._cache_at < STATUS_TTL:
                return self._cache
            cards, skipped = self.cards()
            table = process_table() if any(c.start and c.kind in STARTABLE for c in cards) else {}
            apps = []
            for c in cards:
                status = self.status_of(c, table)
                apps.append(self._public(c, status, self._foreign(c, status, table)))
            self._cache = {"ok": True, "apps": apps, "skipped": skipped, "families": list(FAMILIES), "at": int(now * 1000)}
            self._cache_at = now
            return self._cache

    def _owned(self, card: Card, pid: int, table: dict) -> bool:
        """Is this listener the card's own program? (A started-here process, or evidence on it or a parent.)
        The answer cannot change for the same process, so it is kept by pid and start time."""
        key = (card.id, pid, proc_created(pid))
        if key in self._owner_cache:
            return self._owner_cache[key]
        chain = chain_of(pid, table)
        rec = self.state.get(card.id)
        ok = any(rec and i["pid"] == rec["pid"] and i["created"] == rec["created"] for i in chain) or any(evidence(i, card) for i in chain)
        if len(self._owner_cache) > 256:
            self._owner_cache.clear()
        self._owner_cache[key] = ok
        return ok

    def _foreign(self, card: Card, status: str, table: dict) -> str | None:
        """When the port of a program that can be started is held by something that is not it: who holds it."""
        if status != "running" or not card.port or not card.start or card.kind not in STARTABLE or self.is_self(card):
            return None
        bad = [p for p in (listeners_on(card.port) or []) if not self._owned(card, p, table)]
        if not bad:
            return None
        info = proc_info(bad[0], table, want_cwd=False)
        return _who(info) if info else f"process {bad[0]}"

    def _public(self, c: Card, status: str, foreign: str | None = None) -> dict:
        me = self.is_self(c)
        folder_kind = c.kind in ("tool", "plugin")
        starting = False
        if status != "running" and c.id in self._starting:
            p = self._popen.get(c.id)
            if time.time() < self._starting[c.id] and p is not None and p.poll() is None:
                starting = True
            else:
                self._starting.pop(c.id, None)
        elif status == "running":
            self._starting.pop(c.id, None)
        return {
            "id": c.id, "name": c.name, "family": c.family, "kind": c.kind, "blurb": c.blurb,
            "port": (self._port_fn() or c.port) if me else c.port,
            "status": status, "starting": starting, "self": me, "foreign": foreign,
            "canStart": bool(c.start) and c.kind in STARTABLE and not me,
            "canStop": bool(c.start) and c.kind in STARTABLE and not me,
            "canOpen": folder_kind or bool(c.open),
            "openLabel": "Open folder" if folder_kind else "Open",
            "actions": c.actions, "folder": c.folder, "card": c.path,
        }

    # -- guards -------------------------------------------------------------

    @staticmethod
    def _self_tree(table: dict) -> set:
        """This process and every parent of it: never ended."""
        out = {os.getpid()}
        cur = os.getpid()
        while cur in table:
            cur = table[cur][0]
            if not cur or cur in out:
                break
            out.add(cur)
        return out

    def _lock_for(self, cid: str) -> threading.Lock:
        with self._lock:
            return self._busy.setdefault(cid, threading.Lock())

    def _lookup(self, cid: str):
        """(card, None) or (None, (http status, error payload))."""
        card = self.find(cid)
        if card is None:
            return None, (404, _err("I do not know a program with that name.", "unknown"))
        if _off_limits(self.cfg, card.folder) or _off_limits(self.cfg, " ".join(card.start["cmd"]) if card.start else ""):
            return None, (403, _err("That program is off limits: it is never started, stopped or opened from here.", "off_limits"))
        return card, None

    # -- start --------------------------------------------------------------

    def start(self, cid: str) -> tuple[int, dict]:
        card, bad = self._lookup(cid)
        if bad:
            return bad
        if self.is_self(card):
            return 400, _err("This is the window you are using.", "self")
        if not card.start or card.kind not in STARTABLE:
            return 400, _err(f"{card.name} has nothing to start. It does not run on its own.", "no_start")
        lk = self._lock_for(card.id)
        if not lk.acquire(blocking=False):
            return 409, _err("I am already working on this one. Wait a moment.", "busy")
        try:
            return self._start(card)
        except Exception:
            log.exception("programs: start failed for %s", card.id)
            return 500, _err("Something went wrong while starting it. The Theater log has the details.", "internal")
        finally:
            lk.release()
            self._invalidate()

    def _start(self, card: Card) -> tuple[int, dict]:
        table = process_table()
        if self.status_of(card, table) == "running":
            if not card.port:
                return 200, _ok(f"{card.name} is already running.", status="running")
            pids = listeners_on(card.port) or []
            if self._is_ours(card, pids, table):
                return 200, _ok(f"{card.name} is already running.", status="running")
            who = ", ".join(_who(i) for i in (proc_info(p, table, False) for p in pids) if i) or "another program"
            return 409, _err(f"Port {card.port} is already in use by {who}, and I cannot tell that it is {card.name}. "
                             "I did not start a second copy. Close that program or change the port, then try again.",
                             "port_taken", port=card.port)
        spec, problem = self._launch_spec(card)
        if problem:
            return 400, _err(problem, "cannot_launch")
        log_path = os.path.join(self.log_dir, card.id + ".log")
        try:
            proc = _spawn(spec["argv"], spec["cwd"], spec["env"], spec["window"], log_path)
        except OSError as exc:
            return 500, _err(f"Windows would not start it: {exc.strerror or exc}.", "spawn_failed")
        self._popen[card.id] = proc
        self.state.set(card.id, proc.pid, proc_created(proc.pid))
        log.info("programs: started %s (pid %s) from %s", card.id, proc.pid, spec["cwd"])
        deadline = time.time() + (START_WAIT if card.port else QUICK_WAIT)
        while time.time() < deadline:
            code = proc.poll()
            if card.port and port_open(card.port):
                self._starting.pop(card.id, None)
                return 200, _ok(f"{card.name} started and is answering on port {card.port}.", status="running")
            if code is not None:
                self.state.drop(card.id)
                tail = _tail(log_path) if spec["window"] == "hidden" else ""
                return 500, _err(f"{card.name} stopped right away (exit code {code})." + (f" It said: {tail}" if tail else ""),
                                 "exited", exitCode=code)
            time.sleep(0.2)
        if card.port:
            self._starting[card.id] = time.time() + STARTING_GRACE
            return 200, _ok(f"{card.name} is still getting ready. It will show as running when port {card.port} answers.",
                            status="stopped", starting=True)
        return 200, _ok(f"{card.name} started.", status="running")

    def _launch_spec(self, card: Card):
        s = card.start
        cwd = s["cwd"]
        if not os.path.isdir(cwd):
            return None, f"The folder {cwd} is missing, so I cannot start {card.name}."
        env = os.environ.copy()
        env.update(s["env"])
        exe = os.path.normpath(s["cmd"][0])
        if os.path.isabs(exe):
            pass
        elif os.sep in exe or "/" in s["cmd"][0]:
            exe = os.path.normpath(os.path.join(card.folder, exe))
        else:
            exe = shutil.which(s["cmd"][0], path=env.get("PATH")) or ""
        if not exe or not os.path.isfile(exe):
            return None, f"I cannot find the program {s['cmd'][0]} that starts {card.name}."
        argv = [exe]
        for a in s["cmd"][1:]:
            p = a if os.path.isabs(a) else os.path.join(cwd, a)
            # a script named relative to the folder is passed in full, so the running program's command line names its folder
            argv.append(os.path.normpath(p) if not a.startswith("-") and os.path.isfile(p) else a)
        return {"argv": argv, "cwd": cwd, "env": env, "window": s["window"]}, None

    def _is_ours(self, card: Card, listener_pids: list, table: dict) -> bool:
        """Is everything on the card's port this card's own (so Start can say 'already running')?"""
        return bool(listener_pids) and all(self._owned(card, lp, table) for lp in listener_pids)

    # -- stop ---------------------------------------------------------------

    def plan_stop(self, card: Card, table: dict | None = None, use_record: bool = True) -> dict:
        """What Stop would end, and why. Never ends anything itself.
        {"ok": True, "targets": []}                      nothing is running
        {"ok": True, "targets": [{pid, created, name, why}]}
        {"ok": False, "error": ..., "code": ...}         it cannot prove the process is the card's"""
        table = table if table is not None else process_table()
        mine = self._self_tree(table)

        def refuse(info: dict, why: str) -> dict:
            return _err(f"I will not stop {_who(info)}: {why}.", "off_limits")

        rec = self.state.get(card.id) if use_record else None
        if rec and rec.get("created") is not None and proc_created(rec["pid"]) == rec["created"] and rec["pid"] in table:
            info = proc_info(rec["pid"], table, False) or {"pid": rec["pid"], "name": table[rec["pid"]][1], "created": rec["created"]}
            if rec["pid"] in mine or (info.get("name") or "").lower() in NEVER_KILL:
                return refuse(info, "it is Agent Theater or part of Windows")
            return {"ok": True, "targets": [{"pid": rec["pid"], "created": rec["created"], "name": info.get("name"),
                                             "why": "this window started it"}]}
        if card.port:
            pids = listeners_on(card.port)
            if pids is None:
                return _err("I could not read which programs are using ports, so I did not stop anything.", "unreadable")
            targets, seen = [], set()
            for lp in pids:
                chain = chain_of(lp, table)
                proof = [evidence(i, card) for i in chain]
                first = next((k for k, w in enumerate(proof) if w), None)
                if first is None:
                    who = _who(chain[0]) if chain else f"process {lp}"
                    return _err(f"Port {card.port} is in use by {who}, and I cannot prove it belongs to {card.name}, "
                                "so I left it alone. Close it from its own window.", "not_proven", port=card.port)
                top = first
                while top + 1 < len(chain) and proof[top + 1]:
                    top += 1
                if any(_off_limits(self.cfg, " ".join(filter(None, (i["cmdline"], i["cwd"], i["exe"])))) for i in chain[: top + 1]):
                    return _err("That program is off limits: it is never stopped from here.", "off_limits")
                tgt = chain[top]
                if tgt["pid"] in mine or tgt["pid"] <= 4 or (tgt.get("name") or "").lower() in NEVER_KILL:
                    return refuse(tgt, "it is Agent Theater, a parent of it, or part of Windows")
                if tgt["pid"] not in seen:
                    seen.add(tgt["pid"])
                    targets.append({"pid": tgt["pid"], "created": tgt["created"], "name": tgt["name"], "why": proof[top]})
            return {"ok": True, "targets": targets}
        if card.start and card.kind in STARTABLE:
            found = self._scan(card, table)
            ids = {i["pid"] for i in found}
            targets = []
            for i in found:
                if i["ppid"] in ids:
                    continue
                if i["pid"] in mine:
                    return refuse(i, "it is Agent Theater or a parent of it")
                targets.append({"pid": i["pid"], "created": i["created"], "name": i["name"],
                                "why": "it was started from the program's own files"})
            return {"ok": True, "targets": targets}
        return {"ok": True, "targets": []}

    def stop(self, cid: str) -> tuple[int, dict]:
        card, bad = self._lookup(cid)
        if bad:
            return bad
        if self.is_self(card):
            return 400, _err("This is the window you are using. Close it like any other window.", "self")
        if not card.start or card.kind not in STARTABLE:
            return 400, _err(f"{card.name} does not run on its own, so there is nothing to stop.", "no_stop")
        lk = self._lock_for(card.id)
        if not lk.acquire(blocking=False):
            return 409, _err("I am already working on this one. Wait a moment.", "busy")
        try:
            return self._stop(card)
        except Exception:
            log.exception("programs: stop failed for %s", card.id)
            return 500, _err("Something went wrong while stopping it. The Theater log has the details.", "internal")
        finally:
            lk.release()
            self._invalidate()

    def _stop(self, card: Card) -> tuple[int, dict]:
        killed: list = []
        for rnd in range(3):
            plan = self.plan_stop(card, use_record=(rnd == 0))
            if not plan["ok"]:
                code = plan.get("code", "error")
                http = {"not_proven": 409, "off_limits": 403}.get(code, 500)
                if killed:
                    return http, _err(f"I stopped part of it, but then: {plan['error']}", code)
                return http, plan
            if not plan["targets"]:
                break
            for t in plan["targets"]:
                if proc_created(t["pid"]) != t["created"]:
                    continue   # gone already, or the number now belongs to another process
                ok = _kill_tree(t["pid"])
                log.info("programs: stop %s: taskkill /T /F pid %s (%s, %s): %s", card.id, t["pid"], t["name"], t["why"],
                         "ok" if ok else "failed")
                killed.append(t["pid"])
            end = time.time() + 6.0
            while time.time() < end and self.status_of(card) == "running":
                time.sleep(0.2)
            if self.status_of(card) != "running":
                break
        self._popen.pop(card.id, None)
        self._starting.pop(card.id, None)
        if self.status_of(card) == "running":
            where = f" It is still using port {card.port}." if card.port else ""
            return 500, _err(f"I tried to stop {card.name}, but it is still running.{where}", "still_running")
        self.state.drop(card.id)
        if not killed:
            return 200, _ok(f"{card.name} was not running.", status="stopped")
        return 200, _ok(f"{card.name} stopped.", status="stopped")

    # -- open ---------------------------------------------------------------

    def open(self, cid: str) -> tuple[int, dict]:
        card, bad = self._lookup(cid)
        if bad:
            return bad
        try:
            if card.kind in ("tool", "plugin"):
                self.opener(card.folder)
                return 200, _ok(f"Opened the folder of {card.name}.")
            if not card.open:
                return 400, _err(f"{card.name} has nothing to open.", "no_open")
            if card.open_is_url:
                if card.kind == "server" and self.status_of(card) != "running":
                    return 409, _err(f"{card.name} is not running yet. Press Start first.", "not_running")
                self.opener(card.open)
                return 200, _ok(f"Opened {card.name} in your browser.")
            target = os.path.normpath(os.path.join(card.folder, card.open))
            if not os.path.exists(target):
                return 404, _err(f"I cannot find {card.open}. It may have moved.", "missing")
            if os.path.splitext(target)[1].lower() in EXEC_EXT:
                return 400, _err(f"{card.open} is a program file. Use Start for that, not Open.", "no_open")
            self.opener(target)
            return 200, _ok(f"Opened {os.path.basename(target)}.")
        except OSError as exc:
            return 500, _err(f"Windows could not open it: {exc.strerror or exc}.", "open_failed")
