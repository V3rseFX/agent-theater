# -*- coding: utf-8 -*-
"""Agent Theater phone view: a second, READ-ONLY web server for the owner's phone.

It is reached through Tailscale Serve (HTTPS outside, plain HTTP to 127.0.0.1 here), so it only ever binds
127.0.0.1. Security rules, in order of importance:

  * GET and HEAD only. Every other method is 405.
  * Default deny. Only the routes listed in ROUTES exist; everything else is 404.
  * Strict Host check (127.0.0.1, localhost, and the names in phone.hosts). Anything else is 403.
  * Nothing here starts, stops, opens or reveals anything (no /api/apps, /api/open, /api/reveal).
  * /file and /thumb serve only media the engine has emitted or the history allows, and only media extensions.
  * Static files: exactly phone.js and phone.css; the page: exactly phone.html. No directory lookups.

Standard library only. The desktop Handler's plumbing (send, media ranges, SSE) is reused by subclassing it.
"""
from __future__ import annotations

import logging
import os
import re
import threading
from urllib.parse import parse_qs, urlsplit

import theater_server as srv
from theater_core import APP_DIR, MEDIA_EXT, VID_EXT, ext_of

log = logging.getLogger("theater")

DEFAULT_PORT = 8766
DEFAULT_HOSTS: list[str] = []      # your own tailnet name goes in config.json, "phone": {"hosts": [...]}
MAX_SSE = 8                       # a phone needs one stream; a few spare for reconnect overlap
STATIC_FILES = {                  # exact request path -> (file name, content type)
    "/": ("phone.html", "text/html; charset=utf-8"),
    "/static/phone.js": ("phone.js", "text/javascript; charset=utf-8"),
    "/static/phone.css": ("phone.css", "text/css; charset=utf-8"),
}
ROUTES = ("/", "/static/phone.js", "/static/phone.css", "/api/ping", "/api/state", "/api/stream",
          "/api/history", "/api/history/item", "/file", "/thumb")   # plus /cache/<name>
HOST_RE = re.compile(r"^([a-z0-9.\-]+)(?::(\d{1,5}))?$")
PAGE_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; media-src 'self'; "
            "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


