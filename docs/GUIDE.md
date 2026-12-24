# Agent Theater guide

A Windows desktop app (its own native window) that shows every open Claude Code session on this PC
and what its agents are doing right now, with the media they touch front and center: pictures they
look at or make, video they render, audio they generate.

One card per session: a big 16:9 stage with the newest media (badge says LOOKING AT or MADE), the
latest thing the agent said as a subtitle, a live activity feed in plain words, a filmstrip of the last
14 media, and a row of its helpers (subagents). A "Studio" card shows renders from watched folders
(set in the config) that no session owns.

## Using it

- Top bar: live, busy and done counts, clock, **Now hearing**, **Sound** with a volume slider (both
  remembered), **Hide idle**, the alerts bell, **Grid / Focus / Programs / History** (see below), connection light. A pulsing
  **N need you** button appears when a session waits on you; click it to jump there.
- Each card wears one state: **NEEDS YOU** (stuck on a permission prompt, a question or a plan to approve; always first, never hidden), **WORKING**, **HELPERS** (only its helpers are busy), **DONE 8M AGO**
  (it finished in the last 10 minutes and waits for you), **IDLE** or **ENDED**. Cards sort in that
  order, working first, and Hide idle hides only the plain idle ones, so a card that just finished
  stays in view. The **done** count in the top bar is the number of sessions waiting for you.
- Sound is one voice at a time. With Sound on, one stage video plays with its sound and the rest stay
  muted: the card you picked with its speaker button (top right of a video stage), else the focused
  card, else the newest video that has sound. Videos with no audio track are skipped and show a plain
  **No sound** label instead of a speaker; filmstrip videos with sound are marked.
- A video the theater chose by itself is heard once: it fades out at the end of its first pass and
  keeps playing silently, until something new shows up. A video you picked with the speaker keeps its
  sound on every loop. Switching voices fades over a moment instead of cutting.
- **Now hearing** in the top bar names the file and the session; click it to jump to that card. The
  card being heard glows with the sound. `M` mutes and unmutes.
- New audio files play by themselves and take the voice while they last; the lightbox has its own
  sound. Click the lit speaker to mute.
- Click a card header for Focus (card fills the window, others become chips on a rail). `Esc` goes back.
- Click a filmstrip thumbnail to pin it to the stage; **GO LIVE** returns to following the newest.
- Click a helper to show its media and feed on the stage; click it again to return.
- Double-click any media for a lightbox with **Open** and **Show in folder**.
  The lightbox steps through everything that session saw or made, oldest to newest (Left/Right arrows,
  the side buttons, or the strip of thumbnails under it). Pictures of any size: **Fit** (F) shows all of it,
  **Width** (W) fills the width from the top (best for tall page captures), **1:1** (1) is real size;
  scroll to zoom at the pointer, drag to move, double-click for 100%, Up/Down/PgUp/PgDn/Home/End to move,
  and a small map (click or drag it) shows where you are on a picture bigger than the window.
  Tiny sprites grow by whole steps and stay sharp.
  Stepping to a picture of the same size keeps your zoom, so you can flip between versions at one detail.
- **Compare** (C, pictures only): AFTER is the picture you are on, BEFORE is the one before it (right-click a
  thumbnail, or the Before button, to pick another; Swap or X trades them). **Wipe** has a line you drag,
  **Side by side** zooms and moves both together, **Diff** turns what stayed the same black so only changes light up.
  Arrows move AFTER; BEFORE follows unless you picked it.
- **Flipbook** (P, or the FLIPBOOK button on a card): plays the session's pictures in order like an animation.
  Space or P play/pause, [ and ] speed (1 to 24 fps, remembered), O onion skin (the frame before, faint, on top),
  arrows step one frame, the strip jumps.
- Audio shows a waveform with a play button and live bars while playing; a video that is still being
  written shows a pulsing "Rendering" tile with its growing size.

## Space view

Everyone in one open space, joined by cables: **You**, then sessions, then their helpers, then the project folders they
work in. Drag empty space to move, scroll to zoom at the pointer, double-click a node to fly to it.

