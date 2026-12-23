# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
"""``genesisctl emulator test``: automated tests in the QEMU virtual head unit.

The guest is the factory MeeGo userspace (UISH, dhavn_wm, the OEM apps) on the
factory kernel; every peer of it (MICOM, LCD links, touch, keys) is SIMULATED
(docs/emulator.md). A pass here means the app behaved in the
factory userspace on a virtual machine. It never proves SGX535 rendering, MICOM
timing, audio hardware or acceptance on real hardware.

Suites (``--suite``, default ``smoke,conformance``):

  smoke        the guest is ready and healthy: UISH and HOME up, the three MICOM
               input nodes, /dev/micom traffic, HOME answers a key, a tap
               navigates, nothing in the factory crash-loops
  input        the knob through the factory and App Kit paths, both directions,
               several detents, rapid reversals, push, long push (hello)
  conformance  per app profile (opendh_apps/*/conformance.ini, or a path): deploy, launch, window, steady, foreground file,
               knob, touch, HOME, a factory button, a factory screen over it,
               single copy, relaunch, crash and recovery, repeated deploy, logs
  lifecycle    alias of conformance without the input probes

``--suite-file PATH.py`` runs a suite kept in another repository (devkit/emulator_suite.py).

Isolation: on the snapshot-capable machine (``--micom-link uart``, the default)
every app starts from the same saved VM state ("test-base", the factory HOME
screen); otherwise the runner cleans up the app's processes and files and says
so. Readiness is checked by observable state (processes, windows, logs), never
by a bare sleep; the waits below are upper bounds.

On a failure the runner saves a screenshot, the app log, the factory logs, the X
window tree and the process list under the run's results directory.
"""

import configparser
import hashlib
import json
import os
import re
import shlex
import sys
import time

from .errors import DevkitError, EXIT_GENERIC, EXIT_USAGE
from .paths import QEMU_DIR, WS

sys.path.insert(0, QEMU_DIR)
from ppm import read_ppm, write_png  # noqa: E402

#: Directories of app profiles besides opendh_apps/*/conformance.ini.
PROFILE_DIRS = []
SUITES = ("smoke", "input", "audio", "conformance", "lifecycle")
#: Suites an add-on registers: name -> (runs in "all", fn(runner, args)).
EXTRA_SUITES = {}
#: The Runner subclass that has their methods, if any.
RUNNER = None
DEFAULT_SUITES = ("smoke", "conformance")
BASE_SNAPSHOT = "test-base"
X_ENV = "DISPLAY=:0 XAUTHORITY=/home/meego/.Xauthority"
# For shell pipelines: an env prefix only reaches the first command of a pipeline.
X_EXPORT = "export DISPLAY=:0 XAUTHORITY=/home/meego/.Xauthority;"
TEST_DIR = "/tmp/odh-test"          # guest: per-app logs and exit-code files
CLK_TCK = 100.0                     # guest USER_HZ
PANEL = (1280, 720)
# The factory screens a test expects in front (WM_NAME of the top full-panel window).
HOME_WINDOWS = ("AppHomeMenu",)
#: Kernel lines that mean a process crashed during a probe.
CRASH_RE = re.compile(r"segfault at|general protection|Out of memory|Killed process")
#: App-log lines that are an error (case-insensitive) unless the profile allows them.
ERROR_RE = re.compile(r"\b(error|fatal|segmentation fault|assert(ion)? fail|abort(ed)?)\b", re.I)


def q(s):
    return "'" + str(s).replace("'", "'\\''") + "'"


# ---------------------------------------------------------------- the guest

class Guest(object):
    """Thin, observable operations on the running guest (serial shell + QMP)."""

    def __init__(self, eng, sdir, asset_root=None, log=None, profile="usa-sop-10.031"):
        self.eng, self.sdir, self.asset_root, self.profile = eng, sdir, asset_root, profile
        self.log = log or (lambda msg: None)
        self._sh = None

    # The serial shell is one session for the whole run (opening one costs ~0.3 s).
    def shell(self):
        if self._sh is None:
            self._sh = self.eng.gs.GuestShell(os.path.join(self.sdir, "serial.sock"), timeout=60)
            self._sh.__enter__()
        return self._sh

    def close(self):
        if self._sh is not None:
            try:
                self._sh.__exit__(None, None, None)
            except Exception:
                pass
            self._sh = None

    def reopen(self):
        self.close()
        return self.shell()

    def run(self, command, timeout=30):
        try:
            return self.shell().run(command, timeout=timeout)
        except self.eng.gs.GuestShellError:
            # a snapshot load or a stuck command: one fresh session, then give up
            return self.reopen().run(command, timeout=timeout)

    def out(self, command, timeout=30):
        return self.run(command, timeout)[1]

    def push(self, pairs, timeout=120):
        return self.shell().push(pairs, timeout=timeout)

    # input
    def key(self, *names, hold=0.1, gap=0.25):
        self._quiet(self.eng.run.cmd_key, _ns(self, names=list(names), hold=hold, gap=gap))

    def tap(self, x, y, hold=0.15):
        self._quiet(self.eng.run.cmd_tap, _ns(self, x=x, y=y, to_x=None, to_y=None, hold=hold))

    @staticmethod
    def _quiet(fn, ns):
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            return fn(ns)

    # screen
    def frame(self):
        """The panel as (width, height, RGB bytes), straight from QEMU's screendump."""
        tmp = os.path.join(self.sdir, "test-frame.ppm")
        if os.path.exists(tmp):
            os.unlink(tmp)
        self.eng.run.monitor(self.sdir, "screendump %s" % tmp)
        for _ in range(50):
            if os.path.exists(tmp) and os.path.getsize(tmp) >= PANEL[0] * PANEL[1] * 3:
                break
            time.sleep(0.05)
        return read_ppm(tmp)

    def screenshot(self, path):
        w, h, rgb = self.frame()
        write_png(path, w, h, rgb)
        return path

    # windows
    def window(self, name):
        """{"id", "viewable", "override", "geometry": [x, y, w, h]} or None."""
        rc, text = self.run("%s xwininfo -name %s 2>/dev/null" % (X_EXPORT, q(name)), timeout=15)
        if rc != 0 or "Window id" not in text:
            return None
        return _parse_xwininfo(text)

    def front(self):
        """WM_NAME of the topmost viewable full-panel window that is not dhavn_wm's OSD."""
        text = self.out(
            "%s xwininfo -root -children 2>/dev/null | sed -n 's/^ *\\(0x[0-9a-f]*\\) .*/\\1/p' | "
            "while read w; do xwininfo -id $w 2>/dev/null | grep -E 'Window id|Map State|Width|Height'"
            " | tr '\\n' ' '; echo; done" % X_EXPORT, timeout=30)
        for line in text.splitlines():
            m = re.search(r'Window id: (0x[0-9a-f]+) "([^"]*)".*Width: (\d+).*Height: (\d+).*Map State: (\w+)',
                          line)
            if not m:
                continue
            name, w, h, state = m.group(2), int(m.group(3)), int(m.group(4)), m.group(5)
            if state == "IsViewable" and w >= PANEL[0] and h >= PANEL[1] and name != "dhavn_wm":
                return name
        return None

    def wait(self, fn, timeout, step=0.2):
        """Poll fn() until it is truthy; (value, seconds) or (None, timeout)."""
        t0 = time.time()
        while True:
            v = fn()
            if v:
                return v, round(time.time() - t0, 3)
            if time.time() - t0 >= timeout:
                return None, round(time.time() - t0, 3)
            time.sleep(step)

    # processes
    def pids(self, name):
        return [int(p) for p in self.out("pidof -x %s" % q(name)).split() if p.isdigit()]

    def cpu_ticks(self, pid):
        text = self.out("cat /proc/%d/stat 2>/dev/null" % pid)
        if ")" not in text:
            return None
        f = text.rsplit(")", 1)[1].split()
        return int(f[11]) + int(f[12])

    def dmesg_lines(self):
        return int(self.out("dmesg | wc -l").strip() or 0)

    def dmesg_since(self, n):
        return self.out("dmesg | tail -n +%d" % (n + 1)).splitlines()