class PhoneHandler(srv.Handler):
    server_version = "AgentTheaterPhone/1.0"

    # -- who may talk to us -------------------------------------------------------

    @property
    def phone(self) -> "PhoneServer":
        return self.server.phone

    def _host_ok(self) -> bool:
        m = HOST_RE.match((self.headers.get("Host") or "").strip().lower())
        if not m:
            return False
        name, port = m.group(1), m.group(2)
        if name in ("127.0.0.1", "localhost"):
            return port is None or int(port) == self.phone.port
        return name in self.phone.hosts   # a tailnet name: Tailscale Serve may or may not add its port

    # -- methods: GET and HEAD only ---------------------------------------------------

    def _no_method(self):
        self.close_connection = True
        self._send(405, b"read only", extra={"Allow": "GET, HEAD"})

    do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_TRACE = do_CONNECT = _no_method

    def _send(self, code, body=b"", ctype="text/plain; charset=utf-8", extra=None, head_only=False):
        extra = dict(extra or {})
        extra.setdefault("Referrer-Policy", "no-referrer")
        extra.setdefault("X-Frame-Options", "DENY")
        super()._send(code, body, ctype, extra, head_only)

    # -- the allow-list ---------------------------------------------------------------

    def _route(self, head_only: bool):
        try:
            if not self._host_ok():
                return self._send(403, b"bad host", head_only=head_only)
            u = urlsplit(self.path)
            p = u.path
            hit = STATIC_FILES.get(p)
            if hit:
                return self._phone_file(hit, head_only)
            if p == "/api/ping":
                return self._send(200, b"agent-theater-phone", head_only=head_only)
            if p == "/api/state":
                return self._json(self.engine.snapshot(), head_only=head_only)
            if p == "/api/stream":
                return self._phone_stream(head_only)
            if p == "/api/history":
                return self._history(u, head_only)
            if p == "/api/history/item":
                return self._history_item(u, head_only)
            if p.startswith("/cache/"):
                name = p[len("/cache/"):]
                if not srv.CACHE_NAME_RE.match(name):
                    return self._send(404, b"not found", head_only=head_only)
                return self._serve_media(os.path.join(self.engine.cache_dir, name), head_only,
                                         "private, max-age=31536000, immutable")
            if p in ("/file", "/thumb"):
                return self._phone_media(u, head_only, thumb=p == "/thumb")
            self._send(404, b"not found", head_only=head_only)
        except (ConnectionError, OSError):
            self.close_connection = True
        except Exception:
            log.exception("phone request failed: %s", self.path)
            try:
                self._send(500, b"server error", head_only=head_only)
            except Exception:
                self.close_connection = True

    def _phone_file(self, hit, head_only: bool):
        name, ctype = hit
        try:
            with open(os.path.join(APP_DIR, "static", name), "rb") as f:
                body = f.read()
        except OSError:
            return self._send(404, b"not found", head_only=head_only)
        extra = {"Content-Security-Policy": PAGE_CSP} if name == "phone.html" else None
        self._send(200, body, ctype, extra, head_only)

    def _phone_stream(self, head_only: bool):
        if head_only:
            return self._send(200, b"", "text/event-stream; charset=utf-8", head_only=True)
        if not self.phone.sse_slots.acquire(blocking=False):
            return self._send(503, b"too many streams")
        try:
            self._sse()
        finally:
            self.phone.sse_slots.release()

    def _history(self, u, head_only: bool):
        q = parse_qs(u.query)
        text = (q.get("q") or [""])[0][:200]
        day = (q.get("day") or [""])[0][:10]
        try:
            limit = max(1, min(500, int((q.get("limit") or ["200"])[0])))
        except ValueError:
            limit = 200
        data = None
        try:
            fn = getattr(self.engine, "history_list", None)
            if fn is not None:
                data = fn(text, day, limit)
        except Exception:
            log.exception("phone history list failed")
        self._json(data if isinstance(data, dict) else {"days": [], "total": 0}, head_only=head_only)

    def _history_item(self, u, head_only: bool):
        rid = (parse_qs(u.query).get("id") or [""])[0][:200]
        item = None
        fn = getattr(self.engine, "history_item", None)
        if fn is not None and rid:
            try:
                item = fn(rid)
            except Exception:
                log.exception("phone history get failed")
        if not item:
            return self._json({"error": "not found"}, 404, head_only=head_only)
        self._json(item, head_only=head_only)

    def _history_allows(self, p: str) -> bool:
        fn = getattr(self.engine, "history_allows", None)
        try:
            return bool(fn and p and fn(p))
        except Exception:
            return False

    def _phone_media(self, u, head_only: bool, thumb: bool):
        q = parse_qs(u.query)
        p = (q.get("p") or [""])[0]
        real = self.engine.registered_path(p)
        if not real and p and ext_of(p) in MEDIA_EXT and self._history_allows(p):
            real = p
        if not real or ext_of(real) not in MEDIA_EXT or ext_of(p) not in MEDIA_EXT or not os.path.isfile(real):
            return self._send(403, b"not a media file this server has shown", head_only=head_only)
        cc = "private, max-age=3600" if (q.get("v") or [""])[0] else "no-cache"
        if thumb:
            small = self.engine.thumb_for(real)
            if small:
                return self._serve_media(small, head_only, cc)
            if ext_of(real) in VID_EXT:   # no still frame could be made: say so, never send the whole clip as a picture
                return self._send(404, b"no poster", head_only=head_only)
        self._serve_media(real, head_only, cc)


class PhoneServer:
    def __init__(self, app, cfg: dict):
        cfg = cfg or {}
        if isinstance(cfg.get("phone"), dict):
            pc = cfg["phone"]                       # the whole config.json was passed
        elif "claude_home" not in cfg and any(k in cfg for k in ("hosts", "enabled", "port")):
            pc = cfg                                # just the "phone" section
        else:
            pc = {}
        self.app = app
        self.enabled = bool(pc.get("enabled", False))
        try:
            self.port = int(pc.get("port", DEFAULT_PORT))
        except (TypeError, ValueError):
            self.port = DEFAULT_PORT
        hosts = pc.get("hosts", DEFAULT_HOSTS)
        if isinstance(hosts, str):
            hosts = [hosts]
        self.hosts = {str(h).strip().lower().split(":")[0] for h in (hosts or []) if str(h).strip()}
        self.sse_slots = threading.BoundedSemaphore(MAX_SSE)
        self.httpd = None
        self.ok = False
        self._thread: threading.Thread | None = None

    @property
    def stopping(self) -> bool:      # read by the shared SSE loop through `self.app.stopping`
        return bool(getattr(self.app, "stopping", False))

    def start(self) -> "PhoneServer":
        if not self.enabled:
            log.info("phone view is off (phone.enabled is false)")
            return self
        try:
            httpd = srv._Server(("127.0.0.1", self.port), PhoneHandler, self.app)
        except OSError as exc:
            log.error("phone view could not bind 127.0.0.1:%s (%s); the desktop app keeps working", self.port, exc)
            return self
        httpd.phone = self
        self.httpd = httpd
        self.port = httpd.server_address[1]
        self._thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.2},
                                        name="theater-phone", daemon=True)
        self._thread.start()
        self.ok = True
        log.info("phone view serving on http://127.0.0.1:%s/ for hosts %s", self.port, sorted(self.hosts))
        return self

    def stop(self) -> None:
        self.ok = False
        h, self.httpd = self.httpd, None
        if h is not None:
            try:
                h.shutdown()
                h.server_close()
            except Exception:
                pass
