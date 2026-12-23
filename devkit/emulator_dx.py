# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
"""genesisctl emulator apps | run | play | diag: the everyday loop.

Everything here talks to the local QEMU guest only; nothing can reach a vehicle.
"""
from __future__ import print_function

import json
import os
import shutil
import subprocess
import tarfile
import time

from .errors import DevkitError, EXIT_GENERIC, EXIT_USAGE
from . import emulator_test as et, sdk
from .paths import KIT


def app_list():
    out = []
    for app_id, path in sorted(et.profile_paths().items()):
        p = et.load_profile(path)
        out.append({"id": app_id, "title": p["title"], "runnable": p["runnable"], "reason": p["reason"],
                    "gl": p["gl"], "builds": bool(build_command(p, "", "")), "profile": os.path.relpath(path, et.WS)})
    return out


def build_command(prof, build, asset_root):
    """The shell command that builds this app: [qemu] build, or its own Makefile."""
    if prof["build_cmd"]:
        return et.resolve(prof["build_cmd"], prof, build, asset_root)
    here = os.path.dirname(os.path.abspath(prof["path"]))
    if os.path.isfile(os.path.join(here, "Makefile")):
        return "make -C %s KIT=%s" % (et.q(here), et.q(os.path.join(KIT, "hu")))
    return None


