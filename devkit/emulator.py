# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
"""``genesisctl emulator``: the QEMU virtual Genesis DH head unit (local only).

Every command here acts on a QEMU guest on this machine, through Unix sockets
in its state directory (serial shell, QMP, monitor, transfer disk). None of
them opens a TCP socket or looks for a real head unit: when the emulator is not
running a command fails with ``emulator_not_running``; it never falls back.

The engine is qemu/ (prepare.py, run.py, guestshell.py).
"""

import argparse
import contextlib
import importlib.util
import io
import json
import os
import sys
import time

from .errors import EXIT_OK, EXIT_USAGE, EXIT_GENERIC, EXIT_OFFLINE, DevkitError
from .output import emit_json, write
from .paths import QEMU_DIR

BANNER = "[EMULATOR] QEMU virtual head unit on this machine; SIMULATED peers, no vehicle contact"

#: Guest log files (the factory's own locations).
GUEST_LOGS = {
    "uish": "/log_data/log/log.log",
    "messages": "/log_data/log/messages",
    "xorg": "/log_data/log/Xorg.0.log",
    "xsession": "/home/meego/.xsession-errors",
}
#: Host-side logs in the state directory.
HOST_LOGS = {
    "serial": "serial.log",
    "qemu": "qemu.stderr",
    "micom": "micom-spi.jsonl",
    "micom-uart": "micom-uart.jsonl",
    "lcd-front": "lcd-front.jsonl",
    "lcd-rear": "lcd-rear.jsonl",
}


