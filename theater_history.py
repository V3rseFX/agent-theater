"""Agent Theater history store.

Keeps one small JSON record per Claude Code session (<root>\\<YYYY-MM>\\<sessionId>.json),
a per-day spend ledger (<root>\\spend.json) and an in-memory index so listing is fast.
Standard library only. Public methods never raise.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time

log = logging.getLogger("theater.history")

MAX_EVENTS = 200
MAX_MEDIA = 60
MAX_HELPERS = 50
LIVE_WINDOW_MS = 180_000
SPEND_WRITE_GAP = 30.0
EXISTS_TTL = 30.0
PREVIEW_POOL = 6
PREVIEW_N = 4
_MONTH_RE = re.compile(r"^\d{4}-\d{2}$")


def _norm_key(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _safe_name(sid: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", str(sid))[:120] or "unknown"


def _day_of(ms: float) -> str:
    try:
        return time.strftime("%Y-%m-%d", time.localtime(float(ms) / 1000.0))
    except (OverflowError, OSError, ValueError, TypeError):
        return "1970-01-01"


def _day_of_s(sec: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(sec))


def _month_of(ms: float) -> str:
    try:
        return time.strftime("%Y-%m", time.localtime(float(ms) / 1000.0))
    except (OverflowError, OSError, ValueError, TypeError):
        return time.strftime("%Y-%m")


def _num(v, default=0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _one_line(s, n=200) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()[:n]


class History:
    def __init__(self, root: str, keep_days: int = 30):
        self.root = root
        self.keep_days = max(1, int(keep_days or 30))
        self.lock = threading.RLock()
        self._entries: dict[str, dict] = {}      # id -> index entry
        self._paths: dict[str, str] = {}         # id -> record file path
        self._fp: dict[str, tuple] = {}          # id -> last written fingerprint
        self._mem: dict[str, dict] = {}          # id -> full record, for records written by this process
        self._search: dict[str, tuple] = {}      # id -> (joined lower text, lines)
        self._files: dict[str, set] = {}         # id -> set of normalized media paths
        self._cache: dict[str, set] = {}         # id -> set of /cache/ base names
        self._allow_ref: dict[str, int] = {}
        self._cache_ref: dict[str, int] = {}
        self._allow_set: set[str] = set()
        self._cache_set: set[str] = set()
        self._exists: dict[str, tuple] = {}      # path -> (ok, checked_at)
        self._spend: dict = {"days": {}}
        self._spend_dirty = False
        self._spend_written = 0.0
        try:
            os.makedirs(self.root, exist_ok=True)
        except OSError as e:
            log.warning("history root not made: %s", e)
        self._load_spend()
        self._build_index()

    # ---- low level io ----------------------------------------------------

    @staticmethod
    def _read_json(path: str):
        last = None
        for i in range(3):
            try:
                with open(path, "rb") as f:
                    return json.loads(f.read().decode("utf-8"))
            except FileNotFoundError:
                return None
            except (PermissionError, OSError) as e:
                last = e
                time.sleep(0.02)
            except (ValueError, UnicodeDecodeError) as e:
                last = e
                break
        log.info("skipped unreadable file %s: %s", path, last)
        return None

    @staticmethod
    def _write_json(path: str, obj) -> bool:
        tmp = path + ".tmp"
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            data = json.dumps(obj, ensure_ascii=True, separators=(",", ":")).encode("ascii")
            with open(tmp, "wb") as f:
                f.write(data)
            for i in range(4):
                try:
                    os.replace(tmp, path)
                    return True
                except PermissionError:
                    time.sleep(0.03)
            os.replace(tmp, path)
            return True
        except Exception as e:
            log.warning("write failed for %s: %s", path, e)
            try:
                os.remove(tmp)
            except OSError:
                pass
            return False

    # ---- index -----------------------------------------------------------

    def _build_index(self):
        try:
            months = [m for m in os.listdir(self.root) if _MONTH_RE.match(m)]
        except OSError:
            return
        for m in months:
            d = os.path.join(self.root, m)
            try:
                names = os.listdir(d)
            except OSError:
                continue
            for fn in names:
                if not fn.endswith(".json"):
                    continue
                p = os.path.join(d, fn)
                try:
                    rec = self._read_json(p)
                    if not isinstance(rec, dict) or not rec.get("id"):
                        continue
                    self._index_record(rec, p)
                except Exception as e:
                    log.info("skipped %s: %s", p, e)

    @staticmethod
    def _make_entry(rec: dict) -> dict:
        ev = rec.get("events") or []
        md = rec.get("media") or []
        said = ""
        for e in reversed(ev):
            if isinstance(e, dict) and e.get("kind") == "say":
                said = _one_line(e.get("label"))
                break
        if not said and ev and isinstance(ev[-1], dict):
            said = _one_line(ev[-1].get("label"))
        pool = sorted((m for m in md if isinstance(m, dict)), key=lambda m: _num(m.get("ts")), reverse=True)
        la = _num(rec.get("lastActivity"))
        return {
            "id": rec["id"], "title": rec.get("title") or "", "name": rec.get("name") or "",
            "cwd": rec.get("cwd") or "", "startedAt": _num(rec.get("startedAt")),
            "endedAt": rec.get("endedAt") or 0, "lastActivity": la,
            "costUsd": rec.get("costUsd"), "eventCount": len(ev), "mediaCount": len(md),
            "helperCount": len(rec.get("helpers") or []), "lastSaid": said,
            "preview": pool[:PREVIEW_POOL], "final": bool(rec.get("final")), "day": _day_of(la),
        }

    def _index_record(self, rec: dict, path: str):
        sid = rec["id"]
        entry = self._make_entry(rec)
        files, cache = set(), set()
        for m in rec.get("media") or []:
            if not isinstance(m, dict):
                continue
            url = str(m.get("url") or "")
            if url.startswith("/cache/"):
                cache.add(url[len("/cache/"):].split("?", 1)[0])
            p = m.get("path")
            if p:
                try:
                    files.add(_norm_key(p))
                except Exception:
                    pass
        with self.lock:
            self._entries[sid] = entry
            self._paths[sid] = path
            self._search.pop(sid, None)
            self._swap_refs(sid, files, cache)

    def _swap_refs(self, sid, files: set, cache: set):
        old_f = self._files.get(sid, set())
        old_c = self._cache.get(sid, set())
        for k in old_f - files:
            n = self._allow_ref.get(k, 0) - 1
            if n <= 0:
                self._allow_ref.pop(k, None)
                self._allow_set.discard(k)
            else:
                self._allow_ref[k] = n
        for k in files - old_f:
            self._allow_ref[k] = self._allow_ref.get(k, 0) + 1
            self._allow_set.add(k)
        for k in old_c - cache:
            n = self._cache_ref.get(k, 0) - 1
            if n <= 0:
                self._cache_ref.pop(k, None)
                self._cache_set.discard(k)
            else:
                self._cache_ref[k] = n
        for k in cache - old_c:
            self._cache_ref[k] = self._cache_ref.get(k, 0) + 1
            self._cache_set.add(k)
        self._files[sid] = files
        self._cache[sid] = cache

    def _drop_index(self, sid):
        self._swap_refs(sid, set(), set())
        self._files.pop(sid, None)
        self._cache.pop(sid, None)
        for d in (self._entries, self._paths, self._fp, self._mem, self._search):
            d.pop(sid, None)

    # ---- recording -------------------------------------------------------

    @staticmethod
    def _fingerprint(sess: dict, final: bool) -> tuple:
        ev = sess.get("events") or []
        md = sess.get("media") or []
        us = sess.get("usage") or {}
        return (len(ev), ev[-1].get("id") if ev else None, len(md), md[-1].get("id") if md else None,
                sess.get("title"), us.get("costUsd") if isinstance(us, dict) else None, bool(final))

    @staticmethod
    def _ev_key(e: dict):
        return (e.get("kind"), e.get("tool"), e.get("ts"), e.get("label"))

    @staticmethod
    def _md_key(m: dict):
        return m.get("key") or f"{m.get('path')}|{m.get('ts')}|{m.get('role')}"

    def _merge(self, old: dict | None, sess: dict, final: bool) -> dict:
        old = old or {}
        evs: dict = {}
        for e in list(old.get("events") or []) + list(sess.get("events") or []):
            if isinstance(e, dict):
                evs[self._ev_key(e)] = dict(e)
        events = sorted(evs.values(), key=lambda e: _num(e.get("ts")))[-MAX_EVENTS:]
        seen = set()
        for i, e in enumerate(events):   # ids restart with every app run; keep them unique inside one record
            eid = e.get("id")
            if eid in seen or eid is None:
                eid = f"h{i}_{eid}"
                e["id"] = eid
            seen.add(eid)
        mds: dict = {}
        for m in list(old.get("media") or []) + list(sess.get("media") or []):
            if isinstance(m, dict):
                mds[self._md_key(m)] = dict(m)
        media = sorted(mds.values(), key=lambda m: _num(m.get("ts")))[-MAX_MEDIA:]
        seen = set()
        for i, m in enumerate(media):
            mid = m.get("id")
            if mid in seen or mid is None:
                mid = f"hm{i}_{mid}"
                m["id"] = mid
            seen.add(mid)
        helpers, hseen = [], set()
        for h in list(old.get("helpers") or []) + list(sess.get("helpers") or []):
            if not isinstance(h, dict):
                continue
            r = {"description": h.get("description") or "", "model": h.get("model") or "",
                 "agentType": h.get("agentType") or ""}
            k = (r["description"], r["model"], r["agentType"])
            if k not in hseen:
                hseen.add(k)
                helpers.append(r)
        helpers = helpers[-MAX_HELPERS:]
        us = sess.get("usage") if isinstance(sess.get("usage"), dict) else {}
        cost = us.get("costUsd")
        if cost is None:
            cost = old.get("costUsd")
        starts = [v for v in (_num(old.get("startedAt")), _num(sess.get("startedAt"))) if v > 0]
        return {
            "v": 1, "id": sess.get("sessionId"),
            "title": sess.get("title") or old.get("title") or "",
            "name": sess.get("name") or old.get("name") or "", "cwd": sess.get("cwd") or old.get("cwd") or "",
            "startedAt": min(starts) if starts else 0,
            "endedAt": sess.get("endedAt") or old.get("endedAt") or 0,
            "lastActivity": max(_num(old.get("lastActivity")), _num(sess.get("lastActivity"))),
            "costUsd": cost, "final": bool(final), "savedAt": int(time.time() * 1000),
            "events": events, "media": media, "helpers": helpers,
        }

    def record(self, sess: dict, final: bool = False) -> None:
        try:
            sid = sess.get("sessionId")
            if not sid:
                return
            fp = self._fingerprint(sess, final)
            with self.lock:
                if self._fp.get(sid) == fp:
                    return
                old = self._mem.get(sid)
                path = self._paths.get(sid)
            if old is None and path:
                old = self._read_json(path)
            rec = self._merge(old, sess, final)
            if not path:
                path = os.path.join(self.root, _month_of(rec["startedAt"] or rec["lastActivity"]),
                                    _safe_name(sid) + ".json")
            if not self._write_json(path, rec):
                return
            self._index_record(rec, path)
            with self.lock:
                self._fp[sid] = fp
                if final:
                    self._mem.pop(sid, None)
                else:
                    self._mem[sid] = rec
        except Exception as e:
            log.warning("record failed: %s", e)

    # ---- spend -----------------------------------------------------------

    def _spend_path(self) -> str:
        return os.path.join(self.root, "spend.json")

    def _load_spend(self):
        d = self._read_json(self._spend_path())
        if isinstance(d, dict) and isinstance(d.get("days"), dict):
            self._spend = d

    def note_cost(self, session_id: str, cost_usd, now: float | None = None) -> None:
        try:
            if not session_id or cost_usd is None:
                return
            cost = float(cost_usd)
            now = time.time() if now is None else now
            day = _day_of_s(now)
            flush = False
            with self.lock:
                days = self._spend.setdefault("days", {})
                today = days.setdefault(day, {})
                row = today.get(session_id)
                if row is None:
                    base = 0.0
                    for d in sorted((x for x in days if x < day), reverse=True):
                        prev = days[d].get(session_id)
                        if prev:
                            base = _num(prev.get("last"))
                            break
                    today[session_id] = {"first": cost, "last": cost, "base": base}
                    self._spend_dirty = True
                elif row.get("last") != cost:
                    row["last"] = cost
                    self._spend_dirty = True
                if self._spend_dirty and time.time() - self._spend_written >= SPEND_WRITE_GAP:
                    flush = True
            if flush:
                self.flush()
        except Exception as e:
            log.warning("note_cost failed: %s", e)

    def flush(self) -> None:
        """Write spend.json now if anything changed."""
        try:
            with self.lock:
                if not self._spend_dirty:
                    return
                snap = json.loads(json.dumps(self._spend))
                self._spend_dirty = False
                self._spend_written = time.time()
            if not self._write_json(self._spend_path(), snap):
                with self.lock:
                    self._spend_dirty = True
        except Exception as e:
            log.warning("flush failed: %s", e)

    def _day_total(self, day: str) -> float:
        total = 0.0
        for row in (self._spend.get("days", {}).get(day) or {}).values():
            total += max(0.0, _num(row.get("last")) - _num(row.get("base")))
        return round(total, 4)

    def spend_today(self, now: float | None = None) -> dict | None:
        try:
            day = _day_of_s(time.time() if now is None else now)
            with self.lock:
                return {"todayUsd": self._day_total(day), "day": day}
        except Exception as e:
            log.warning("spend_today failed: %s", e)
            return None

    # ---- reading ---------------------------------------------------------

    def _file_ok(self, path: str, now: float) -> bool:
        hit = self._exists.get(path)
        if hit and now - hit[1] < EXISTS_TTL:
            return hit[0]
        try:
            ok = os.path.exists(path)
        except (OSError, ValueError):
            ok = False
        if len(self._exists) > 5000:
            self._exists.clear()
        self._exists[path] = (ok, now)
        return ok

    def _item_ok(self, m: dict, now: float) -> bool:
        p = m.get("path")
        if not p or str(m.get("url") or "").startswith("/cache/"):
            return True
        return self._file_ok(p, now)

    def _search_text(self, sid: str):
        with self.lock:
            hit = self._search.get(sid)
            rec = self._mem.get(sid)
            path = self._paths.get(sid)
        if hit:
            return hit
        if rec is None and path:
            rec = self._read_json(path)
        if not isinstance(rec, dict):
            return ("", [])
        lines = [str(rec.get(k) or "") for k in ("title", "name", "cwd")]
        lines += [str(e.get("label") or "") for e in rec.get("events") or [] if isinstance(e, dict)]
        lines += [str(m.get("name") or "") for m in rec.get("media") or [] if isinstance(m, dict)]
        lines = [x for x in lines if x]
        val = ("\n".join(lines).lower(), lines)
        with self.lock:
            if sid in self._entries:
                self._search[sid] = val
        return val

    def _out(self, e: dict, now_ms: float, now: float) -> dict:
        prev = [m for m in e["preview"] if self._item_ok(m, now)][:PREVIEW_N]
        return {
            "id": e["id"], "title": e["title"], "name": e["name"], "cwd": e["cwd"],
            "startedAt": e["startedAt"], "endedAt": e["endedAt"], "lastActivity": e["lastActivity"],
            "live": (not e["final"]) and (now_ms - e["lastActivity"] < LIVE_WINDOW_MS),
            "costUsd": e["costUsd"], "eventCount": e["eventCount"], "mediaCount": e["mediaCount"],
            "helperCount": e["helperCount"], "lastSaid": e["lastSaid"], "preview": prev,
        }

    def list(self, q: str = "", day: str = "", limit: int = 200) -> dict:
        try:
            now = time.time()
            now_ms = now * 1000.0
            q = (q or "").strip().lower()
            try:
                limit = max(1, int(limit))
            except (TypeError, ValueError):
                limit = 200
            with self.lock:
                ents = [e for e in self._entries.values() if not day or e["day"] == day]
            ents.sort(key=lambda e: e["lastActivity"], reverse=True)
            hits: dict[str, str] = {}
            if q:
                kept = []
                for e in ents:
                    joined, lines = self._search_text(e["id"])
                    if q in joined:
                        for ln in lines:
                            if q in ln.lower():
                                hits[e["id"]] = _one_line(ln, 200)
                                break
                        kept.append(e)
                ents = kept
            total = len(ents)
            days: list[dict] = []
            by_day: dict[str, dict] = {}
            with self.lock:
                for e in ents[:limit]:
                    o = self._out(e, now_ms, now)
                    if e["id"] in hits:
                        o["hit"] = hits[e["id"]]
                    g = by_day.get(e["day"])
                    if g is None:
                        g = by_day[e["day"]] = {"day": e["day"], "spendUsd": self._day_total(e["day"]), "sessions": []}
                        days.append(g)
                    g["sessions"].append(o)
                spend = {"todayUsd": self._day_total(_day_of_s(now)), "day": _day_of_s(now)}
            return {"spendToday": spend, "total": total, "days": days}
        except Exception as e:
            log.warning("list failed: %s", e)
            return {"spendToday": None, "total": 0, "days": []}

    def get(self, record_id: str) -> dict | None:
        try:
            with self.lock:
                e = self._entries.get(record_id)
                path = self._paths.get(record_id)
            if e is None or not path:
                return None
            rec = self._read_json(path)
            if not isinstance(rec, dict):
                return None
            now = time.time()
            out = self._out(e, now * 1000.0, now)
            media = [m for m in rec.get("media") or [] if isinstance(m, dict) and self._item_ok(m, now)]
            out["mediaCount"] = len(media)
            out["events"] = rec.get("events") or []
            out["media"] = media
            out["helpers"] = rec.get("helpers") or []
            return out
        except Exception as e:
            log.warning("get failed: %s", e)
            return None

    def allows(self, path: str) -> bool:
        try:
            return bool(path) and _norm_key(path) in self._allow_set
        except Exception:
            return False

    def cache_names(self) -> set:
        try:
            with self.lock:
                return set(self._cache_set)
        except Exception:
            return set()

    # ---- clean-up --------------------------------------------------------

    def prune(self, now: float | None = None) -> int:
        try:
            now = time.time() if now is None else now
            cutoff = (now - self.keep_days * 86400) * 1000.0
            with self.lock:
                old = [(sid, self._paths.get(sid)) for sid, e in self._entries.items() if e["lastActivity"] < cutoff]
            n = 0
            for sid, p in old:
                try:
                    if p and os.path.exists(p):
                        os.remove(p)
                except OSError as e:
                    log.info("could not delete %s: %s", p, e)
                    continue
                with self.lock:
                    self._drop_index(sid)
                n += 1
            try:
                for m in os.listdir(self.root):
                    d = os.path.join(self.root, m)
                    if _MONTH_RE.match(m) and os.path.isdir(d) and not os.listdir(d):
                        os.rmdir(d)
            except OSError:
                pass
            keep_from = _day_of_s(cutoff / 1000.0)
            with self.lock:
                days = self._spend.get("days", {})
                for d in [d for d in days if d < keep_from]:
                    del days[d]
                    self._spend_dirty = True
            self.flush()
            return n
        except Exception as e:
            log.warning("prune failed: %s", e)
            return 0
