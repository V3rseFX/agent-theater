"""Self test for theater_history.py. No server needed. Run with Python 3.11 or newer."""
import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from theater_history import History  # noqa: E402

results = []


def check(name, ok, extra=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra else ""))


tmp = tempfile.mkdtemp(prefix="hist_selftest_")
root = os.path.join(tmp, "history")
media_dir = os.path.join(tmp, "media")
os.makedirs(media_dir)


def mkfile(name):
    p = os.path.join(media_dir, name)
    with open(p, "wb") as f:
        f.write(b"x" * 10)
    return p


def sess(sid, n_ev=3, n_md=1, title="Fix the login page", cost=1.5, last=None, started=None, ev_from=0, md_from=0,
         files=None):
    now = time.time() * 1000
    last = last if last is not None else now
    evs = [{"id": f"e{i}", "kind": "tool", "tool": "Bash", "family": "bash", "ts": last - (1000 - i) * 1000,
            "label": f"step {i}"} for i in range(ev_from, ev_from + n_ev)]
    mds = []
    for i in range(md_from, md_from + n_md):
        p = (files or {}).get(i) or mkfile(f"{sid}_{i}.png")
        mds.append({"id": f"m{i}", "kind": "image", "role": "made", "tool": "Write", "name": os.path.basename(p),
                    "path": p, "dir": media_dir, "url": "/file?p=x", "size": 10, "mtime": 1.0,
                    "ts": last - (1000 - i) * 500, "state": "ready", "src": "tool", "key": f"{p}|10"})
    return {"sessionId": sid, "name": "my-project-3c", "title": title, "cwd": "C:\\work\\proj",
            "startedAt": (started or last - 60000), "lastActivity": last, "endedAt": 0,
            "usage": {"costUsd": cost}, "events": evs, "media": mds,
            "helpers": [{"id": "h1", "description": "scout", "model": "haiku", "agentType": "Explore", "events": [1]}]}


