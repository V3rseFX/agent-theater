# -*- coding: utf-8 -*-
"""What each agent has used, at API prices, read from the transcripts (every reply records its tokens).

Claude Code reports one cost per session, helpers included. The Space view also wants it per helper and over time, so
this reads the token counts itself. Prices: platform.claude.com/docs/en/about-claude/pricing, read 2026-12-23.
A model that is not in the table is counted at nothing and named in `unknown`, never guessed.
"""
from __future__ import annotations

import json
import os
import re

# dollars per million tokens: input, output, cache read. Cache writes are 1.25x input (5 min) and 2x input (1 hour).
PRICES = {
    "fable-5-2": (8, 40, .20), "mythos-5-2": (8, 40, .20), "fable-5-1": (10, 50, .25), "mythos-5-1": (10, 50, .25),
    "fable-5": (10, 50, 1), "mythos-5": (10, 50, 1),
    "opus-5-6": (4, 20, .20), "opus-5-5": (4, 20, .20), "opus-5": (5, 25, .5), "opus-4-8": (5, 25, .5), "opus-4-7": (5, 25, .5),
    "opus-4-6": (5, 25, .5), "opus-4-5": (5, 25, .5),
    "sonnet-5-6": (2, 10, .10), "sonnet-5-5": (2, 10, .10), "sonnet-5": (2, 10, .20), "sonnet-4-6": (3, 15, .3), "sonnet-4-5": (3, 15, .3),
    "haiku-5-5": (.1, .5, .01), "haiku-4-5": (1, 5, .1),
}
HAIKU_LONG = (.5, 2.5, .05)      # haiku 5.5, prompt over 100,000 tokens
_NAME = re.compile(r"(?:fable|mythos|opus|sonnet|haiku)-\d+(?:-\d(?!\d))?")
BUCKET_MS = 60000.0
NEW_JOB_MS = 300000.0          # a helper that was done this long and is told something new has a new job


def price_of(model: str):
    m = _NAME.search(model or "")
    return PRICES.get(m.group(0)) if m else None


def cost_of(model: str, u: dict) -> float | None:
    p = price_of(model)
    if p is None:
        return None
    n = lambda k, d=u: int(d.get(k) or 0)
    write, read, plain = n("cache_creation_input_tokens"), n("cache_read_input_tokens"), n("input_tokens")
    if "haiku-5-5" in model and write + read + plain > 100000:
        p = HAIKU_LONG
    hour = n("ephemeral_1h_input_tokens", u.get("cache_creation") or {})
    usd = (plain * p[0] + (write - hour) * p[0] * 1.25 + hour * p[0] * 2 + read * p[2] + n("output_tokens") * p[1]) / 1e6
    if u.get("speed") == "fast":
        usd *= 2
    if u.get("inference_geo") == "us":
        usd *= 1.1
    return usd + n("web_search_requests", u.get("server_tool_use") or {}) * .01


class Meter:
    """Adds up one transcript file, reading only what is new since the last time."""

    def __init__(self, path: str, parse_ts, helper: bool = False):
        self.path, self.parse_ts, self.helper = path, parse_ts, helper
        self.runs: list[float] = []            # when it was given each job (ms): the clock on its box counts from here
        self._over = 0.0                       # when it ended its last turn; 0 while it is in the middle of one
        self.offset = 0
        self.total = 0.0
        self.by_id: dict[str, float] = {}
        self.points: list[list[float]] = []    # [time in ms, total so far], one per minute with activity
        self.unknown: set[str] = set()

    def poll(self) -> bool:
        size = os.path.getsize(self.path)
        if size < self.offset:                  # the file was replaced: start over
            self.__init__(self.path, self.parse_ts, self.helper)
        if size == self.offset:
            return False
        before = self.total, len(self.runs)
        with open(self.path, "rb") as f:
            f.seek(self.offset)
            for raw in f:
                if not raw.endswith(b"\n"):     # still being written
                    break
                self.offset += len(raw)
                if b'"usage"' in raw and b'"assistant"' in raw:
                    self._line(raw)
                elif b'"type":"user"' in raw and b'"tool_result"' not in raw:
                    self._job(raw)
        return (self.total, len(self.runs)) != before

    def _job(self, raw: bytes):
        """A session's job starts with the person's own message. A helper's starts with its first line, and again when
        it had been finished for a while and got something new to do; its own background work reporting back is no new job."""
        try:
            d = json.loads(raw)
            ts = self.parse_ts(d.get("timestamp"))
            if d.get("type") != "user" or not ts:
                return
            c = (d.get("message") or {}).get("content")
            text = c if isinstance(c, str) else next((str(b.get("text") or "") for b in c or [] if isinstance(b, dict) and b.get("type") == "text"), "")
            who = (d.get("origin") or {}).get("kind")
        except (ValueError, TypeError, AttributeError):
            return
        if text.startswith("[Request interrupted"):
            self._over = ts
            return
        if self.helper:
            new = not self.runs or (who == "coordinator" and self._over and ts - self._over > NEW_JOB_MS)
        else:
            new = not d.get("isMeta") and not d.get("isCompactSummary") and who in (None, "human") and (
                not text.startswith("<") or text.startswith("<command-name>"))
        self._over = 0.0
        if new:
            self.runs.append(ts)

    def _line(self, raw: bytes):
        try:
            d = json.loads(raw)
            m = d.get("message") or {}
            u, model = m.get("usage"), str(m.get("model") or "")
            if d.get("type") == "assistant":
                self._over = 0.0 if m.get("stop_reason") in (None, "tool_use", "pause_turn") else self.parse_ts(d.get("timestamp")) or 0.0
            if d.get("type") != "assistant" or not isinstance(u, dict) or model.startswith("<"):
                return
            usd = cost_of(model, u)
            ts = self.parse_ts(d.get("timestamp")) or 0.0
        except (ValueError, TypeError, AttributeError):
            return
        if usd is None:
            self.unknown.add(model)
            return
        mid = str(m.get("id") or d.get("uuid") or len(self.by_id))
        # one reply is written as several lines that repeat its usage: count it once, at its highest
        add = usd - self.by_id.get(mid, 0.0)
        if add <= 0:
            return
        self.by_id[mid] = usd
        self.total += add
        if self.points and ts - self.points[-1][0] < BUCKET_MS:
            self.points[-1][1] = round(self.total, 4)
        else:
            self.points.append([ts, round(self.total, 4)])

    def add_at(self, ts: float, usd: float):
        """Money spent for this agent by a call outside its own transcript (a memory squeeze)."""
        self.total += usd
        i = len(self.points)
        while i and self.points[i - 1][0] > ts:
            i -= 1
            self.points[i][1] = round(self.points[i][1] + usd, 4)
        if i == len(self.points):
            self.points.append([ts, round(self.total, 4)])
        else:
            self.points.insert(i, [ts, round((self.points[i - 1][1] if i else 0.0) + usd, 4)])