- **Cables** carry a light for each live action: gold = you wrote something, white = it answered, the others take the
  colour of the kind of work (green commands, blue files, violet searches, cyan web, amber pictures). A pale, bigger light
  is an edit. Moving dots mean "working now". An orange cable and a beacon mean the session needs you.
- **Folders** come from the path each action touched. A git worktree is its own folder; inside a big repo with
  `projects/active/<name>` each project is its own. A folder leaves the map an hour after the last action there. At most 12 show.
- **"File with two editors"**: two agents that do not work for each other edited the same file in the last 30 minutes. Only
  the edit tools count (Edit, Write, MultiEdit, NotebookEdit); a file changed by a shell command is not seen.
- **Clocks**: the chip on a box = time on its job. A session counts from your last message, a helper from when it was given the job
  (or something new after 5+ quiet minutes). "this step 3m" = the action running now; "waiting 7m" = needs you; "took 40m" = finished.
  Read from the full transcripts (`theater_cost.Meter.runs`), so they survive a restart. Badge and red button say who is stuck and for how long.
- **Agent bubble**: a robot on the top right corner, in the session's colour. A session says **Master Agent** (with a crown), a helper says
  **Sub-Agent**. It blinks while working, is duller when idle, quiet or done, and is only the robot from far out. Folders have none.
- **Handoff** (`theater_handoff.py`, `GET /api/handoff?o=<agent>`): click a cable between two agents to read what was asked and what came
  back, newest on top; "Read the handoff" in a Sub-Agent's side panel does the same. The cable from You shows your messages and the
  answers. Read from the agent's own transcript on each click: up to 20 exchanges (the first and the newest), 24,000 characters each.
  A rewind shows only what was said by then. Cables to folders have nothing to open.
- **Label**: a helper box says "Sub-Agent · <the session that started it>" over its full job name.
- **"May be stuck"** (red badge, `static\space_watch.js`): *Keeps failing* = 3 failures in a row or 4 of the last 10;
  *Going in circles* = the same action 4 times in 12 with no edit in between (waiting commands do not count), or one file
  written from scratch 4 times; *Gone quiet* = one action running over 11 minutes, or 10 minutes of silence in the middle of
  its work. Limits come from 134 real agents. Failed actions are red on the timeline. A rewind shows trouble as it was.
- **What it used**: a cable is as thick as what the agent and its helpers used in the last 8 hours. Click You for who used the
  most, a session for where it went. `theater_cost.py` counts the tokens of each reply (and each memory squeeze) at API prices;
  **the price table in it is from 2026-12-23**, a new model needs a new line. Claude Code's own total can be higher; the
  difference shows as "Not tied to one agent" (cause not found: about a quarter in sessions with many helpers).
- **Timeline** (Hide on its right end, the Show timeline tab, the top button or B; remembered): a lane per session, a tick per action, a tall gold tick where you wrote. Click or drag it to **rewind** the
  whole map (amber frame), **Play** to replay at 10x, 60x or 300x. **Live** returns to now. Up to 8 hours back. In a
  rewind, pictures are read from disk, so a file that was overwritten since shows its newest version.
- **Director** (D): the camera finds the action by itself, with a caption. A session that needs you gets the next shot.
- **Click a node** for its side panel: state, last words, pictures, how it has worked, folders, step by step.
- Drag a node to place it (a session brings its helpers; hold Shift to move it alone). Places are remembered. **Tidy up** resets.
- **Picture wall** (W, or the button next to "Around me"; `static\space_wall.js`): every picture and video the agents made, on a
  line that starts at whoever made it, oldest first. "Show the last" (30 min, 2 hours, 8 hours) picks how far back. Click a picture
  to open it with the rest of its line; click a name to zoom to its line; a video plays under the pointer; the Director walks
  the lines; a rewind shows the wall as it was. Numbered frames made together are one stack with a count (a long one keeps
  about 60 to 120 frames, spread evenly). A line over 24 pictures keeps the first and the newest, the rest is behind "+N".
  Left off: web page screenshots, and old files an agent only looked at. A file that was overwritten shows its newest version.
  The wall is saved once a minute to `~\.claude\agent-theater\wall.json`, so a restart does not empty it.
- **Needs you, and helpers**: a helper's permission prompt leaves no line in the main transcript, so the note from
  `attention_hook.py` is also dropped when Claude Code's own session file says the session moved on.
