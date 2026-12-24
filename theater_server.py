# -*- coding: utf-8 -*-
"""Agent Theater HTTP server: the page, a JSON snapshot, a Server-Sent-Events stream,
cached images, and range-capable serving of registered media files.

Standard library only. Listens on 127.0.0.1 with SO_EXCLUSIVEADDRUSE so two copies can
never silently share a port on Windows.
"""
from __future__ import annotations

import argparse
import http.client
import json
import logging
import logging.handlers
import mimetypes
import os
import queue
import re
import select
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import theater_apps
import theater_core as core
from theater_core import APP_DIR, MEDIA_EXT, VID_EXT, Engine, ext_of

log = logging.getLogger("theater")

CONTENT_TYPES = {
    "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp", "gif": "image/gif",
    "bmp": "image/bmp", "svg": "image/svg+xml", "avif": "image/avif",
    "mp4": "video/mp4", "webm": "video/webm", "mov": "video/mp4", "m4v": "video/mp4",
    "mkv": "video/x-matroska", "avi": "video/x-msvideo",
    "wav": "audio/wav", "mp3": "audio/mpeg", "ogg": "audio/ogg", "flac": "audio/flac",
    "m4a": "audio/mp4", "aac": "audio/aac", "opus": "audio/ogg",
}
STATIC_TYPES = {".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                ".html": "text/html; charset=utf-8", ".ico": "image/x-icon", ".svg": "image/svg+xml"}
CACHE_NAME_RE = re.compile(r"^[0-9a-f]{16}\.(?:png|jpg|webp|gif)$")
STATIC_NAME_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")


# --------------------------------------------------------------------------- CLI + config

def parse_args(argv=None):
    ap = argparse.ArgumentParser(prog="theater", description="Agent Theater: watch every open Claude Code session and the media its agents touch.")
    ap.add_argument("--claude-home", help="Claude data folder (default: ~/.claude, or config.json)")
    ap.add_argument("--port", type=int, help="port to listen on (default 8765; the next 10 are tried if taken; 0 = any free port)")
    ap.add_argument("--no-window", action="store_true", help="run the server only, without a window")
    ap.add_argument("--config", help="path to a config.json (default: the one beside theater.pyw)")
    ap.add_argument("--debug", action="store_true", help="enable the browser dev tools (F12) in the window")
    ap.add_argument("--ensure", action="store_true",
                    help="for the SessionStart hook: if Agent Theater is not running, start it detached; never opens a second window; prints nothing")
    return ap.parse_args(argv)


def build_config(args) -> dict:
    return core.load_config(args.config, {"claude_home": args.claude_home, "port": args.port})


def setup_logging(log_file: str | None = None, level=logging.INFO):
    root = logging.getLogger("theater")
    root.setLevel(level)
    for h in list(root.handlers):
        root.removeHandler(h)
    if log_file:
        os.makedirs(os.path.dirname(log_file), exist_ok=True)
        h = logging.handlers.RotatingFileHandler(log_file, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    else:
        h = logging.NullHandler()
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    root.addHandler(h)
    root.propagate = False


# --------------------------------------------------------------------------- tiny client helpers

def http_get(port: int, path: str, timeout: float = 1.0, headers: dict | None = None):
    """(status, headers dict, body bytes) from 127.0.0.1:port, no proxies involved."""
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        c.request("GET", path, headers=headers or {})
        r = c.getresponse()
        body = r.read()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, body
    finally:
        c.close()


def find_running(start_port: int, tries: int = 11, timeout: float = 0.7):
    """Port of an already-running Agent Theater server, or None."""
    ports = [start_port] if start_port == 0 else range(start_port, start_port + tries)
    for p in ports:
        try:
            status, _h, body = http_get(p, "/api/ping", timeout)
        except (OSError, http.client.HTTPException):
            continue
        if status == 200 and body.strip() == b"agent-theater":
            return p
    return None


# --------------------------------------------------------------------------- server

class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False   # on Windows SO_REUSEADDR would let two servers share a port
    request_queue_size = 64

    def __init__(self, addr, handler, app):
        self.app = app
        super().__init__(addr, handler)

    def server_bind(self):
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        self.socket.bind(self.server_address)
        self.server_address = self.socket.getsockname()
        self.server_name = self.server_address[0]   # skip getfqdn(): it can stall on Windows
        self.server_port = self.server_address[1]

    def handle_error(self, request, client_address):  # dropped connections are normal here
        log.debug("connection error from %s", client_address, exc_info=True)


class TheaterServer:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.engine = Engine(cfg)
        self.apps = theater_apps.Apps(cfg, APP_DIR, lambda: self.port)   # the Programs view
        self.httpd: _Server | None = None
        self.port = 0
        self.stopping = False
        self.phone = None   # the read-only phone server (theater_phone.py)
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    def _bind(self, port: int) -> _Server:
        last = None
        skip = int((self.cfg.get("phone") or {}).get("port") or 8766)   # the phone server's port is not ours to take
        for p in ([0] if port == 0 else range(port, port + 11)):
            if p == skip and p != port:
                continue
            try:
                return _Server(("127.0.0.1", p), Handler, self)
            except OSError as exc:   # 10048 in use / 10013 exclusive-use clash: try the next port
                last = exc
        raise last or OSError("no free port")

    def start(self):
        self.httpd = self._bind(int(self.cfg.get("port", 8765)))
        self.port = self.httpd.server_address[1]
        self.engine.start()
        self._thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.2},
                                        name="theater-http", daemon=True)
        self._thread.start()
        log.info("Agent Theater serving on %s (claude home %s)", self.url, self.engine.home)
        try:
            import theater_phone
            self.phone = theater_phone.PhoneServer(self, self.cfg).start()
        except Exception:
            log.exception("phone server did not start")
        return self

    def stop(self):
        self.stopping = True
        try:
            if self.phone:
                self.phone.stop()
        except Exception:
            pass
        try:
            if self.httpd:
                self.httpd.shutdown()
                self.httpd.server_close()
        except Exception:
            pass
        self.engine.stop()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "AgentTheater/1.0"
    timeout = 90

    # -- plumbing -----------------------------------------------------------

    def log_message(self, fmt, *args):  # never write to a console (there is none under pythonw)
        pass

    @property
    def app(self) -> TheaterServer:
        return self.server.app

    @property
    def engine(self) -> Engine:
        return self.server.app.engine

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").lower()
        port = self.app.port
        return host in (f"127.0.0.1:{port}", f"localhost:{port}", "127.0.0.1", "localhost")

    def _origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin or origin == "null":
            return origin is None
        try:
            u = urlsplit(origin)
            return u.hostname in ("127.0.0.1", "localhost") and (u.port == self.app.port)
        except ValueError:
            return False

    def _send(self, code: int, body: bytes = b"", ctype: str = "text/plain; charset=utf-8",
              extra: dict | None = None, head_only: bool = False):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if not head_only and body:
            self.wfile.write(body)

    def _json(self, obj, code: int = 200, head_only: bool = False):
        body = json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8", head_only=head_only)

    # -- routing ------------------------------------------------------------

    def do_HEAD(self):
        self._route(head_only=True)

    def do_GET(self):
        self._route(head_only=False)

    def do_POST(self):
        if not self._host_ok() or not self._origin_ok():
            return self._send(403, b"forbidden")
        u = urlsplit(self.path)
        raw = b""
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n:
                raw = self.rfile.read(min(n, 65536))
        except (ValueError, OSError):
            pass
        if u.path in ("/api/open", "/api/reveal"):
            return self._open_or_reveal(u, reveal=u.path == "/api/reveal")
        if u.path in ("/api/apps/start", "/api/apps/stop", "/api/apps/open"):
            return self._apps_post(u, raw)
        self._send(404, b"not found")

    def _route(self, head_only: bool):
        try:
            if not self._host_ok():
                return self._send(403, b"bad host", head_only=head_only)
            u = urlsplit(self.path)
            p = u.path
            if p in ("/", "/index.html"):
                return self._static_file(os.path.join(APP_DIR, "index.html"), head_only)
            if p == "/api/ping":
                return self._send(200, b"agent-theater", head_only=head_only)
            if p == "/api/state":
                return self._json(self.engine.snapshot(), head_only=head_only)
            if p == "/api/tape":
                return self._json(self.engine.tape_snapshot(), head_only=head_only)
            if p == "/api/handoff":
                item = self.engine.handoff((parse_qs(u.query).get("o") or [""])[0])
                return self._json(item or {"error": "not found"}, 200 if item else 404, head_only=head_only)
            if p == "/api/apps":
                return self._json(self.app.apps.snapshot(), head_only=head_only)
            if p == "/api/history":
                q = parse_qs(u.query)
                try:
                    limit = max(1, min(1000, int((q.get("limit") or ["200"])[0])))
                except ValueError:
                    limit = 200
                return self._json(self.engine.history_list((q.get("q") or [""])[0], (q.get("day") or [""])[0], limit),
                                  head_only=head_only)
            if p == "/api/history/item":
                item = self.engine.history_item((parse_qs(u.query).get("id") or [""])[0])
                if item is None:
                    return self._json({"error": "not found"}, 404, head_only=head_only)
                return self._json(item, head_only=head_only)
            if p == "/api/stream":
                return self._sse()
            if p.startswith("/cache/"):
                name = p[len("/cache/"):]
                if not CACHE_NAME_RE.match(name):
                    return self._send(404, b"not found", head_only=head_only)
                # content-addressed (the name is a hash of the data): safe to keep for a long time
                return self._serve_media(os.path.join(self.engine.cache_dir, name), head_only,
                                         "private, max-age=31536000, immutable")
            if p == "/file":
                return self._file_route(u, head_only)
            if p == "/thumb":
                return self._file_route(u, head_only, thumb=True)
            if p.startswith("/static/"):
                name = p[len("/static/"):]
                if not STATIC_NAME_RE.match(name):
                    return self._send(404, b"not found", head_only=head_only)
                return self._static_file(os.path.join(APP_DIR, "static", name), head_only)
            if p == "/favicon.ico":
                return self._static_file(os.path.join(APP_DIR, "icon.ico"), head_only)
            self._send(404, b"not found", head_only=head_only)
        except (ConnectionError, socket.timeout):
            self.close_connection = True
        except Exception:
            log.exception("request failed: %s", self.path)
            try:
                self._send(500, b"server error", head_only=head_only)
            except Exception:
                self.close_connection = True

    # -- static -------------------------------------------------------------

    def _static_file(self, path: str, head_only: bool):
        try:
            with open(path, "rb") as f:
                body = f.read()
        except OSError:
            return self._send(404, b"not found", head_only=head_only)
        ctype = STATIC_TYPES.get(os.path.splitext(path)[1].lower()) or mimetypes.guess_type(path)[0] or "application/octet-stream"
        self._send(200, body, ctype, head_only=head_only)

    # -- media --------------------------------------------------------------

    def _file_route(self, u, head_only: bool, thumb: bool = False):
        q = parse_qs(u.query)
        p = (q.get("p") or [""])[0]
        real = self.engine.registered_path(p)
        if not real and p and ext_of(p) in MEDIA_EXT and self.engine.history_allows(p):
            real = p   # media of a kept history record, though no live card shows it any more
        if not real or ext_of(real) not in MEDIA_EXT or ext_of(p) not in MEDIA_EXT:
            return self._send(403, b"not a media file this server has shown", head_only=head_only)
        # the page's URLs carry v=<size>-<mtime>, which changes whenever the file does
        cc = "private, max-age=3600" if (q.get("v") or [""])[0] else "no-cache"
        if thumb:   # a small cached copy for the filmstrip; the original when one cannot be made
            small = self.engine.thumb_for(real)
            if small:
                return self._serve_media(small, head_only, cc)
            if ext_of(real) in VID_EXT:   # no still frame could be made: say so, never send the whole clip as a picture
                return self._send(404, b"no poster", head_only=head_only)
        self._serve_media(real, head_only, cc)

    def _serve_media(self, path: str, head_only: bool, cache_control: str = "no-cache"):
        try:
            size = os.path.getsize(path)
            f = open(path, "rb")
        except OSError:
            return self._send(404, b"gone", head_only=head_only)
        with f:
            ctype = CONTENT_TYPES.get(ext_of(path)) or "application/octet-stream"
            start, end, status = 0, size - 1, 200
            rng = self.headers.get("Range")
            if rng and rng.lower().startswith("bytes="):
                spec = rng[6:].split(",")[0].strip()
                a, _, b = spec.partition("-")
                try:
                    if a == "" and b:
                        start = max(0, size - int(b))
                    else:
                        start = int(a)
                        end = int(b) if b else size - 1
                except ValueError:
                    start, end = 0, size - 1
                else:
                    end = min(end, size - 1)
                    if size == 0 or start > end or start >= size:
                        return self._send(416, b"", extra={"Content-Range": f"bytes */{size}"}, head_only=head_only)
                    status = 206
            length = end - start + 1 if size else 0
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Cache-Control", cache_control)
            self.send_header("X-Content-Type-Options", "nosniff")
            if not ctype.startswith(("video/", "audio/", "image/png", "image/jpeg", "image/webp", "image/gif")):
                # an SVG opened directly cannot run script. Plain pictures and clips go without the header:
                # iPhone Safari shows nothing for media that carries it.
                self.send_header("Content-Security-Policy", "sandbox")
            self.end_headers()
            if head_only or not length:
                return
            f.seek(start)
            left = length
            while left > 0:
                chunk = f.read(min(262144, left))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (ConnectionError, socket.timeout, OSError):
                    self.close_connection = True
                    return
                left -= len(chunk)

    def _apps_post(self, u, raw: bytes):
        """POST /api/apps/start|stop|open with {"id": "<card id>"} (or ?id=). The work is in theater_apps."""
        action = u.path.rsplit("/", 1)[-1]
        cid = ""
        try:
            data = json.loads(raw.decode("utf-8")) if raw.strip() else {}
            if isinstance(data, dict):
                cid = str(data.get("id") or "")
        except (ValueError, UnicodeDecodeError):
            return self._json({"ok": False, "error": "I could not read that request.", "code": "bad_request"}, 400)
        cid = cid or (parse_qs(u.query).get("id") or [""])[0]
        if not cid:
            return self._json({"ok": False, "error": "Say which program, with its id.", "code": "bad_request"}, 400)
        try:
            code, payload = getattr(self.app.apps, action)(cid)
        except Exception:
            log.exception("apps %s failed: %s", action, cid)
            return self._json({"ok": False, "error": "Something went wrong. The Theater log has the details.", "code": "internal"}, 500)
        self._json(payload, code)

    def _open_or_reveal(self, u, reveal: bool):
        q = parse_qs(u.query)
        p = (q.get("p") or [""])[0]
        real = self.engine.registered_path(p)
        if not real or ext_of(real) not in MEDIA_EXT:
            return self._json({"ok": False, "error": "not a registered media file"}, 403)
        if not os.path.isfile(real):
            return self._json({"ok": False, "error": "file is gone"}, 404)
        try:
            if reveal:
                subprocess.Popen('explorer /select,"%s"' % real.replace("/", "\\"))
            elif hasattr(os, "startfile"):
                os.startfile(real)  # type: ignore[attr-defined]
            else:
                return self._json({"ok": False, "error": "open is Windows-only"}, 501)
        except OSError as exc:
            return self._json({"ok": False, "error": str(exc)}, 500)
        self._json({"ok": True})

    # -- server-sent events ---------------------------------------------------

    def _peer_closed(self) -> bool:
        """True when the browser has hung up. An EventSource never sends after its request,
        so 'readable' means end-of-stream. This notices a closed window within a second
        instead of waiting for the next keepalive write to fail."""
        try:
            r, _w, _x = select.select([self.connection], [], [], 0)
            if r:
                return self.connection.recv(1, socket.MSG_PEEK) == b""
        except (OSError, ValueError):
            return True
        return False

    def _sse(self):
        eng = self.engine
        q = eng.subscribe()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True
        eng.client_connected()
        try:
            self.wfile.write(b"retry: 2000\n: connected\n\n")
            last = time.time()
            while not self.app.stopping:
                try:
                    payload = q.get(timeout=1.0)
                except queue.Empty:
                    if self._peer_closed():
                        break
                    if time.time() - last >= 15.0:
                        self.wfile.write(b": keepalive\n\n")
                        last = time.time()
                    continue
                if payload == "__drop__":
                    break
                self.wfile.write(b"data: " + payload.encode("utf-8") + b"\n\n")
                last = time.time()
        except (ConnectionError, socket.timeout, OSError):
            pass
        finally:
            eng.unsubscribe(q)
            eng.client_gone()