def build(prof, build_dir, asset_root):
    cmd = build_command(prof, build_dir, asset_root)
    if not cmd:
        raise DevkitError("emulator_run", "no build recipe for %s" % prof["id"],
                          hint="pass --build DIR with its files, or add 'build =' to [qemu] in %s" % prof["path"],
                          exit_code=EXIT_USAGE)
    os.makedirs(build_dir, exist_ok=True)
    t0 = time.time()
    # An app's own Makefile compiles with the SDK; a profile's build line brings its own tools.
    env = dict(os.environ, **(sdk.build_env() if not prof["build_cmd"] else {}))
    r = subprocess.run(["sh", "-ec", cmd], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if r.returncode:
        raise DevkitError("emulator_build", "the build of %s failed:\n%s" % (prof["id"], r.stdout[-3000:]),
                          exit_code=EXIT_GENERIC)
    return round(time.time() - t0, 2)


def run_app(eng, sdir, args, asset_root):
    """Build, install and (re)start one app, then wait for its window."""
    path = et.profile_paths([args.app])
    prof = et.load_profile(list(path.values())[0])
    out = {"app": prof["id"], "build_s": None}
    build_dir = args.build
    if not build_dir:
        build_dir = os.path.join(sdir, "build", prof["id"])
        if not args.no_build:
            out["build_s"] = build(prof, build_dir, asset_root)
    if prof["gl"] == "soft" and args.gl_scale > 1:
        prof["env"] = (prof["env"] + " OPENDH_EGL_SCALE=%d" % args.gl_scale).strip()
    try:
        pairs = et.stage_pairs(prof, build_dir, asset_root)
    except LookupError as err:
        raise DevkitError("emulator_run", str(err), hint="pass --build DIR", exit_code=EXIT_USAGE)
    g = et.Guest(eng, sdir, asset_root, profile=args.profile)
    try:
        t0 = time.time()
        if prof["gl"] == "soft":
            from . import emulator
            emulator._gles_ensure(g.shell(), 60)
        res = g.push(pairs)
        g.run("mkdir -p %s; chmod 1777 %s; chown -R meego:meego /home/meego/opendh 2>/dev/null; %s"
              % (et.TEST_DIR, et.TEST_DIR, prof["pre"] or "true"))
        out["files"] = [{"file": f["file"], "sha256": f["sha256"]} for f in res["files"]]
        out["deploy_s"] = round(time.time() - t0, 2)
        app = et.App(g, prof)
        t0 = time.time()
        g.run("rm -f %s" % app.log)
        app.launch()
        w, _ = app.wait_window()
        out["window_s"] = round(time.time() - t0, 2)
        out["ok"], out["pid"], out["guest_log"] = bool(w), app.pid(), app.log
        out["log"] = app.tail(12)
        if w and args.screenshot:
            time.sleep(1)
            out["screenshot"] = g.screenshot(os.path.abspath(args.screenshot))
    finally:
        g.close()
    return out


def parse_sequence(text):
    """[(line number, verb, args)] from an input sequence file."""
    need = {"key": (1, 99), "tap": (2, 2), "drag": (4, 4), "wait": (1, 1), "window": (1, 9), "gone": (1, 9),
            "shot": (1, 1), "inject": (1, 2), "sh": (1, 99)}
    steps = []
    for n, line in enumerate(text.splitlines(), 1):
        words = line.split("#", 1)[0].split()
        if not words:
            continue
        lo, hi = need.get(words[0], (None, None))
        if lo is None:
            raise DevkitError("usage", "line %d: unknown step %r (have %s)" % (n, words[0], ", ".join(sorted(need))),
                              exit_code=EXIT_USAGE)
        if not lo <= len(words) - 1 <= hi:
            raise DevkitError("usage", "line %d: wrong number of arguments for %s" % (n, words[0]),
                              exit_code=EXIT_USAGE)
        if words[0] in ("tap", "drag", "wait"):
            try:
                [float(w) for w in words[1:]]
            except ValueError:
                raise DevkitError("usage", "line %d: %s needs numbers" % (n, words[0]), exit_code=EXIT_USAGE)
        steps.append((n, words[0], words[1:]))
    return steps


def play(eng, sdir, args, asset_root, emit):
    """Run an input sequence; stops at the first step that fails."""
    steps = parse_sequence(open(args.file).read())
    shots = os.path.abspath(args.shots or os.path.join(sdir, "shots"))
    g = et.Guest(eng, sdir, asset_root, profile=args.profile)
    out = {"ok": True, "steps": [], "shots": []}
    try:
        for n, verb, a in steps:
            ok, note = True, ""
            if verb == "key":
                g.key(*a)
            elif verb == "tap":
                g.tap(int(a[0]), int(a[1]))
            elif verb == "drag":
                g._quiet(eng.run.cmd_tap, et._ns(g, x=int(a[0]), y=int(a[1]), to_x=int(a[2]), to_y=int(a[3]),
                                                 hold=0.3))
            elif verb == "wait":
                time.sleep(float(a[0]))
            elif verb in ("window", "gone"):
                name = " ".join(a)

                def there():
                    w = g.window(name)
                    return bool(w and w["viewable"]) == (verb == "window")
                v, dt = g.wait(there, 15, step=0.2)
                ok, note = bool(v), "%.1f s" % dt
            elif verb == "shot":
                os.makedirs(shots, exist_ok=True)
                note = g.screenshot(os.path.join(shots, a[0] + ".png"))
                out["shots"].append(note)
            elif verb == "inject":
                from . import emulator
                note = emulator.inject(sdir, *a)
                ok = note.startswith("ok")
            elif verb == "sh":
                rc, text = g.run(" ".join(a))
                ok, note = rc == 0, text.strip()[-200:]
            out["steps"].append({"line": n, "step": " ".join([verb] + a), "ok": ok, "note": note})
            emit("%3d %s %s%s" % (n, "ok  " if ok else "FAIL", " ".join([verb] + a), "  " + note if note else ""))
            if not ok:
                out["ok"] = False
                break
    finally:
        g.close()
    return out


def _commit():
    if not os.path.exists(os.path.join(et.WS, ".git")):
        return None
    return subprocess.run(["git", "-C", et.WS, "rev-parse", "HEAD"], stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True).stdout.strip() or None


def _scrub(work):
    """Take this computer's host name and home directory out of the collected text files."""
    words = [(os.path.expanduser("~").encode(), b"~"), (os.uname().nodename.encode(), b"HOST")]
    for name in os.listdir(work):
        p = os.path.join(work, name)
        if name.endswith(".png"):
            continue
        with open(p, "rb") as f:
            data = f.read()
        for word, new in words:
            if len(word) > 3 and word != b"localhost":
                data = data.replace(word, new)
        with open(p, "wb") as f:
            f.write(data)


def diag(eng, sdir, args, asset_root):
    """One .tar.gz with the state of the VM, the stubs, the guest logs and the screen.

    Holds text logs and one screenshot; no disk image, no firmware file.
    """
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = os.path.abspath(args.output or os.path.join(sdir, "diag", "emulator-%s.tar.gz" % stamp))
    work = os.path.join(sdir, "diag", stamp)
    os.makedirs(work, exist_ok=True)
    for name in sorted(os.listdir(sdir)):
        p = os.path.join(sdir, name)
        if os.path.isfile(p) and name.endswith((".log", ".jsonl", ".json", ".stderr")):
            with open(p, "rb") as f:
                f.seek(max(0, os.path.getsize(p) - 400000))
                open(os.path.join(work, name), "wb").write(f.read())
    running = bool(eng.run.running_pid(sdir))
    if running:
        g = et.Guest(eng, sdir, asset_root, profile=args.profile)
        try:
            jobs = {
                "guest-uish.log": "tail -n 400 /log_data/log/log.log",
                "guest-messages.log": "tail -n 400 /log_data/log/messages",
                "guest-dmesg.log": "dmesg | tail -n 400",
                "guest-ps.txt": "ps axww -o pid,ppid,stat,etime,rss,comm,args",
                "guest-windows.txt": "%s xwininfo -root -tree" % et.X_EXPORT,
                "guest-input.txt": "cat /proc/bus/input/devices",
                "guest-memory.txt": "cat /proc/meminfo; df -h",
                "guest-app-logs.txt": "tail -n 100 %s/*.log /tmp/*.log 2>/dev/null" % et.TEST_DIR,
            }
            for name, cmd in jobs.items():
                try:
                    text = g.out(cmd, timeout=30)
                except Exception as err:
                    text = "could not collect: %r\n" % err
                open(os.path.join(work, name), "w").write(text)
            try:
                g.screenshot(os.path.join(work, "screen.png"))
            except Exception as err:
                open(os.path.join(work, "screen.error"), "w").write(repr(err))
        finally:
            g.close()
    u = os.uname()          # no host name, user name or path: people attach this to reports
    json.dump({"running": running, "commit": _commit(), "host": "%s %s %s" % (u.sysname, u.release, u.machine),
               "label": "QEMU / SIMULATED"}, open(os.path.join(work, "about.json"), "w"), indent=1)
    _scrub(work)
    files = sorted(os.listdir(work))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with tarfile.open(out, "w:gz") as t:
        t.add(work, arcname="emulator-" + stamp)
    shutil.rmtree(work)
    return {"ok": True, "path": out, "running": running, "files": files, "kb": os.path.getsize(out) // 1024}
