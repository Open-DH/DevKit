# SPDX-License-Identifier: MIT-0
"""Public suite interface v1. Select tabs by their visible marker and page content."""
import configparser
from pathlib import Path
import shlex
import time

NAME = "navigation"
INTERFACE = 1
TABS = [(240, 230), (640, 230), (1040, 230)]
MARKER_Y = 276
BODY = (55, 305, 1160, 305)
BACK = (1150, 140)


def selected(frame):
    w, h, pixels = frame
    active = []
    for i, (x, _) in enumerate(TABS):
        start = (MARKER_Y * w + x - 12) * 3
        if pixels[start:start + 72] == bytes.fromhex("eb8203") * 24:
            active.append(i)
    return active


def run(ctx):
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read(Path(__file__).resolve().parents[1] / "conformance.ini")
    ident, title = cfg["app"]["id"], cfg["app"]["window"]
    exe = "/home/meego/opendh/apps/{0}/{0}".format(ident)
    ctx.push([(str(Path(ctx.build_dir) / ident), exe, 0o755)])
    ctx.ensure_home()
    launch = "cd %s && DISPLAY=:0 XAUTHORITY=/home/meego/.Xauthority %s" % (
        shlex.quote(str(Path(exe).parent)), shlex.quote(exe))
    ctx.run("setsid su meego -c %s </dev/null >/dev/null 2>&1 & true" % shlex.quote(launch))
    if not ctx.check("window mapped", bool(ctx.wait(lambda: ctx.window(title), 20)[0])):
        return
    seen = {}
    for index, action, page in [(0, None, 0), (1, "cw", 1), (2, "cw", 2), (3, "ccw", 1),
                                (4, TABS[0], 0), (5, TABS[2], 2), (6, TABS[1], 1)]:
        if isinstance(action, tuple):
            ctx.tap(*action)
        elif action:
            ctx.key(action)

        def rendered():
            frame = ctx.frame()
            if selected(frame) != [page]:
                return None
            digest = ctx.digest(frame, BODY)
            if page in seen:
                return digest if digest == seen[page] else None
            return digest if digest not in seen.values() else None

        digest, _ = ctx.wait(rendered, 4)
        time.sleep(.2)
        stable = rendered()
        ctx.screenshot("%02d-page-%d" % (index, page))
        if not ctx.check("%s selects page %d and its content" % (action or "launch", page),
                         bool(digest and stable == digest), {"digest": stable, "prior": dict(seen)}):
            return
        seen[page] = digest
    ctx.tap(*BACK)
    ctx.check("Back dismisses the app", bool(ctx.wait(lambda: not ctx.window(title), 4)[0]))
