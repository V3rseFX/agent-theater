# -*- coding: utf-8 -*-
"""Headless check of the enlarged viewer (developer tool, not part of the app).

One fake session that made three pictures: a tiny sprite, a tall page capture and a huge render.
Opens the viewer from the stage and checks fit, 1:1, drag, wheel zoom at the pointer, the map,
the strip, stepping, Width mode on the tall page, End, sharp upscale of the sprite, and closing.
Saves a few screenshots of the headless page to the folder given as the first argument.
"""
import json
import os
import sys
import tempfile
import time

from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ui_check as U  # noqa: E402

SHOTS = sys.argv[1] if len(sys.argv) > 1 else os.path.join(tempfile.gettempdir(), "viewer-shots")


def big_png(path, w, h, seed):
    im = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(im)
    for y in range(0, h, 40):
        t = y / h
        d.rectangle([0, y, w, y + 40], fill=(int(40 + 180 * t), int(90 + seed * 30) % 255, int(200 - 150 * t)))
    for x in range(0, w, 250):
        d.line([x, 0, x, h], fill=(255, 255, 255), width=3)
    for y in range(0, h, 250):
        d.line([0, y, w, y], fill=(255, 255, 255), width=3)
    d.rectangle([0, 0, 300, 300], fill=(255, 40, 40))              # top-left marker
    d.rectangle([w - 300, h - 300, w, h], fill=(40, 255, 80))      # bottom-right marker
    im.save(path)


ST = """(() => { const v = document.getElementById('lb-view').getBoundingClientRect(), img = document.querySelector('#lb-view img');
  const r = img ? img.getBoundingClientRect() : null;
  return { open: !document.getElementById('lightbox').hidden, nat: img ? [img.naturalWidth, img.naturalHeight] : null,
    view: [v.left, v.top, v.right, v.bottom], img: r ? [r.left, r.top, r.right, r.bottom] : null,
    pct: document.getElementById('lb-pct').textContent, map: !document.getElementById('lb-map').hidden,
    strip: document.querySelectorAll('#lb-strip .thumb').length, on: [...document.querySelectorAll('#lb-strip .thumb')].findIndex(b => b.classList.contains('on')),
    prev: !document.getElementById('lb-prev').hidden, meta: document.getElementById('lb-meta').textContent, name: document.getElementById('lb-name').textContent,
    px: img ? img.parentNode.classList.contains('px') : null, mode: document.getElementById('lb-cmpbar').hidden ? (document.getElementById('lb-flipbar').hidden ? 'one' : 'flip') : 'compare', zoomOn: [...document.querySelectorAll('#lb-zoom button.on')].map(b => b.dataset.z),
    errors: window.__theaterErrors };
})()"""


def inside(s, tol=1.0):
    v, r = s["view"], s["img"]
    return r[0] >= v[0] - tol and r[1] >= v[1] - tol and r[2] <= v[2] + tol and r[3] <= v[3] + tol


def covers(s, tol=1.0):
    v, r = s["view"], s["img"]
    return r[0] <= v[0] + tol and r[1] <= v[1] + tol and r[2] >= v[2] - tol and r[3] >= v[3] - tol


def px_at(path, x, y):
    with Image.open(path) as im:
        return im.convert("RGB").getpixel((int(round(x)), int(round(y))))


WHITE = lambda c: min(c) > 200
GREY = lambda c: abs(c[0] - 60) < 14 and abs(c[1] - 60) < 14 and abs(c[2] - 70) < 14
DARK = lambda c: max(c) < 30
SQ = lambda k: (60 + 90 * k, 150)   # centre of the square in pose_(k+1), picture pixels