- Keys: F show all, D director, / find, T tidy, H cinema (no controls), Space play or pause, L live, arrows step through
  agents, + and - zoom, Esc back.

How it works: `theater_tape.py` keeps up to 30,000 actions from the last 8 hours in memory (refilled from the transcripts at
start: the last 3 MB of each session, 4 MB of each finished helper), tagged with place and file. `GET /api/tape` sends it;
live events carry the same tags. `/clear` removes that session from it. `static\space.js` draws the nodes as page
elements in one scaled layer and the cables on one canvas; it runs at about 24 frames a second when only the cables move and
stops when another view is open.

## Programs view

**Grid / Focus / Programs** in the top bar. Programs replaces the session grid with one card per program on this PC,
grouped under Video, Trading, Agents and Desk. A card shows a status dot and word (Running, Stopped, Starting), the port
if it has one, and the buttons that fit it: **Start**, **Stop**, **Open** (tools and plugins get **Open
folder**), plus a "What it can do" list. The Agent Theater card reads **This window** and has no buttons. A button
shows a busy state while its request is out, and the card refreshes after. The page reads `GET /api/apps` every 3 s,
and only while Programs is showing. The chosen view is remembered like Grid and Focus.

### Cards

A card is a small file named `app.card.json` in the program's own folder. The Theater reads
`<the folder that holds agent-theater>\*\app.card.json` plus the paths in `config.json` under `"app_cards"` (a card file, or a folder that
holds one). A card that cannot be used is skipped, never a crash: the
reason goes to `.tmp\theater.log` and to a short note at the bottom of the view, and the other cards still load.

```json
{
  "id": "my-app",
  "name": "My App",
  "family": "Desk",
  "kind": "server",
  "blurb": "One plain sentence about it.",
  "start": {"cmd": ["C:/.../pythonw.exe", "serve_forever.py"], "cwd": ".", "env": {}, "window": "hidden"},
  "port": 8656,
  "open": "http://127.0.0.1:8656",
  "actions": [{"name": "Read the list", "how": "GET /api/items"}]
}
```

| key | meaning |
|---|---|
| `id` | required; lowercase letters, digits, `-` and `_`; one per card |
| `name`, `blurb` | what the card says; `blurb` is one plain sentence (5th grade reading level, no em dashes) |
| `family` | required; `Video`, `Trading`, `Agents` or `Desk` (any other word gets its own heading after those) |
| `kind` | required; `server` (listens on a port), `window` (a desktop app), `file` (just opens a file), `tool` (command line), `plugin` (lives inside another app) |
| `start` | only used by `server` and `window`; leave it out when there is nothing to start. `cmd` is the command as a list. `cwd` and any file named in `cmd` start from the card's folder. `env` adds variables. `window` is `hidden` (output goes to `.tmp\programs\<id>.log`), `minimized` or `normal` |
| `port` | optional; the program is Running when something listens on 127.0.0.1 at this port |
| `open` | optional; a URL, or a file path relative to the card. `tool` and `plugin` cards always open their folder. A program file (`.exe`, `.bat`, `.py`, ...) is refused: that is what Start is for |
| `actions` | 1 to 4 short `{name, how}` entries: what an agent could ask the program to do. Only things the code really does today |
| `job` | optional; the route that reports a running job, like `/api/job/{id}`. The Theater ignores it. |

**Status** is `running`, `stopped` or `n/a` (file, tool and plugin cards). With a port it comes from Windows' list of
listening ports: instant, and it makes no connection to the program (a TCP connect to a closed port takes about 2 s on this PC;
that connect is only the fallback). With no port it is a running process started from the card's own files:
its command line names the folder, and it is the card's script or a program inside that folder. A terminal that merely
mentions the folder does not count. Readings are reused for 2 s. When the port is held by something that is not the card's
program, the API
still says `running` but adds `foreign` (who holds it), and the card reads **Port in use** with no Start or Stop.

**Start** launches the command detached (own console or none, out of any job that lets it leave, no inherited handles),
so the program keeps running after the Theater closes. It waits up to 20 s for a server's port to answer; a program that
exits at once is reported with the last lines it printed. If the port is already taken by something that is not this
program, Start names the port and the process and starts nothing.

