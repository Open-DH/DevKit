# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
"""Test suites that live outside the DevKit: ``genesisctl emulator test --suite-file PATH.py``.

The file defines ``NAME = "my-suite"`` and ``run(ctx)``. It gets the same guest, snapshot
isolation, report, evidence and exit codes as the built-in suites. ``ctx`` is a Context; its
public names below are the interface other repositories rely on (docs/suites.md).
"""
import importlib.util
import os
import re
import time

from .emulator_test import HOME_WINDOWS, PANEL, TEST_DIR, X_ENV, q, region_digest
from .errors import DevkitError, EXIT_USAGE
from .paths import QEMU_DIR

#: Raised when a name in the interface changes meaning or goes away.
INTERFACE = 1
SHIM_DIR = "/home/meego/opendh/qemu-bin"


def load(path):
    """(name, module) of a suite file, or a usage error that says what is wrong with it."""
    path = os.path.abspath(path)
    if not os.path.isfile(path):
        raise DevkitError("usage", "no such suite file %s" % path, exit_code=EXIT_USAGE)
    spec = importlib.util.spec_from_file_location(
        "opendh_suite_" + re.sub(r"\W", "_", os.path.basename(path)[:-3]), path)
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except Exception as err:
        raise DevkitError("usage", "%s does not load: %s: %s" % (path, type(err).__name__, err),
                          exit_code=EXIT_USAGE)
    name = getattr(mod, "NAME", None)
    if not callable(getattr(mod, "run", None)) or not isinstance(name, str) or not name:
        raise DevkitError("usage", "%s must define NAME = \"...\" and run(ctx)" % path, exit_code=EXIT_USAGE)
    need = getattr(mod, "INTERFACE", INTERFACE)
    if need != INTERFACE:
        raise DevkitError("usage", "%s needs suite interface %s; this DevKit has %d" % (path, need, INTERFACE),
                          exit_code=EXIT_USAGE)
    return name, mod


class Adapter(object):
    """The SIMULATED adapter and phone (qemu/adapter.py, qemu/stubs/cpc200_sim.py)."""

    def __init__(self, sdir):
        from . import emulator
        self._a, self._sdir = emulator._load("adapter"), sdir

    def attach(self, fps=15, audio=True, idr_delay=0.0):
        """Plug it in. idr_delay: seconds the phone takes to answer a keyframe request."""
        return self._a.adapter_attach(self._sdir, fps=fps, audio=audio, idr_delay=idr_delay)

    def detach(self):
        return self._a.adapter_detach(self._sdir)

    def _ctl(self, word):
        reply = self._a.adapter_ctl(self._sdir, word)
        if not reply.get("ok"):
            raise DevkitError("adapter", "%s: %s" % (word, reply.get("error") or "no adapter is attached"))
        return reply

    def status(self):
        """attached, streaming, clip, mic, voices, counts (messages from the program under test)."""
        return self._ctl("status")

    def plug(self):
        return self._ctl("plug")

    def unplug(self):
        return self._ctl("unplug")

    def host_ui(self):
        """The phone asks for the factory screen (its car icon)."""
        return self._ctl("host-ui")

    def mic(self, on):
        return self._ctl("mic-on" if on else "mic-off")

    def voice(self, kind, on):
        """A second audio stream: "nav" (48 kHz stereo) or "voice" (16 kHz mono)."""
        if kind not in ("nav", "voice"):
            raise ValueError("kind is \"nav\" or \"voice\"")
        return self._ctl("%s-%s" % (kind, "on" if on else "off"))

    def duck(self, on):
        """The adapter asks for low music (0.1) under a prompt, or for the normal level again."""
        return self._ctl("duck" if on else "unduck")

    def events(self):
        """Everything recorded since attach(), oldest first."""
        return self._a.adapter_events(self._sdir)