class SideCalls:
    """The session's side calls (subagents/model-calls): squeezing a full memory costs money, and belongs to an agent."""

    def __init__(self, path: str, parse_ts):
        self.path, self.parse_ts = path, parse_ts
        self.offset = 0
        self.who: dict[str, tuple[str, str]] = {}      # line id -> (agent id or "", model)

    def poll(self) -> list[tuple[str, float, float]]:
        """New spends as (agent id or "" for the session itself, time in ms, dollars)."""
        out: list[tuple[str, float, float]] = []
        try:
            if os.path.getsize(self.path) <= self.offset:
                return out
            f = open(self.path, "rb")
        except OSError:
            return out
        with f:
            f.seek(self.offset)
            for raw in f:
                if not raw.endswith(b"\n"):
                    break
                self.offset += len(raw)
                try:
                    d = json.loads(raw)
                    a = d.get("attachment") or {}
                    who = self.who.get(d.get("parentUuid") or "")
                    if "sent" in a:
                        runs = (a["sent"].get("from") or {}).get("runs") or []
                        ids = [str(r.get("agentId") or "") for r in runs]
                        who = (next((x for x in ids if x != "model-calls"), ""), str(a["sent"].get("model") or ""))
                    if who:
                        self.who[d.get("uuid") or ""] = who
                    usage = (a.get("came") or {}).get("usage")
                    if who and isinstance(usage, dict):
                        usd = cost_of(who[1], usage)
                        if usd:
                            out.append((who[0], self.parse_ts(d.get("timestamp")) or 0.0, usd))
                except (ValueError, TypeError, AttributeError):
                    continue
        return out


class Ledger:
    """Every agent's meter. `sweep` reads what is new for the sessions it is given and says which agents changed."""

    def __init__(self, parse_ts):
        self.parse_ts = parse_ts
        self.meters: dict[str, Meter] = {}
        self.runs: dict[str, list[float]] = {}      # owner key -> when it was given each job
        self.sides: dict[str, SideCalls] = {}

    def sweep(self, sessions, pause=None) -> dict[str, list]:
        """sessions: (pid, transcript path). Returns {owner key: points} for the agents whose total moved."""
        changed: dict[str, list] = {}
        live = set()
        for pid, transcript in sessions:
            sub = os.path.join(transcript[:-len(".jsonl")], "subagents")
            files = {f"s{pid}": transcript}
            try:
                for e in os.scandir(sub):
                    if e.name.startswith("agent-") and e.name.endswith(".jsonl"):
                        files[f"h{pid}:{e.name[6:-6]}"] = e.path
            except OSError:
                pass
            for okey, path in files.items():
                live.add(path)
                m = self.meters.get(path) or self.meters.setdefault(path, Meter(path, self.parse_ts, okey[0] == "h"))
                try:
                    if m.poll():
                        changed[okey], self.runs[okey] = m.points, list(m.runs)
                        if pause:
                            pause()
                except OSError:
                    continue
            side = os.path.join(sub, "model-calls", "calls.jsonl.record")
            live.add(side)
            for agent, ts, usd in (self.sides.get(side) or self.sides.setdefault(side, SideCalls(side, self.parse_ts))).poll():
                okey = f"h{pid}:{agent}" if f"h{pid}:{agent}" in files else f"s{pid}"
                self.meters[files[okey]].add_at(ts, usd)
                changed[okey] = self.meters[files[okey]].points
        for d in (self.meters, self.sides):
            for path in [p for p in d if p not in live]:
                del d[path]
        return changed