def _ns(guest, **kw):
    import argparse
    base = {"profile": guest.profile, "state_dir": guest.sdir, "asset_root": guest.asset_root}
    base.update(kw)
    ns = argparse.Namespace(**base)
    return ns


def _parse_xwininfo(text):
    def num(label):
        m = re.search(label + r":\s+(-?\d+)", text)
        return int(m.group(1)) if m else None
    m = re.search(r"Window id: (0x[0-9a-f]+)", text)
    return {"id": m.group(1) if m else None,
            "viewable": "IsViewable" in text,
            "override": bool(re.search(r"Override Redirect State: yes", text)),
            "geometry": [num("Absolute upper-left X"), num("Absolute upper-left Y"),
                         num("Width"), num("Height")]}


def _wav_tail_hz(path, nbytes, rate=44100):
    """Zero-crossing frequency of the last nbytes of a QEMU wav (S16LE stereo)."""
    import struct
    try:
        with open(path, "rb") as f:
            f.seek(-min(nbytes, os.path.getsize(path) - 44), 2)
            data = f.read()
    except (OSError, ValueError):
        return None
    n = len(data) // 4
    left = struct.unpack("<%dh" % (2 * n), data[:4 * n])[0::2]
    sound = [i for i, v in enumerate(left) if abs(v) > 200]
    if not sound:
        return 0
    seg = left[sound[0]:sound[-1] + 1]
    zc = sum(1 for a, b in zip(seg, seg[1:]) if a < 0 <= b)
    return int(round(zc * float(rate) / max(1, len(seg))))


def region_digest(frame, region):
    """SHA-256 of a [x, y, w, h] crop of a frame: equal digests = identical pixels."""
    w, h, rgb = frame
    x0, y0, rw, rh = region
    hsh = hashlib.sha256()
    for y in range(y0, min(h, y0 + rh)):
        hsh.update(rgb[(y * w + x0) * 3:(y * w + min(w, x0 + rw)) * 3])
    return hsh.hexdigest()[:16]


def mean_luma(frame):
    w, h, rgb = frame
    step = 97 * 3
    vals = [rgb[i] * 3 + rgb[i + 1] * 6 + rgb[i + 2] for i in range(0, len(rgb) - 2, step)]
    return sum(vals) / (10.0 * max(1, len(vals)))


# ---------------------------------------------------------------- results

class Results(object):
    def __init__(self, root):
        self.root = root
        os.makedirs(root, exist_ok=True)
        self.checks = []
        self.measures = {}

    def add(self, suite, subject, name, ok, label, detail=None, expected=False):
        item = {"suite": suite, "subject": subject, "check": name, "ok": bool(ok), "label": label,
                "expected_defect": bool(expected), "detail": detail}
        self.checks.append(item)
        return bool(ok)

    def skip(self, suite, subject, name, reason):
        self.checks.append({"suite": suite, "subject": subject, "check": name, "ok": None,
                            "label": "SKIPPED", "expected_defect": False, "detail": {"reason": reason}})

    def observe(self, suite, subject, name, label, detail=None):
        """Recorded, not judged: never counted as a pass."""
        self.checks.append({"suite": suite, "subject": subject, "check": name, "ok": None,
                            "label": "OBSERVATION; " + label, "expected_defect": False, "detail": detail})

    def dir(self, *parts):
        d = os.path.join(self.root, *parts)
        os.makedirs(d, exist_ok=True)
        return d

    def summary(self):
        real = [c for c in self.checks if c["ok"] is not None and not c["expected_defect"]]
        known = [c for c in self.checks if c["expected_defect"] and c["ok"] is False]
        fixed = [c for c in self.checks if c["expected_defect"] and c["ok"]]
        return {"passed": sum(1 for c in real if c["ok"]), "failed": sum(1 for c in real if not c["ok"]),
                "skipped": sum(1 for c in self.checks if c["label"] == "SKIPPED"),
                "observations": sum(1 for c in self.checks if c["label"].startswith("OBSERVATION")),
                "known_defects": len(known), "now_fixed": len(fixed),
                "ok": all(c["ok"] for c in real) and not fixed}


# ---------------------------------------------------------------- app profiles

def load_profile(path):
    """A kit conformance profile plus its optional [qemu] section."""
    ini = configparser.ConfigParser(interpolation=None)
    ini.read(path)
    a = ini["app"]
    qs = ini["qemu"] if ini.has_section("qemu") else {}

    def qget(key, default=""):
        return qs.get(key, default) if qs else default
    prof = {
        "id": a.get("id", os.path.basename(path)[:-4]),
        "title": a.get("title", ""),
        "window": a.get("window", ""),
        "geometry": [int(x) for x in a.get("geometry", "0 0 1280 720").split()],
        "argv": shlex.split(a.get("argv", "")),
        "cwd": a.get("cwd", "/home/meego"),
        "stage": [[x.strip() for x in l.split("->")] for l in a.get("stage", "").splitlines() if "->" in l],
        "exit_codes": [int(x) for x in a.get("exit_codes", "0 20").split()],
        "nav_key": qget("nav_key", "media"),
        "path": path,
        "runnable": (qget("runnable", "yes").lower() in ("yes", "true", "1")) and
                    a.getboolean("runnable", True) if not qs or "runnable" not in qs else
                    qget("runnable").lower() in ("yes", "true", "1"),
        "reason": qget("reason", a.get("reason", "")),
        "gl": qget("gl", "factory"),
        "probes": qget("probes", "").split() or None,
        "expected_failures": [l.strip() for l in qget("expected_failures", "").splitlines() if l.strip()],
        "knob": qget("knob", "alive"),          # direction | screen | alive | leaves
        "touch": qget("touch", "alive"),        # leaves | screen | alive | none
        "push": qget("push", "alive"),          # leaves | alive
        "kit": qget("kit", "yes").lower() in ("yes", "true", "1"),   # logs `[odh] leave reason=`
        "region": [int(x) for x in qget("region", "0 93 1280 627").split()],
        "start_timeout": float(qget("start_timeout", "25")),
        "single": qget("single", "yes").lower() in ("yes", "true", "1"),
        "allow_log": qget("allow_log", ""),
        "tap": [int(x) for x in qget("tap", "640 400").split()],
        "env": qget("env", ""),
        "build_cmd": " ".join(qget("build", "").split()),
        "deps": [[x.strip() for x in l.split("->")] for l in qget("stage", "").splitlines() if "->" in l],
        "pre": qget("pre", ""),
    }
    return prof