class Context(object):
    INTERFACE = INTERFACE

    def __init__(self, runner, name, build_dir=None):
        self._r, self._g, self.name = runner, runner.g, name
        self.build_dir = os.path.abspath(build_dir) if build_dir else None
        self.label = "QEMU / SIMULATED peers"
        self.home_windows, self.panel = HOME_WINDOWS, PANEL
        self._adapter = None

    # results
    def check(self, name, ok, detail=None, expected=False):
        """One judged result. expected=True: a known defect; passing then fails the run."""
        return bool(self._r.check(self.name, self.name, name, ok, self.label, detail, expected))

    def skip(self, name, reason):
        self._r.r.skip(self.name, self.name, name, reason)
        self.log("  SKIP %s: %s" % (name, reason))

    def observe(self, name, detail=None):
        self._r.r.observe(self.name, self.name, name, self.label, detail)

    def measure(self, name, value):
        self._r.r.measures[name] = value

    def result_dir(self, name=""):
        return self._r.r.dir(self.name, name) if name else self._r.r.dir(self.name)

    def log(self, text):
        self._r.emit(text)

    # guest
    def restore(self):
        """Back to the saved factory HOME; programs and files of this suite are gone."""
        self._r.restore()

    def ensure_home(self):
        return self._r.ensure_home()

    def push(self, files):
        """[(host path, guest path, mode)] -> {guest path: sha256 as read back in the guest}."""
        return {f["file"]: f["sha256"] for f in self._g.push(list(files))["files"]}

    def run(self, command, timeout=30):
        """(exit code, output) of a root shell command."""
        return self._g.run(command, timeout)

    def out(self, command, timeout=30):
        return self._g.out(command, timeout)

    def wait(self, fn, timeout, step=0.3):
        """(first true value of fn(), seconds), or (None, seconds) after the timeout."""
        return self._g.wait(fn, timeout, step=step)

    def pids(self, name):
        return self._g.pids(name)

    def window(self, name):
        return self._g.window(name)

    def front(self):
        return self._g.front()

    def on_home(self):
        return self._g.front() in HOME_WINDOWS

    def frame(self):
        return self._g.frame()

    def digest(self, frame, region=None):
        """Equal digests mean identical pixels. region: (x, y, w, h)."""
        return region_digest(frame, region or (0, 0) + PANEL)

    def screenshot(self, name):
        return self._g.screenshot(os.path.join(self.result_dir(), name + ".png"))

    def tap(self, x, y):
        self._g.tap(x, y)

    def key(self, name):
        self._g.key(name)

    def cover(self, name, seconds):
        """A SIMULATED factory window (such as AppCamera) over the panel for some seconds."""
        self._g.push([(os.path.join(QEMU_DIR, "guest", "opendh-qemu-cover.py"), TEST_DIR + "/cover", 0o755)])
        self._g.run("%s setsid python %s/cover %s %d </dev/null >/dev/null 2>&1 & true"
                    % (X_ENV, TEST_DIR, q(name), seconds))

    def install_media_shims(self):
        """The software stand-ins for the hardware video pipeline and the digital audio output.

        Returns the guest directory to put first on the PATH of the program under test.
        """
        guest = os.path.join(QEMU_DIR, "guest")
        self._g.push([(os.path.join(guest, "opendh-qemu-gst-launch.py"), SHIM_DIR + "/gst-launch-0.10", 0o755),
                      (os.path.join(guest, "asoundrc.qemu"), "/home/meego/.asoundrc", 0o644)])
        self._g.run("chown -R meego:meego /home/meego/opendh /home/meego/.asoundrc")
        return SHIM_DIR

    @property
    def adapter(self):
        if self._adapter is None:
            self._adapter = Adapter(self._r.sdir)
        return self._adapter


def run_file(runner, name, mod, build_dir):
    ctx = Context(runner, name, build_dir)
    run = runner.eng.run
    if run.attached(runner.sdir):
        run.detach(runner.sdir)
    runner.restore()
    t0 = time.time()
    try:
        mod.run(ctx)
    except Exception as err:                 # a broken suite is a failed check, not a lost report
        import traceback
        ctx.check("the suite runs to its end", False, {"error": "%s: %s" % (type(err).__name__, err),
                                                       "traceback": traceback.format_exc()[-2000:]})
    finally:
        if run.attached(runner.sdir):
            run.detach(runner.sdir)
        ctx.measure(name + "_suite_s", round(time.time() - t0, 1))
