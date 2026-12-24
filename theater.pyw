# -*- coding: utf-8 -*-
"""Agent Theater launcher.

  pythonw theater.pyw                 open the window (starts the server too)
  python  theater.pyw --no-window     server only
  options: --claude-home DIR  --port N  --config FILE  --debug

Single instance: if a server already answers /api/ping on the configured port (or the next
ten), a window is opened on that server instead of starting a second one.
The process exits when the window closes.
"""
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import theater_server as srv  # noqa: E402

EDGE_PATHS = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)
WEBVIEW2_KEYS = (
    "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}",   # WebView2 Runtime
    "{2CD8A007-E189-409D-A2C8-9AF4EF3C72AA}",   # beta
)


def say(*parts):
    """print() that survives pythonw, where there is no console."""
    try:
        if sys.stdout:
            print(*parts, flush=True)
    except Exception:
        pass


def webview2_installed() -> bool:
    try:
        import winreg
    except ImportError:
        return False
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for base in (r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients", r"SOFTWARE\Microsoft\EdgeUpdate\Clients"):
            for key in WEBVIEW2_KEYS:
                try:
                    with winreg.OpenKey(hive, base + "\\" + key) as k:
                        if winreg.QueryValueEx(k, "pv")[0]:
                            return True
                except OSError:
                    continue
    return False


def set_app_id():
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("AgentTheater.App")
    except Exception:
        pass


def wait_for_clients_to_leave(app, grace: float = 1.5, quiet: float = 4.0):
    """The window closed. If another window (opened by a second launch) is still attached
    to this server, stay up for it; otherwise exit right away."""
    time.sleep(grace)   # the closed window's own stream drops within a second
    if app.engine.sse_count == 0:
        return
    idle_since = None
    while True:
        if app.engine.sse_count > 0:
            idle_since = None
        else:
            idle_since = idle_since or time.time()
            if time.time() - idle_since >= quiet:
                return
        time.sleep(1.0)


def run_edge(url: str, app, idle_limit: float = 60.0) -> int:
    """Fallback window: Edge in app mode with its own profile. Exits when no page has been
    connected to the event stream for `idle_limit` seconds."""
    exe = next((p for p in EDGE_PATHS if os.path.isfile(p)), None)
    if not exe:
        import webbrowser
        webbrowser.open(url)
        if app is None:
            return 0
        exe = None
    proc = None
    if exe:
        profile = os.path.join(HERE, ".edge-profile")
        proc = subprocess.Popen([
            exe, f"--app={url}", f"--user-data-dir={profile}", "--no-first-run",
            "--no-default-browser-check", "--window-size=1600,1000",
            "--autoplay-policy=no-user-gesture-required",
        ])
    if app is None:
        if proc:
            proc.wait()
        return 0
    last_seen = time.time()
    while True:
        time.sleep(min(2.0, max(0.1, idle_limit / 4)))
        if app.engine.sse_count > 0:
            last_seen = time.time()
        elif time.time() - last_seen > idle_limit:
            break
    if proc and proc.poll() is None:   # our own process only, by PID
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
    app.stop()
    return 0


def run_window(url: str, app, args) -> int:
    try:
        import webview
    except Exception as exc:
        srv.log.warning("pywebview unavailable (%s); using Edge app mode", exc)
        return run_edge(url, app)
    if not webview2_installed():
        srv.log.warning("WebView2 runtime not found; using Edge app mode")
        return run_edge(url, app)
    # let new audio autoplay without a click once the Sound toggle is on
    os.environ.setdefault("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "--autoplay-policy=no-user-gesture-required")
    set_app_id()
    icon = os.path.join(HERE, "icon.ico")
    try:
        webview.create_window("Agent Theater", url, width=1600, height=1000, min_size=(900, 600),
                              background_color="#0a0a0d", text_select=True, zoomable=True)
        webview.start(private_mode=False, storage_path=os.path.join(HERE, ".webview"),
                      icon=icon if os.path.isfile(icon) else None, debug=bool(args.debug))
    except Exception:
        srv.log.exception("pywebview failed; using Edge app mode")
        return run_edge(url, app)
    if app is not None:
        wait_for_clients_to_leave(app)
        app.stop()
    return 0


def _launch_detached(log) -> bool:
    """Start `pythonw theater.pyw` outside the caller's process tree, so it outlives the Claude
    session whose hook started it. WMI Win32_Process.Create (parent = WmiPrvSE) first; a detached
    Popen as the fallback."""
    import base64
    exe = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.isfile(exe):
        exe = sys.executable
    script = os.path.join(HERE, "theater.pyw")
    cmdline = f'"{exe}" "{script}"'.replace("'", "''")
    here = HERE.replace("'", "''")
    ps = ("$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments "
          f"@{{ CommandLine = '{cmdline}'; CurrentDirectory = '{here}' }}; exit [int]$r.ReturnValue")
    no_window = 0x08000000  # CREATE_NO_WINDOW
    try:
        r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand",
                            base64.b64encode(ps.encode("utf-16-le")).decode("ascii")],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=no_window, timeout=20)
        if r.returncode == 0:
            log.info("ensure: started Agent Theater via WMI")
            return True
        log.warning("ensure: WMI create returned %s; trying a detached Popen", r.returncode)
    except Exception as exc:
        log.warning("ensure: WMI launch failed (%s); trying a detached Popen", exc)
    detached, new_group, breakaway = 0x00000008, 0x00000200, 0x01000000
    for flags in (detached | new_group | breakaway, detached | new_group):
        try:
            subprocess.Popen([exe, script], cwd=HERE, close_fds=True, creationflags=flags,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            log.info("ensure: started Agent Theater via Popen (flags %#x)", flags)
            return True
        except OSError as exc:
            log.warning("ensure: Popen flags %#x failed (%s)", flags, exc)
    return False


def ensure(cfg) -> int:
    """SessionStart hook entry: make sure Agent Theater is open. Quiet (hook stdout becomes model
    context), fast, and safe when several sessions start at once."""
    log = srv.log
    entry = os.environ.get("CLAUDE_CODE_ENTRYPOINT", "")
    log.info("ensure: hook fired (entrypoint=%s)", entry or "?")
    if entry.startswith("sdk"):         # headless `claude -p` runs: don't pop a window for them
        return 0
    if cfg.get("autostart") is False:    # config.json switch to turn the hook off without editing settings
        return 0
    if srv.find_running(cfg["port"], timeout=0.4) is not None:
        return 0
    os.makedirs(os.path.join(HERE, ".tmp"), exist_ok=True)
    lock = os.path.join(HERE, ".tmp", "ensure.lock")
    for _ in range(2):
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except FileExistsError:
            try:
                if time.time() - os.stat(lock).st_mtime < 20:   # another session is launching it right now
                    return 0
                os.remove(lock)                                  # stale lock from an old run
            except OSError:
                return 0
    else:
        return 0
    _launch_detached(log)   # the lock expires on its own after 20 s, covering the window's startup
    return 0


def main(argv=None) -> int:
    args = srv.parse_args(argv)
    cfg = srv.build_config(args)
    srv.setup_logging(os.path.join(HERE, ".tmp", "theater.log"))
    if args.ensure:
        return ensure(cfg)
    existing = srv.find_running(cfg["port"])
    app = None
    if existing is not None:
        url = f"http://127.0.0.1:{existing}/"
        srv.log.info("Agent Theater already running at %s", url)
        if args.no_window:
            say("Agent Theater already running at", url)
            return 0
    else:
        app = srv.TheaterServer(cfg).start()
        url = app.url
        say("Agent Theater serving on", url)
        if args.no_window:
            try:
                while True:
                    time.sleep(1.0)
            except KeyboardInterrupt:
                pass
            app.stop()
            return 0
    return run_window(url, app, args)


def _crash_log(exc_text: str):
    """Under pythonw nobody sees a traceback, so leave one next to the log."""
    try:
        os.makedirs(os.path.join(HERE, ".tmp"), exist_ok=True)
        with open(os.path.join(HERE, ".tmp", "theater-crash.txt"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + exc_text + "\n")
    except OSError:
        pass


if __name__ == "__main__":
    try:
        code = main()
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else 0
    except BaseException:
        import traceback
        _crash_log(traceback.format_exc())
        code = 1
    if sys.stdout:
        try:
            sys.stdout.flush()
        except Exception:
            pass
    os._exit(code or 0)
