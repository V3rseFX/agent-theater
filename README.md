# Agent Theater

A Windows desktop app that shows every open [Claude Code](https://claude.com/claude-code) session on your PC and what its agents are doing right now, live. The pictures, video and sound they look at or make are front and center.

![Space view: sessions, their helpers and the folders they work in, joined by live cables](docs/space.png)

*The sessions in these pictures are made up.*

## What it shows

- **Space**: an open map of you, your sessions, their helpers and the folders they work in. Every action runs down a cable as a light. Rewind up to 8 hours, or let the Director camera find the action.
- **Grid** and **Focus**: one card per session with a big live picture, the last thing the agent said, a plain-words feed, its pictures and its helpers.
- **Needs you**: an orange alert when a session waits for a permission, an answer or a plan to approve.
- **May be stuck**: a red badge when an agent keeps failing, goes in circles or goes quiet, with how long.
- **Handoffs**: click a cable to read what an agent was asked and what it reported back.
- **Cost and memory**: how full each session is, and what each agent used at API prices.
- **Picture viewer**: zoom, compare two pictures (wipe, side by side, diff) and play a set as a flipbook.
- **History**: the last 30 days of sessions, with search.
- **Programs**: start, stop and open your own apps from small card files.
- **Phone view**: a read-only page, off by default.

It only watches. It never replies to, starts or steers an agent.

![Grid view: one card per session](docs/grid.png)

## Set up

You need Windows 10 or 11, Python 3.11 or newer, and Claude Code. `ffmpeg` on your PATH is optional (it finds which videos have sound).

```powershell
git clone https://github.com/V3rseFX/agent-theater
cd agent-theater
python -m pip install -r requirements.txt
python theater.pyw
```

For a Desktop shortcut with no console window, run `python make_shortcut.py`.

Settings are optional: copy `config.example.json` to `config.json` and change what you want.

### Better usage numbers (optional)

This small plugin writes each session's memory use, plan limits and cost to a file the app reads. Inside Claude Code:

```
/plugin marketplace add V3rseFX/agent-theater
/plugin install agent-theater-usage@agent-theater
```

Without it, the app works out memory use from the transcript, and plan limits stay empty.

### Open by itself, and catch every permission prompt (optional)

Merge this into the `hooks` part of `~/.claude/settings.json`. Change both paths to yours, and keep any hooks you already have.

```json
{
  "hooks": {
    "SessionStart": [{ "matcher": "startup|resume", "hooks": [{ "type": "command", "command": "C:\\path\\to\\pythonw.exe", "args": ["C:\\path\\to\\agent-theater\\theater.pyw", "--ensure"], "timeout": 30, "async": true }] }],
    "Notification": [{ "matcher": "permission_prompt|elicitation_dialog|elicitation_url_dialog|agent_needs_input", "hooks": [{ "type": "command", "command": "C:\\path\\to\\pythonw.exe", "args": ["C:\\path\\to\\agent-theater\\attention_hook.py"], "timeout": 10, "async": true }] }],
    "UserPromptSubmit": [{ "hooks": [{ "type": "command", "command": "C:\\path\\to\\pythonw.exe", "args": ["C:\\path\\to\\agent-theater\\attention_hook.py"], "timeout": 10, "async": true }] }],
    "Stop": [{ "hooks": [{ "type": "command", "command": "C:\\path\\to\\pythonw.exe", "args": ["C:\\path\\to\\agent-theater\\attention_hook.py"], "timeout": 10, "async": true }] }],
    "SessionEnd": [{ "hooks": [{ "type": "command", "command": "C:\\path\\to\\pythonw.exe", "args": ["C:\\path\\to\\agent-theater\\attention_hook.py"], "timeout": 10, "async": true }] }]
  }
}
```

## Privacy

Everything stays on your PC. The server listens on `127.0.0.1` only and reads the files Claude Code already keeps in `~/.claude`. It saves its history in `~/.claude/agent-theater`. Nothing is sent out unless you set an [ntfy](https://ntfy.sh) topic for phone alerts, and those say only that a session needs you, unless you turn on details.

## Good to know

- Windows only.
- It reads Claude Code's own files, and their layout can change with an update.
- API prices are a dated table in `theater_cost.py`. A new model needs a new line.

Full guide, with every key and setting: [docs/GUIDE.md](docs/GUIDE.md)

## Tests

```powershell
python selftest.py --fast
python history_selftest.py
python phone_selftest.py
python tests/ui/ui_check.py
python tests/ui/space_check.py map
python tests/ui/viewer_check.py
```

`space_check.py` also takes `time`, `watch`, `wall` and `hand`. The page checks need Edge and Node 22 or newer. Most run in a hidden window.