def profile_paths(ids=None):
    """Registered profile directories and every opendh_apps/*/conformance.ini."""
    found = {}
    for root in PROFILE_DIRS:
        if os.path.isdir(root):
            for name in sorted(os.listdir(root)):
                if name.endswith(".ini"):
                    p = load_profile(os.path.join(root, name))
                    found[p["id"]] = os.path.join(root, name)
    apps = os.path.join(WS, "opendh_apps")
    if os.path.isdir(apps):
        for name in sorted(os.listdir(apps)):
            p = os.path.join(apps, name, "conformance.ini")
            if os.path.isfile(p):
                found.setdefault(load_profile(p)["id"], p)
    if not ids:
        return found
    out = {}
    for i in ids:
        if i.endswith(".ini") and os.path.isfile(i):
            out[load_profile(i)["id"]] = os.path.abspath(i)
        elif i in found:
            out[i] = found[i]
        else:
            raise DevkitError("usage", "no app profile %r (have %s)" % (i, ", ".join(sorted(found))),
                              exit_code=EXIT_USAGE)
    return out


def resolve(src, prof, build, asset_root):
    src = src.replace("${DIR}", os.path.dirname(os.path.abspath(prof["path"])))
    src = src.replace("${WS}", WS).replace("${ASSETS}", asset_root or WS)
    if build:
        src = src.replace("${BUILD}", build)
    return src


def stage_pairs(prof, build, asset_root):
    """[(local, guest, mode)] for every staged file; directories are expanded."""
    pairs = []
    # a [qemu] stage line replaces an [app] line with the same guest path
    for dst, src in {d: s for s, d in prof["stage"] + prof["deps"]}.items():
        local = resolve(src, prof, build, asset_root)
        if "${BUILD}" in local or not os.path.exists(local):
            raise LookupError("stage source missing: %s" % local)
        if os.path.isdir(local):
            for root, _dirs, files in os.walk(local):
                for f in sorted(files):
                    lp = os.path.join(root, f)
                    pairs.append((lp, os.path.join(dst, os.path.relpath(lp, local)),
                                  0o755 if os.access(lp, os.X_OK) else 0o644))
        else:
            pairs.append((local, dst, 0o755))
    if prof["argv"][0] not in [p[1] for p in pairs]:
        raise LookupError("the staged files do not include %s" % prof["argv"][0])
    return pairs


# ---------------------------------------------------------------- app control

class App(object):
    def __init__(self, guest, prof):
        self.g, self.p = guest, prof
        self.exe = prof["argv"][0]
        self.name = os.path.basename(self.exe)
        self.log = "%s/%s.log" % (TEST_DIR, self.name)
        self.rcfile = "%s/%s.rc" % (TEST_DIR, self.name)

    def launch(self, kill_first=True):
        """Start as meego on :0 under a shell that records the exit status."""
        env = X_ENV
        if self.p["gl"] == "soft":
            env += " LD_LIBRARY_PATH=/home/meego/opendh/qemu-gles"
        if self.p["env"]:
            env += " " + self.p["env"]
        args = " ".join(q(a) for a in self.p["argv"][1:])
        inner = "cd %s && %s %s %s >>%s 2>&1; echo $? >%s" % (
            q(self.p["cwd"]), env, q(self.exe), args, self.log, self.rcfile)
        cmd = ("mkdir -p %s; chmod 1777 %s; rm -f %s; "
               "setsid su meego -c %s </dev/null >/dev/null 2>&1 & true" % (
                   TEST_DIR, TEST_DIR, self.rcfile, q(inner)))
        if kill_first and self.pids():
            # an app can need seconds to leave on software GL, and a new copy
            # started meanwhile rightly refuses ("another instance is running")
            self.g.run("killall %s 2>/dev/null" % q(self.name))
            if not self.g.wait(lambda: not self.pids(), 12)[0]:
                self.g.run("killall -9 %s 2>/dev/null; sleep 0.5" % q(self.name))
        self.g.run(cmd)

    def pids(self):
        return self.g.pids(self.name)

    def pid(self):
        p = self.pids()
        return p[0] if p else None

    def rc(self):
        text = self.g.out("cat %s 2>/dev/null" % self.rcfile).strip()
        return int(text) if text.lstrip("-").isdigit() else None

    def wait_rc(self, timeout):
        v, dt = self.g.wait(lambda: self.rc() is not None, timeout)
        return self.rc() if v else None

    def wait_window(self, timeout=None):
        def up():
            w = self.g.window(self.p["window"])
            if w and w["viewable"]:
                return w
            return "gone" if self.rc() is not None else None     # it exited: stop waiting
        w, dt = self.g.wait(up, timeout or self.p["start_timeout"], step=0.3)
        return (None if w == "gone" else w), dt

    def wait_gone(self, timeout=3.0):
        def gone():
            w = self.g.window(self.p["window"])
            return (not w or not w["viewable"]) or None
        v, dt = self.g.wait(gone, timeout, step=0.1)
        return bool(v), dt

    def tail(self, n=20):
        return self.g.out("tail -n %d %s 2>/dev/null" % (n, self.log)).splitlines()

    def leave_line(self):
        lines = [l for l in self.g.out("grep -a 'leave reason=' %s 2>/dev/null" % self.log).splitlines()]
        return lines[-1].strip() if lines else None

    def stop(self):
        if self.pid():
            self.g.run("killall %s 2>/dev/null; sleep 0.3; killall -9 %s 2>/dev/null; true"
                       % (q(self.name), q(self.name)))
            self.g.wait(lambda: not self.g.pids(self.name), 3)
        self.g.run("rm -f /tmp/opendh/%s.lock 2>/dev/null; true" % q(self.p["id"]))


# ---------------------------------------------------------------- runner

