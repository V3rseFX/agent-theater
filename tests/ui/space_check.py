# -*- coding: utf-8 -*-
"""Check of the Space view (developer tool). Real page + real server code in a headless Edge; the actors are made up and
fed in through the same door as live messages, so nothing depends on what is running on the PC.
Usage: python space_check.py [part]   part = map | time | watch | wall | hand (default: all). Nothing is shown on screen."""
import json, os, subprocess, sys, tempfile, time
HERE = os.path.dirname(os.path.abspath(__file__)); APP = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, APP)
import theater_core as core, theater_server as srv  # noqa: E402
part = sys.argv[1] if len(sys.argv) > 1 else "both"
RES = []
def check(name, ok, detail=""):
    RES.append(bool(ok)); print(("PASS  " if ok else "FAIL  ") + name + (f"   [{detail}]" if detail != "" else ""), flush=True)
tmp = tempfile.mkdtemp(prefix="at-space-"); home = os.path.join(tmp, "home"); os.makedirs(os.path.join(home, "sessions"))
core.History = None
cfg = srv.build_config(srv.parse_args(["--claude-home", home, "--port", "0"]))
cfg.update(cache_dir=os.path.join(tmp, "cache"), extra_watch_dirs=[], alerts={"toast": False, "sound": False}, phone={"enabled": False}, apps_tmp=os.path.join(tmp, "apps"))
app = srv.TheaterServer(cfg).start()
br = subprocess.Popen(["node", os.path.join(HERE, "cdp_bridge.mjs"), app.url, {"map": "9421", "time": "9422", "wall": "9424", "hand": "9425"}.get(part, "9423"), "1600", "900"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8")
for l in br.stdout:
    if l.startswith("READY"): break
def cmd(**o):
    br.stdin.write(json.dumps({"tag": "t", **o}) + "\n"); br.stdin.flush()
    for l in br.stdout:
        if l.startswith("RESULT "): return json.loads(l[7:])
def J(x):
    r = cmd(cmd="eval", expr=x)
    if r.get("error"): check("script ran: " + x[:70], False, r["error"][:300])
    return r.get("value")
def wait(x, t=6):
    end = time.time() + t
    while time.time() < end:
        if J("!!(" + x + ")"): return True
        time.sleep(.1)
    return False
SETUP = r"""(() => {
  const now = Date.now(), A = AgentSpace, X = window.__theater; window.Q = A._t; let seq = 9e6;
  window.say = m => { m.seq = ++seq; X.apply(m, true); A.onMessage(m); };
  window.ses = (k, o) => say({type:'session', key:k, sessionId:'sid'+k, data:Object.assign({key:k, sessionId:'sid'+k, title:'Session '+k, status:'busy', busy:true, alive:true, startedAt:now-7200000+ +k, lastActivity:Date.now(), events:[], media:[], helpers:[]}, o)});
  window.hlp = (k, h, o) => say({type:'helper', key:k, sessionId:'sid'+k, helperId:h, data:Object.assign({id:h, description:'Helper '+h, model:'sonnet', active:true, finished:false, lastActivity:Date.now(), full:true}, o)});
  window.evt = (k, h, e) => say({type:'event', key:k, sessionId:'sid'+k, helperId:h || undefined, data:Object.assign({id:'x'+(++seq), kind:'tool', tool:'Bash', family:'terminal', ts:Date.now(), label:'Do a thing'}, e)});
  window.plc = n => ({id:'c:\\p\\'+n, name:n, path:'C:\\p\\'+n});
  window.hitTest = () => { const n = [...Q.N.values()].filter(n => !n.dead), bad = []; for (let i = 0; i < n.length; i++) for (let j = i+1; j < n.length; j++) { const a = n[i], b = n[j]; if (a.tx < b.tx+b.w && b.tx < a.tx+a.w && a.ty < b.ty+b.h && b.ty < a.ty+a.h) bad.push(a.d.title+' x '+b.d.title); } return bad; };
  AT.setView('space');
})()"""
wait("window.AgentSpace && document.querySelector('#conn.ok')", 12)
J(SETUP); wait("Q.T.loaded")
J("""(() => { for (const k of ['1','2','3','4']) ses(k); ses('5', {busy:false, status:'idle'});
  for (let i = 0; i < 7; i++) hlp('1', 'a'+i); hlp('2','b0'); hlp('2','b1',{parentId:'b0'}); hlp('3','c0',{finished:true, active:false});
  evt('1','a0',{place:plc('alpha')}); evt('2','b0',{place:plc('alpha')}); evt('2','b1',{place:plc('beta')}); evt('3',null,{place:plc('gamma')}); })()""")
wait("Q.N.size === 19")
def ptr(kind, x, y, **k):
    J(f"document.elementFromPoint({x},{y}).dispatchEvent(new PointerEvent('pointer{kind}',{{bubbles:true,pointerId:1,button:0,buttons:{0 if kind=='up' else 1},clientX:{x},clientY:{y}}}))")
J("Element.prototype.setPointerCapture = function(){}")      # made-up pointers cannot be captured
CEN = "(id => { const r = document.querySelector('[data-id=\"'+id+'\"]').getBoundingClientRect(); return [r.left + 30, r.top + 12]; })"
key = lambda k: J(f"document.body.dispatchEvent(new KeyboardEvent('keydown',{{key:{json.dumps(k)},bubbles:true}}))")
T0 = time.time()
def part_map():
    check("m1 one node for you, each session, helper and folder", J("Q.N.size") == 19, J("Q.N.size"))
    for lay in ("flow", "around"):
        J(f"Q.setLayout('{lay}')"); bad = J("hitTest()")
        check(f"m2 {lay}: no node sits on another", bad == [], bad)
        time.sleep(1.3)
        out = J("[...document.querySelectorAll('.sn')].filter(e => { const r = e.getBoundingClientRect(); return r.left < 0 || r.right > innerWidth || r.top < 54 || r.bottom > document.getElementById('sp-dock').getBoundingClientRect().top + 8; }).length")
        check(f"m3 {lay}: Show all puts every node on screen, above the timeline", out == 0, out)
    J("Q.setLayout('flow')")
    v = J("[...Q.N.values()].filter(n => (b => b ? b.textContent : '')(n.el.querySelector('.sn-bot')) !== ({session: 'Master Agent', helper: 'Sub-Agent'}[n.d.type] || '')).map(n => n.d.id)"); check("m26 sessions say Master Agent, helpers say Sub-Agent, and nothing else has a bubble", v == [] and J("document.querySelectorAll('.sn-bot').length") == 15, v)
    if os.environ.get("SHOTS"):
        for nm, k in (("fit", None), ("far", .25), ("near", 1)):
            J("Q.fitAll(true)" if k is None else f"(n => {{ const b = [n.tx - 300/{k}, n.ty - 100/{k}, n.tx + 900/{k}, n.ty + 500/{k}]; Q.lookAt ? Q.lookAt(...b, {k}, 9, true) : 0; Object.assign(Q.cam, {{x: n.tx + 100, y: n.ty + 200, k: {k}}}); if (Q.goal) Object.assign(Q.goal, {{x: n.tx + 100, y: n.ty + 200, k: {k}}}); Q.reconcile(); }})(Q.N.get('h1:a0'))")
            time.sleep(1.2); print(nm, J("[Q.cam.k, document.getElementById('space').dataset.lod]"), cmd(cmd="shot", path=os.path.join(os.environ["SHOTS"], nm + ".png")).get("value"))
    check("m4 a helper started by a helper hangs from that helper", J("Q.N.get('h2:b1').d.parent") == "h2:b0")
    check("m5 a folder two agents use is one node with both on it", J("Q.N.get('p:c:\\\\p\\\\alpha').d.who.size") == 2)
    J("Q.pulses.length = 0; evt('3', null, {place: plc('delta'), label: 'New place'})")
    check("m6 a new action puts its folder on the map and sends a light there", wait("Q.N.has('p:c:\\\\p\\\\delta') && Q.pulses.some(p => p.b.endsWith('delta'))", 3))
    J("hlp('4','d0')"); check("m7 a new helper appears and is joined to its session", wait("Q.M.links.some(l => l.a === 's4' && l.b === 'h4:d0')", 3))
    # same file, two editors
    J("""for (const h of ['a1','a2']) evt('1', h, {tool:'Edit', family:'file', act:'edit', file:'C:\\\\p\\\\alpha\\\\same.js', place: plc('alpha'), label:'Editing same.js'})""")
    ok = wait("!document.getElementById('sp-clash').hidden", 3); J("document.getElementById('sp-clash').click()")
    check("m8 two agents editing one file: warning, and a click opens that folder with both names", ok and J("document.querySelectorAll('#sp-panel .p-clash .pgo').length") == 2, J("document.getElementById('sp-clash').textContent"))
    J("evt('1','a1',{tool:'Read',family:'file',act:'read',file:'C:\\\\p\\\\alpha\\\\other.js',place:plc('alpha')}); evt('1','a2',{tool:'Read',family:'file',act:'read',file:'C:\\\\p\\\\alpha\\\\other.js',place:plc('alpha')})"); time.sleep(.3)
    check("m9 two agents only READING one file is not a warning", J("Q.M.clashes") == 1, J("Q.M.clashes"))
    J("evt('2','b0',{tool:'Write',family:'file',act:'edit',file:'C:\\\\p\\\\beta\\\\report.md',place:plc('beta')}); evt('2',null,{tool:'Edit',family:'file',act:'edit',file:'C:\\\\p\\\\beta\\\\report.md',place:plc('beta')})"); time.sleep(.3)
    check("m9b a session editing its own helper's file is a handoff, not a warning", J("Q.M.clashes") == 1 and J("[...Q.N.values()].find(n => n.d.title === 'beta').d.files.size") == 1, J("Q.M.clashes"))
    J("evt('3', null, {label:'S=C:/x/y; timeout 90 node lag.mjs'})"); time.sleep(.3)
    check("m9c a raw command is shown in plain words", J("Q.N.get('s3').el.querySelector('.sn-actt').textContent") == "Running a script")
    # needs you
    J("ses('4', {status:'waiting', busy:false, needs:{kind:'question', text:'Red or blue?', since:Date.now()}})")
    check("m10 a session that needs you: the node says so, and so does You", wait("Q.N.get('s4').el.dataset.state === 'needs' && document.querySelector('.sn-you b').textContent === '1 needs you'", 3))
    J("Q.director(true)"); check("m11 the Director goes straight to the one that needs you", wait("Q.dir.target === 's4' && document.getElementById('sp-caption').textContent.includes('Red or blue?')", 3))
    # mouse
    time.sleep(.3); J("Q.select(null); Q.fitAll(true)"); time.sleep(.3)
    check("m12 Director turns off when you take over", (ptr("down", 700, 300), ptr("move", 760, 330), ptr("up", 760, 330), J("Q.dir.on"))[-1] is False)
    J("Q.fitAll(true)"); time.sleep(.3)
    x, y = J(CEN + "('s2')"); before = J("[Q.N.get('s2').tx, Q.N.get('h2:b0').tx, Q.cam.k]")
    ptr("down", x, y); ptr("move", x + 60, y + 40); ptr("up", x + 60, y + 40); after = J("[Q.N.get('s2').tx, Q.N.get('h2:b0').tx]")
    d = 60 / before[2]
    check("m13 dragging a session moves it and its helpers with the pointer", abs(after[0] - before[0] - d) < 2 and abs(after[1] - before[1] - d) < 2, f"{after[0]-before[0]:.0f} {after[1]-before[1]:.0f} want {d:.0f}")
    J("Q.reconcile()"); check("m14 the new spot is saved and survives the next update", abs(J("Q.N.get('s2').tx") - after[0]) < 2 and J("JSON.parse(localStorage.getItem('theater.space')).pos['s:sid2'].length") == 2)
    check("m15 Tidy up shows only then, and puts it back", J("!document.getElementById('sp-tidy').hidden") and (key("t"), abs(J("Q.N.get('s2').tx") - before[0]) < 2)[1])
    J("Q.fitAll(true)"); time.sleep(.2); x, y = J(CEN + "('s1')"); ptr("down", x, y); ptr("up", x, y)
    check("m16 a click opens the side panel for that node", J("!document.getElementById('sp-panel').hidden && document.getElementById('sp-panel-t').textContent") == "Session 1")
    key("Escape"); check("m17 Esc closes it", J("document.getElementById('sp-panel').hidden"))
    w0 = J("[Q.cam.x + (500 - innerWidth/2)/Q.cam.k, Q.cam.y]"); J("document.elementFromPoint(500,400).dispatchEvent(new WheelEvent('wheel',{bubbles:true,cancelable:true,deltaY:-400,clientX:500,clientY:400}))"); time.sleep(.8)
    w1 = J("[Q.cam.x + (500 - innerWidth/2)/Q.cam.k, Q.cam.k]"); check("m18 the wheel zooms at the pointer", abs(w1[0] - w0[0]) < 3 and w1[1] > 0, f"{w0[0]:.0f} {w1[0]:.0f}")
    key("/"); J("(q => { q.value = 'same'; q.dispatchEvent(new Event('input')); })(document.getElementById('sp-find-q'))")
    check("m19 Find also finds a file by name, in its folder", J("document.querySelector('#sp-find-list b').textContent") == "alpha"); J("document.getElementById('sp-find-q').dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))")
    check("m20 Enter goes there", J("Q.sel || ''").endswith("alpha") and J("document.getElementById('sp-find').hidden"))
    J("Q.select(null)"); key("h"); time.sleep(.2); c = J("getComputedStyle(document.getElementById('topbar')).display + getComputedStyle(document.getElementById('sp-dock')).display"); key("Escape")
    check("m21 Cinema hides every control and Esc brings them back", c == "nonenone" and J("getComputedStyle(document.getElementById('sp-dock')).display") == "grid", c)
    vis = "['sp-dock','sp-docko'].map(i => getComputedStyle(document.getElementById(i)).display !== 'none')"
    J("document.getElementById('sp-dockx').click()"); a = J(vis); sv = J("JSON.parse(localStorage.getItem('theater.space')).dock"); J("document.getElementById('sp-docko').click()"); b = J(vis); key("b"); c = J(vis); key("b"); d = J(vis)
    check("m25 Hide puts the timeline away and is remembered; the tab and B bring it back", [a, sv, b, c, d] == [[False, True], False, [True, False], [False, True], [True, False]], [a, sv, b, c, d])
    for w, hh in ((1100, 700), (2560, 1400)):
        cmd(cmd="viewport", w=w, h=hh); time.sleep(.5); J("Q.fitAll(true)"); time.sleep(.2)
        o = J("[document.documentElement.scrollWidth <= innerWidth, [...document.querySelectorAll('#sp-bar > *, #sp-dock > *')].every(e => e.getBoundingClientRect().right <= innerWidth + 1), hitTest().length]")
        check(f"m22 {w}x{hh}: nothing runs off the window", o == [True, True, 0], o)
    J("AT.setView('grid')"); time.sleep(.3); n = J("Q.N.get('s1').el.style.transform"); J("evt('1','a0',{place:plc('zeta')})"); time.sleep(.4)
    check("m23 in Grid the Space view rests, and the cards are there", J("!Q.N.has('p:c:\\\\p\\\\zeta') && getComputedStyle(document.getElementById('space')).display === 'none' && document.querySelectorAll('.card').length") == 5)
    J("AT.setView('space')"); check("m24 back in Space it catches up", wait("Q.N.size > 10", 3))
def part_time():
    J("""(() => { const n = Date.now(), M = 60000; Q.T.by.clear(); Q.T.first = n - 100*M;
      const put = (o, min, e) => { let b = Q.T.by.get(o); if (!b) Q.T.by.set(o, b = {ev:[], md:[]}); b.ev.push(Object.assign({o, kind:'tool', family:'terminal', label:'at '+min, ts:n-min*M}, e)); };
      Q.T.owners = {s1:{key:'1',sid:'sid1',title:'Session 1',start:1}, s2:{key:'2',sid:'sid2',title:'Session 2',start:2}, s9:{key:'9',sid:'sid9',title:'Closed one',start:0}, 'h9:z':{key:'9',sid:'sid9',hid:'z',title:'Old helper',end:n-60*M}};
      put('s9',90,{}); put('s9',70,{place:plc('old')}); put('h9:z',80,{}); put('h9:z',61,{}); put('s1',50,{place:plc('mid')}); put('s1',5,{place:plc('new')}); put('s2',3,{}); })()""")
    J("Q.scrub(Date.now() - 70*60000)"); time.sleep(.5)
    ids = J("[...Q.M.nodes.keys()].sort()"); check("t1 70 minutes back: only who was there then, even a closed session and its helper", ids == ["h9:z", "p:c:\\p\\old", "s9", "you"], ids)
    check("t2 nothing on the map is from after that moment", J("[...Q.M.nodes.values()].every(d => (!d.last || d.last <= Q.R.t) && (!d.act || d.act.ts <= Q.R.t))"))
    check("t3 the page says it is the past", J("document.getElementById('space').classList.contains('past') && /ago/.test(document.getElementById('sp-when').textContent)"), J("document.getElementById('sp-when').textContent"))
    J("evt('1', null, {label:'live while rewound'})"); time.sleep(.3)
    check("t4 live news while rewound does not leak into the past", J("Q.M.nodes.has('s1')") is False)
    J("Q.scrub(Date.now() - 49.9*60000)"); time.sleep(.4); check("t5 50 minutes back: Session 1 is working in its folder", J("Q.M.nodes.get('s1').state") == "working" and J("Q.M.nodes.has('p:c:\\\\p\\\\mid')"))
    a = J("Q.R.t"); J("Q.P.speed = 60; Q.playPause()"); time.sleep(1.5); b = J("Q.R.t")
    check("t6 Replay at 60x runs about a minute a second", b and 45000 < (b - a) < 150000, f"{(b-a)/1000:.0f}s in 1.5s")
    J("Q.P.speed = 300; Q.scrub(Date.now() - 60000); Q.playPause()"); check("t7 a replay that reaches now goes live by itself", wait("Q.R.t === null && !document.getElementById('space').classList.contains('past')", 5))
    check("t8 live again: the real sessions are back", wait("['s1','s2','s3','s4','s5'].every(k => Q.M.nodes.has(k))", 3))
    r = J("(() => { const b = document.getElementById('sp-lanes').getBoundingClientRect(); return [b.left + 176 + (b.width - 190) / 2, b.top + 20]; })()"); ptr("down", *r); ptr("up", *r); time.sleep(.2)
    check("t9 a click in the middle of the timeline goes one hour back (2 hours shown)", abs(J("(Date.now() - Q.R.t) / 60000") - 60) < 2, J("(Date.now() - Q.R.t) / 60000")); key("l")
    # the recorder itself
    import theater_tape
    tp = app.engine.tape; g = os.path.join(tmp, "Repo", ".git"); os.makedirs(g); tp.places.tmp = "?"; tp.places.cache.clear()
    theater_tape._SKIP, keep = ("\\windows\\",), theater_tape._SKIP
    e = tp.tag("Edit", {"file_path": os.path.join(tmp, "Repo", "src", "a.js")}, ""); check("t10 an edit is tagged with its file and its repo", e.get("act") == "edit" and e["place"]["name"] == "Repo" and e["file"].endswith("a.js"), e)
    c = tp.tag("Bash", {"command": 'cd "%s" && npm test' % os.path.join(tmp, "Repo").replace("\\", "/")}, ""); check("t11 a command is placed by the folder it runs in", c.get("place", {}).get("name") == "Repo", c)
    check("t12 a made-up path, a variable or junk is no place and no error", all(not tp.tag("Bash", {"command": q}, "").get("place") for q in ("cd C:/zz_nope/b && x", 'cat "$X/y"', "echo hi", "\0 C:/", "")))
    theater_tape._SKIP = keep; t = time.time() * 1000
    for o in ("s7", "h7:q", "s77"): tp.add_event(o, {"ts": t, "kind": "tool", "label": "x"}); tp.note_owner(o, key="7")
    tp.add_event("s77", {"ts": t - 9 * 3600e3, "kind": "tool", "label": "too old"}); tp.forget("s7", "h7:"); s = tp.snapshot()
    check("t13 /clear forgets that session and its helpers only; nothing older than 8 hours is kept", [x["o"] for x in s["events"]] == ["s77"] and list(s["owners"]) == ["s77"], s["events"])
def part_watch():
    """Trouble spotting and what each agent used."""
    J("""(() => { let n = 0; const M = 60000;
      window.act = (o, secAgo, e) => { const t = Date.now() - secAgo*1000; let b = Q.T.by.get(o); if (!b) Q.T.by.set(o, b = {ev:[], md:[]}); b.ev.push(Object.assign({o, kind:'tool', tool:'Bash', family:'terminal', label:'Do a thing', ts:t, c:'c'+(++n), k:'k'+n, end:t+500}, e)); };
      window.fresh = o => { Q.T.by.delete(o); delete Q.T.ends[o]; };
      window.tr = o => { Q.reconcile(); const d = Q.M.nodes.get(o), t = d && d.trouble; return t ? t.kind + t.n : null; }; })()""")
    o = "h1:a0"
    def case(name, js, want, own=o):
        J(f"fresh('{own}'); {js}"); got = J(f"tr('{own}')"); check(name, got == want, got)
    case("w1 two failures in a row: not yet", "[30,20,10].forEach((s,i) => act('h1:a0', s, i ? {x:'no'} : {}))", None)
    case("w2 three in a row: keeps failing", "[40,30,20,10].forEach((s,i) => act('h1:a0', s, i ? {x:'no such file'} : {}))", "fail3")
    check("w3 the node, the button and the cable show it", J("Q.N.get('h1:a0').el.classList.contains('trouble') && !Q.N.get('h1:a0').r.warn.hidden && document.getElementById('sp-trouble').textContent === ' may be stuck · 30sHelper a0' && Q.N.get('h1:a0').r.warnT.textContent === 'Keeps failing · 30s'"), J("document.getElementById('sp-trouble').textContent"))
    J("document.getElementById('sp-trouble').click()"); check("w4 a click goes there, and the panel says why in its own words", J("Q.sel") == o and J("document.querySelector('#sp-panel .p-clash .p-why').textContent") == "no such file")
    J("Q.director(true)"); time.sleep(.3); a = J("[Q.dir.target, document.getElementById('sp-caption').textContent.includes('Keeps failing')]"); J("Q.director(false); Q.select(null)")
    check("w5 the Director shows it", a == [o, True], a)
    J("act('h1:a0', 1, {})"); check("w6 one success and it is over", J("tr('h1:a0')") is None)
    case("w7 four failures spread over ten actions", "for (let i = 0; i < 10; i++) act('h1:a0', 60-i*5, i % 3 ? {} : {x:'no'})", "fail4")
    case("w8 the same call four times: going in circles", "for (let i = 0; i < 8; i++) act('h1:a0', 60-i*5, i % 2 ? {} : {k:'same'})", "loop4")
    case("w9 run, edit, run again is normal work", "for (let i = 0; i < 8; i++) act('h1:a0', 60-i*5, i % 2 ? {tool:'Edit', act:'edit', file:'C:/a.js'} : {k:'same'})", None)
    case("w10 waiting on purpose (no mark) is not a loop", "for (let i = 0; i < 8; i++) act('h1:a0', 60-i*5, {k:''})", None)
    case("w11 one command for 12 minutes: gone quiet", "act('h1:a0', 740, {}); act('h1:a0', 725, {end: undefined})", "quiet12")
    case("w12 a helper it started may take as long as it needs", "act('h1:a0', 725, {end: undefined, tool:'Agent'})", None)
    case("w13 silent for 11 minutes in the middle of its work", "act('h1:a0', 670, {})", "quiet11")
    case("w14 silent after it finished its turn: fine", "act('h1:a0', 670, {}); Q.T.ends['h1:a0'] = [Date.now() - 660000]", None)
    case("w14b failures from a job it already finished do not count", "[2400,2390,2380].forEach(s => act('h1:a0', s, {x:'no'})); Q.T.ends['h1:a0'] = [Date.now() - 2300000]; act('h1:a0', 20, {x:'no'})", None)
    case("w15 an idle session is never in trouble", "[40,30,20].forEach(s => act('s5', s, {x:'no'}))", None, "s5")
    case("w16 a finished helper is never in trouble", "[40,30,20].forEach(s => act('h3:c0', s, {x:'no'}))", None, "h3:c0")
    J("fresh('h1:a0'); evt('1','a0',{c:'L1',k:'L1'}); say({type:'result',key:'1',sessionId:'sid1',helperId:'a0',data:{c:'L1',end:Date.now(),x:'boom'}})")
    check("w17 a live result lands on its own action", J("(e => e.x + !!e.end)(Q.T.by.get('h1:a0').ev.find(e => e.c === 'L1'))") == "boomtrue")
    J("fresh('h1:a0'); [1800,1790,1780].forEach(s => act('h1:a0', s, {x:'then'})); act('h1:a0', 1700, {}); Q.T.owners['h1:a0'] = {key:'1',sid:'sid1',hid:'a0',title:'Helper a0'}; Q.T.owners.s1 = {key:'1',sid:'sid1',title:'Session 1'}; Q.scrub(Date.now() - 1770e3)"); time.sleep(.4)
    check("w18 a rewind shows the trouble as it was", J("tr('h1:a0')") == "fail3"); J("Q.scrub(Date.now() - 1690e3)"); time.sleep(.3)
    check("w19 and later that it got over it", J("tr('h1:a0')") is None); J("Q.goLive()")
    # the clocks
    J("""(() => { const n = Date.now(), m = 60e3; for (const o of ['s1','h1:a0','h1:a1']) fresh(o); hlp('3','c1',{finished:true, active:false, lastActivity:n-5*m});
      Q.T.runs = new Map([['s1',[n-300*m, n-90.2*m]], ['h1:a0',[n-72.5*m]], ['h3:c1',[n-45*m]]]); act('h1:a0', 190, {end: undefined}); Q.reconcile(); })()""")
    v = J("['s1','h1:a0','h1:a1','h3:c1'].map(i => (r => [r.clock.hidden ? '' : r.clockT.textContent, r.sub.textContent])(Q.N.get(i).r))")
    check("w32 the box says how long: the job, this step, what a finished one took; no clock when not known", v[0][0] == "1h 30m" and v[1] == ["1h 12m", "this step 3m · Sonnet"] and v[2][0] == "" and v[3][1].startswith("took 40m"), v)
    check("w33 a helper's box says whose helper it is", J("Q.N.get('h1:a0').r.tag.textContent") == "Sub-Agent · Session 1", J("Q.N.get('h1:a0').r.tag.textContent"))
    J("evt('1', null, {kind:'prompt', tool:'', family:'prompt', label:'Now do this'}); say({type:'used',key:'2',sessionId:'sid2',data:{p:null, run:Date.now()-20.5*60000}})"); time.sleep(.4)
    v = J("['s1','s2'].map(i => Q.N.get(i).r.clockT.textContent)"); check("w34 a new message from you starts the clock again at once; the server's word moves it too", v[0].endswith("s") and v[1] == "20m", v)
    J("ses('4', {status:'waiting', busy:false, needs:{kind:'question', text:'Red?', since:Date.now()-7.5*60000}})"); time.sleep(.3); v = J("Q.N.get('s4').r.clockT.textContent"); check("w35 one that needs you says how long it has been waiting", v == "waiting 7m", v); J("ses('4')")
    J("fresh('h1:a1'); Q.T.runs.set('h1:a1',[Date.now()-20*60000]); act('h1:a1', 740, {}); act('h1:a1', 725, {end: undefined}); Q.reconcile(); Q.select('h1:a1')"); time.sleep(.2)
    v = J("[Q.N.get('h1:a1').r.warnT.textContent, document.querySelector('#sp-panel .p-clash').textContent]"); check("w36 a stuck one says since when, on the box and in the panel", v[0] == "Gone quiet · 12m" and "going on for 12m, since" in v[1], v)
    J("[40,30,20].forEach(s => act('h2:b0', s, {x:'no'})); Q.reconcile()"); v = J("document.getElementById('sp-trouble').textContent"); check("w37 with two stuck, the button gives the longest", v == " may be stuck · up to 12m2 agents", v); J("Q.select(null); ['h1:a0','h1:a1','h2:b0'].forEach(fresh); Q.reconcile()")
    over = J("[...document.querySelectorAll('.sn-helper:not(.over)')].filter(e => e.scrollHeight > e.clientHeight + 1).length"); check("w38 everything fits in the box", over == 0, over)
    # money
    J("""(() => { const n = Date.now(), H = 3600e3; Q.T.used.clear();
      Q.T.used.set('s1', [[n-9*H, 5], [n-H, 6]]); Q.T.used.set('h1:a0', [[n-2*H, 10], [n-60e3, 40]]); Q.T.used.set('h1:gone', [[n-3*H, 4]]); Q.T.used.set('s2', [[n-H, 2]]); Q.reconcile(); })()""")
    v = J("(d => [d.used, d.all, d.lately])(Q.M.nodes.get('s1'))"); check("w20 a session counts its helpers, gone ones too; the last 8 hours leave out older use", v == [6, 50, 45], v)
    w = J("['h1:a0','s1','s2','h1:a1'].map(i => +Q.M.links.find(l => l.b === i).w.toFixed(1))"); check("w21 the more it used, the thicker the cable", w[1] > w[0] > w[2] > w[3] == 2, w)
    check("w22 each helper shows its own number", J("Q.N.get('h1:a0').r.cost.textContent + Q.N.get('h1:a1').r.cost.textContent") == "$40.00")
    J("Q.select('you')"); check("w23 You: a list of who used the most, biggest first", J("[...document.querySelectorAll('#sp-panel .pu')].slice(0,2).map(e => e.querySelector('span').textContent + e.querySelector('b').textContent)") == ["Helper a0$40.00", "Session 2$2.00"], J("document.querySelector('#sp-panel .p-used').textContent"))
    J("ses('1', {usage:{costUsd:60, percent:10}})"); time.sleep(.3); J("Q.select('s1')"); check("w24 a session: where it went, with the part no agent can be named for", "Not tied to one agent$10.00" in J("document.querySelector('#sp-panel .p-used').textContent"), J("document.querySelector('#sp-panel .p-used').textContent"))
    J("say({type:'used',key:'1',sessionId:'sid1',helperId:'a0',data:{p:[Date.now(), 41.5]}})"); check("w25 a live number moves it", wait("Q.N.get('h1:a0').r.cost.textContent === '$41.50'", 3)); J("Q.select(null)")
    # the recorder and the meter themselves
    import theater_cost as tc
    tp = app.engine.tape; t = time.time() * 1000
    s1 = tp.sign("Bash", {"command": "npm test"}); check("w26 the same call gets the same mark, waiting gets none", s1 and s1 == tp.sign("Bash", {"command": "npm test"}) != tp.sign("Bash", {"command": "npm run x"}) and not tp.sign("Bash", {"command": "sleep 5; cat x"}))
    def res(err): tp.add_event("s8", {"ts": t, "kind": "tool", "c": "q"}); return tp.result("s8", "q", t + 1, err)
    check("w27 the reason is the useful line", res("Exit code 1\nstarting\nTypeError: x is not a function\n  at a.js")["x"] == "TypeError: x is not a function" and res("<tool_use_error>File does not exist.</tool_use_error>")["x"] == "File does not exist.")
    check("w28 a call you stopped is not a failure", "x" not in res("[Request interrupted by user for tool use]") and "x" not in res("The user doesn't want to proceed with this tool use.") and "x" not in res(None))
    M1 = 1000000; c = lambda m, **k: round(tc.cost_of(m, k) or -1, 4)
    check("w29 prices: opus 5.6, sonnet 5.6, haiku 5.5 short and long, a model not on the list", [c("claude-opus-5-6", output_tokens=M1, cache_read_input_tokens=M1), c("claude-sonnet-5-6", cache_creation_input_tokens=M1, cache_creation={"ephemeral_1h_input_tokens": M1}), c("claude-haiku-5-5", input_tokens=90000), c("claude-haiku-5-5", input_tokens=200000), c("other-9", input_tokens=5), tc.price_of("claude-opus-5-20270101")] == [20.2, 4.0, .009, .1, -1, (5, 25, .5)])
    tr = os.path.join(tmp, "x.jsonl"); sub = os.path.join(tmp, "x", "subagents"); os.makedirs(os.path.join(sub, "model-calls"))
    line = lambda i, out, at: json.dumps({"type": "assistant", "timestamp": at, "message": {"id": i, "model": "claude-opus-5-6", "usage": {"output_tokens": out}}}) + "\n"
    open(tr, "w").write(line("a", 50000, "2026-12-23T10:00:00Z") * 3 + line("b", 50000, "2026-12-23T10:05:00Z")); open(os.path.join(sub, "agent-z.jsonl"), "w").write(line("c", 100000, "2026-12-23T10:09:00Z"))
    open(os.path.join(sub, "model-calls", "calls.jsonl.record"), "w").write(json.dumps({"uuid": "1", "attachment": {"sent": {"model": "claude-opus-5-6", "from": {"runs": [{"agentId": "z"}, {"agentId": "model-calls"}]}}}}) + "\n" + json.dumps({"uuid": "2", "parentUuid": "1", "timestamp": "2026-12-23T10:08:00Z", "attachment": {"came": {"usage": {"output_tokens": 50000}}}}) + "\n")
    led = tc.Ledger(core.parse_ts); g = led.sweep([(5, tr)]); tot = {k: round(v[-1][1], 3) for k, v in g.items()}
    check("w30 a reply written on three lines counts once; a memory squeeze goes to its helper", tot == {"s5": 2.0, "h5:z": 3.0} and [round(p[1], 2) for p in g["h5:z"]] == [1.0, 3.0], g)
    open(tr, "a").write(line("d", 50000, "2026-12-23T10:20:00Z")[:-20]); half = led.sweep([(5, tr)]); open(tr, "a").write(line("d", 50000, "2026-12-23T10:20:00Z")[-20:]); g = led.sweep([(5, tr)])
    check("w31 a half-written line waits; nothing is counted twice", half == {} and round(g["s5"][-1][1], 3) == 3.0, (half, g))
    U = lambda at, text, **k: json.dumps({"type": "user", "timestamp": at, "message": {"content": text}, **k}).replace('"type": "user"', '"type":"user"') + "\n"
    end = lambda at: json.dumps({"type": "assistant", "timestamp": at, "message": {"id": at, "model": "claude-opus-5-6", "stop_reason": "end_turn", "usage": {"output_tokens": 1}}}) + "\n"
    D = "2026-12-23T%s:00Z"; t2 = os.path.join(tmp, "y.jsonl"); s2 = os.path.join(tmp, "y", "subagents"); os.makedirs(s2)
    open(t2, "w").write(U(D % "10:00", "Go", origin={"kind": "human"}) + end(D % "10:01") + U(D % "10:30", "<task-notification>", origin={"kind": "task-notification"}) + U(D % "10:40", "long ago", isCompactSummary=True) + U(D % "10:50", "[Image: x]", isMeta=True) + U(D % "11:00", "And this"))
    co = {"isMeta": True, "origin": {"kind": "coordinator"}}
    open(os.path.join(s2, "agent-q.jsonl"), "w").write(U(D % "10:00", "Job one") + end(D % "10:05") + U(D % "10:06", "Also", **co) + end(D % "10:10") + U(D % "10:40", "note", isMeta=True, origin={"kind": "task-notification"}) + end(D % "10:41") + U(D % "11:00", "Job two", **co))
    led = tc.Ledger(core.parse_ts); led.sweep([(6, t2)]); hm = lambda l: [time.strftime("%H:%M", time.gmtime(x / 1000)) for x in l]
    check("w39 the clock starts at your message or a helper's new job, never at a note or a memory squeeze", [hm(led.runs["s6"]), hm(led.runs["h6:q"])] == [["10:00", "11:00"], ["10:00", "11:00"]], {k: hm(v) for k, v in led.runs.items()})
def part_wall():
    """The picture wall: who made what, in time order; stacks; rewind; and the file that keeps it over a restart."""
    from urllib.parse import quote
    from PIL import Image
    d = os.path.join(tmp, "art"); os.makedirs(d); eng = app.engine
    def pic(name, w=300, h=200):
        p = os.path.join(d, name); Image.new("RGB", (w, h), (90, 60, 160)).save(p); eng.register(p); return p
    J("window.pic = (o, path, ago, e) => { const t = Date.now() - ago*1000; let b = Q.T.by.get(o); if (!b) Q.T.by.set(o, b = {ev:[], md:[]}); b.md.push(Object.assign({o, id:'p'+Math.random(), kind:'image', role:'made', tool:'Bash', src:'tool', name:path.split('\\\\').pop(), path, dir:path.slice(0, path.lastIndexOf('\\\\')), url:'/file?p='+encodeURIComponent(path), size:1, mtime:t, ts:t, state:'ready'}, e)); b.md.sort((x, y) => x.ts - y.ts); }")
    put = lambda o, p, ago, **e: J(f"pic({json.dumps(o)}, {json.dumps(p)}, {ago}, {json.dumps(e)})")
    for i, n in enumerate(["sketch.png", "lines.png", "final.png"]): put("h1:a0", pic(n, 300 + i * 100), 900 - i * 300)
    put("s2", pic("wide.png", 900, 200), 700); put("s2", pic("tall.png", 100, 400), 600)
    put("s2", pic("page.png"), 500, src="result"); put("s2", pic("old.png"), 400, role="seen", mtime=1000); put("s1", os.path.join(d, "missing.png"), 300)
    for i in range(8): put("h2:b0", pic(f"walk{i:03}.png"), 200 - i, g="G1", gn=8)
    J("Q.T.owners['h1:a0'] = {key:'1',sid:'sid1',hid:'a0',title:'Helper a0'}; Q.T.owners['h2:b0'] = {key:'2',sid:'sid2',hid:'b0',title:'Helper b0'}; document.querySelector('#sp-layout [data-l=wall]').click()")
    check("p1 the button opens the wall: only makers and pictures", J("[...Q.M.nodes.values()].every(d => d.type === 'maker' || d.type === 'pic') && document.querySelector('#sp-layout [data-l=wall]').getAttribute('aria-pressed') === 'true'"))
    line = lambda o: J(f"[...Q.M.nodes.values()].filter(d => d.type === 'pic' && d.o === '{o}').map(d => d.title)")
    check("p2 a helper's pictures hang on its own line, oldest first", line("h1:a0") == ["sketch.png", "lines.png", "final.png"], line("h1:a0"))
    check("p3 page screenshots and old files somebody looked at stay off", line("s2") == ["wide.png", "tall.png"], line("s2"))
    check("p4 a picture that will not load comes down, and its empty line with it", wait("!Q.M.nodes.has('w:s1')"))
    check("p5 the frames of an animation are one stack with the count", len(line("h2:b0")) == 1 and line("h2:b0") == ["art"] and J("[...document.querySelectorAll('.wp em')].map(e => e.textContent)") == ["8 frames"])
    check("p6 every picture loads and takes its own shape", wait("document.querySelectorAll('.wp img.in').length === 6 && (n => n('wide') > 2.5 * n('tall'))(s => [...Q.N.values()].find(n => n.d.title === s + '.png').w)"), J("[...Q.N.values()].map(n => [n.d.title, n.w])"))
    time.sleep(.5); bad = J("hitTest()"); check("p7 nothing hangs on top of something else", bad == [], bad)
    out = J("[...document.querySelectorAll('.sn:not(.gone)')].filter(e => { const r = e.getBoundingClientRect(); return r.left < 0 || r.right > innerWidth || r.top < 54 || r.bottom > document.getElementById('sp-dock').getBoundingClientRect().top + 8; }).length"); check("p8 all of it is on screen, above the timeline", out == 0, out)
    J("Q.scrub(Date.now() - 750e3)"); time.sleep(.3)
    v = J("[[...Q.M.nodes.values()].filter(d => !d.later).map(d => d.title).sort(), Q.M.nodes.get('w:h1:a0').count, [...Q.N.values()].filter(n => n.d.later).every(n => getComputedStyle(n.el).visibility === 'hidden')]")
    check("p9 a rewind shows only what was made by then", v == [["Helper a0", "sketch.png"], "1 picture", True], v)
    p0 = J("[...Q.N.values()].map(n => [n.d.id, n.tx, n.ty])"); J("Q.goLive()"); time.sleep(.3); check("p10 and nothing moves when the rest comes back", p0 == J("[...Q.N.values()].map(n => [n.d.id, n.tx, n.ty])"))
    def tap(id):
        x, y = J(f"(r => [r.left + r.width / 2, r.top + r.height / 2])(Q.N.get({json.dumps(id)}).el.getBoundingClientRect())"); ptr("down", x, y); ptr("up", x, y)
    tap("i:f:" + os.path.join(d, "lines.png").lower()); check("p11 a click opens the picture with the rest of its line", J("[document.getElementById('lb-name').textContent, document.querySelectorAll('#lb-strip .thumb').length, document.getElementById('lightbox').hidden]") == ["lines.png", 3, False]); J("document.getElementById('lb-close').click()")
    tap("i:g:G1"); check("p12 a click on a stack opens all its frames in order", J("[document.getElementById('lb-name').textContent, document.querySelectorAll('#lb-strip .thumb').length]") == ["walk000.png", 8]); J("document.getElementById('lb-close').click()")
    p = pic("new.png"); J(f"say({{type:'media', key:'1', sessionId:'sid1', helperId:'a0', data:{{id:'n1', kind:'image', role:'made', tool:'Bash', src:'tool', name:'new.png', path:{json.dumps(p)}, url:'/file?p='+encodeURIComponent({json.dumps(p)}), size:1, mtime:Date.now(), ts:Date.now(), state:'ready'}}}})")
    check("p13 a new picture hangs itself at the end, lit up", wait("(l => l.length === 4 && l[3].title === 'new.png' && l[3].fresh)([...Q.M.nodes.values()].filter(d => d.type === 'pic' && d.o === 'h1:a0'))", 3))
    for i in range(40): put("h3:c0", pic(f"x{i}y.png"), 1000 - i)
    J("Q.T.owners['h3:c0'] = {key:'3',sid:'sid3',hid:'c0',title:'Helper c0'}; Q.reconcile()")
    v = J("(l => [l.length, l[0].title, l[1].more, l[l.length-1].title])([...Q.M.nodes.values()].filter(d => d.type === 'pic' && d.o === 'h3:c0'))"); check("p14 a very long line keeps its first picture and the newest, with the rest folded", v == [24, "x0y.png", 17, "x39y.png"], v)
    J("Q.T.by.delete('h3:c0'); Q.reconcile(); Q.director(true)"); time.sleep(.3); a = J("[!!Q.dir.target, document.getElementById('sp-caption').classList.contains('on')]"); J("Q.director(false)"); check("p15 the Director walks the wall with a caption", a == [True, True], a)
    J("ses('4', {status:'waiting', busy:false, needs:{kind:'permission', text:'Say yes', since:Date.now()}}); AgentSpace.jump('4')"); check("p16 'needs you' takes you back to the map", J("[Q.P.layout, Q.sel]") == ["flow", "s4"]); time.sleep(.6)
    key("w"); on = J("Q.P.layout"); J("Q.T.by.forEach(b => b.md.length = 0); Q.reconcile()"); check("p17 W opens the wall; an empty one says so", on == "wall" and J("!document.getElementById('sp-empty').hidden")); key("w"); check("p18 and W goes back to the map", J("Q.P.layout") == "flow" and wait("Q.N.has('you')"))
    # the recorder
    import theater_tape as tt
    t = time.time() * 1000; mk = lambda n, ts, **k: {"id": "m1", "kind": "image", "state": "ready", "name": n, "path": os.path.join(d, n), "dir": d, "key": n + str(ts), "ts": ts, "src": "watch", **k}
    tp = tt.Tape(core.to_native, core.CD_RE); [tp.add_media("s1", mk(f"f{i:04}.png", t + i)) for i in range(923)]; tp.add_media("s1", mk("f0001.png", t + 60000)); tp.add_media("s1", mk("poster.png", t))
    n = len(tp.media); gs = {x[1].get("g") for x in tp.media}; idx = [int(x[1]["name"][1:5]) for x in tp.media if x[1].get("g") and x[1]["ts"] < t + 5000]
    check("p19 923 frames take the room of about 100, spread evenly; a later burst is a new stack", n < 130 and len(gs) == 3 and len({b - a for a, b in zip(idx, idx[1:])}) == 1 and max(x[1].get("gn", 0) for x in tp.media) > 900, (n, len(gs), idx[:4]))
    f = os.path.join(tmp, "w", "wall.json"); tp = tt.Tape(core.to_native, core.CD_RE); tp.note_owner("s5", key="5", sid="aaaa1111x", title="Old"); tp.note_owner("h5:q", key="5", sid="aaaa1111x", hid="q", title="Kid")
    tp.add_media("s5", mk("final.png", t)); tp.add_media("h5:q", mk("tall.png", t)); tp.add_media("s5", mk("nofile.png", t)); tp.add_media("s5", mk("wide.png", t - 9 * 3600e3)); tp.save(f)
    a = tt.Tape(core.to_native, core.CD_RE); got = a.load(f, {"s5": "aaaa1111x"}); a.add_media("s5", mk("final.png", t))
    check("p20 after a restart the pictures are back once, on the same agent; deleted and too old ones are not", len(got) == 2 and [x[0] for x in a.media] == ["s5", "h5:q"] or [x[0] for x in a.media] == ["h5:q", "s5"], [x[0] for x in a.media])
    b = tt.Tape(core.to_native, core.CD_RE); b.load(f, {"s5": "bbbb"}); s = b.snapshot(); check("p21 if that window now holds another conversation, they keep their own name", sorted(m["o"] for m in s["media"]) == ["h5~aaaa1111:q", "s5~aaaa1111"] and s["owners"]["s5~aaaa1111"]["title"] == "Old", list(s["owners"]))
    open(f, "w").write("{half"); check("p22 a broken file is only an empty wall", tt.Tape(core.to_native, core.CD_RE).load(f, {}) == [])
def part_hand():
    import theater_handoff as th
    def L(kind, text, sec, stop=None, **k):
        m = {"role": kind, "id": k.pop("mid", None), "content": [{"type": "text", "text": text}]}
        if kind == "assistant": m["stop_reason"] = stop
        ts = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() - 1000 + sec))
        return json.dumps({"type": kind, "message": m, "timestamp": ts, **k}, separators=(",", ":")) + "\n"
    f = os.path.join(tmp, "a0.jsonl"); sf = os.path.join(tmp, "s1.jsonl"); one = os.path.join(tmp, "a1.jsonl")
    open(f, "w", encoding="utf-8").write(L("user", "<system-reminder>secret note</system-reminder>\nPaint the <b>door</b> **red**", 0) + L("assistant", "Looking first", 10, "tool_use") + L("user", "summary of before", 20, isCompactSummary=True)
        + L("user", "hidden", 25, isMeta=True) + L("assistant", "# Done\n\nThe door is `red`.", 100, "end_turn", mid="m1") + L("assistant", "- Two coats", 101, "end_turn", mid="m1") + L("user", "<task-notification>x</task-notification>", 150)
        + L("user", "Now the window", 200) + L("assistant", "Window done. " + "Long line. " * 200, 300, "end_turn", mid="m2") + '{"type":"user","mess')
    open(sf, "w", encoding="utf-8").write("".join(L("user", f"ask {i}", i * 2) + L("assistant", f"answer {i}", i * 2 + 1, "end_turn", mid=f"q{i}") for i in range(30)))
    open(one, "w", encoding="utf-8").write(L("user", "Sweep the floor", 500) + L("assistant", "Sweeping", 510, "tool_use"))
    d = th.read(f, core.parse_ts); t = d["turns"]
    check("h1 orders and reports are read, notes and summaries are not", [x["ask"] for x in t] == ["Paint the <b>door</b> **red**", "Now the window"] and t[0]["say"] == "# Done\n\nThe door is `red`.\n\n- Two coats" and t[1]["say"].startswith("Window done"), t[0])
    q = th.read(sf, core.parse_ts); check("h2 a long talk keeps its first and newest", (len(q["turns"]), q["left"], q["turns"][0]["ask"], q["turns"][-1]["say"]) == (20, 10, "ask 0", "answer 29"), q["left"])
    check("h3 only agents on the map can be read", [app.engine.handoff(x) for x in ("", "h1:../../x", "s99", "h99:abc")] == [None] * 4)
    pd = os.path.join(tmp, "proj", "SID", "subagents"); os.makedirs(pd); s = core.Session(77); s.session_id, s.transcript = "SID", os.path.join(tmp, "proj", "SID.jsonl")
    import shutil; shutil.copy(sf, s.transcript); shutil.copy(one, os.path.join(pd, "agent-zz9.jsonl"))
    with app.engine.lock: app.engine.sessions[77] = s; got = [app.engine.handoff(x) for x in ("s77", "h77:zz9", "h77:nope")]; app.engine.sessions.pop(77)
    check("h3b the real paths are found: a session, and a finished helper", got[0]["left"] == 10 and got[1]["turns"][0]["ask"] == "Sweep the floor" and got[2] is None)
    app.engine._handoff_path = {"h1:a0": f, "s1": sf, "h1:a1": one}.get
    J("Q.setLayout('flow'); Q.fitAll(true)"); time.sleep(1.2)
    MID = "((a, b) => { const c = Q.curve(Q.N.get(a), Q.N.get(b)), r = document.getElementById('space').getBoundingClientRect(); for (const u of [.5,.4,.3,.6,.25,.7,.2,.15]) { const p = Q.on(c, u), x = (p[0]-Q.cam.x)*Q.cam.k + r.width/2 + r.left, y = (p[1]-Q.cam.y)*Q.cam.k + r.height/2 + r.top; if (Q.cableAt(x, y) === a+'>'+b && !document.elementFromPoint(x, y).closest('.sn,.sp-ui')) return [x, y]; } return null; })"
    p = J(MID + "('s1','h1:a0')"); check("h4 a cable can be found under the pointer", bool(p), p)
    x, y = p; J(f"document.elementFromPoint({x},{y}).dispatchEvent(new PointerEvent('pointermove',{{bubbles:true,pointerId:1,clientX:{x},clientY:{y}}}))"); check("h5 the pointer turns into a hand on it", J("getComputedStyle(document.getElementById('space')).cursor") == "pointer")
    ptr("down", x, y); ptr("up", x, y); ok = wait("document.querySelectorAll('#sp-panel .ho').length === 4")
    txt = J("[...document.querySelectorAll('#sp-panel .ho')].map(e => e.innerText)") or []
    check("h6 a click shows the orders and the reports, newest on top", ok and J("Q.cable") == "s1>h1:a0" and "Now the window" in txt[0] and "Window done" in txt[1] and "door" in txt[2] and "Two coats" in txt[3], txt)
    check("h7 text is shown as text, with bold and code", J("[document.querySelectorAll('#sp-panel .ho-t b').length, document.querySelector('#sp-panel .ho-t b').textContent, document.querySelector('#sp-panel .ho-t code').textContent]") == [1, "red", "red"] and "<b>door</b>" in txt[2])
    a = J("document.querySelector('.ho-t.cut').clientHeight"); J("document.querySelector('.ho-more').click()"); b = J("document.querySelector('.ho.back .ho-t').clientHeight"); check("h8 a long one is folded and opens", b > a, [a, b])
    if os.environ.get("SHOTS"): J("document.querySelector('.ho-more').click()"); time.sleep(.6); cmd(cmd="shot", path=os.path.join(os.environ["SHOTS"], "hand.png"))
    J("evt('1', null, {ts: Date.now() - 995e3}); evt('1', 'a0', {ts: Date.now() - 990e3}); evt('1', 'a0', {ts: Date.now() - 860e3})"); J("Q.scrub(Date.now() - 850e3)"); time.sleep(.5); past = J("[...document.querySelectorAll('#sp-panel .ho')].map(e => e.innerText)"); J("Q.goLive()"); time.sleep(.3)
    check("h9 a rewind shows only what was said by then", len(past) == 2 and "door" in past[0] and "Two coats" in past[1], past)
    key("Escape"); check("h10 Esc closes it", J("[document.getElementById('sp-panel').hidden, Q.cable]") == [True, None])
    J("Q.pickCable('s1>h1:a1')"); check("h11 one still at work says so", wait("document.getElementById('sp-panel').innerText.includes('It is still working')"))
    J("Q.pickCable('you>s1')"); check("h12 your own cable shows what you asked and what it answered", wait("document.getElementById('sp-panel').innerText.includes('answer 29')") and J("document.getElementById('sp-panel').innerText.includes('10 older messages')"))
    J("Q.pickCable('s2>h2:b0')"); check("h13 an agent with no log gets a plain sentence", wait("document.getElementById('sp-panel').innerText.includes('Nothing written down')"))
    J("Q.select('h1:a0'); [...document.querySelectorAll('.p-acts button')].find(b => b.textContent === 'Read the handoff').click()"); check("h14 the side panel has a button for it too", wait("Q.cable === 's1>h1:a0' && document.querySelectorAll('#sp-panel .ho').length === 4"))
    J("Q.select(null)"); pl = J("(l => { const c = Q.curve(Q.N.get(l.a), Q.N.get(l.b)); const p = Q.on(c, .5), r = document.getElementById('space').getBoundingClientRect(); const g = Q.cableAt((p[0]-Q.cam.x)*Q.cam.k + r.width/2 + r.left, (p[1]-Q.cam.y)*Q.cam.k + r.height/2 + r.top); return !g || !g.includes('p:'); })(Q.M.links.find(l => l.kind === 'place'))"); check("h15 a folder cable has nothing to open", pl)
try:
    if part in ("hand", "both"): part_hand()
    if part in ("map", "both"): part_map()
    if part in ("time", "both"): part_time()
    if part in ("watch", "both"): part_watch()
    if part in ("wall", "both"): part_wall()
    ms = J("(() => { const t = performance.now(); let n = 0; for (const a of Q.M.links) for (let i = 0; i < 20; i++) { Q.curve(Q.N.get(a.a), Q.N.get(a.b)); n++; } const q = performance.now(); Q.reconcile(); return (performance.now() - q).toFixed(1); })()")
    check("z1 one full update of the map is quick", float(ms) < 40, ms + " ms")
    errs = J("window.__theaterErrors"); check("z2 no script errors", errs == [], errs)
finally:
    try: br.stdin.write('{"cmd":"quit"}\n'); br.stdin.flush(); br.wait(10)
    except Exception: br.kill()
    app.stop()
    import shutil; shutil.rmtree(tmp, ignore_errors=True)
print(f"{sum(RES)}/{len(RES)} passed", flush=True); os._exit(0 if all(RES) else 1)
