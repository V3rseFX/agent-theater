# -*- coding: utf-8 -*-
"""Creates icon.ico (needs PIL; skipped when PIL is missing) and the Desktop shortcut
'Agent Theater.lnk' that starts pythonw theater.pyw from this folder.

  python make_shortcut.py
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ICON = os.path.join(HERE, "icon.ico")
LNK = os.path.join(os.path.expanduser("~"), "Desktop", "Agent Theater.lnk")


def make_icon(path: str) -> bool:
    try:
        from PIL import Image, ImageDraw, ImageFilter
    except ImportError:
        print("PIL not available: skipping icon.ico")
        return False
    S = 1024
    amber = (240, 179, 90)
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))

    # dark rounded tile with a faint vertical gradient
    tile = Image.new("RGBA", (S, S), (10, 10, 13, 255))
    g = ImageDraw.Draw(tile)
    for y in range(S):
        t = y / S
        g.line([(0, y), (S, y)], fill=(int(10 + 10 * t), int(10 + 9 * t), int(13 + 16 * t), 255))
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([24, 24, S - 24, S - 24], radius=210, fill=255)

    # spotlight cone from the top
    cone = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    cd = ImageDraw.Draw(cone)
    cd.polygon([(430, 70), (594, 70), (900, 880), (124, 880)], fill=(240, 179, 90, 70))
    cone = cone.filter(ImageFilter.GaussianBlur(34))

    # stage glow at the bottom
    glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    for i in range(46):
        k = i / 46
        gd.ellipse([140 + 170 * k, 760 + 60 * k, S - 140 - 170 * k, 960 - 60 * k], fill=(240, 179, 90, int(5 + 7 * k)))
    glow = glow.filter(ImageFilter.GaussianBlur(10))

    tile = Image.alpha_composite(tile, cone)
    tile = Image.alpha_composite(tile, glow)

    # play triangle with a soft halo
    halo = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(halo).polygon([(400, 330), (400, 694), (726, 512)], fill=(240, 179, 90, 200))
    halo = halo.filter(ImageFilter.GaussianBlur(40))
    tile = Image.alpha_composite(tile, halo)
    ImageDraw.Draw(tile).polygon([(404, 340), (404, 684), (712, 512)], fill=(250, 248, 242, 255))

    # thin amber frame
    fr = ImageDraw.Draw(tile)
    fr.rounded_rectangle([24, 24, S - 24, S - 24], radius=210, outline=amber + (170,), width=10)

    img.paste(tile, (0, 0), mask)
    sizes = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (24, 24), (16, 16)]
    img.resize((256, 256), Image.LANCZOS).save(path, format="ICO", sizes=sizes)
    print("wrote", path)
    return True


def make_shortcut(has_icon: bool) -> None:
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.isfile(pythonw):
        pythonw = sys.executable
    target = os.path.join(HERE, "theater.pyw")
    ps = (
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut('%s'); "
        "$s.TargetPath = '%s'; $s.Arguments = '\"%s\"'; $s.WorkingDirectory = '%s'; "
        "$s.Description = 'Agent Theater: every open Claude Code session and the media its agents touch, live'; "
        "%s$s.Save()"
    ) % (LNK.replace("'", "''"), pythonw.replace("'", "''"), target.replace("'", "''"), HERE.replace("'", "''"),
         ("$s.IconLocation = '%s,0'; " % ICON.replace("'", "''")) if has_icon else "")
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True)
    if r.returncode != 0:
        print("shortcut failed:", r.stderr.strip())
        sys.exit(1)
    print("wrote", LNK, "->", pythonw, target)


if __name__ == "__main__":
    ok = make_icon(ICON)
    make_shortcut(ok and os.path.isfile(ICON))
