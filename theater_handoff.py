# -*- coding: utf-8 -*-
"""What was asked, and what came back: read from an agent's own transcript when somebody clicks its cable.

A helper's transcript starts with the order it was given; a later plain user line is a follow-up. Its report is the last
text of a turn that is really over. A session's transcript works the same way, with you as the one who asks.
"""
import json
import re

MAX_TEXT = 24000      # characters of one order or report
MAX_TURNS = 20        # the first one and the newest are kept
_REMIND = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)


def _text(content) -> str:
    if isinstance(content, str):
        return content
    return "\n\n".join(str(b.get("text") or "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text")


def _cut(t: str) -> str:
    return t if len(t) <= MAX_TEXT else t[:MAX_TEXT] + "\n\n(The rest is left out: it is very long.)"


def read(path: str, parse_ts) -> dict:
    """{"turns": [{"ask", "askTs", "say", "sayTs"}], "left": how many in the middle were left out}"""
    turns, msg_id, parts = [], None, []
    with open(path, "rb") as f:
        for raw in f:      # transcripts reach 60 MB, so only lines that can matter are decoded
            user = b'"type":"user"' in raw and b'"tool_result"' not in raw
            if not user and not (b'"type":"assistant"' in raw and b'"type":"text"' in raw and b'"stop_reason":"tool_use"' not in raw):
                continue
            try:
                d = json.loads(raw)
                m = d["message"]
                ts = parse_ts(d.get("timestamp")) or 0
                kind = d.get("type")
                text = _text(m.get("content")).strip()
            except (ValueError, KeyError, TypeError, AttributeError):
                continue      # half a line while it is being written, or a line of another kind
            if d.get("isMeta") or d.get("isCompactSummary"):
                continue
            if kind == "user":
                text = _REMIND.sub("", text).strip()
                if text and not text.startswith(("<", "[Request interrupted")):
                    turns.append({"ask": _cut(text), "askTs": ts, "say": "", "sayTs": 0})
            elif kind == "assistant" and turns and text and m.get("stop_reason") not in (None, "tool_use", "pause_turn"):
                if m.get("id") and m.get("id") == msg_id:      # one reply, written as several lines
                    parts.append(text)
                else:
                    msg_id, parts = m.get("id"), [text]
                turns[-1].update(say=_cut("\n\n".join(parts)), sayTs=ts)
    left = max(0, len(turns) - MAX_TURNS)
    return {"turns": turns[:1] + turns[1 + left:], "left": left}