class Runner(object):
    def __init__(self, eng, sdir, args, emit):
        self.eng, self.sdir, self.args = eng, sdir, args
        self.emit = emit
        stamp = time.strftime("%Y%m%d-%H%M%S")
        root = args.results or os.path.join(sdir, "tests", stamp)
        self.r = Results(root)
        self.g = Guest(eng, sdir, args.asset_root or os.environ.get("OPENDH_QEMU_ASSETS"), log=emit,
                       profile=args.profile)
        self.snapshots = False
        self.isolation = "cleanup"

    # ------------------------------------------------ guest preparation
    def ensure_home(self):
        """Factory HOME in front: confirm the USA notice on a fresh overlay, then HOME."""
        def home_front():
            f = self.g.front()
            return f if f in HOME_WINDOWS else None
        end = time.time() + 90          # after a fresh boot the notice ignores input for a while
        while time.time() < end:
            f = self.g.front()
            if f in HOME_WINDOWS:
                return f
            # the USA safety notice (AppStandBy draws it; Confirm at 355,640), else HOME
            if self.g.window("AppStandBy") and f in (None, "AppStandBy"):
                self.g.tap(355, 640)
            self.g.key("home")
            v, _ = self.g.wait(home_front, 8, step=0.5)
            if v:
                return v
        return self.g.front()

    def prepare_isolation(self):
        machine = self.eng.run._machine_of(self.sdir)
        if self.args.no_snapshot:
            self.isolation = "cleanup (--no-snapshot)"
            return
        if machine.get("micom_link") != "uart":
            self.isolation = "cleanup (this machine cannot snapshot: %s)" % machine
            return
        have = self.eng.run.snapshot_list(self.sdir)
        if BASE_SNAPSHOT in have and have[BASE_SNAPSHOT]["machine"] == machine and not self.args.fresh_base:
            self.snapshots = True
            self.isolation = "snapshot %s" % BASE_SNAPSHOT
            return
        front = self.ensure_home()
        if front not in HOME_WINDOWS:
            raise DevkitError("emulator_test", "the factory HOME screen does not come up (in front: %s), so there is "
                              "no state to test from" % front, hint="genesisctl emulator home, or emulator diag",
                              exit_code=EXIT_GENERIC)
        self.g.run("rm -rf %s /home/meego/opendh/apps /tmp/opendh; sync" % TEST_DIR)
        t0 = time.time()
        self.g.close()                       # no shell session inside the saved state
        self.eng.run.snapshot_save(self.sdir, BASE_SNAPSHOT, note="factory HOME, for emulator test")
        self.r.measures["snapshot_save_s"] = round(time.time() - t0, 2)
        self.snapshots = True
        self.isolation = "snapshot %s" % BASE_SNAPSHOT

    def restore(self):
        """Every app starts from the same guest state."""
        if self.snapshots:
            self.g.close()
            t0 = time.time()
            self.eng.run.snapshot_load(self.sdir, BASE_SNAPSHOT)
            # the guest clock comes back from the snapshot: set it to the host's
            self.g.reopen()
            self.g.run("date -u -s @%d >/dev/null 2>&1; true" % int(time.time()))
            self.r.measures.setdefault("snapshot_load_s", []).append(round(time.time() - t0, 2))

    # ------------------------------------------------ evidence on failure
    def bundle(self, subject, probe, app=None):
        d = self.r.dir(subject, probe)
        try:
            self.g.screenshot(os.path.join(d, "screen.png"))
        except Exception as e:
            open(os.path.join(d, "screen.error"), "w").write(repr(e))
        parts = {
            "app.log": "cat %s 2>/dev/null" % app.log if app else "true",
            "uish.log": "tail -n 80 /log_data/log/log.log",
            "messages.log": "tail -n 80 /log_data/log/messages",
            "dmesg.log": "dmesg | tail -n 60",
            "windows.txt": "%s xwininfo -root -children" % X_EXPORT,
            "ps.txt": "ps axww -o pid,ppid,stat,etime,rss,comm,args",
        }
        for name, cmd in parts.items():
            try:
                open(os.path.join(d, name), "w").write(self.g.out(cmd, timeout=30))
            except Exception as e:
                open(os.path.join(d, name), "w").write("could not collect: %r\n" % e)
        return d

    def check(self, suite, subject, name, ok, label, detail=None, expected=False, app=None, probe=None):
        if not ok and not expected and not self.args.no_bundle:
            detail = dict(detail or {}, evidence=os.path.relpath(
                self.bundle(subject, probe or re.sub(r"\W+", "-", name)[:40], app), self.r.root))
        self.r.add(suite, subject, name, ok, label, detail, expected)
        self.emit("  %s %s" % ("PASS" if ok else ("KNOWN" if expected else "FAIL"), name))
        return ok

    # ------------------------------------------------ smoke
    def suite_smoke(self):
        S, L = "smoke", "SIMULATED peers; factory userspace in QEMU"
        h = self.eng_health()
        self.check(S, "guest", "UISH, boot power status and the HOME app are up",
                   h.get("uish_pid") and h.get("boot_power") and "AppHomeMenu" in h.get("apps", []), L, h)
        devs = self.g.out("grep Name= /proc/bus/input/devices")
        names = [n for n in ("MICOM touchscreen", "MICOM Hard Keys", "MICOM Dial Encoders") if n in devs]
        self.check(S, "guest", "the three MICOM input nodes exist (touch, hard keys, dial)",
                   len(names) == 3, L, {"found": names})
        nums = self.g.out("cat /sys/class/input/event[012]/device/name")
        self.check(S, "guest", "event0 is the touchscreen, event1 the hard keys, event2 the dial (the factory's numbers)",
                   re.search(r"touchscreen\s+.*Hard Keys\s+.*Dial Encoders", nums), L, {"names": nums.split("\n")})
        link = self.g.out("readlink /dev/micom; readlink /dev/ttyAM3; readlink /dev/ttyAM4").split()
        frames = self.micom_frames()
        self.check(S, "guest", "micommanager talks to the MICOM stub over /dev/micom",
                   frames["from_guest"] > 0 and frames["to_guest"] > 0, L,
                   dict(frames, links=link))
        front = self.ensure_home()
        self.check(S, "guest", "factory HOME is in front (notice confirmed if shown)", front in HOME_WINDOWS,
                   L, {"front": front})
        f = self.g.frame()
        self.check(S, "guest", "the panel is not black (mean luma > 8)", mean_luma(f) > 8, L,
                   {"mean_luma": round(mean_luma(f), 1)})
        # a tap navigates away from HOME, HOME comes back
        before = region_digest(f, [0, 93, 1280, 627])
        # a profile names another spot when its home screen has no tile there
        self.g.tap(*self.eng.prepare.load_profile(self.g.profile).get("home_tap", [937, 255]))
        v, dt = self.g.wait(lambda: region_digest(self.g.frame(), [0, 93, 1280, 627]) != before or None, 8, 0.4)
        self.check(S, "guest", "a tap on HOME changes the factory screen", bool(v), L,
                   {"seconds": dt, "front": self.g.front()})
        self.g.key("home")
        v, dt = self.g.wait(lambda: (self.g.front() in HOME_WINDOWS) or None, 8, 0.4)
        self.check(S, "guest", "the HOME key returns to factory HOME", bool(v), L, {"seconds": dt})
        # knob in the factory: one detent moves the HOME focus, the opposite one restores it
        self.g.wait(lambda: None, 1.0)
        a = region_digest(self.g.frame(), [0, 93, 1280, 627])
        self.g.key("cw")
        time.sleep(0.8)
        b = region_digest(self.g.frame(), [0, 93, 1280, 627])
        self.g.key("ccw")
        time.sleep(0.8)
        c = region_digest(self.g.frame(), [0, 93, 1280, 627])
        self.check(S, "guest", "factory HOME: knob cw moves the focus, ccw moves it back",
                   a != b and a == c, L, {"before": a, "after_cw": b, "after_ccw": c})
        crashes = [l for l in self.g.out("dmesg").splitlines() if CRASH_RE.search(l)]
        loops = self.crash_loops()
        self.check(S, "guest", "no factory process is crash-looping beyond the known CAMERA loop",
                   not [n for n in loops if n not in KNOWN_FACTORY_LOOPS], L,
                   {"respawning": loops, "kernel_crash_lines": crashes[-10:],
                    "known": sorted(KNOWN_FACTORY_LOOPS)})

        # MICOM car-interface event -> factory: ignition on reaches the OEM apps
        n = self.g.out("grep -a -c . /log_data/log/log.log").strip() or "0"
        self.inject("8390", "0901")
        v, dt = self.g.wait(lambda: "IGN ON" in self.g.out(
            "tail -n +%s /log_data/log/log.log | grep -a 'EVT_IGN_CHANGED'" % n) or None, 8, 0.5)
        self.check(S, "guest", "a MICOM ignition-on event (8390 0901) reaches the factory apps",
                   bool(v), L + "; event meaning observed in QEMU, not measured in a vehicle",
                   {"seconds": dt})
        self.inject("8390", "0900")

    def inject(self, cmd, payload):
        import socket
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(5)
        s.connect(os.path.join(self.sdir, "micom-spi.ctl"))
        s.sendall(("%s %s\n" % (cmd, payload)).encode())
        s.shutdown(socket.SHUT_WR)
        reply = s.recv(64)
        s.close()
        return reply

    def eng_health(self):
        from .emulator import GUEST_LOGS
        lines = [l.strip() for l in self.g.out(
            "pidof UIStateManagerDaemon; ls /app/bin | while read b; do pidof $b >/dev/null && echo app:$b; "
            "done; grep -a -o 'Power Status in Boot is [A-Za-z ]*' %s | tail -1" % GUEST_LOGS["uish"]).splitlines()
            if l.strip()]
        h = {"uish_pid": None, "apps": [], "boot_power": None}
        for l in lines:
            if l.startswith("app:"):
                h["apps"].append(l[4:])
            elif l.startswith("Power Status"):
                h["boot_power"] = l.replace("Power Status in Boot is ", "")
            elif l.split()[0].isdigit():
                h["uish_pid"] = int(l.split()[0])
        return h

    def micom_frames(self):
        counts = {"from_guest": 0, "to_guest": 0, "requests": {}}
        path = os.path.join(self.sdir, "micom-spi.jsonl")
        started = self.started()
        try:
            for line in open(path):
                rec = json.loads(line)
                if rec.get("t", 0) < started:
                    continue
                if rec.get("dir") == "from-guest":
                    counts["from_guest"] += 1
                    counts["requests"][rec["cmd"]] = counts["requests"].get(rec["cmd"], 0) + 1
                elif rec.get("dir") == "to-guest":
                    counts["to_guest"] += 1
        except (OSError, ValueError):
            pass
        counts["requests"] = dict(sorted(counts["requests"].items(), key=lambda kv: -kv[1])[:8])
        return counts

    def started(self):
        try:
            return json.load(open(os.path.join(self.sdir, "run.json")))["started"]
        except (OSError, ValueError, KeyError):
            return 0

    def crash_loops(self):
        """Factory processes started more than twice since boot (UISH restarts them)."""
        # Only this boot: the run overlay keeps the log across boots, and the boot
        # gate marks each boot's start in it.
        text = self.g.out("L=/log_data/log/log.log; n=$(grep -a -n 'opendh-qemu-gate: boot' $L | tail -1 | cut -d: -f1);"
                          " tail -n +${n:-1} $L | grep -a -o 'Start Process : [A-Za-z_]*'"
                          " | sort | uniq -c | sort -rn | head -n 12")
        out = []
        for line in text.splitlines():
            parts = line.split()
            if len(parts) >= 5 and parts[0].isdigit() and int(parts[0]) > 2:
                out.append(parts[-1])
        return out

    # ------------------------------------------------ audio
    def suite_audio(self):
        """Virtual audio: card layout, playback, mixer, host output, a prerecorded mic.

        SIMULATED throughout: QEMU's Intel HDA is not the hardware's Cirrus codec, the
        loopback is not a real microphone, and the ML7213 is never opened (no
        DMA in QEMU: a stream on it never returns).
        """
        S, L = "audio", "SIMULATED: QEMU Intel HDA + snd-aloop, not the real audio path"
        machine = self.eng.run._machine_of(self.sdir)
        mode = machine.get("audio", "none")
        if mode == "off":
            self.r.skip(S, "audio", "audio suite", "this guest was started with --audio off")
            return
        helper = TEST_DIR + "/opendh-qemu-audio"
        self.g.run("mkdir -p %s" % TEST_DIR)
        self.g.push([(os.path.join(QEMU_DIR, "guest", "opendh-qemu-audio.py"), helper, 0o755)])
        A = "python %s" % helper
        cards = self.g.out("cat /proc/asound/cards")
        self.check(S, "audio", "card 0 is the HDA controller and card 1 the ML7213 (the factory numbering)",
                   re.search(r"^ ?0 \[Intel", cards, re.M) and re.search(r"^ ?1 \[ml7213", cards, re.M),
                   L, {"cards": cards.strip().splitlines()[::2]})
        self.g.run("%s tone %s/tone.raw 440 1" % (A, TEST_DIR), timeout=60)
        wav = os.path.join(self.sdir, "audio-out.wav")
        size0 = os.path.getsize(wav) if mode == "wav" and os.path.exists(wav) else 0
        t0 = time.time()
        rc, out = self.g.run("aplay -q -D plughw:0,0 -f S16_LE -c2 -r 48000 -t raw %s/tone.raw" % TEST_DIR,
                             timeout=20)
        dt = round(time.time() - t0, 2)
        self.check(S, "audio", "a 1 s tone plays to card 0 and the stream ends on time (0.8-4 s)",
                   rc == 0 and 0.8 <= dt <= 4, L, {"rc": rc, "seconds": dt, "out": out.strip()[-200:]})
        if mode == "wav":
            time.sleep(0.5)
            grown = os.path.getsize(wav) - size0 if os.path.exists(wav) else 0
            hz = _wav_tail_hz(wav, grown)
            self.check(S, "audio", "the host WAV received the tone (about 440 Hz)",
                       grown > 100000 and hz and abs(hz - 440) < 15, L, {"bytes": grown, "hz": hz})
        rc, out = self.g.run("amixer -c 0 sset Master 50% unmute >/dev/null; amixer -c 0 sget Master; "
                             "amixer -c 0 sset Master mute >/dev/null; amixer -c 0 sget Master; "
                             "amixer -c 0 sset Master 100% unmute >/dev/null")
        self.check(S, "audio", "the card 0 Master control takes a volume and mute and reads them back",
                   rc == 0 and "[50%]" in out and "[off]" in out, L, {"out": out.strip()[-300:]})
        loop = self.g.out("%s loop-load" % A, timeout=30)
        self.check(S, "audio", "snd-aloop loads as the virtual microphone card", "loop_card=5" in loop, L,
                   {"out": loop.strip()})
        rc, out = self.g.run("%s roundtrip %s/tone.raw %s/cap.raw" % (A, TEST_DIR, TEST_DIR), timeout=40)
        got = dict(kv.split("=", 1) for kv in out.split() if "=" in kv)
        hz = int(got.get("hz", 0) or 0)
        self.check(S, "audio", "the prerecorded tone comes back from the loopback capture (440 Hz)",
                   abs(hz - 440) < 15 and int(got.get("rms", 0)) > 1000, L, got)
        if got.get("first_sound_ms") not in (None, "None"):
            self.r.measures["loopback_first_sound_ms"] = int(got["first_sound_ms"]) - 300
        rc, out = self.g.run("%s streams %s/tone.raw" % (A, TEST_DIR), timeout=30)
        self.check(S, "audio", "two playback streams run at once (loopback substreams 0 and 1)",
                   rc == 0 and "rcs=0,0" in out, L, {"out": out.strip()})
        loops = self.crash_loops()
        services = self.g.out("pidof GSTAudioRouterWrapper pulseaudio; true").split()
        self.r.observe(S, "audio", "factory audio services after the probes", L,
                   {"pids": services, "respawning": loops,
                    "note": "hda-checker (rc.local) aborts on the QEMU codec: it drives Cirrus NIDs"})

    # ------------------------------------------------ input (hello)
    def suite_input(self, build, ids=None):
        """Direction, detents, reversals, push, long push, wheel keys on an Xlib app that draws
        its knob state (hello by default; --app PATH.ini picks another build of it)."""
        S = "input"
        paths = profile_paths(ids or ["hello"])
        prof = load_profile(list(paths.values())[0])
        app = App(self.g, prof)
        self.restore()
        try:
            self.deploy(prof, self.own_build(prof, build))
        except LookupError as e:
            self.r.skip(S, "hello", "input suite", str(e))
            return
        L = "SIMULATED knob (QMP PS/2 -> input bridge -> MICOM dial node); hello's Xlib fallback"
        region = prof["region"]
        app.launch()
        w, dt = app.wait_window()
        if not self.check(S, "hello", "hello maps its window", bool(w), L, {"seconds": dt}, app=app):
            return
        time.sleep(1.0)
        shot = lambda: region_digest(self.g.frame(), region)
        d0 = shot()

        def turn(*names, gap=0.25, want=None):
            """The picture after a turn; with want, up to 3 s for that picture to come."""
            self.g.key(*names, gap=gap)
            time.sleep(0.6)
            end, got = time.time() + 3, shot()
            while want and got != want and time.time() < end:
                time.sleep(0.3)
                got = shot()
            return got
        d1 = turn("cw")
        d3 = turn("cwx2")
        d1b = turn("ccwx2")
        self.check(S, "hello", "evdev fallback: cw x1 changes the counter", d1 != d0, L, {"d0": d0, "d1": d1},
                   app=app)
        self.check(S, "hello", "evdev fallback: cw x3 then ccw x2 = cw x1 (direction kept, several detents)",
                   d1b == d1 and d3 != d1, L, {"cw1": d1, "cw3": d3, "cw3_ccw2": d1b}, app=app)
        d2 = turn("cw")
        dr = turn("ccw", "cw", "ccw", "cw", "ccw", "cw", gap=0.03, want=d2)
        self.check(S, "hello", "evdev fallback: six rapid alternating detents leave the counter unchanged",
                   dr == d2, L, {"before": d2, "after": dr}, app=app)
        dfast = turn("cwx4", gap=0.02)
        dback = turn("ccwx4", gap=0.02, want=dr)
        self.check(S, "hello", "evdev fallback: 4 fast detents each way return to the same counter",
                   dback == dr and dfast != dr, L, {"before": dr, "after_cw4": dfast, "after_ccw4": dback},
                   app=app)
        # push = back (hello's rule); long push = back too
        self.g.key("push")
        gone, dt = app.wait_gone(3)
        rc = app.wait_rc(3)
        self.check(S, "hello", "knob push leaves with reason back", gone and "reason=back" in
                   (app.leave_line() or ""), L, {"seconds": dt, "rc": rc, "leave": app.leave_line()}, app=app)
        app.launch()
        app.wait_window()
        time.sleep(0.8)
        self.g.key("long-push")
        gone, dt = app.wait_gone(3)
        self.check(S, "hello", "long push leaves with reason back", gone and "reason=back" in
                   (app.leave_line() or ""), L, {"seconds": dt, "leave": app.leave_line()}, app=app)
        # factory receives the knob too (nothing grabs it)
        app.launch()
        app.wait_window()
        time.sleep(0.8)
        uish0 = self.g.out("wc -l </log_data/log/log.log").strip()
        self.g.key("cw")
        time.sleep(0.8)
        new = self.g.out("tail -n +%s /log_data/log/log.log | grep -a -c -i -E 'jog|rotary|dial|ccp' "
                         "2>/dev/null; true" % uish0).strip()
        self.r.observe(S, "hello", "UISH also logs the knob turn while hello is in front",
                       "nothing grabs the knob in QEMU", {"uish_dial_lines": new})
        app.stop()
        # wheel and other keys
        app.launch()
        app.wait_window()
        time.sleep(0.8)
        self.g.key("vol-up", "next")
        time.sleep(0.8)
        self.check(S, "hello", "steering-wheel keys (vol-up, next) do not close the app",
                   bool(app.pid()) and not app.wait_gone(0.5)[0], L, {"pid": app.pid()}, app=app)
        app.stop()

    # ------------------------------------------------ conformance
    def deploy(self, prof, build):
        pairs = stage_pairs(prof, build, self.g.asset_root)
        if prof["gl"] == "soft":
            from .emulator import _gles_build, GLES_GUEST, GLES_LIBS
            libs = _gles_build()
            pairs += [(l, "%s/%s" % (GLES_GUEST, n), 0o755) for l, n in zip(libs, GLES_LIBS)]
        t0 = time.time()
        res = self.push_pairs(pairs)
        if prof["pre"]:
            self.g.run(prof["pre"])
        self.g.run("chown -R meego:meego /home/meego/opendh 2>/dev/null; mkdir -p %s; chmod 1777 %s"
                   % (TEST_DIR, TEST_DIR))
        return res, round(time.time() - t0, 2)

    def push_pairs(self, pairs):
        out, batch, size = [], [], 0
        limit = 400 << 20
        for p in pairs:
            n = os.path.getsize(p[0])
            if batch and size + n > limit:
                out.append(self.g.push(batch))
                batch, size = [], 0
            batch.append(p)
            size += n
        if batch:
            out.append(self.g.push(batch))
        return out

    def own_build(self, prof, build):
        """--build DIR as given; without it, build with the app's recipe as `emulator run` does."""
        from . import emulator_dx
        root = self.g.asset_root or WS
        out = os.path.join(self.sdir, "build", prof["id"])
        if build or not emulator_dx.build_command(prof, out, root):
            return build
        emulator_dx.build(prof, out, root)
        return out

    def suite_conformance(self, ids, build, with_input=True):
        S = "conformance"
        for pid, path in profile_paths(ids).items():
            prof = load_profile(path)
            if ids is None and not prof["runnable"]:
                self.r.skip(S, pid, "app", prof["reason"] or "not runnable in QEMU")
                self.emit("%s: not runnable in QEMU (%s)" % (pid, prof["reason"]))
                continue
            if not prof["runnable"] and ids:
                self.r.skip(S, pid, "app", prof["reason"] or "not runnable in QEMU")
                continue
            self.emit("%s:" % pid)
            try:
                try:
                    app_build = self.own_build(prof, build)
                except DevkitError as e:
                    self.check(S, pid, "build", False, "BUILD", {"error": e.message[-1500:]})
                    continue
                self.conform(prof, app_build, with_input)
            except LookupError as e:
                self.r.skip(S, pid, "deploy", str(e))
                self.emit("  SKIP %s" % e)
            except Exception as e:   # a harness error is a failed check, never a crash of the run
                self.check(S, pid, "harness error", False, "HARNESS", {"error": repr(e)})

    def conform(self, prof, build, with_input):
        S, pid = "conformance", prof["id"]
        L = "QEMU: factory userspace, SIMULATED peers" + (", software GLES2 (--gl soft)"
                                                         if prof["gl"] == "soft" else "")
        exp = prof["expected_failures"]
        probes = prof["probes"] or ["deploy", "launch", "steady", "foreground", "knob", "touch", "home",
                                    "nav", "cover", "single", "relaunch", "crash", "redeploy", "logs"]
        if not with_input:
            probes = [p for p in probes if p not in ("knob", "touch")]
        app = App(self.g, prof)
        # A software-GL frame can take a second or more, and an app leaves between
        # frames: allow 9 s there. The time taken is always in the details.
        lim = self.leave_limit = 9 if prof["gl"] == "soft" else 3
        self.restore()
        dmesg0 = self.g.dmesg_lines()
        t0 = time.time()
        res, secs = self.deploy(prof, build)
        files = [f for r in res for f in r["files"]]
        self.check(S, pid, "deploy: %d file(s) installed with matching SHA-256, no reboot" % len(files),
                   bool(files), L, {"seconds": secs, "files": [(f["file"], f["sha256"][:12]) for f in files][:12]},
                   app=app, probe="deploy")
        self.r.measures.setdefault("deploy_s", {})[pid] = secs

        def start(tag):
            app.launch()
            w, dt = app.wait_window()
            return w, dt

        w, dt = start("launch")
        self.r.measures.setdefault("launch_to_window_s", {})[pid] = dt
        good = bool(w) and w["override"] and w["geometry"] == prof["geometry"]
        if not self.check(S, pid, "launch: one override-redirect %dx%d+%d+%d window within %.0f s"
                          % (prof["geometry"][2], prof["geometry"][3], prof["geometry"][0], prof["geometry"][1],
                             prof["start_timeout"]), good, L,
                          {"window": w, "seconds": dt, "log": app.tail(8)}, "launch" in exp, app=app,
                          probe="launch"):
            app.stop()
            return
        shot = self.r.dir(pid)
        try:
            self.g.screenshot(os.path.join(shot, "launched.png"))
        except Exception:
            pass
        time.sleep(1.0)
        pid_now = app.pid()

        def alive():
            return app.pid() == pid_now and bool(app.wait_window(0.1)[0])

        if "steady" in probes:
            k0, t_0 = self.g.cpu_ticks(pid_now), time.time()
            time.sleep(3.0)
            k1, span = self.g.cpu_ticks(pid_now), time.time() - t_0
            cpu = None if k0 is None or k1 is None else round(100.0 * (k1 - k0) / CLK_TCK / span, 1)
            self.check(S, pid, "steady: still up after 3 s with dhavn_wm and UISH running", alive(), L,
                       {"cpu_pct_guest": cpu}, "steady" in exp, app=app, probe="steady")
            self.r.measures.setdefault("idle_cpu_pct", {})[pid] = cpu
        if "foreground" in probes and prof["kit"]:
            fg = self.g.out("cat /tmp/opendh/foreground 2>/dev/null").strip()
            self.check(S, pid, "foreground: /tmp/opendh/foreground names the app while it runs",
                       fg == prof["id"], L, {"foreground": fg}, "foreground" in exp, app=app, probe="foreground")
        if "knob" in probes:
            self.probe_knob(prof, app, alive, L, exp)
        if "touch" in probes and prof["touch"] != "none":
            self.probe_touch(prof, app, alive, L, exp)
            if not app.pid():
                start("after-touch")
                time.sleep(0.8)
        for probe, key in (("home", "home"), ("nav", prof["nav_key"])):
            if probe not in probes:
                continue
            if not app.pid():
                start(probe)
                time.sleep(0.8)
            t_0 = time.time()
            self.g.key(key)
            gone, dt = app.wait_gone(lim)
            rc = app.wait_rc(max(0.5, lim - (time.time() - t_0)))
            front = self.g.front()
            leave = app.leave_line() if prof["kit"] else None
            factory = front not in (prof["window"], None)
            ok = gone and rc in prof["exit_codes"] and factory
            self.check(S, pid, "%s: key %s leaves within %d s, exit code in %s, a factory screen in front"
                       % (probe, key, lim, prof["exit_codes"]), ok, L,
                       {"window_gone": gone, "seconds": dt, "rc": rc, "front": front, "leave": leave,
                        "log": app.tail(6)}, probe in exp, app=app, probe=probe)
            if probe == "home" and gone:
                hf = front in HOME_WINDOWS
                self.check(S, pid, "home: the factory HOME screen is the one in front", hf, L, {"front": front},
                           "home-front" in exp, app=app, probe="home-front")
            app.stop()
            self.ensure_home()
        if "cover" in probes:
            self.g.push([(os.path.join(QEMU_DIR, "guest", "opendh-qemu-cover.py"), TEST_DIR + "/cover", 0o755)])
            start("cover")
            time.sleep(1.0)
            t_0 = time.time()
            self.g.run("%s setsid python %s/cover AppCamera 8 </dev/null >/dev/null 2>&1 & true"
                       % (X_ENV, TEST_DIR))
            gone, dt = app.wait_gone(lim + 1)
            self.check(S, pid, "cover: a factory window named AppCamera over the panel removes ours within %d s" % (lim + 1),
                       gone, L + "; SIMULATED camera window (opendh-qemu-cover)", {"seconds": dt, "rc": app.rc(),
                                                                         "log": app.tail(6)},
                       "cover" in exp, app=app, probe="cover")
            self.g.run("pkill -f %s/cover; true" % TEST_DIR)
            app.stop()
        if "single" in probes and prof["single"]:
            start("single")
            first = app.pid()
            app.launch(kill_first=False)
            rc2 = app.wait_rc(6)
            self.check(S, pid, "single copy: a second start exits and the first keeps running",
                       rc2 is not None and app.pid() == first, L, {"first": first, "second_rc": rc2,
                                                                   "now": self.g.pids(app.name)},
                       "single" in exp, app=app, probe="single")
            app.stop()
        if "relaunch" in probes:
            start("relaunch-1")
            p1 = app.pid()
            app.stop()
            w2, dt2 = start("relaunch-2")
            p2 = app.pid()
            self.check(S, pid, "relaunch: stopped and started again, a new process maps the window",
                       bool(w2) and p2 and p2 != p1, L, {"pids": [p1, p2], "seconds": dt2},
                       "relaunch" in exp, app=app, probe="relaunch")
        if "crash" in probes:
            if not app.pid():
                start("crash")
            p1 = app.pid()
            self.g.run("kill -SEGV %s" % p1)
            rc = app.wait_rc(5)
            gone, _ = app.wait_gone(3)
            front = self.g.front()
            self.check(S, pid, "crash: SIGSEGV is detected (exit status 139) and the window goes",
                       rc == 139 and gone, L, {"rc": rc, "front": front}, "crash" in exp, app=app, probe="crash")
            self.ensure_home()
            w3, dt3 = start("recover")
            self.check(S, pid, "crash recovery: the app starts again after the crash (no stale lock)",
                       bool(w3), L, {"seconds": dt3, "log": app.tail(6)}, "recover" in exp, app=app,
                       probe="recover")
            app.stop()
        if "redeploy" in probes:
            times = []
            ok = True
            for i in range(3):
                t_0 = time.time()
                self.deploy(prof, build)
                w4, _ = start("redeploy-%d" % i)
                times.append(round(time.time() - t_0, 2))
                ok = ok and bool(w4)
            self.check(S, pid, "redeploy: deploy + launch 3 times in a row without a reboot", ok, L,
                       {"seconds": times}, "redeploy" in exp, app=app, probe="redeploy")
            self.r.measures.setdefault("redeploy_launch_s", {})[pid] = times
            app.stop()
        if "logs" in probes:
            log = self.g.out("cat %s 2>/dev/null" % app.log).splitlines()
            allow = re.compile(prof["allow_log"]) if prof["allow_log"] else None
            errs = [l for l in log if ERROR_RE.search(l) and not (allow and allow.search(l))
                    and "SIGSEGV" not in l]
            kern = [l for l in self.g.dmesg_since(dmesg0) if CRASH_RE.search(l)
                    and app.name[:15] not in l]
            self.check(S, pid, "logs: no error lines in the app log (outside the crash probe)", not errs, L,
                       {"errors": errs[:10], "lines": len(log)}, "logs" in exp, app=app, probe="logs")
            self.check(S, pid, "logs: no other process crashed during the probes (kernel log)", not kern, L,
                       {"kernel": kern[:10]}, "kernel" in exp, app=app, probe="kernel")
            open(os.path.join(self.r.dir(pid), "app.log"), "w").write("\n".join(log) + "\n")
        app.stop()
        self.r.measures.setdefault("app_total_s", {})[pid] = round(time.time() - t0, 1)

    def probe_knob(self, prof, app, alive, L, exp):
        S, pid = "conformance", prof["id"]
        region = prof["region"]
        if prof["knob"] == "leaves":
            self.g.key("cw")
            gone, dt = app.wait_gone(self.leave_limit)
            self.check(S, pid, "knob: a turn leaves the app", gone, L + "; SIMULATED knob",
                       {"seconds": dt, "rc": app.rc(), "log": app.tail(4)}, "knob" in exp, app=app, probe="knob")
            app.stop()
            app.launch()
            app.wait_window()
            time.sleep(0.8)
            return
        d0 = region_digest(self.g.frame(), region)
        self.g.key("cwx2")
        time.sleep(0.8)
        d1 = region_digest(self.g.frame(), region)
        self.g.key("ccwx2")
        time.sleep(0.8)
        d2 = region_digest(self.g.frame(), region)
        if prof["knob"] == "direction":
            ok = d1 != d0 and d2 == d0 and alive()
            name = "knob: cw x2 changes the screen and ccw x2 restores it (direction kept)"
        elif prof["knob"] == "screen":
            ok = d1 != d0 and alive()
            name = "knob: cw x2 changes the screen and the app stays up"
        else:
            ok = alive()
            name = "knob: the app stays up through cw x2 and ccw x2"
        self.check(S, pid, name, ok, L + "; SIMULATED knob", {"d0": d0, "cw2": d1, "ccw2": d2},
                   "knob" in exp, app=app, probe="knob")

    def probe_touch(self, prof, app, alive, L, exp):
        S, pid = "conformance", prof["id"]
        region = prof["region"]
        d0 = region_digest(self.g.frame(), region)
        self.g.tap(*prof["tap"])
        if prof["touch"] == "leaves":
            gone, dt = app.wait_gone(self.leave_limit)
            ok, detail = gone, {"seconds": dt, "leave": app.leave_line()}
            name = "touch: a tap in the app area is Back (the app leaves)"
        else:
            time.sleep(0.8)
            d1 = region_digest(self.g.frame(), region)
            ok = alive() and (d1 != d0 if prof["touch"] == "screen" else True)
            detail = {"d0": d0, "d1": d1}
            name = "touch: a tap %s" % ("changes the screen" if prof["touch"] == "screen" else
                                        "is delivered and the app stays up")
        self.check(S, pid, name, ok, L + "; SIMULATED touch", detail, "touch" in exp, app=app, probe="touch")

    # ------------------------------------------------ report
    def write(self, meta):
        summary = self.r.summary()
        report = dict(meta, summary=summary, isolation=self.isolation, measures=self.r.measures,
                      checks=self.r.checks, results_dir=self.r.root)
        with open(os.path.join(self.r.root, "report.json"), "w") as f:
            json.dump(report, f, indent=1, default=str)
        lines = ["# QEMU virtual HU test report", "",
                 "%s. Suites: %s. Isolation: %s. Machine: %s." % (
                     time.strftime("%Y-%m-%d %H:%M %Z"), ", ".join(meta["suites"]), self.isolation,
                     meta.get("machine")), "",
                 "All results are QEMU/SIMULATED: factory userspace, simulated MICOM and inputs, "
                 "no SGX535, no audio hardware.", "",
                 "**%d passed, %d failed, %d skipped, %d known defects%s**" % (
                     summary["passed"], summary["failed"], summary["skipped"], summary["known_defects"],
                     ", %d expected failures now pass" % summary["now_fixed"] if summary["now_fixed"] else ""),
                 "", "| Suite | Subject | Check | Result |", "|---|---|---|---|"]
        for c in self.r.checks:
            res = ("observed" if c["label"].startswith("OBS") else "skip") if c["ok"] is None else ("pass" if c["ok"] else ("known defect" if c["expected_defect"]
                                                                       else "**FAIL**"))
            if c["ok"] and c["expected_defect"]:
                res = "**NOW FIXED** (update the profile)"
            ev = (c.get("detail") or {}).get("evidence") if isinstance(c.get("detail"), dict) else None
            lines.append("| %s | %s | %s | %s%s |" % (c["suite"], c["subject"], c["check"].replace("|", "/"), res,
                                                     " ([evidence](%s))" % ev if ev else ""))
        lines += ["", "Measures: `%s`" % json.dumps(self.r.measures, default=str)]
        open(os.path.join(self.r.root, "report.md"), "w").write("\n".join(lines) + "\n")
        return report


