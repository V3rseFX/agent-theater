# -*- coding: utf-8 -*-
"""Agent Theater attention hook. Run by Claude Code hooks (pythonw), JSON on stdin.

It tells the Theater when a session is stuck waiting for you, even for prompts the session files do not show:

  Notification (permission_prompt, elicitation_dialog, elicitation_url_dialog, agent_needs_input)
      -> writes   <claude home>\\agent-theater\\attention\\<sessionId>.json
  UserPromptSubmit, PostToolUse, PostToolUseFailure, Stop, SessionEnd
      -> deletes that file
  anything else -> does nothing

It never prints, never fails loudly and exits 0 whatever happens. The claude home is ~\\.claude, or the
folder in the AGENT_THEATER_HOME environment variable (the self-test uses that).
"""
import json
import os
import re
import sys
import time

KIND_OF = {"permission_prompt": "permission", "elicitation_dialog": "input",
           "elicitation_url_dialog": "input", "agent_needs_input": "input"}
CLEAR = ("UserPromptSubmit", "PostToolUse", "PostToolUseFailure", "Stop", "SessionEnd")


def main() -> None:
    raw = sys.stdin.buffer.read()
    d = json.loads(raw.decode("utf-8", "replace"))
    if not isinstance(d, dict):
        return
    sid = str(d.get("session_id") or "")
    if not re.fullmatch(r"[A-Za-z0-9_\-]{1,100}", sid):
        return
    home = os.environ.get("AGENT_THEATER_HOME") or os.path.join(os.path.expanduser("~"), ".claude")
    folder = os.path.join(home, "agent-theater", "attention")
    path = os.path.join(folder, sid + ".json")
    ev = d.get("hook_event_name")
    if ev in CLEAR:
        try:
            os.remove(path)
        except OSError:
            pass
        return
    if ev != "Notification":
        return
    ntype = str(d.get("notification_type") or "")
    kind = KIND_OF.get(ntype)
    if not kind:
        return
    text = re.sub(r"\s+", " ", str(d.get("message") or "")).strip()[:200]
    if not text:
        text = "Claude needs your permission" if kind == "permission" else "Claude needs your input"
    os.makedirs(folder, exist_ok=True)
    rec = {"sessionId": sid, "kind": kind, "text": text, "since": int(time.time() * 1000), "event": ntype}
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rec, f)
    os.replace(tmp, path)


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        pass
    sys.exit(0)