**Stop** ends only a process tree it can prove is the card's: a process this launcher started (PID and start time are kept
in `.tmp\programs-state.json`, so a restarted Theater still knows), or the process listening on the card's port when it,
or one of its parents, has the card's folder in its command line or runs from that folder. It ends the topmost such parent
with `taskkill /T /F /PID`, so a supervisor such as a `serve_forever.py` cannot start the server again. No proof,
no kill: the card says it left the program alone. It never ends the Theater or a parent of it, a Windows system process,
or anything whose path or command contains a word from `apps_off_limits` in the config.

**Open** hands a URL or file to Windows' default app (a server must be running), or shows a tool's or plugin's folder.

## Config (`config.json`, all optional)

| key | default | meaning |
|---|---|---|
| `port` | 8765 | tried first; the next 10 are tried if taken (`0` = any free port) |
| `claude_home` | `~\.claude` | where `sessions\` and `projects\` live |
| `extra_watch_dirs` | none | folders whose new media go to the Studio card |
| `backfill_bytes` | 3145728 | how much of each transcript tail is read when first seen |
| `poll_seconds` | 2.0 | poll interval for sessions, transcripts and folders |
| `app_cards` | none | extra program cards for the Programs view: paths to `app.card.json` files (or to folders holding one) outside `projects\active\*` |

CLI: `--claude-home DIR`, `--port N`, `--config FILE`, `--no-window`, `--debug` (F12 dev tools).

## How detection works

1. **Sessions**: every `~\.claude\sessions\<pid>.json` (the `*.key` files are ignored). A session is live
   when its PID is alive *and* the process creation time matches the file's `procStart` (so a stale file
   cannot match a reused PID after a crash or reboot). `status` is `busy`/`idle`; a transcript written in
   the last 15 s also counts as busy. The `sessionId` is re-read every poll (a `/clear` starts a new
   conversation on the same card: the old one is saved to History, then the card's feed, subtitle, pictures,
   helpers and the old conversation's folders are cleared, so only the new conversation shows). Dead sessions stay as a greyed "ended" card for 5 minutes. Headless SDK runs
   (`entrypoint` other than `cli`, e.g. `claude -p` spawned by another tool) only get a card once they have a
   transcript, so a group of transcript-less workers does not become a wall of empty cards.
2. **Transcript**: `projects\*\<sessionId>.jsonl`, tailed live (binary reads, partial lines buffered).
   On first sight only the last 3 MB is read, silently, to fill the card. Title comes from the latest
   `ai-title` line (`aiTitle`) or `custom-title.json` beside the session folder.
3. **Helpers**: `projects\<slug>\<sessionId>\subagents\agent-<id>.jsonl` plus its `.meta.json`.
   Active = not finished and written within 15 min. Finished helpers show for 10 minutes, then fold
   into a "N finished helpers" chip.
4. **Events**: each tool call becomes a one-line plain-words label (Bash/PowerShell use their description,
   Read/Write/Edit name the file, Agent says "Started helper: ...", and so on); assistant text becomes the
   subtitle; user prompts show up as prompts.
5. **Media**: paths ending in a media extension are found in every string of a tool call's input and in
   tool-result text (`C:\`, `C:/`, git-bash `/c/`, quoted paths with spaces, relative paths resolved
   against the entry's `cwd` or a preceding `cd X &&`). The body of a `Write`/`Edit` is only mined for
   folders to watch, never reported as media, and result text of `Read`/`Grep`/`Glob`/web tools is skipped
   (it is content, not something the agent touched). `Read` is "looking at"; anything else is "made" if
   the file's mtime is within 15 min of the entry, otherwise "looking at". Images inside tool results (for
   example browser screenshots) are decoded into `cache\<sha1>.<ext>`; a `Read` of an image on disk uses the
   file itself instead. `.git` and `node_modules` folders are skipped, and so is the theater's own
   `.tmp\` folder, so a screenshot of this window never takes over a stage. A media file that is
   deleted drops out of its card on the next poll instead of leaving a broken tile.
6. **Sound probe**: each finished video is asked of `ffprobe` once per file version, on its own
   thread with an 8 s limit, and gets `hasAudio` true, false, or unknown (no ffprobe, unreadable).
   When the server cannot say, the page notices by itself if no sound comes out.
7. **Folder watcher**: every folder a session mentions (plus its `cwd`, non-recursive) is scanned each poll.
   A new or changed media file is emitted once its size has stayed the same for two polls **and** no other
   process still has it open for writing (a share-mode probe; ffmpeg's mp4 muxer, for one, leaves the file at
   48 bytes until the very end). A video that is still being written is shown as "rendering" meanwhile, with
   its file name, size and an elapsed timer. Files that already existed when a folder was first seen are not
   reported, however long the app has been running. A file counts for the session (or helper) that most
   recently worked in that folder. The Studio card watches `extra_watch_dirs` and their newest subfolders.

## Server

`http://127.0.0.1:<port>` only, with `SO_EXCLUSIVEADDRUSE`. `GET /` page, `/api/ping`, `/api/state`
(snapshot), `/api/stream` (Server-Sent Events: `event`, `media`, `session`, `helper`, `session_end`,
`session_drop`, 15 s keepalive), `/cache/<hash>.<ext>`, `/file?p=<path>` (HTTP Range, 206),
`/thumb?p=<path>` (a small WebP copy for the filmstrip, at most 288x176, made with PIL and kept in
`cache\thumbs\`; pictures under 48 KB are sent as they are), and
`POST /api/open` / `POST /api/reveal`. `/file`, `/thumb`, open and reveal only serve media files the server has
itself emitted (so a `.py`, or any unlisted file, gets 403). Foreign `Host` / `Origin` headers are refused.
The Programs view adds `GET /api/apps` (cards plus live status) and `POST /api/apps/start`, `/stop` and `/open` with
`{"id": "<card id>"}`; the POSTs get the same Host and Origin checks, and the logic lives in `theater_apps.py`.

## Files

`theater.pyw` launcher + window - `theater_core.py` engine - `theater_server.py` HTTP/SSE -
`theater_apps.py` Programs view (cards, status, start, stop, open) - `theater_tape.py`, `theater_cost.py`, `theater_handoff.py`, `static\space.js`, `static\space_watch.js`, `static\space_wall.js`, `static\space.css` Space view - `app.card.json` this program's own card -
`index.html`, `static\app.css`, `static\app.js` UI - `selftest.py` - `make_shortcut.py` -
`config.json` - `cache\` decoded images (`cache\thumbs\` small filmstrip copies) - `.tmp\` logs and scratch (`theater.log`,
`programs-state.json`, `programs\<id>.log`).

## Known limits

- Windows only. It depends on Claude Code's current on-disk layout (`sessions\`, `projects\`, `subagents\`)
  and on the `aiTitle` field; a layout change would blank the cards, not break the machine.
- Media is found from what the transcript says. A script that writes into a folder never mentioned and
  not the `cwd` will not be seen (unless that folder is added to `extra_watch_dirs`). Result text that just
  lists many files contributes at most 6.
- "Made" versus "looking at" is a heuristic (file mtime near the entry time).
- Filmstrip pictures are small cached copies, but video thumbnails are still the video itself.
- Playback is whatever WebView2 supports: mp4/webm/mov (H.264) are fine; avi/mkv may show "Can't play".
- The "still open for writing" probe is Windows-only, and a file another program keeps open for writing
  for more than 15 minutes is treated as finished anyway.
- Browsers allow 6 connections per host; video thumbnails are loaded 3 at a time and off-screen videos
  release their connection after 30 s to stay under that.
- Several sessions in one folder share that folder's new files; the most recently active one gets them.

## Autostart with every session

A user-level SessionStart hook in `~\.claude\settings.json` (matcher `startup|resume`, async, so it never slows a session's start) runs `pythonw theater.pyw --ensure`:

- already open: does nothing (about 0.2 s, no second window);
- closed: starts it through WMI (`Win32_Process.Create`), so it is not part of any Claude process tree and outlives the session that started it;
- headless `claude -p` runs (`CLAUDE_CODE_ENTRYPOINT=sdk-*`): skipped, so those never pop it open;
- several sessions starting at once: a 20 s lock file in `.tmp\ensure.lock` lets only one launch through.

Turn it off without touching settings: set `"autostart": false` in `config.json`. Remove it fully with `/hooks` or by deleting the `hooks.SessionStart` entry. Each call logs one line to `.tmp\theater.log`.

## Usage: context window, plan limits, session cost

- **Plan limits (top bar):** 5-hour and weekly percent used plus reset time, as Claude Code itself reports them. Per window, the freshest reading from any session wins; a window whose reset time has passed is dropped until a new reading arrives.
- **Per session (under each card's header):** context window fill (tokens / window) and the session's cost at API prices (Claude Code's own `/cost` figure). The top bar also totals the cost of the open sessions.
- **Source:** the `agent-theater-usage` mod (the `usage-plugin` folder here) writes `~/.claude/agent-theater/usage/<sessionId>.json` on session start and every usage change, from `$.session.usage()` / `session.measure`. Sessions that have not loaded the mod yet (started before it was installed) fall back to the transcript: the last reply's input tokens over the model's window from `~/.claude/cache/model-catalog`; they show no cost and do not feed the plan meters.
- Usage files older than 7 days for sessions that are no longer open are deleted.

## Needs you, alerts, history, phone (added 2026-11-23)

**Needs you.** A session's `needs` is set from three places, first hit wins: `status: "waiting"` (+ `waitingFor`) in
`~\.claude\sessions\<pid>.json`; an `AskUserQuestion` or `ExitPlanMode` call in the transcript with no answer yet; a file
`~\.claude\agent-theater\attention\<sessionId>.json` written by `attention_hook.py`. That script is registered in
`~\.claude\settings.json` as an async hook on `Notification` (permission and input prompts), `UserPromptSubmit`, `Stop`
and `SessionEnd` (those three clear the file). It is deliberately NOT on `PostToolUse`: that would start a process on
every tool call. A hook file is also dropped when the transcript moves on.

**Alerts** (`theater_attention.py`). One alert per change: `needs` (a session started waiting on you), `done` (it worked
for at least `done_min_seconds` and stopped), `plan` (a plan limit crossed 80 or 95 percent). Nothing rings on the first
tick after start. Each alert goes to the page (`alert` SSE event, chime, toast in the window, bell list of the last 30),
to a Windows toast, and, only when `ntfy_topic` is set, to ntfy as a phone push. The push text is generic ("A session
needs you") unless `ntfy_detail` is true, so no titles or paths leave the PC by default.

`config.json`: `"alerts": {"sound": true, "toast": true, "done_min_seconds": 60, "ntfy_topic": "", "ntfy_server": "https://ntfy.sh", "ntfy_detail": false}`

**Usage warnings.** Plan windows and each session's context carry `level` (`ok` under 80, `warn` 80 to 94, `high` 95+).
The top bar shows **Open now** (cost of the open sessions) and **Today** (spend since local midnight, from history).

**History** (`theater_history.py`). Every conversation is saved to `~\.claude\agent-theater\history\<YYYY-MM>\<sessionId>.json`
every 60 s, on `/clear` and on end: feed, media, helpers, cost. Kept `history_days` (default 30). The History view lists
days with their spend, searches titles, folders, feed lines and file names, and opens a detail panel. Routes:
`GET /api/history?q=&day=&limit=` and `GET /api/history/item?id=`. Daily spend lives in `history\spend.json`.

**Phone view** (`theater_phone.py`, `static\phone.*`). A second, read-only server on `127.0.0.1:8766`: GET and HEAD only,
a fixed list of routes (page, state, stream, history, emitted media), no Programs, no open, no start or stop. Tailscale
Serve forwards `https://<your-pc>.<your-tailnet>.ts.net:8445/` to it (tailnet only):
`tailscale serve --bg --https=8445 http://127.0.0.1:8766`; undo with `tailscale serve --https=8445 off`.
`config.json`: It is off until you set `"phone": {"enabled": true, "port": 8766, "hosts": ["<your-pc>.<your-tailnet>.ts.net"]}`.

**Cache.** Cleaned at start and every 6 hours, kept under 300 MB (`cache_max_mb`), never deleting a file a live card or a
kept history record points at.