def compare_and_flip(bridge, J, wait, key, card):
    pose = lambda n: f"(() => {{ const i = document.querySelector('#lb-view img'); return !!i && i.naturalWidth === 400 && document.getElementById('lb-name').textContent === 'pose_{n}.png'; }})()"
    # screen point of a picture pixel, in frame k (0 = the first frame; side by side has two)
    at = lambda px, py, k=0: J(f"""(() => {{ const f = document.querySelectorAll('#lb-view .lb-frame')[{k}].getBoundingClientRect();
        return [f.left + {px} / 400 * f.width, f.top + {py} / 300 * f.height]; }})()""")
    shot = lambda name: (bridge.shot(os.path.join(SHOTS, name)), os.path.join(SHOTS, name))[1]
    bridge.viewport(1600, 900)
    J(f"{card}.querySelectorAll('.strip .thumb')[0].dispatchEvent(new MouseEvent('dblclick', {{bubbles: true}}))")
    wait(pose(1))
    key("+")
    pct1 = J("document.getElementById('lb-pct').textContent")
    key("ArrowRight"); wait(pose(2)); time.sleep(0.2)
    pct2 = J("document.getElementById('lb-pct').textContent")
    U.check("V18 stepping to a picture of the same size keeps the zoom (to flip between versions at a detail)", pct1 == pct2 and pct1 not in ("200%", ""), f"{pct1} -> {pct2}")
    key("f")
    # ---- compare
    key("c"); time.sleep(0.4)
    s = J(ST)
    ab = J("[...document.querySelectorAll('#lb-strip .thumb')].map(b => b.dataset.ab || '')")
    labs = J("[...document.querySelectorAll('#lb-view .lb-lab')].map(l => l.textContent)")
    U.check("V19 C opens Compare: AFTER = this picture, BEFORE = the one before it, marked in the strip, labels shown",
            s["mode"] == "compare" and ab[:2] == ["BEFORE", "AFTER"] and len(labs) == 2 and "pose_1" in labs[0] and "pose_2" in labs[1], f"mode={s['mode']} ab={ab} labs={labs}")
    U.check("V20 Wipe is the default and its line is in the middle", J("!document.getElementById('lb-wipe').hidden && document.querySelector('#lb-cmpbar [data-how=wipe]').classList.contains('on')"))
    # at the middle line: the left half is BEFORE (pose_1), the right half AFTER (pose_2). Both squares sit in the left half.
    p0, p1 = at(*SQ(0)), at(*SQ(1))
    img = shot("5-compare-wipe.png")
    U.check("V21 wipe in the middle: BEFORE's square shows, AFTER's square (left of the line) is hidden", WHITE(px_at(img, *p0)) and GREY(px_at(img, *p1)), f"{px_at(img, *p0)} {px_at(img, *p1)}")
    J("""(() => { const w = document.getElementById('lb-wipe'), r = w.getBoundingClientRect(), y = r.top + 40;
        w.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true, pointerId: 21, button: 0, clientX: r.left + 13, clientY: y}));
        w.dispatchEvent(new PointerEvent('pointermove', {bubbles: true, pointerId: 21, clientX: -5000, clientY: y}));
        w.dispatchEvent(new PointerEvent('pointerup', {bubbles: true, pointerId: 21, clientX: -5000, clientY: y})); })()""")
    img = shot("6-compare-wipe-left.png")
    U.check("V22 dragging the line all the way left shows only AFTER", GREY(px_at(img, *p0)) and WHITE(px_at(img, *p1)) and J(ST)["open"], f"{px_at(img, *p0)} {px_at(img, *p1)}")
    J("document.querySelector('#lb-cmpbar [data-how=side]').click()"); time.sleep(0.3)
    a0, b1 = at(*SQ(0), 0), at(*SQ(1), 1)
    img = shot("7-compare-side.png")
    panes = J("document.querySelectorAll('#lb-view .lb-pane').length")
    U.check("V23 Side by side: two panes, BEFORE's square in the left one, AFTER's in the right one", panes == 2 and WHITE(px_at(img, *a0)) and WHITE(px_at(img, *b1)) and a0[0] < 800 < b1[0], f"panes={panes} {a0} {b1}")
    J("""(() => { const v = document.getElementById('lb-view'), r = v.getBoundingClientRect();
        v.dispatchEvent(new WheelEvent('wheel', {bubbles: true, cancelable: true, deltaY: -400, clientX: r.left + 100, clientY: r.top + 200})); })()""")
    fr = J("[...document.querySelectorAll('#lb-view .lb-frame')].map(f => f.style.transform)")
    U.check("V24 side by side zooms both together", len(fr) == 2 and fr[0] == fr[1] and "scale(" in fr[0], f"{fr}")
    key("f")
    J("document.querySelector('#lb-cmpbar [data-how=diff]').click()"); time.sleep(0.3)
    p0, p1, bg = at(*SQ(0)), at(*SQ(1)), at(350, 40)
    img = shot("8-compare-diff.png")
    U.check("V25 Diff: the unchanged background goes black, both changed squares light up", DARK(px_at(img, *bg)) and WHITE(px_at(img, *p0)) and WHITE(px_at(img, *p1)), f"bg={px_at(img, *bg)} {px_at(img, *p0)} {px_at(img, *p1)}")
    key("ArrowRight"); wait(pose(3)); time.sleep(0.3)
    ab = J("[...document.querySelectorAll('#lb-strip .thumb')].map(b => b.dataset.ab || '')")
    U.check("V26 Right arrow in Compare: AFTER moves on and BEFORE follows (pose_2 vs pose_3)", ab[:3] == ["", "BEFORE", "AFTER"], f"{ab[:4]}")
    J("document.querySelectorAll('#lb-strip .thumb')[0].dispatchEvent(new MouseEvent('contextmenu', {bubbles: true, cancelable: true}))"); time.sleep(0.3)
    ab = J("[...document.querySelectorAll('#lb-strip .thumb')].map(b => b.dataset.ab || '')")
    U.check("V27 right-click a thumbnail picks it as BEFORE", ab[:3] == ["BEFORE", "", "AFTER"], f"{ab[:4]}")
    key("ArrowRight"); wait(pose(4)); time.sleep(0.3)
    ab = J("[...document.querySelectorAll('#lb-strip .thumb')].map(b => b.dataset.ab || '')")
    U.check("V28 a picked BEFORE stays put while AFTER steps", ab[:4] == ["BEFORE", "", "", "AFTER"], f"{ab[:4]}")
    J("document.getElementById('lb-cmp-swap').click()"); wait(pose(1)); time.sleep(0.3)
    ab = J("[...document.querySelectorAll('#lb-strip .thumb')].map(b => b.dataset.ab || '')")
    U.check("V29 Swap trades BEFORE and AFTER", ab[:4] == ["AFTER", "", "", "BEFORE"], f"{ab[:4]}")
    key("c"); time.sleep(0.3)
    s = J(ST)
    U.check("V30 C again leaves Compare (one picture, no labels, no marks)", s["mode"] == "one" and J("document.querySelectorAll('#lb-view .lb-lab').length === 0 && document.getElementById('lb-wipe').hidden && ![...document.querySelectorAll('#lb-strip .thumb')].some(b => b.dataset.ab)"), f"mode={s['mode']}")
    # ---- flipbook
    key("p"); time.sleep(0.2)
    names = set()
    t0 = time.time()
    while time.time() - t0 < 2.4:
        names.add(J("document.getElementById('lb-name').textContent")); time.sleep(0.07)
    s = J(ST)
    U.check("V31 P plays the flipbook: it moves through the pictures by itself", s["mode"] == "flip" and len(names) >= 4, f"mode={s['mode']} seen={sorted(names)}")
    U.check("V32 the flipbook shows a frame counter and speed", J("/^Frame \\d+ \\/ 7$/.test(document.getElementById('lb-flip-n').textContent) && /fps$/.test(document.getElementById('lb-flip-fps').textContent)"),
            J("document.getElementById('lb-flip-n').textContent + ' | ' + document.getElementById('lb-flip-fps').textContent"))
    key("p"); time.sleep(0.4)
    n1 = J("document.getElementById('lb-name').textContent"); time.sleep(0.8)
    n2 = J("document.getElementById('lb-name').textContent")
    U.check("V33 P pauses it", n1 == n2 and J("document.getElementById('lb-flip-play').textContent.includes('Play')"), f"{n1} / {n2}")
    f0 = J("document.getElementById('lb-flip-fps').textContent")
    key("]")
    f1 = J("document.getElementById('lb-flip-fps').textContent")
    key("["); key("[")
    f2 = J("document.getElementById('lb-flip-fps').textContent")
    U.check("V34 ] and [ change the speed", f0 != f1 and f2 != f0 and int(f1.split()[0]) > int(f0.split()[0]) > int(f2.split()[0]), f"{f0} {f1} {f2}")
    key("]")
    J("document.querySelectorAll('#lb-strip .thumb')[1].click()"); wait(pose(2))
    key("o"); time.sleep(0.4)
    on_ = J("(() => { const o = document.querySelector('#lb-view .lb-onion'); return o ? decodeURIComponent(o.src) : ''; })()")
    U.check("V35 onion skin lays the frame before on top, faint", "pose_1.png" in on_ and J("getComputedStyle(document.querySelector('#lb-view .lb-onion')).opacity") in ("0.32",), f"{on_[-30:]}")
    shot("9-flipbook-onion.png")
    key("o")
    key("ArrowRight"); wait(pose(3))
    U.check("V36 arrows step one frame at a time in the flipbook", J("document.getElementById('lb-flip-n').textContent") == "Frame 3 / 7")
    key("p"); key("p")   # play, then leave? no: P toggles play while in the flipbook; use the x button to leave
    J("document.getElementById('lb-flip-x').click()"); time.sleep(0.3)
    n1 = J("document.getElementById('lb-name').textContent"); time.sleep(0.7)
    U.check("V37 leaving the flipbook stops playback", J(ST)["mode"] == "one" and n1 == J("document.getElementById('lb-name').textContent"))
    key("Escape")
    wait("document.getElementById('lightbox').hidden")
    J(f"{card}.querySelector('.flipbtn').click()")
    ok = wait("!document.getElementById('lightbox').hidden && !document.getElementById('lb-flipbar').hidden")
    n1 = J("document.getElementById('lb-name').textContent"); time.sleep(0.9)
    U.check("V38 the card's FLIPBOOK button opens the viewer already playing", ok and n1 != J("document.getElementById('lb-name').textContent"),
            f"{n1} " + str(J("(() => { const t = window.__theater; return {playing: t.FL.playing, busy: t.FL.busy, mode: t.LB.mode, i: t.LB.i, n: t.LB.list.length, kinds: t.LB.list.map(x => x.kind + ':' + x.state)}; })()")))
    key("Escape")
    U.check("V39 Esc closes it and playback stops", wait("document.getElementById('lightbox').hidden"))