#: Factory processes that respawn in every QEMU boot because their hardware is absent
#: (they are in its log): the camera app.
KNOWN_FACTORY_LOOPS = {"AppCamera", "CAMERA", "AppDvrs"}


def run_tests(eng, sdir, args, emit):
    from . import emulator_suite
    files = [emulator_suite.load(p) for p in getattr(args, "suite_file", None) or ()]
    default = "" if files and not args.app else ",".join(DEFAULT_SUITES)
    suites = [s.strip() for s in (args.suite or default).split(",") if s.strip()]
    known = SUITES + tuple(EXTRA_SUITES)
    bad = [s for s in suites if s not in known + ("all",)]
    if bad:
        raise DevkitError("usage", "unknown suite %s (have %s, all)" % (",".join(bad), ", ".join(known)),
                          exit_code=EXIT_USAGE)
    if "all" in suites:
        suites = ["smoke", "input", "audio"] + [n for n, (every, _) in EXTRA_SUITES.items() if every] + ["conformance"]
    ids = args.app or None
    if ids and not set(suites) & {"conformance", "lifecycle", "input"}:
        suites.append("conformance")
    runner = (RUNNER or Runner)(eng, sdir, args, emit)
    t0 = time.time()
    meta = {"suites": suites + [n for n, _ in files], "apps": ids, "machine": eng.run._machine_of(sdir),
            "scenario": json.load(open(os.path.join(sdir, "run.json"))).get("scenario"),
            "build": args.build, "started": t0, "label": "QEMU / SIMULATED"}
    try:
        runner.prepare_isolation()
        emit("isolation: %s; results %s" % (runner.isolation, runner.r.root))
        if "smoke" in suites:
            emit("smoke:")
            runner.restore()
            runner.suite_smoke()
        if "audio" in suites:
            emit("audio:")
            runner.restore()
            runner.suite_audio()
        for name, (_, fn) in EXTRA_SUITES.items():
            if name in suites:
                emit("%s:" % name)
                fn(runner, args)
        for name, mod in files:
            emit("%s:" % name)
            emulator_suite.run_file(runner, name, mod, args.build)
        if "input" in suites:
            emit("input (hello):")
            runner.suite_input(args.build, ids)
        if "conformance" in suites or "lifecycle" in suites:
            runner.suite_conformance(ids, args.build, with_input="conformance" in suites)
        if runner.snapshots and not args.keep_state:
            runner.restore()
    finally:
        meta["elapsed_s"] = round(time.time() - t0, 1)
        report = runner.write(meta)
        runner.g.close()
    return report