try:
    h = History(root)
    s1 = sess("s-one")
    h.record(s1)
    out = h.list()
    ok = out["total"] == 1 and len(out["days"]) == 1 and out["days"][0]["sessions"][0]["id"] == "s-one"
    check("record then list", ok)
    got = h.get("s-one")
    check("get returns events, media, helpers",
          got and len(got["events"]) == 3 and len(got["media"]) == 1
          and got["helpers"] == [{"description": "scout", "model": "haiku", "agentType": "Explore"}]
          and got["costUsd"] == 1.5 and got["helperCount"] == 1)
    check("get unknown id is None", h.get("nope") is None)

    # live flag
    e = out["days"][0]["sessions"][0]
    check("live flag true for fresh non-final", e["live"] is True)
    h.record(sess("s-old", last=time.time() * 1000 - 600000, title="Old one"))
    old = [s for d in h.list()["days"] for s in d["sessions"] if s["id"] == "s-old"][0]
    check("live flag false when stale", old["live"] is False)
    h.record(sess("s-fin"), final=True)
    fin = [s for d in h.list()["days"] for s in d["sessions"] if s["id"] == "s-fin"][0]
    check("live flag false when final", fin["live"] is False)

    # skip when unchanged
    month_dir = [os.path.join(root, m) for m in os.listdir(root) if os.path.isdir(os.path.join(root, m))][0]
    fp = os.path.join(month_dir, "s-one.json")
    m1 = os.stat(fp).st_mtime_ns
    time.sleep(0.05)
    h.record(sess("s-one"))
    check("unchanged record is not rewritten", os.stat(fp).st_mtime_ns == m1)
    h.record(sess("s-one", n_ev=4))
    check("changed record is rewritten", os.stat(fp).st_mtime_ns != m1)

    # merge across restart
    big = sess("s-merge", n_ev=10, n_md=3)
    h.record(big)
    h2 = History(root)  # simulated restart: a fresh object reads the folder
    tail = sess("s-merge", n_ev=2, n_md=1, ev_from=8, md_from=2, last=big["lastActivity"])
    h2.record(tail)
    g = h2.get("s-merge")
    check("merge keeps old events after restart", len(g["events"]) == 10, f"{len(g['events'])} events")
    check("merge keeps old media after restart", len(g["media"]) == 3, f"{len(g['media'])} media")
    ids = [x["id"] for x in g["events"]]
    check("merged event ids are unique", len(ids) == len(set(ids)))
    tss = [x["ts"] for x in g["events"]]
    check("merged events ordered by ts", tss == sorted(tss))
    capd = sess("s-cap", n_ev=60, n_md=30)
    for rnd in range(5):
        h2.record(sess("s-cap", n_ev=60, n_md=30, ev_from=rnd * 60, md_from=rnd * 30, last=time.time() * 1000 + rnd * 100000))
    g = h2.get("s-cap")
    check("caps at 200 events and 60 media", len(g["events"]) == 200 and len(g["media"]) == 60,
          f"{len(g['events'])}/{len(g['media'])}")

    # search
    r = h.list(q="step 2")
    check("search hit finds label with hit line",
          r["total"] >= 1 and any(s.get("hit") == "step 2" for d in r["days"] for s in d["sessions"]))
    r = h.list(q="LOGIN PAGE")
    check("search is case blind over title", r["total"] >= 1)
    r = h.list(q="s-one_0.png")
    check("search hits media file name", r["total"] == 1 and r["days"][0]["sessions"][0]["id"] == "s-one")
    r = h.list(q="zzz-no-such-thing")
    check("search miss gives empty", r["total"] == 0 and r["days"] == [])
    r = h.list()
    check("no hit key without q", all("hit" not in s for d in r["days"] for s in d["sessions"]))

    # day grouping
    two_days_ago = time.time() * 1000 - 2 * 86400 * 1000
    h.record(sess("s-d2", last=two_days_ago, title="Two days back"))
    r = h.list()
    days = [d["day"] for d in r["days"]]
    check("day grouping newest first", len(days) >= 2 and days == sorted(days, reverse=True), str(days))
    dd = time.strftime("%Y-%m-%d", time.localtime(two_days_ago / 1000))
    r = h.list(day=dd)
    check("day filter", r["total"] == 1 and r["days"][0]["day"] == dd)
    r = h.list(limit=2)
    check("limit trims sessions but keeps total", sum(len(d["sessions"]) for d in r["days"]) == 2 and r["total"] > 2)

    # allows and cache_names
    pfile = h.get("s-one")["media"][0]["path"]
    check("allows a kept media path", h.allows(pfile))
    check("allows is case and slash tolerant", h.allows(pfile.replace("\\", "/").upper()))
    check("allows rejects other path", not h.allows(os.path.join(media_dir, "other.png")))
    cs = sess("s-cache", n_md=0)
    cs["media"] = [{"id": "m1", "kind": "image", "role": "seen", "tool": "x", "name": "shot.png",
                    "path": os.path.join(tmp, "cache", "abc123.png"), "url": "/cache/abc123.png", "size": 5,
                    "mtime": 1.0, "ts": time.time() * 1000, "state": "ready", "src": "result", "key": "cache:abc"}]
    h.record(cs)
    check("cache_names holds the cache file", "abc123.png" in h.cache_names())
    check("cache item kept at read time even if file absent", len(h.get("s-cache")["media"]) == 1)

    # missing media dropped at read time
    gone = h.get("s-one")["media"][0]["path"]
    os.remove(gone)
    h3 = History(root)
    check("missing media file dropped at read", len(h3.get("s-one")["media"]) == 0)
    pv = [s for d in h3.list()["days"] for s in d["sessions"] if s["id"] == "s-one"][0]
    check("missing media dropped from preview", pv["preview"] == [])

    # corrupt file
    bad = os.path.join(month_dir, "corrupt.json")
    with open(bad, "w") as f:
        f.write('{"id": "broken", "events": [')
    with open(os.path.join(month_dir, "zero.json"), "wb") as f:
        f.write(b"")
    try:
        h4 = History(root)
        ok = h4.list()["total"] >= 1 and h4.get("broken") is None
    except Exception as ex:
        ok = False
    check("corrupt record skipped without crash", ok)

    # spend across two days and a restart
    sp = History(os.path.join(tmp, "spendtest"))
    d1 = time.mktime((2026, 11, 20, 12, 0, 0, 0, 0, -1))
    d2 = d1 + 86400
    sp.note_cost("A", 3.0, now=d1)      # A starts day 1 already at $3: spent $3
    sp.note_cost("A", 5.0, now=d1 + 60)
    sp.note_cost("B", 1.0, now=d1)
    sp.note_cost("B", 2.0, now=d1 + 60)
    t1 = sp.spend_today(now=d1)
    check("spend day one", abs(t1["todayUsd"] - 7.0) < 1e-6 and t1["day"] == "2026-11-20", str(t1))
    sp.flush()
    sp2 = History(os.path.join(tmp, "spendtest"))  # restart
    sp2.note_cost("A", 5.5, now=d2)     # first sight on day 2 is not a baseline; yesterday's last (5.0) is
    sp2.note_cost("A", 6.0, now=d2 + 60)
    sp2.note_cost("C", 2.0, now=d2 + 60)  # new session already at $2: spent $2
    t2 = sp2.spend_today(now=d2)
    check("spend day two uses yesterday's last as baseline", abs(t2["todayUsd"] - 3.0) < 1e-6, str(t2))
    check("spend day one survives restart", abs(sp2.spend_today(now=d1)["todayUsd"] - 7.0) < 1e-6)
    sp3 = History(os.path.join(tmp, "spendtest"))
    sp3.flush()
    sp2.flush()
    sp3 = History(os.path.join(tmp, "spendtest"))
    check("spend.json is written", abs(sp3.spend_today(now=d2)["todayUsd"] - 3.0) < 1e-6)
    sp.note_cost("A", None, now=d1)
    check("None cost ignored", abs(sp.spend_today(now=d1)["todayUsd"] - 7.0) < 1e-6)
    # write throttle: second change within 30 s must not hit disk
    spp = os.path.join(tmp, "spendtest", "spend.json")
    m0 = os.stat(spp).st_mtime_ns
    sp2.note_cost("A", 7.0, now=d2 + 120)
    check("spend writes throttled to 30 s", os.stat(spp).st_mtime_ns == m0)

    # prune
    hp = History(os.path.join(tmp, "prunetest"), keep_days=30)
    hp.record(sess("p-old", last=(time.time() - 40 * 86400) * 1000, started=(time.time() - 41 * 86400) * 1000))
    hp.record(sess("p-new"))
    long_ago = time.time() - 40 * 86400
    hp.note_cost("p-old", 4.0, now=long_ago)
    hp.note_cost("p-new", 1.0)
    pf = hp.get("p-old")["media"][0]["path"]
    check("old record present before prune", hp.get("p-old") is not None and hp.allows(pf))
    n = hp.prune()
    check("prune removes old record only", n == 1 and hp.get("p-old") is None and hp.get("p-new") is not None, f"n={n}")
    check("prune drops allow entry", not hp.allows(pf))
    months = [m for m in os.listdir(os.path.join(tmp, "prunetest")) if os.path.isdir(os.path.join(tmp, "prunetest", m))]
    check("prune removes empty month folder", len(months) == 1, str(months))
    hp.flush()
    check("prune drops old spend days", hp.spend_today(now=long_ago)["todayUsd"] == 0.0)

    # speed
    hs = History(os.path.join(tmp, "speed"))
    base = time.time() * 1000
    shared = [mkfile(f"sp_{i}.png") for i in range(4)]
    for i in range(500):
        s = sess(f"speed-{i:04d}", n_ev=60, n_md=4, last=base - i * 1000, files={k: shared[k] for k in range(4)})
        hs.record(s)
    hs.list()
    t = time.perf_counter()
    for _ in range(10):
        hs.list()
    list_ms = (time.perf_counter() - t) / 10 * 1000
    check("list() of 500 records under 50 ms", list_ms < 50, f"{list_ms:.2f} ms")
    keep = sess("speed-0007", n_ev=60, n_md=4, last=base - 7000, files={k: shared[k] for k in range(4)})
    hs.record(keep)  # same content: skip path
    t = time.perf_counter()
    for _ in range(200):
        hs.record(keep)
    rec_ms = (time.perf_counter() - t) / 200 * 1000
    check("record() unchanged-skip under 1 ms", rec_ms < 1.0, f"{rec_ms:.4f} ms")
    t = time.perf_counter()
    hs.list(q="step 59")
    first_q = (time.perf_counter() - t) * 1000
    t = time.perf_counter()
    hs.list(q="step 58")
    warm_q = (time.perf_counter() - t) * 1000
    print(f"info: search first {first_q:.1f} ms, warm {warm_q:.1f} ms")
    t = time.perf_counter()
    hs.cache_names()
    hs.allows(shared[0])
    print(f"info: allows+cache_names {(time.perf_counter() - t) * 1000:.3f} ms")
finally:
    shutil.rmtree(tmp, ignore_errors=True)

passed = sum(results)
print(f"{passed}/{len(results)} passed")
sys.exit(0 if passed == len(results) else 1)