def main():
    tmp = tempfile.mkdtemp(prefix="agent-theater-viewer-")
    home = os.path.join(tmp, "claude")
    os.makedirs(os.path.join(home, "sessions"), exist_ok=True)
    os.makedirs(SHOTS, exist_ok=True)
    kids, bridge, app = [], None, None
    try:
        a = U.Sess(home, tmp, "viewer-session", "busy", "Viewer test"); kids.append(a)
        sprite = os.path.join(a.cwd, "sprite.png"); tall = os.path.join(a.cwd, "page_capture.png"); huge = os.path.join(a.cwd, "huge_render.png")
        Image.new("RGB", (48, 48), (230, 60, 200)).save(sprite)
        frames = []
        for k in range(4):   # four versions of one 400x300 picture: a white square that moves right
            fp = os.path.join(a.cwd, f"pose_{k + 1}.png")
            im = Image.new("RGB", (400, 300), (60, 60, 70))
            ImageDraw.Draw(im).rectangle([30 + 90 * k, 120, 89 + 90 * k, 179], fill=(255, 255, 255))
            im.save(fp); frames.append(fp)
        big_png(tall, 1400, 9000, 1)
        big_png(huge, 6000, 3500, 2)
        a.prompt("make pictures")
        for i, p in enumerate((*frames, sprite, tall, huge)):
            os.utime(p, None)
            a.tool(f"w{i}", "Write", {"file_path": p, "content": "x"})
            time.sleep(1.1)
        a.title_line()

        cfg = U.core.load_config(None, {"claude_home": home, "port": 0})
        cfg.update(cache_dir=os.path.join(tmp, "cache"), extra_watch_dirs=[])
        app = U.srv.TheaterServer(cfg).start()
        bridge = U.Bridge(f"http://127.0.0.1:{app.port}/", 9361)
        if not bridge.ready.wait(40):
            print("FATAL: bridge not ready"); return 2
        bridge.viewport(1600, 900)
        J = bridge.ev
        card = "[...document.querySelectorAll('.card')].find(c => c.querySelector('.name').textContent === 'Viewer test')"

        def wait(expr, timeout=12):
            t0 = time.time()
            while time.time() - t0 < timeout:
                if J(expr):
                    return True
                time.sleep(0.25)
            return False

        U.check("V0 the card shows all seven pictures and a Flipbook button", wait(f"(() => {{ const c = {card}; return c && c.querySelectorAll('.strip .thumb').length === 7 && !c.querySelector('.flipbtn').hidden; }})()", 20))
        J(f"{card}.querySelector('.strip').scrollIntoView({{block: 'center'}})"); time.sleep(1.0); bridge.shot(os.path.join(SHOTS, "0-card.png"))
        J(f"{card}.querySelector('.stage').dispatchEvent(new MouseEvent('dblclick', {{bubbles: true}}))")
        wait("(() => { const i = document.querySelector('#lb-view img'); return i && i.style.visibility === '' && i.naturalWidth > 0; })()")
        time.sleep(0.4)
        s = J(ST)
        U.check("V1 a 6000x3500 picture opens fitted: all of it on screen", s["open"] and s["nat"] == [6000, 3500] and inside(s), f"view={s['view']} img={s['img']} pct={s['pct']}")
        U.check("V2 strip lists the session's 7 pictures, the newest marked; side buttons shown; meta has position and size",
                s["strip"] == 7 and s["on"] == 6 and s["prev"] and "7 / 7" in s["meta"] and "6000 × 3500" in s["meta"], f"{s['strip']} on={s['on']} meta={s['meta']!r}")
        U.check("V3 fit mode: no map, Fit button lit", not s["map"] and s["zoomOn"] == ["fit"], f"map={s['map']} on={s['zoomOn']}")
        bridge.shot(os.path.join(SHOTS, "1-huge-fit.png"))

        key = lambda k: J(f"window.dispatchEvent(new KeyboardEvent('keydown', {{key: {json.dumps(k)}, bubbles: true}}))")
        key("1")
        s = J(ST)
        U.check("V4 '1' shows real size: 100%, picture larger than the window, map shown", s["pct"] == "100%" and covers(s) and s["map"], f"pct={s['pct']} img={s['img']} map={s['map']}")
        before = s["img"]
        J("""(() => { const v = document.getElementById('lb-view'), r = v.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
          const o = (t, dx, dy) => v.dispatchEvent(new PointerEvent(t, {bubbles: true, pointerId: 7, button: 0, buttons: 1, clientX: x + dx, clientY: y + dy}));
          o('pointerdown', 0, 0); for (let k = 1; k <= 10; k++) o('pointermove', -50 * k, -30 * k); o('pointerup', -500, -300); })()""")
        s = J(ST)
        moved = [round(s["img"][0] - before[0]), round(s["img"][1] - before[1])]
        U.check("V5 dragging moves the picture with the pointer and the viewer stays open", s["open"] and moved == [-500, -300] and covers(s), f"moved={moved}")
        J("""(() => { const v = document.getElementById('lb-view'); v.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true, pointerId: 8, button: 0, clientX: 300, clientY: 300}));
          v.dispatchEvent(new PointerEvent('pointermove', {bubbles: true, pointerId: 8, clientX: 300 + 99999, clientY: 300 + 99999}));
          v.dispatchEvent(new PointerEvent('pointerup', {bubbles: true, pointerId: 8, clientX: 99999, clientY: 99999})); })()""")
        s = J(ST)
        U.check("V6 dragging past the edge stops at the picture's corner (no empty gap)", covers(s) and abs(s["img"][0] - s["view"][0]) < 1.5 and abs(s["img"][1] - s["view"][1]) < 1.5, f"img={s['img']} view={s['view']}")
        bridge.shot(os.path.join(SHOTS, "2-huge-1to1-topleft.png"))
        # wheel zoom keeps the point under the pointer
        pt = J("""(() => { const v = document.getElementById('lb-view').getBoundingClientRect(), img = document.querySelector('#lb-view img').getBoundingClientRect();
          const cx = v.left + v.width * .6, cy = v.top + v.height * .4, sc = img.width / 6000;
          return { cx, cy, ix: (cx - img.left) / sc, iy: (cy - img.top) / sc }; })()""")
        J(f"document.getElementById('lb-view').dispatchEvent(new WheelEvent('wheel', {{bubbles: true, cancelable: true, deltaY: -300, clientX: {pt['cx']}, clientY: {pt['cy']}}}))")
        after = J(f"""(() => {{ const img = document.querySelector('#lb-view img').getBoundingClientRect(), sc = img.width / 6000;
          return {{ ix: ({pt['cx']} - img.left) / sc, iy: ({pt['cy']} - img.top) / sc, sc }}; }})()""")
        U.check("V7 wheel zooms in around the pointer (same picture point stays under it)",
                after["sc"] > 1.3 and abs(after["ix"] - pt["ix"]) < 2 and abs(after["iy"] - pt["iy"]) < 2, f"before=({pt['ix']:.1f},{pt['iy']:.1f}) after=({after['ix']:.1f},{after['iy']:.1f}) scale={after['sc']:.2f}")
        key("f")
        s = J(ST)
        U.check("V8 'f' fits it again", inside(s) and s["zoomOn"] == ["fit"] and not s["map"], f"img={s['img']}")
        # step to the tall page capture
        key("ArrowLeft")
        wait("(() => { const i = document.querySelector('#lb-view img'); return i && i.naturalWidth === 1400 && i.style.visibility === ''; })()")
        s = J(ST)
        U.check("V9 Left arrow steps to the previous picture (the 1400x9000 page), fitted on screen", s["nat"] == [1400, 9000] and inside(s) and s["on"] == 5 and "6 / 7" in s["meta"], f"nat={s['nat']} img={s['img']} meta={s['meta']!r}")
        key("w")
        s = J(ST)
        vw = s["view"][2] - s["view"][0]
        U.check("V10 'w' fills the width from the top, map shown", abs((s["img"][2] - s["img"][0]) - min(vw, 1400)) < 1.5 and abs(s["img"][1] - s["view"][1]) < 1.5 and s["map"], f"img={s['img']} view={s['view']}")
        bridge.shot(os.path.join(SHOTS, "3-tall-width-top.png"))
        key("End")
        s = J(ST)
        U.check("V11 End goes to the bottom of the page", abs(s["img"][3] - s["view"][3]) < 1.5, f"img bottom={s['img'][3]} view bottom={s['view'][3]}")
        # map click jumps
        J("""(() => { const m = document.getElementById('lb-map'), r = m.getBoundingClientRect();
          m.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true, pointerId: 9, button: 0, clientX: r.left + r.width / 2, clientY: r.top + 2}));
          m.dispatchEvent(new PointerEvent('pointerup', {bubbles: true, pointerId: 9, clientX: r.left + r.width / 2, clientY: r.top + 2})); })()""")
        s = J(ST)
        U.check("V12 clicking the top of the map jumps to the top", abs(s["img"][1] - s["view"][1]) < 1.5 and s["open"], f"img top={s['img'][1]}")
        # the sprite
        J("document.getElementById('lb-prev').click()")
        wait("(() => { const i = document.querySelector('#lb-view img'); return i && i.naturalWidth === 48 && i.style.visibility === ''; })()")
        s = J(ST)
        side = s["img"][2] - s["img"][0]
        U.check("V13 a 48px sprite is enlarged by whole steps, sharp (pixelated), and fits", s["nat"] == [48, 48] and side >= 96 and abs(side / 48 - round(side / 48)) < 0.01 and s["px"] and inside(s), f"side={side} px={s['px']} pct={s['pct']}")
        bridge.shot(os.path.join(SHOTS, "4-sprite.png"))
        J("document.querySelectorAll('#lb-strip .thumb')[6].click()")
        wait("(() => { const i = document.querySelector('#lb-view img'); return i && i.naturalWidth === 6000; })()")
        s = J(ST)
        U.check("V14 clicking a strip thumbnail opens that picture", s["nat"] == [6000, 3500] and s["on"] == 6, f"nat={s['nat']}")
        bridge.viewport(1100, 700)
        time.sleep(0.6)
        s = J(ST)
        U.check("V15 after the window shrinks the picture is re-fitted", inside(s), f"img={s['img']} view={s['view']}")
        J("""(() => { const v = document.getElementById('lb-view'), r = v.getBoundingClientRect();
          v.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true, pointerId: 10, button: 0, clientX: r.left + 4, clientY: r.top + 4}));
          v.dispatchEvent(new PointerEvent('pointerup', {bubbles: true, pointerId: 10, clientX: r.left + 4, clientY: r.top + 4})); })()""")
        s = J(ST)
        U.check("V16 a plain click on the dark area closes the viewer", not s["open"])
        compare_and_flip(bridge, J, wait, key, card)
        s = J(ST)
        U.check("V40 no JS errors", s["errors"] == [], f"{s['errors']}")
    finally:
        if bridge:
            bridge.quit()
        if app:
            try:
                app.stop()
            except Exception:
                pass
        for k in kids:
            try:
                k.child.kill()
            except Exception:
                pass
    print("-" * 60)
    print(f"{sum(U.RES)}/{len(U.RES)} viewer checks passed")
    return 0 if all(U.RES) else 1


if __name__ == "__main__":
    sys.exit(main())