def _load(name):
    path = os.path.join(QEMU_DIR, name + ".py")
    if QEMU_DIR not in sys.path:
        sys.path.insert(0, QEMU_DIR)
    spec = importlib.util.spec_from_file_location("opendh_qemu_" + name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Engine(object):
    """The qemu/ modules, imported once per command."""

    def __init__(self):
        self.prepare = _load("prepare")
        self.run = _load("run")
        self.gs = _load("guestshell")


def _ns(args, **extra):
    base = {"profile": args.profile, "state_dir": args.state_dir,
            "asset_root": args.asset_root or os.environ.get("OPENDH_QEMU_ASSETS")}
    base.update(extra)
    return argparse.Namespace(**base)


def _sdir(eng, args):
    return eng.prepare.state_dir(eng.prepare.load_profile(args.profile), args.state_dir)


def _call(fn, ns):
    """Run a run.py command, capturing what it prints; map its errors."""
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            code = fn(ns)
    except Exception as err:  # run.GuestError and OSError from sockets
        if type(err).__name__ == "GuestError":
            raise DevkitError("emulator", str(err), exit_code=EXIT_GENERIC)
        raise
    return code, out.getvalue()


def _require_running(eng, args):
    sdir = _sdir(eng, args)
    pid = eng.run.running_pid(sdir)
    if not pid:
        raise DevkitError("emulator_not_running", "the emulator is not running",
                          hint="genesisctl emulator start", exit_code=EXIT_OFFLINE)
    return sdir, pid


def _shell(eng, sdir, timeout=30.0):
    return eng.gs.GuestShell(os.path.join(sdir, "serial.sock"), timeout=timeout)


def _guest(eng, sdir, command, timeout=30.0):
    try:
        with _shell(eng, sdir, timeout) as sh:
            return sh.run(command, timeout=timeout)
    except eng.gs.GuestShellError as err:
        raise DevkitError("emulator_shell", str(err), exit_code=EXIT_GENERIC)


def _out(args, payload, human):
    if args.json:
        emit_json(payload)
    else:
        write(sys.stdout, BANNER + "\n" + human.rstrip("\n") + "\n")


# ---------------------------------------------------------------- commands

def cmd_prepare(args, eng):
    if not (args.asset_root or os.environ.get("OPENDH_QEMU_ASSETS")) and args.compat != "list":
        raise DevkitError("usage", "say where your firmware images are: --asset-root DIR or OPENDH_QEMU_ASSETS",
                          exit_code=EXIT_USAGE)
    argv = ["--profile", args.profile, "--compat", args.compat]
    if args.state_dir:
        argv += ["--state-dir", args.state_dir]
    if args.asset_root:
        argv += ["--asset-root", args.asset_root]
    if args.rebuild:
        argv.append("--rebuild")
    return eng.prepare.main(argv)


def _scenario_arg(eng, args):
    """--scenario (the shared genesisctl option) names a stub scenario here."""
    name = getattr(args, "scenario", None)
    if not name:
        return None
    have = sorted(f[:-5] for f in os.listdir(os.path.join(QEMU_DIR, "stubs", "scenarios"))
                  if f.endswith(".json"))
    if name not in have and not os.path.isfile(name):
        raise DevkitError("usage", "unknown emulator scenario %r; known: %s" % (name, ", ".join(have)),
                          exit_code=EXIT_USAGE)
    return name


def cmd_start(args, eng):
    ns = _ns(args, headless=args.headless, stage="verbose", accel=None, append=None,
             dry_run=False, stubs=args.stubs,
             rules=eng.run.DEFAULT_RULES if args.rules is None else args.rules,
             scenario=_scenario_arg(eng, args), smp=args.smp, memory=args.memory,
             micom_link=args.micom_link, audio=args.audio, audio_wav=args.audio_wav)
    code, text = _call(eng.run.cmd_start, ns)
    payload = {"ok": code == 0, "started": True, "detail": text.strip().splitlines()}
    if code == 0 and args.wait:
        payload["ready"] = _wait_ready(eng, args, args.wait)
        if not payload["ready"]["ok"]:
            _out(args, payload, text + "not ready: %s" % payload["ready"]["reason"])
            return EXIT_GENERIC
    _out(args, payload, text + ("ready: %s\n" % payload["ready"]["summary"] if args.wait else ""))
    return code


def _guest_health(eng, sdir, timeout=15.0):
    rc, out = _guest(eng, sdir,
                     "cat /proc/uptime; pidof UIStateManagerDaemon; "
                     "ls /app/bin | while read b; do pidof $b >/dev/null && echo app:$b; done; "
                     "grep -a -o 'Power Status in Boot is [A-Za-z ]*' %s | tail -1"
                     % GUEST_LOGS["uish"], timeout=timeout)
    lines = [l.strip() for l in out.splitlines() if l.strip()]
    import re
    up = next((float(m.group(1)) for m in (re.match(r"^(\d+\.\d+) \d+\.\d+$", l) for l in lines) if m), None)
    health = {"uptime_s": up,
              "uish_pid": None, "apps": [], "boot_power": None}
    for l in lines:
        if l.startswith("app:"):
            health["apps"].append(l[4:])
        elif l.startswith("Power Status"):
            health["boot_power"] = l.replace("Power Status in Boot is ", "")
        elif l.isdigit():
            health["uish_pid"] = int(l)
    return health


def _start_window(eng, sdir):
    """"AppHomeMenu" or "AppStandBy" (the start-up notice) if its window is on the panel."""
    rc, out = _guest(eng, sdir, "export DISPLAY=:0 XAUTHORITY=/home/meego/.Xauthority; "
                     "for w in AppHomeMenu AppStandBy; do xwininfo -name $w 2>/dev/null | "
                     "grep -q IsViewable && echo window:$w; done")
    seen = [l.strip()[7:] for l in out.splitlines() if l.strip().startswith("window:")]
    return seen[0] if seen else None


def _wait_ready(eng, args, seconds):
    """Ready = UISH up, the HOME app running and UISH's boot power status logged.

    Without KVM the guest's log service can start after UISH has sent that line, and then
    it is nowhere. So a start-up window (HOME, or the notice before it) also counts, once
    no more OEM apps are starting."""
    sdir = _sdir(eng, args)
    end = time.time() + seconds
    last = "no serial shell yet"
    before = None
    while time.time() < end:
        try:
            h = _guest_health(eng, sdir, timeout=30)
        except (DevkitError, OSError) as err:       # OSError: the shell's socket closed early in the boot
            last = getattr(err, "message", None) or str(err)
            time.sleep(3)
            continue
        if h["uish_pid"] and h["boot_power"] and "AppHomeMenu" in h["apps"]:
            h.update(ok=True, summary="UISH pid %d, %s, %d OEM apps"
                     % (h["uish_pid"], h["boot_power"], len(h["apps"])))
            return h
        apps, settled = (h["uish_pid"], sorted(h["apps"])), False
        if h["uish_pid"] and "AppHomeMenu" in h["apps"] and apps == before:
            try:
                settled = _start_window(eng, sdir)
            except (DevkitError, OSError):
                pass
        if settled:
            h.update(ok=True, summary="UISH pid %d, %s in view, %d OEM apps (no boot power status in the log)"
                     % (h["uish_pid"], settled, len(h["apps"])))
            return h
        before = apps
        last = "UISH %s, boot power %s, %d apps" % (h["uish_pid"], h["boot_power"], len(h["apps"]))
        time.sleep(3)
    return {"ok": False, "reason": "after %d s: %s" % (seconds, last)}


def cmd_status(args, eng):
    sdir = _sdir(eng, args)
    pid = eng.run.running_pid(sdir)
    payload = {"running": bool(pid), "pid": pid, "state_dir": sdir, "profile": args.profile,
               "vehicle_contact": False}
    if pid:
        meta = json.load(open(os.path.join(sdir, "run.json")))
        stubs = {}
        for name, spid in sorted(meta.get("stubs", {}).items()):
            try:
                os.kill(spid, 0)
                stubs[name] = spid
            except OSError:
                stubs[name] = None
        payload["stubs"] = stubs
        payload["scenario"] = meta.get("scenario")
        payload["vm"] = eng.run.monitor(sdir, "info status").splitlines()[1:2]
        if not args.no_guest:
            try:
                payload["guest"] = _guest_health(eng, sdir)
            except DevkitError as err:
                payload["guest"] = {"error": err.message}
    if pid:
        g = payload.get("guest", {})
        human = "running pid %d; stubs %s\n" % (pid, ", ".join(
            "%s%s" % (n, "" if p else " (dead)") for n, p in payload["stubs"].items()) or "none")
        if payload.get("scenario"):
            human += "scenario: %s\n" % payload["scenario"]
        if None in payload["stubs"].values():
            human += "a stub died: genesisctl emulator scenario restart-stubs\n"
        if "error" in g:
            human += "guest: %s\n" % g["error"]
        elif g:
            human += "guest: up %.0f s, UISH %s, boot %s, %d OEM apps\n" % (
                g["uptime_s"] or 0, g["uish_pid"], g["boot_power"], len(g["apps"]))
    else:
        human = "not running (%s)\n" % sdir
    _out(args, payload, human)
    return EXIT_OK if pid else EXIT_OFFLINE


def cmd_shell(args, eng):
    sdir, _ = _require_running(eng, args)
    if args.command_text:
        rc, out = _guest(eng, sdir, " ".join(args.command_text), timeout=args.guest_timeout)
        if args.json:
            emit_json({"exit_code": rc, "output": out})
        else:
            sys.stdout.write(out)
        return rc
    try:
        with _shell(eng, sdir) as sh:
            sh.interactive()
    except eng.gs.GuestShellError as err:
        raise DevkitError("emulator_shell", str(err), exit_code=EXIT_GENERIC)
    return EXIT_OK


def cmd_stop(args, eng):
    """sync the guest's filesystems over the serial shell, then quit QEMU.

    The factory userspace has no ACPI power-button handler, so QEMU's
    system_powerdown is ignored; on the hardware power-off is MICOM-driven. --force skips the sync.
    """
    sdir = _sdir(eng, args)
    synced = None
    if eng.run.running_pid(sdir) and not args.force:
        try:
            rc, _ = _guest(eng, sdir, "sync", timeout=args.grace)
            synced = rc == 0
        except DevkitError as err:
            synced = False
            write(sys.stderr, "genesisctl: guest sync failed (%s); quitting anyway\n" % err.message)
    code, text = _call(eng.run.cmd_stop, _ns(args, force=True, timeout=args.grace))
    if synced:
        text = "guest filesystems synced\n" + text
    _out(args, {"ok": code == 0, "synced": synced, "detail": text.strip()}, text)
    return code


def cmd_reset(args, eng):
    code, text = _call(eng.run.cmd_reset, _ns(args))
    _out(args, {"ok": code == 0, "detail": text.strip()}, text)
    return code


def cmd_tap(args, eng):
    _require_running(eng, args)
    to = args.to or (None, None)
    code, text = _call(eng.run.cmd_tap, _ns(args, x=args.x, y=args.y, to_x=to[0], to_y=to[1],
                                            hold=args.hold))
    _out(args, {"ok": code == 0, "detail": text.strip()}, text)
    return code


def cmd_key(args, eng):
    _require_running(eng, args)
    code, text = _call(eng.run.cmd_key, _ns(args, names=args.names, hold=args.hold, gap=args.gap))
    _out(args, {"ok": code == 0, "detail": text.strip()}, text)
    return code


def cmd_screenshot(args, eng):
    _require_running(eng, args)
    code, text = _call(eng.run.cmd_screenshot, _ns(args, out=args.path))
    _out(args, {"ok": code == 0, "path": os.path.abspath(args.path)}, text)
    return code


def inject(sdir, cmd, payload=""):
    """Send one frame through the micom-spi stub; its one-line answer."""
    ctl = os.path.join(sdir, "micom-spi.ctl")
    if not os.path.exists(ctl):
        raise DevkitError("emulator", "the micom-spi stub is not attached (%s)" % ctl,
                          exit_code=EXIT_GENERIC)
    import socket
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(5)
    s.connect(ctl)
    s.sendall(("%s %s\n" % (cmd, payload or "")).encode())
    s.shutdown(socket.SHUT_WR)  # the stub reads to EOF before it answers
    reply = s.recv(4096).decode().strip()
    s.close()
    return reply


def cmd_inject(args, eng):
    """Send a MICOM event to the guest through the micom-spi stub."""
    sdir, _ = _require_running(eng, args)
    reply = inject(sdir, args.cmd, args.payload)
    _out(args, {"ok": reply.startswith("ok"), "reply": reply}, reply)
    return EXIT_OK if reply.startswith("ok") else EXIT_GENERIC


def _parse_pair(text):
    if ":" not in text:
        raise DevkitError("usage", "deploy wants LOCAL:/guest/path, got %r" % text, exit_code=EXIT_USAGE)
    local, remote = text.rsplit(":", 1)
    if not os.path.isfile(local):
        raise DevkitError("usage", "no such file %s" % local, exit_code=EXIT_USAGE)
    return local, remote


def cmd_deploy(args, eng):
    """Install files into the running guest and optionally restart a process: no reboot."""
    sdir, _ = _require_running(eng, args)
    pairs = [_parse_pair(p) for p in args.files]
    mode = int(args.mode, 8) if args.mode else None
    try:
        with _shell(eng, sdir, timeout=args.guest_timeout) as sh:
            result = sh.push([(l, r, mode) for l, r in pairs], timeout=args.guest_timeout)
            if args.restart:
                rc, out = sh.run("killall %s 2>&1; sleep %s; pidof %s"
                                 % (args.restart, args.settle, args.restart), timeout=args.guest_timeout)
                result["restart"] = {"process": args.restart, "pids_after": out.split()}
            if args.launch:
                if args.gl == "soft":
                    result["gles_installed"] = _gles_ensure(sh, args.guest_timeout)
                rc, out = sh.run(_launch_cmd(args.launch, gl=args.gl, cwd=args.cwd, scale=args.gl_scale) % args.settle,
                                 timeout=args.guest_timeout)
                result["launch"] = {"path": args.launch, "output": out,
                                    "pids": next((l[4:].split() for l in out.splitlines()
                                                  if l.startswith("pid:")), [])}
            if args.then:
                rc, out = sh.run(args.then, timeout=args.guest_timeout)
                result["then"] = {"command": args.then, "exit_code": rc, "output": out}
    except eng.gs.GuestShellError as err:
        raise DevkitError("emulator_deploy", str(err), exit_code=EXIT_GENERIC)
    human = "".join("deployed %s (%d bytes, sha256 %s…)\n" % (f["file"], f["bytes"], f["sha256"][:12])
                    for f in result["files"])
    human += "in %.2f s, no reboot\n" % result["summary"]["seconds"]
    if "restart" in result:
        human += "restarted %s: pid %s\n" % (args.restart, " ".join(result["restart"]["pids_after"]) or "none yet")
    if "launch" in result:
        human += "launched %s: pid %s\n" % (args.launch, " ".join(result["launch"]["pids"]) or "NONE")
    if "then" in result:
        human += result["then"]["output"]
    _out(args, result, human)
    if "launch" in result and not result["launch"]["pids"]:
        return EXIT_GENERIC
    if "then" in result and result["then"]["exit_code"] != 0:
        return EXIT_GENERIC
    return EXIT_OK


GLES_DIR = os.path.join(QEMU_DIR, "gles")
GLES_GUEST = "/home/meego/opendh/qemu-gles"
GLES_LIBS = ("libEGL.so.1", "libGLESv2.so.2")


def _launch_cmd(path, args_text="", user="meego", gl="factory", cwd=None, scale=1):
    """Start PATH detached as USER on the factory X display; log to /tmp/<name>.log.

    gl="soft" puts the EGL/GLES2-over-GLX libraries first (QEMU only, SIMULATED
    rendering; qemu/gles/egl_glx.c). cwd defaults to the user's home."""
    q = _q
    name = os.path.basename(path)
    env = "DISPLAY=:0 XAUTHORITY=/home/%s/.Xauthority" % user
    if gl == "soft":
        env += " LD_LIBRARY_PATH=%s" % GLES_GUEST
        if scale > 1:
            env += " OPENDH_EGL_SCALE=%d" % scale
    inner = "cd %s && %s exec %s %s >/tmp/%s.log 2>&1" % (
        q(cwd or "/home/%s" % user), env, path, args_text, name)
    # setsid: su would SIGTERM the app when this shell's session ends.
    return ("killall %s 2>/dev/null; sleep 0.5; cd /home/%s; "
            "setsid su %s -c %s </dev/null >/dev/null 2>&1 & sleep %%s; "
            "echo pid:$(pidof %s); head -n 20 /tmp/%s.log" % (q(name), user, user, q(inner), q(name), name))


def _gles_build():
    """The host-built soft-GL libraries, building them if needed (genesisctl sdk)."""
    import subprocess
    out = [os.path.join(GLES_DIR, "out", n) for n in GLES_LIBS]
    srcs = [os.path.join(GLES_DIR, n) for n in ("egl_glx.c", "gles2_glx.c", "Makefile")]
    newest = max(os.path.getmtime(x) for x in srcs)
    if all(os.path.isfile(o) and os.path.getmtime(o) >= newest for o in out):
        return out
    from . import sdk
    r = subprocess.run(["make", "-s", "-C", GLES_DIR], capture_output=True, text=True,
                       env=dict(os.environ, **sdk.build_env()))
    if r.returncode != 0 or not all(os.path.isfile(o) for o in out):
        raise DevkitError("emulator_gles_build", "building qemu/gles failed: %s"
                          % (r.stderr.strip() or r.stdout.strip())[-400:], exit_code=EXIT_GENERIC)
    return out


def _gles_ensure(sh, timeout):
    """Install the soft-GL libraries in the guest unless the same bytes are there."""
    import hashlib
    files = _gles_build()
    want = [hashlib.sha256(open(f, "rb").read()).hexdigest() for f in files]
    rc, out = sh.run("cd %s 2>/dev/null && sha256sum %s" % (GLES_GUEST, " ".join(GLES_LIBS)),
                     timeout=timeout)
    have = [l.split()[0] for l in out.splitlines() if len(l.split()) == 2]
    if rc == 0 and have == want:
        return False
    sh.push([(f, "%s/%s" % (GLES_GUEST, n), 0o755) for f, n in zip(files, GLES_LIBS)], timeout=timeout)
    return True


def _q(s):
    return "'" + s.replace("'", "'\\''") + "'"


def cmd_launch(args, eng):
    sdir, _ = _require_running(eng, args)
    cmd = _launch_cmd(args.path, " ".join(_q(a) for a in args.app_args or []), gl=args.gl,
                      cwd=args.cwd, scale=args.gl_scale) % args.settle
    try:
        with _shell(eng, sdir, timeout=args.settle + 60) as sh:
            if args.gl == "soft":
                _gles_ensure(sh, args.settle + 60)
            rc, out = sh.run(cmd, timeout=args.settle + 30)
    except eng.gs.GuestShellError as err:
        raise DevkitError("emulator_shell", str(err), exit_code=EXIT_GENERIC)
    pid = next((l[4:].split() for l in out.splitlines() if l.startswith("pid:")), [])
    payload = {"ok": bool(pid), "path": args.path, "pids": pid, "log": out.splitlines()[1:]}
    _out(args, payload, out)
    return EXIT_OK if pid else EXIT_GENERIC


def cmd_logs(args, eng):
    sdir = _sdir(eng, args)
    if args.source in HOST_LOGS:
        path = os.path.join(sdir, HOST_LOGS[args.source])
        if not os.path.exists(path):
            raise DevkitError("not_found", "no %s log yet (%s)" % (args.source, path),
                              exit_code=EXIT_GENERIC)
        with open(path, "rb") as f:
            lines = f.read().decode("utf-8", "replace").splitlines()
        if args.grep:
            lines = [l for l in lines if args.grep in l]
        text = "\n".join(lines[-args.lines:]) + "\n"
    else:
        _require_running(eng, args)
        cmd = "tail -n %d %s" % (args.lines, GUEST_LOGS[args.source]) if not args.grep else \
            "grep -a -F %s %s | tail -n %d" % (eng.gs.shell_quote(args.grep), GUEST_LOGS[args.source],
                                               args.lines)
        _, text = _guest(eng, sdir, cmd)
    if args.json:
        emit_json({"source": args.source, "lines": text.splitlines()})
    else:
        sys.stdout.write(text)
    return EXIT_OK


def cmd_test(args, eng):
    """Automated tests in the guest (devkit/emulator_test.py); starts a headless guest if needed."""
    from . import emulator_test
    sdir = _sdir(eng, args)
    started_here = False
    if not eng.run.running_pid(sdir):
        if args.no_start:
            raise DevkitError("emulator_not_running", "the emulator is not running",
                              hint="genesisctl emulator start, or drop --no-start", exit_code=EXIT_OFFLINE)
        ns = _ns(args, headless=True, stage="verbose", accel=None, append=None, dry_run=False, stubs="all",
                 rules=eng.run.DEFAULT_RULES, scenario=_scenario_arg(eng, args), smp=args.smp,
                 memory=args.memory, micom_link="uart", audio="none", audio_wav=None)
        t0 = time.time()
        _call(eng.run.cmd_start, ns)
        ready = _wait_ready(eng, args, 300)
        if not ready["ok"]:
            raise DevkitError("emulator", "the guest did not become ready: %s" % ready["reason"],
                              hint="it is still running: genesisctl emulator diag, then emulator stop",
                              exit_code=EXIT_GENERIC)
        started_here = True
        boot_s = round(time.time() - t0, 1)
    lines = []

    def emit(msg):
        lines.append(msg)
        if not args.json:
            write(sys.stdout, msg + "\n")
            sys.stdout.flush()
    if not args.json:
        write(sys.stdout, BANNER + "\n")
    try:
        try:
            report = emulator_test.run_tests(eng, sdir, args, emit)
        except Exception as err:
            if type(err).__name__ == "GuestError":
                raise DevkitError("emulator_test", str(err), exit_code=EXIT_GENERIC)
            raise
        if started_here:
            report["measures"]["cold_boot_to_ready_s"] = boot_s
    finally:
        if started_here and not args.keep_running:
            try:
                _guest(eng, sdir, "sync", timeout=20)
            except DevkitError:
                pass
            _call(eng.run.cmd_stop, _ns(args, force=True, timeout=20))
    s = report["summary"]
    if args.json:
        emit_json(report)
    else:
        write(sys.stdout, "%d passed, %d failed, %d skipped, %d known defects%s in %.0f s\nreport: %s\n" % (
            s["passed"], s["failed"], s["skipped"], s["known_defects"],
            ", %d NOW FIXED" % s["now_fixed"] if s["now_fixed"] else "", report["elapsed_s"],
            os.path.join(report["results_dir"], "report.md")))
    return EXIT_OK if s["ok"] else EXIT_GENERIC


def cmd_home(args, eng):
    """Confirm the start-up notice if it is there, then factory HOME."""
    from . import emulator_test
    sdir, _ = _require_running(eng, args)
    ns = argparse.Namespace(results=None, asset_root=args.asset_root, profile=args.profile)
    g = emulator_test.Guest(eng, sdir, _asset_root(args), profile=args.profile)
    runner = emulator_test.Runner.__new__(emulator_test.Runner)
    runner.g, runner.args = g, ns
    try:
        front = runner.ensure_home()
    except eng.gs.GuestShellError as err:
        raise DevkitError("emulator_shell", str(err), exit_code=EXIT_GENERIC)
    finally:
        g.close()
    ok = front in emulator_test.HOME_WINDOWS
    _out(args, {"ok": ok, "front": front}, "factory HOME" if ok else "in front: %s, not HOME" % front)
    return EXIT_OK if ok else EXIT_GENERIC


ADAPTER_ACTIONS = ("sim", "detach", "status", "plug", "unplug", "host-ui", "mic-on", "mic-off", "nav-on", "nav-off",
                   "voice-on", "voice-off", "duck", "unduck")


def cmd_adapter(args, eng):
    """The SIMULATED CPC200-CCPA adapter and phone on the guest's USB 2.0 port."""
    sdir, _ = _require_running(eng, args)
    adapter = _load("adapter")
    try:
        if args.action == "sim":
            out = dict(adapter.adapter_attach(sdir, fps=args.fps, audio=not args.no_audio,
                                              idr_delay=args.idr_delay), ok=True)
        elif args.action == "detach":
            out = {"ok": True, "detached": adapter.adapter_detach(sdir)}
        else:
            out = adapter.adapter_ctl(sdir, args.action)
    except Exception as err:
        if type(err).__name__ == "GuestError":
            raise DevkitError("adapter", str(err), exit_code=EXIT_GENERIC)
        raise
    _out(args, out, json.dumps(out, indent=1, sort_keys=True))
    return EXIT_OK if out.get("ok") else EXIT_GENERIC


def _asset_root(args):
    root = args.asset_root or os.environ.get("OPENDH_QEMU_ASSETS")
    return os.path.abspath(root) if root else None


def _human(args):
    def emit(msg):
        if not args.json:
            write(sys.stdout, msg + "\n")
            sys.stdout.flush()
    return emit


def cmd_apps(args, eng):
    from . import emulator_dx
    apps = emulator_dx.app_list()
    _out(args, {"ok": True, "apps": apps}, "".join("%-20s %-9s %-5s %s\n" % (
        a["id"], "runs" if a["runnable"] else "no", "build" if a["builds"] else "-",
        a["title"] if a["runnable"] else "%s (%s)" % (a["title"], a["reason"])) for a in apps))
    return EXIT_OK


def cmd_run(args, eng):
    from . import emulator_dx
    sdir, _ = _require_running(eng, args)
    rep = emulator_dx.run_app(eng, sdir, args, _asset_root(args))
    built = "built in %.1f s, " % rep["build_s"] if rep["build_s"] is not None else ""
    _out(args, rep, "%s: %sinstalled in %.1f s, %s\n%s" % (
        rep["app"], built, rep["deploy_s"],
        "window up after %.1f s (pid %s)" % (rep["window_s"], rep["pid"]) if rep["ok"] else "NO WINDOW",
        "" if rep["ok"] else "\n".join(rep["log"]) + "\n"))
    return EXIT_OK if rep["ok"] else EXIT_GENERIC


def cmd_play(args, eng):
    from . import emulator_dx
    sdir, _ = _require_running(eng, args)
    rep = emulator_dx.play(eng, sdir, args, _asset_root(args), _human(args))
    if args.json:
        emit_json(rep)
    return EXIT_OK if rep["ok"] else EXIT_GENERIC


def cmd_diag(args, eng):
    from . import emulator_dx
    sdir = _sdir(eng, args)
    rep = emulator_dx.diag(eng, sdir, args, _asset_root(args))
    _out(args, rep, "%s (%d KB, %d files%s)\n" % (rep["path"], rep["kb"], len(rep["files"]),
                                                  "" if rep["running"] else "; the guest is not running"))
    return EXIT_OK


def cmd_bench(args, eng):
    from . import emulator_bench
    sdir, _ = _require_running(eng, args)
    if not args.json:
        write(sys.stdout, BANNER + "\n")

    def emit(msg):
        if not args.json:
            write(sys.stdout, msg + "\n")
            sys.stdout.flush()
    try:
        rep = emulator_bench.run(eng, sdir, args, emit)
    except LookupError as err:
        raise DevkitError("emulator_bench", str(err), hint="pass --build DIR", exit_code=EXIT_USAGE)
    rep["ok"] = not any(a.get("error") for a in rep["apps"])
    if args.json:
        emit_json(rep)
    else:
        write(sys.stdout, "report: %s\n" % rep["report"])
    return EXIT_OK if rep["ok"] else EXIT_GENERIC


def cmd_snapshot(args, eng):
    """Save, load, list or delete a whole-VM snapshot (needs --micom-link uart)."""
    sdir = _sdir(eng, args)
    try:
        if args.action == "list":
            have = eng.run.snapshot_list(sdir)
            payload = {"snapshots": have}
            human = "".join("%-16s %s  %s %s\n" % (t, time.strftime("%Y-%m-%d %H:%M", time.localtime(m["saved"])),
                                                   m["machine"], m.get("note", "")) for t, m in sorted(have.items()))
            _out(args, payload, human or "no snapshots\n")
            return EXIT_OK
        _require_running(eng, args)
        if not args.tag:
            raise DevkitError("usage", "snapshot %s TAG" % args.action, exit_code=EXIT_USAGE)
        if args.action == "save":
            meta = eng.run.snapshot_save(sdir, args.tag, note=args.note or "")
            _out(args, {"ok": True, "tag": args.tag, **meta}, "saved %s in %.1f s\n" % (args.tag, meta["seconds"]))
        elif args.action == "load":
            secs = eng.run.snapshot_load(sdir, args.tag)
            try:
                _guest(eng, sdir, "date -u -s @%d >/dev/null 2>&1; true" % int(time.time()), timeout=10)
            except DevkitError:
                pass
            _out(args, {"ok": True, "tag": args.tag, "seconds": secs}, "loaded %s in %.1f s\n" % (args.tag, secs))
        else:
            eng.run.snapshot_delete(sdir, args.tag)
            _out(args, {"ok": True, "tag": args.tag}, "deleted %s\n" % args.tag)
    except Exception as err:
        if type(err).__name__ == "GuestError":
            raise DevkitError("emulator_snapshot", str(err), exit_code=EXIT_GENERIC)
        raise
    return EXIT_OK


def _scenarios():
    d = os.path.join(QEMU_DIR, "stubs", "scenarios")
    out = {}
    for f in sorted(os.listdir(d)):
        if f.endswith(".json"):
            try:
                out[f[:-5]] = json.load(open(os.path.join(d, f)))
            except ValueError:
                out[f[:-5]] = {"label": "INVALID JSON"}
    return out


def cmd_scenario(args, eng):
    """List virtual-vehicle scenarios, or switch the running guest to one.

    Switching restarts only the host MICOM stub: the guest keeps running, the new
    scenario's rules answer from now on and its events fire again from the switch.
    restart-stubs brings back any host stub that died.
    """
    sdir = _sdir(eng, args)
    if args.action == "list":
        have = _scenarios()
        payload = {"scenarios": {n: {k: v.get(k) for k in ("label", "summary")} for n, v in have.items()}}
        human = "".join("%-16s %-22s %s\n" % (n, v.get("label", ""), v.get("summary", ""))
                        for n, v in have.items())
        _out(args, payload, human or "no scenarios\n")
        return EXIT_OK
    _require_running(eng, args)
    if args.action == "restart-stubs":
        started = eng.run.restart_stubs(sdir)
    else:
        name = None
        if args.action == "apply":
            if not args.name:
                raise DevkitError("usage", "scenario apply NAME", exit_code=EXIT_USAGE)
            args.scenario = args.name
            name = _scenario_arg(eng, args)
        started = eng.run.restart_stubs(sdir, scenario=name)
    _out(args, {"ok": True, "restarted": started},
         "".join("stub %-10s pid %d\n" % kv for kv in sorted(started.items())) or "all stubs alive\n")
    return EXIT_OK


def wav_to_guest_pcm(path):
    """A 16-bit PCM WAV as the loopback's 48 kHz S16LE stereo (nearest sample)."""
    import struct
    import wave
    try:
        with wave.open(path, "rb") as w:
            ch, width, rate, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
            data = w.readframes(n)
    except (OSError, EOFError, wave.Error) as err:
        raise DevkitError("usage", "cannot read %s as a WAV file: %s" % (path, err), exit_code=EXIT_USAGE)
    if width != 2 or not n:
        raise DevkitError("usage", "%s: want a non-empty 16-bit PCM WAV" % path, exit_code=EXIT_USAGE)
    s = struct.unpack("<%dh" % (len(data) // 2), data)
    out = bytearray()
    for i in range(int(len(s) // ch * 48000 / rate)):
        k = min(int(i * rate / 48000), len(s) // ch - 1) * ch
        out += struct.pack("<hh", s[k], s[k + (1 if ch > 1 else 0)])
    return bytes(out)


def cmd_audio(args, eng):
    """A prerecorded microphone for the guest: mic FILE.wav | stop | status.

    The file loops into snd-aloop inside the guest; apps capture it from
    hw:OpenDHLoop,1,0. The host microphone is never used here.
    """
    import tempfile
    sdir, _ = _require_running(eng, args)
    d, helper = "/tmp/odh-audio", "/tmp/odh-audio/opendh-qemu-audio"
    stop = ("for p in $(cat %s/pid 2>/dev/null); do kill -- -$p 2>/dev/null; done; rm -f %s/pid" % (d, d))
    if args.action == "mic":
        if not args.file:
            raise DevkitError("usage", "audio mic FILE.wav", exit_code=EXIT_USAGE)
        with tempfile.NamedTemporaryFile(suffix=".raw") as t:
            t.write(wav_to_guest_pcm(args.file))
            t.flush()
            _guest(eng, sdir, "mkdir -p %s; %s" % (d, stop))
            with _shell(eng, sdir, 60) as g:
                g.push([(os.path.join(QEMU_DIR, "guest", "opendh-qemu-audio.py"), helper, 0o755),
                        (t.name, d + "/mic.raw", 0o644)])
        rc, out = _guest(eng, sdir, "python %s mic %s/mic.raw | tee %s/out; "
                         "sed -n 's/.*pid=\\([0-9]*\\).*/\\1/p' %s/out > %s/pid; test -s %s/pid"
                         % (helper, d, d, d, d, d), timeout=30)
    elif args.action == "stop":
        rc, out = _guest(eng, sdir, stop + "; true")
    else:
        rc, out = _guest(eng, sdir, "cat /proc/asound/cards; cat %s/out 2>/dev/null; pidof aplay arecord; true" % d)
    _out(args, {"ok": rc == 0, "output": out.strip().splitlines()}, out)
    return EXIT_OK if rc == 0 else EXIT_GENERIC


COMMANDS = {
    "prepare": cmd_prepare, "start": cmd_start, "status": cmd_status, "shell": cmd_shell,
    "stop": cmd_stop, "reset": cmd_reset, "tap": cmd_tap, "key": cmd_key, "screenshot": cmd_screenshot,
    "inject": cmd_inject, "deploy": cmd_deploy, "launch": cmd_launch, "logs": cmd_logs,
    "test": cmd_test, "bench": cmd_bench, "apps": cmd_apps, "run": cmd_run, "play": cmd_play, "diag": cmd_diag, "snapshot": cmd_snapshot, "scenario": cmd_scenario,
    "audio": cmd_audio, "home": cmd_home, "adapter": cmd_adapter,
}


def add_parser(sub, common):
    emu = sub.add_parser("emulator", parents=[common],
                         help="QEMU virtual head unit on this machine (never real hardware)")
    emu.add_argument("--profile", default="usa-sop-10.031", help="guest profile (qemu/profiles)")
    emu.add_argument("--state-dir", default=None)
    emu.add_argument("--asset-root", default=None,
                     help="workspace holding the factory inputs (default: OPENDH_QEMU_ASSETS)")
    es = emu.add_subparsers(dest="emulator_command")
    p = es.add_parser("prepare", parents=[common], help="build the derived guest disk from hashed inputs")
    p.add_argument("--compat", default="default", help="default, none, list, or a comma list")
    p.add_argument("--rebuild", action="store_true", help="make the disk again from the images")
    p = es.add_parser("start", parents=[common], help="boot the guest with its host stubs")
    p.add_argument("--headless", action="store_true", help="no window (screenshots still work)")
    p.add_argument("--stubs", default="all")
    p.add_argument("--rules", default=None, help="MICOM reply rules JSON, or 'none'")
    p.add_argument("--wait", type=int, default=0, metavar="SECONDS",
                   help="wait until the factory shell is up and HOME is running")
    p.add_argument("--smp", type=int, default=1, help="virtual CPUs (the hardware: 1 core + HT = 2)")
    p.add_argument("--memory", type=int, default=2048, help="guest MiB (the hardware: 2048)")
    p.add_argument("--micom-link", choices=("uart", "usb"), default="uart",
                   help="uart: snapshot-capable (default); usb: an emulated FTDI port, no snapshots")
    p.add_argument("--audio", choices=("none", "host", "host-mic", "wav", "off"), default="none",
                   help="Intel HDA (factory card numbering): none = null backend, host = host speakers, "
                        "host-mic = also the host microphone (explicit only), wav = record to a file, "
                        "off = no sound device")
    p.add_argument("--audio-wav", default=None, help="--audio wav: output file")
    p = es.add_parser("status", parents=[common], help="VM, stubs and factory-shell health")
    p.add_argument("--no-guest", action="store_true", help="skip the serial-shell health probe")
    p = es.add_parser("shell", parents=[common], help="root shell on the guest console (or -c CMD)")
    p.add_argument("--guest-timeout", type=float, default=30, help="seconds for -c")
    p.add_argument("-c", dest="command_text", nargs=argparse.REMAINDER, default=None)
    p = es.add_parser("stop", parents=[common], help="sync the guest, then quit QEMU")
    p.add_argument("--force", action="store_true")
    p.add_argument("--grace", type=float, default=20, help="seconds allowed for the guest sync")
    es.add_parser("reset", parents=[common], help="discard the guest's writes (new empty overlay)")
    p = es.add_parser("tap", parents=[common], help="touch the panel at pixel X Y (--to drags)")
    p.add_argument("x", type=int)
    p.add_argument("y", type=int)
    p.add_argument("--to", nargs=2, type=int, metavar=("X", "Y"))
    p.add_argument("--hold", type=float, default=0.15)
    p = es.add_parser("key", parents=[common],
                      help="press hard keys or turn the knob: NAME[xN] ... (home, push, cwx3, ...)")
    p.add_argument("names", nargs="+", metavar="NAME[xN]")
    p.add_argument("--hold", type=float, default=0.1, help="seconds each key is held")
    p.add_argument("--gap", type=float, default=0.25, help="seconds between presses")
    p = es.add_parser("screenshot", parents=[common], help="PNG of the panel")
    p.add_argument("path")
    p = es.add_parser("inject", parents=[common], help="send a MICOM event: CMD [PAYLOAD] in hex")
    p.add_argument("cmd")
    p.add_argument("payload", nargs="?")
    p = es.add_parser("deploy", parents=[common],
                      help="install LOCAL:/guest/path files into the running guest, no reboot")
    p.add_argument("files", nargs="+", metavar="LOCAL:GUEST")
    p.add_argument("--mode", default=None, help="octal mode for every file (default: keep)")
    p.add_argument("--restart", default=None, metavar="PROCESS", help="killall it after installing")
    p.add_argument("--settle", type=float, default=2.0, help="seconds to wait after --restart")
    p.add_argument("--launch", default=None, metavar="GUEST_PATH",
                   help="(re)start this program as meego on the factory display afterwards")
    p.add_argument("--gl", choices=("factory", "soft"), default="factory",
                   help="soft: EGL/GLES2 over the factory Mesa GLX for this process (QEMU only, SIMULATED)")
    p.add_argument("--gl-scale", type=int, choices=(1, 2, 3, 4), default=1,
                   help="with --gl soft: draw at 1/N size and enlarge (faster, coarser)")
    p.add_argument("--cwd", default=None, help="guest working directory (default: the user's home)")
    p.add_argument("--then", default=None, metavar="CMD", help="guest shell command to run afterwards")
    p.add_argument("--guest-timeout", type=float, default=120)
    p = es.add_parser("launch", parents=[common],
                      help="(re)start a guest program as meego on the factory display")
    p.add_argument("path")
    p.add_argument("app_args", nargs="*")
    p.add_argument("--settle", type=float, default=3.0)
    p.add_argument("--gl", choices=("factory", "soft"), default="factory",
                   help="soft: EGL/GLES2 over the factory Mesa GLX for this process (QEMU only, SIMULATED)")
    p.add_argument("--gl-scale", type=int, choices=(1, 2, 3, 4), default=1,
                   help="with --gl soft: draw at 1/N size and enlarge (faster, coarser)")
    p.add_argument("--cwd", default=None, help="guest working directory (default: the user's home)")
    p = es.add_parser("logs", parents=[common], help="guest or host logs")
    p.add_argument("source", choices=sorted(list(GUEST_LOGS) + list(HOST_LOGS)))
    p.add_argument("-n", "--lines", type=int, default=50)
    p.add_argument("--grep", default=None, help="fixed string to keep")
    p = es.add_parser("test", parents=[common],
                      help="automated tests in the guest: smoke, input, conformance (see emulator_test.py)")
    p.add_argument("--suite", default=None, help="comma list of smoke, input, audio, conformance, lifecycle, all "
                   "(default smoke,conformance)")
    p.add_argument("--app", action="append", default=None, metavar="ID|PATH.ini",
                   help="app profile id or conformance.ini (repeatable; default: every runnable profile)")
    p.add_argument("--suite-file", action="append", default=None, metavar="PATH.py",
                   help="a suite from another repository (repeatable; alone, it runs only that suite)")
    p.add_argument("--build", default=None, help="directory for ${BUILD} stage sources ")
    p.add_argument("--results", default=None, help="results directory (default STATE/tests/<time>)")
    p.add_argument("--no-snapshot", action="store_true", help="isolate by cleanup only")
    p.add_argument("--fresh-base", action="store_true", help="re-save the test-base snapshot first")
    p.add_argument("--no-bundle", action="store_true", help="no diagnostic bundle on failure")
    p.add_argument("--no-start", action="store_true", help="fail instead of starting a headless guest")
    p.add_argument("--keep-running", action="store_true", help="leave a guest this command started running")
    p.add_argument("--keep-state", action="store_true", help="leave the guest as the last probe left it")
    p.add_argument("--smp", type=int, default=1, help="vCPUs if this command starts the guest")
    p.add_argument("--memory", type=int, default=2048, help="MiB if this command starts the guest")
    es.add_parser("apps", parents=[common], help="the apps this guest knows how to run, build and test")
    p = es.add_parser("run", parents=[common], help="build, install and (re)start one app: APP is an id from `apps`")
    p.add_argument("app", metavar="APP|PATH.ini")
    p.add_argument("--build", default=None, metavar="DIR", help="use the files in DIR instead of building")
    p.add_argument("--no-build", action="store_true", help="reinstall the last build")
    p.add_argument("--gl-scale", type=int, choices=(1, 2, 3, 4), default=1, help="software GL drawing scale")
    p.add_argument("--screenshot", default=None, metavar="PNG", help="save the panel once the window is up")
    p = es.add_parser("play", parents=[common], help="repeat an input sequence: key, tap, drag, wait, window, gone, "
                      "shot, inject, sh (one step per line)")
    p.add_argument("file")
    p.add_argument("--shots", default=None, metavar="DIR", help="where `shot NAME` saves (default STATE/shots)")
    p = es.add_parser("diag", parents=[common], help="collect logs, processes, windows and a screenshot in one .tar.gz")
    p.add_argument("-o", "--output", default=None)
    p = es.add_parser("bench", parents=[common],
                      help="speed on this computer: start, frame rate, CPU, memory (never real hardware's numbers)")
    p.add_argument("--app", action="append", default=None, metavar="ID|PATH.ini")
    p.add_argument("--build", default=None, help="directory for ${BUILD} stage sources")
    p.add_argument("--seconds", type=float, default=12, help="how long to watch each app draw")
    p.add_argument("--gl-scale", type=int, action="append", choices=(1, 2, 3, 4), default=None,
                   help="software GL drawing scale; repeat to compare")
    p.set_defaults(suite=None, results=None, no_snapshot=False, fresh_base=False, no_bundle=True, keep_state=False)
    p = es.add_parser("snapshot", parents=[common], help="whole-VM snapshots: save|load|list|delete TAG")
    p.add_argument("action", choices=("save", "load", "list", "delete"))
    p.add_argument("tag", nargs="?")
    p.add_argument("--note", default=None)
    p = es.add_parser("scenario", parents=[common],
                      help="virtual vehicle scenarios: list | apply NAME | clear | restart-stubs")
    p.add_argument("action", choices=("list", "apply", "clear", "restart-stubs"))
    p.add_argument("name", nargs="?")
    p = es.add_parser("audio", parents=[common], help="prerecorded microphone: mic FILE.wav | stop | status")
    p.add_argument("action", choices=("mic", "stop", "status"))
    p.add_argument("file", nargs="?")
    es.add_parser("home", parents=[common], help="factory HOME in front (confirms the start-up notice)")
    p = es.add_parser("adapter", parents=[common], help="SIMULATED phone-projection adapter and phone on USB")
    p.add_argument("action", choices=ADAPTER_ACTIONS)
    p.add_argument("--fps", type=int, default=15, help="simulated video rate")
    p.add_argument("--no-audio", action="store_true", help="the simulated phone sends no media audio")
    p.add_argument("--idr-delay", type=float, default=0.0, help="seconds the simulated phone takes to answer "
                   "a keyframe request")
    emu.set_defaults(func=None, emulator=True)
    return es


def dispatch(args):
    name = getattr(args, "emulator_command", None)
    if not name:
        raise DevkitError("usage", "genesisctl emulator {%s}" % ",".join(sorted(COMMANDS)),
                          exit_code=EXIT_USAGE)
    if not hasattr(args, "json"):
        args.json = False
    return COMMANDS[name](args, Engine())
