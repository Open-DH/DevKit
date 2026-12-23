# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
"""The emulator's host side: the QEMU command line, the serial shell protocol, the
transfer disk, input codes, controller rules, scenarios and the test runner's helpers.

No guest and no firmware: these run against fakes.
"""
import argparse
import contextlib
import hashlib
import importlib.util
import io
import json
import math
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import types
import unittest
import wave
from unittest import mock

from devkit import emulator, emulator_bench, emulator_dx as dx, emulator_test as et, standalone
from devkit.errors import DevkitError, EXIT_OFFLINE

QEMU = emulator.QEMU_DIR
GUEST_SCRIPTS = sorted(os.path.join(QEMU, "guest", n) for n in os.listdir(os.path.join(QEMU, "guest"))
                       if n.endswith(".py"))


def load(name, *path):
    spec = importlib.util.spec_from_file_location(name, os.path.join(QEMU, *path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class NoNetwork(object):
    """Fail the test if anything opens an AF_INET/AF_INET6 socket."""

    def __enter__(self):
        self.real = socket.socket

        def guarded(family=socket.AF_INET, *a, **kw):
            if family in (socket.AF_INET, socket.AF_INET6):
                raise AssertionError("emulator code opened a network socket")
            return self.real(family, *a, **kw)
        socket.socket = guarded
        return self

    def __exit__(self, *exc):
        socket.socket = self.real


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = standalone.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class LocalOnlyTest(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp(prefix="emu-state-")

    def test_stopped_emulator_fails_locally(self):
        with NoNetwork():
            code, out, _ = run_cli("--json", "emulator", "--state-dir", self.state, "status")
        self.assertEqual(code, EXIT_OFFLINE)
        payload = json.loads(out)
        self.assertFalse(payload["running"])
        self.assertFalse(payload["vehicle_contact"])
        with NoNetwork():
            code, out, _ = run_cli("--json", "emulator", "--state-dir", self.state, "shell", "-c", "true")
        self.assertEqual(code, EXIT_OFFLINE)
        self.assertEqual(json.loads(out)["error"]["code"], "emulator_not_running")
        with NoNetwork():
            code, _, _ = run_cli("emulator", "--state-dir", self.state, "deploy", __file__ + ":/tmp/x")
        self.assertEqual(code, EXIT_OFFLINE)


class QemuCommandTest(unittest.TestCase):
    def test_guest_has_no_network_and_only_unix_sockets(self):
        eng = emulator.Engine()
        prof = eng.prepare.load_profile("usa-sop-10.031")
        sdir = tempfile.mkdtemp(prefix="emu-cmd-")
        cmd = eng.run.build_command(prof, {"kernel": ("/k/vmlinuz", "x")}, sdir, headless=True,
                                    accel="tcg")
        joined = " ".join(cmd)
        self.assertIn("-nic none", joined)
        for word in ("hostfwd", "tcp:", "-netdev", "user,", "tap,", "-vnc 0", "-vnc :"):
            self.assertNotIn(word, joined)
        chardevs = [cmd[i + 1] for i, w in enumerate(cmd) if w == "-chardev"]
        self.assertTrue(chardevs)
        for c in chardevs:
            self.assertTrue(c.startswith("socket,") and ",path=" + sdir in c, c)
        self.assertIn("model=OPENDH XFER", joined)

    def test_kernel_measures_its_own_delay_loop(self):
        # lpj= is the speed of the head unit's processor; on a faster host it stops the boot
        eng = emulator.Engine()
        for name in ("usa-sop-10.031", "kr-sop-10.065", "gcc-sop-014"):
            prof = eng.prepare.load_profile(name)
            self.assertIn("lpj=", prof["factory_cmdline"])
            for stage in eng.run.STAGES:
                words = eng.run.cmdline(prof, stage).split()
                self.assertFalse([w for w in words if w.startswith("lpj=")], (name, stage))
                self.assertIn("root=/dev/sda2", words)

    def test_compat_layers_are_named_and_default(self):
        eng = emulator.Engine()
        for name in eng.prepare.DEFAULT_COMPAT:
            self.assertIn(name, eng.prepare.COMPAT_PATCHES)
        for name in ("input-bridge", "xfer-recv"):
            src = eng.prepare.COMPAT_PATCHES[name]["source"]
            self.assertTrue(os.path.isfile(src), src)


class RegionRules(unittest.TestCase):
    """The simulated controller names the same country as the profile."""
    eng = emulator.Engine()

    def country(self, prof, rules=None):
        with tempfile.TemporaryDirectory() as d:
            path = self.eng.run.region_rules(prof, d, rules or self.eng.run.DEFAULT_RULES)
            if path == "none":
                return path
            with open(path) as f:
                doc = json.load(f)
        return next(r for r in doc["rules"] if r["on"] == "0204")["reply"][0]

    def test_each_profile_gets_its_own_country(self):
        for name, want in (("usa-sop-10.031", 1), ("kr-sop-10.065", 0), ("gcc-sop-014", 4)):
            prof = self.eng.prepare.load_profile(name)
            self.assertEqual(prof["micom_params"]["country"], want)
            self.assertEqual(self.country(prof), ["8204", "00%02x00000000000000" % want])

    def test_a_model_follows_the_country(self):
        with tempfile.TemporaryDirectory() as d:
            stock = os.path.join(d, "stock.json")
            with open(self.eng.run.DEFAULT_RULES) as f:
                doc = dict(json.load(f), model="na-2015")
            with open(stock, "w") as f:
                json.dump(doc, f)
            with mock.patch.object(self.eng.run, "DEFAULT_RULES", stock):
                for country, want in ((0, "kor-2015"), (4, "mes-2015"), (5, None)):
                    with open(self.eng.run.region_rules({"micom_params": {"country": country}}, d, stock)) as f:
                        self.assertEqual(json.load(f)["model"], want)

    def test_your_own_rules_are_used_as_they_are(self):
        prof = self.eng.prepare.load_profile("gcc-sop-014")
        self.assertEqual(self.country(prof, "none"), "none")
        self.assertEqual(self.eng.run.region_rules(prof, "/nonexistent", "mine.json"), "mine.json")


class FakeGuest(threading.Thread):
    """A Unix-socket 'serial shell' that answers guestshell's marker protocol.

    It echoes each line (like a tty with echo on), then prints the start
    marker, the canned output, the end marker with the exit code and the
    prompt in one write: the case that once made run() wait for a newline.
    """

    def __init__(self, path, output=b"hello\r\n", code=0):
        threading.Thread.__init__(self)
        self.daemon = True
        self.output, self.code = output, code
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(path)
        self.srv.listen(1)
        self.commands = []

    def run(self):
        conn, _ = self.srv.accept()
        buf = b""
        while True:
            data = conn.recv(4096)
            if not data:
                return
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                text = line.decode()
                conn.sendall(line + b"\r\n")
                if '__S_""' not in text:
                    continue
                tok = text.split('__S_""', 1)[1].split(";", 1)[0]
                self.commands.append(text.split("; ", 2)[2].rsplit("; echo __E_", 1)[0])
                conn.sendall(b"__S_" + tok.encode() + b"\r\n" + self.output +
                             b"__E_" + tok.encode() + b" " + str(self.code).encode() + b"\r\nsh-3.2# ")


class GuestShellTest(unittest.TestCase):
    def setUp(self):
        self.gs = emulator.Engine().gs
        self.dir = tempfile.mkdtemp(prefix="emu-gs-")
        self.sock = os.path.join(self.dir, "serial.sock")

    def test_marker_protocol_and_exit_code(self):
        guest = FakeGuest(self.sock, output=b"line one\r\nline two\r\n", code=3)
        guest.start()
        with self.gs.GuestShell(self.sock, timeout=5) as sh:
            rc, out = sh.run("echo something")
        self.assertEqual(rc, 3)
        self.assertEqual(out, "line one\nline two\n")
        self.assertEqual(guest.commands, ["echo something"])

    def test_the_line_is_valid_shell_also_for_a_background_command(self):
        for command in ("sleep 0 &", "true", "echo a; true & "):
            sh, sent = self.gs.GuestShell(self.sock, timeout=1), []
            sh._drain = lambda quiet: b""
            sh._send = sent.append
            sh._until = lambda marker, timeout: b"%s 0\n" % marker
            sh.run(command)
            r = subprocess.run(["sh", "-n", "-c", sent[1]], stderr=subprocess.PIPE, text=True)
            self.assertEqual((r.returncode, r.stderr), (0, ""), command)

    def test_second_user_is_refused_while_locked(self):
        FakeGuest(self.sock).start()
        with self.gs.GuestShell(self.sock, timeout=5):
            with self.assertRaises(self.gs.GuestShellError):
                self.gs.GuestShell(self.sock).__enter__()

    def test_push_writes_a_checked_tar_before_running_the_receiver(self):
        xfer = os.path.join(self.dir, "xfer.raw")
        with open(xfer, "wb") as f:
            f.truncate(1 << 20)
        src = os.path.join(self.dir, "app.bin")
        with open(src, "wb") as f:
            f.write(os.urandom(5000))
        want = hashlib.sha256(open(src, "rb").read()).hexdigest()

        def fake_run(command, timeout=None):
            # Stand-in for the guest receiver: parse what the host wrote.
            raw = open(xfer, "rb").read()
            head = raw[:512].split(b"\0")[0].split()
            self.assertEqual(head[0], b"OPENDHX1")
            seq, length, digest = int(head[1]), int(head[2]), head[3].decode()
            self.assertIn("--expect-seq %d" % seq, command)
            data = raw[512:512 + length]
            self.assertEqual(hashlib.sha256(data).hexdigest(), digest)
            tar = tarfile.open(fileobj=io.BytesIO(data))
            m = tar.getmembers()[0]
            self.assertEqual((m.name, m.mode, m.uid), ("opt/app/app.bin", 0o755, 0))
            blob = tar.extractfile(m).read()
            rec = {"file": "/" + m.name, "bytes": len(blob), "mode": "755",
                   "sha256": hashlib.sha256(blob).hexdigest()}
            done = {"done": True, "seq": seq, "files": 1, "payload_sha256": digest}
            return 0, json.dumps(rec) + "\n" + json.dumps(done) + "\n"

        sh = self.gs.GuestShell(self.sock)
        sh.run = fake_run
        result = sh.push([(src, "/opt/app/app.bin", 0o755)])
        self.assertEqual(result["files"][0]["sha256"], want)
        result = sh.push([(src, "/opt/app/app.bin", 0o755)])
        self.assertEqual(result["summary"]["seq"], 2)

    def test_push_rejects_a_guest_checksum_mismatch(self):
        xfer = os.path.join(self.dir, "xfer.raw")
        with open(xfer, "wb") as f:
            f.truncate(1 << 20)
        src = os.path.join(self.dir, "a")
        open(src, "w").write("x")
        sh = self.gs.GuestShell(self.sock)
        sh.run = lambda c, timeout=None: (0, json.dumps({"file": "/a", "sha256": "0" * 64, "bytes": 1}) +
                                          "\n" + json.dumps({"done": True, "seq": 1}) + "\n")
        with self.assertRaises(self.gs.GuestShellError):
            sh.push([(src, "/a", None)])


class GuestScriptsTest(unittest.TestCase):
    """Scripts that run inside the guest must stay ASCII and free of Python 3 syntax."""

    def test_ascii_and_no_python3_only_syntax(self):
        self.assertEqual(len(GUEST_SCRIPTS), 6)
        for path in GUEST_SCRIPTS:
            with open(path, "rb") as f:
                text = f.read().decode("ascii")
            self.assertIsNone(re.search(r"(?<![\w\"'-])[fF][\"']|\bnonlocal |\byield from|\basync def|:=|\bprint [^(]", text), path)


# QEMU qcode -> the Linux key code the guest's atkbd reports for it.
QCODE_LINUX = {"h": 35, "up": 103, "down": 108, "left": 105, "right": 106, "ret": 28,
               "backspace": 14, "bracket_left": 26, "bracket_right": 27, "m": 50, "r": 19,
               "n": 49, "u": 22, "v": 47, "0": 11, "dot": 52, "comma": 51, "minus": 12,
               "equal": 13}


class InputBridgeTest(unittest.TestCase):
    """The guest input bridge turns host keys into the head unit's button codes."""

    def bridge(self):
        return load("odh_qemu_input", "guest", "opendh-qemu-input.py")

    def test_the_tablet_is_unbound_once_the_driver_has_loaded(self):
        mod, tries, got = self.bridge(), [], io.StringIO()
        got.close = lambda: None

        def opener(path, mode):
            tries.append(path)
            if len(tries) < 4:
                raise IOError(2, "not there yet")
            return got
        mod.open, mod.log = opener, lambda text: None
        self.assertTrue(mod.usb_bind("2-1:1.0", "unbind"))
        self.assertEqual((len(tries), got.getvalue()), (4, "2-1:1.0"))
        del tries[:]
        self.assertFalse(mod.usb_bind("2-1:1.0", "unbind", seconds=0))

    def test_every_named_key_reaches_its_code(self):
        mod = self.bridge()
        keys = emulator.Engine().run.KEYS
        want = {"home": 37, "up": 72, "down": 80, "left": 75, "right": 77,
                "push": 82, "media": 27, "radio": 26, "map": 18, "menu": 38, "voice": 59,
                "mute": 63, "next": 64, "prev": 65, "vol-down": 114, "vol-up": 115}
        for name, code in want.items():
            linux = QCODE_LINUX[keys[name]]
            self.assertEqual(mod.translate(linux, 1), [("keys", 1, code, 1)], name)
            self.assertEqual(mod.translate(linux, 0), [("keys", 1, code, 0)], name)
            self.assertEqual(mod.translate(linux, 2), [], name)  # MICOM sends no repeats
        self.assertEqual(set(keys), set(want) | {"long-push", "cw", "ccw"})

    def test_knob_turn_and_long_push(self):
        mod = self.bridge()
        keys = emulator.Engine().run.KEYS
        cw, ccw = QCODE_LINUX[keys["cw"]], QCODE_LINUX[keys["ccw"]]
        self.assertEqual(mod.translate(cw, 1), [("dial", 2, 1, 1)])     # EV_REL REL_Y +1
        self.assertEqual(mod.translate(ccw, 1), [("dial", 2, 1, -1)])
        self.assertEqual(mod.translate(cw, 0), [])
        lp = mod.translate(QCODE_LINUX[keys["long-push"]], 1)
        self.assertEqual([(c, v) for _, _, c, v in lp], [(82, 1), (69, 1), (69, 0), (82, 0)])
        self.assertEqual(mod.translate(30, 1), [])  # an unmapped key does nothing


class LaunchCommandTest(unittest.TestCase):
    def test_launch_detaches_and_quotes(self):
        cmd = emulator._launch_cmd("/home/meego/opendh/apps/hello/hello") % 2
        self.assertIn("setsid su meego -c", cmd)
        self.assertIn("DISPLAY=:0", cmd)
        self.assertIn("killall 'hello'", cmd)
        self.assertNotIn("%s", cmd)
        self.assertNotIn("LD_LIBRARY_PATH", cmd)   # factory GL unless asked

    def test_soft_gl_is_per_process(self):
        cmd = emulator._launch_cmd("/x/dash", gl="soft", cwd="/x") % 2
        self.assertIn("LD_LIBRARY_PATH=%s" % emulator.GLES_GUEST, cmd)
        self.assertIn("cd '\\''/x'\\''", cmd)


# A host harness for the shader fix-up in qemu/gles/gles2_glx.c (the GL calls are stubbed).
FIX_HARNESS = r"""
#include <stdio.h>
#include <stdlib.h>
typedef void (*proc)(void);
proc glXGetProcAddressARB(const unsigned char *n) { (void)n; return 0; }
void glClearDepth(double d) { (void)d; }
void glDepthRange(double n, double f) { (void)n; (void)f; }
#include "gles2_glx.c"
int main(void) {
    char buf[4096]; size_t n = fread(buf, 1, sizeof buf - 1, stdin); buf[n] = 0;
    char *o = odh_gles_fix_source(buf); fputs(o, stdout); free(o); return 0;
}
"""


class SoftGlesTest(unittest.TestCase):
    """GLSL ES 1.00 source made acceptable to desktop GLSL 1.20 (the QEMU soft-GL layer)."""

    def fix(self, src):
        cc = shutil.which("cc") or shutil.which("gcc")
        if not cc:
            self.skipTest("needs a C compiler on this computer: install gcc")
        d = tempfile.mkdtemp(prefix="emu-gles-")
        with open(os.path.join(d, "t.c"), "w") as f:
            f.write(FIX_HARNESS)
        exe = os.path.join(d, "t")
        subprocess.run([cc, "-std=gnu99", "-I", os.path.join(QEMU, "gles"), os.path.join(d, "t.c"),
                        "-o", exe], check=True, capture_output=True)
        return subprocess.run([exe], input=src, capture_output=True, text=True, check=True).stdout

    def test_es_header_is_rewritten(self):
        src = ("#version 100\n#extension GL_OES_standard_derivatives : enable\n"
               "precision mediump float;\nprecision highp int;\nuniform lowp vec4 c;\n"
               "float precisionScale;\nvoid main() { gl_FragColor = c * precisionScale; }\n")
        out = self.fix(src)
        self.assertTrue(out.startswith("#version 120\n#define lowp\n"))
        body = out.split("#define highp\n", 1)[1]
        self.assertNotIn("#version", body)
        self.assertNotIn("GL_OES_", body)
        self.assertNotIn("precision mediump", body)
        self.assertNotIn("precision highp", body)
        self.assertIn("float precisionScale;", body)   # an identifier, not the keyword
        self.assertIn("uniform lowp vec4 c;", body)    # lowp is defined away by the preamble
        self.assertEqual(body.count("\n"), src.count("\n"))   # line numbers kept for logs


class StubRulesTest(unittest.TestCase):
    def load_stub(self):
        sys.path.insert(0, os.path.join(QEMU, "stubs"))
        import micom_stub
        return micom_stub

    def test_shipped_rules_load_and_say_what_they_mean(self):
        stub = self.load_stub()
        rules_path = os.path.join(QEMU, "stubs", "micom_rules.json")
        spec = json.load(open(rules_path))
        s = stub.Stub(argparse.Namespace(rules=rules_path, log=os.devnull, name="t"))
        # The boot-status reply that brings HOME up: byte 1 = normal power on.
        self.assertEqual(s.rules[0x0201], [(0x8201, bytes.fromhex("00010000"))])
        for r in spec["defaults"]:
            self.assertEqual(s.rules[int(r["on"], 16)], [(int(r["reply"], 16), bytes(r["len"]))])
        self.assertEqual(len(s.rules), len(spec["defaults"]) + len(spec["rules"]))
        for r in spec["rules"]:
            self.assertTrue(r["meaning"] and r["what"])

    def test_tokenize_frames(self):
        stub = self.load_stub()
        buf = bytearray(stub.frame(0x0201, b"") + stub.frame(0x8395, b"\x01") + b"\x02")
        self.assertEqual(stub.tokenize(buf), [(0x0201, b""), (0x8395, b"\x01")])
        self.assertEqual(buf, bytearray(b"\x02"))


def _cmd(eng, sdir, **kw):
    prof = eng.prepare.load_profile("usa-sop-10.031")
    return eng.run.build_command(prof, {"kernel": ("/k/vmlinuz", "x")}, sdir, headless=True, accel="tcg", **kw)


class MachineLayoutTest(unittest.TestCase):
    def setUp(self):
        self.eng = emulator.Engine()
        self.sdir = tempfile.mkdtemp(prefix="emu-p2-")

    def test_uart_layout_has_no_usb_serial_and_flags_the_kernel(self):
        cmd = _cmd(self.eng, self.sdir, micom_link="uart")
        joined = " ".join(cmd)
        self.assertNotIn("usb-serial", joined)
        self.assertIn("opendh.micom=uart", cmd[cmd.index("-append") + 1])
        serials = [cmd[i + 1] for i, w in enumerate(cmd) if w == "-serial"]
        self.assertEqual(serials, ["chardev:ser0", "chardev:micom-uart", "chardev:lcd-front", "chardev:micom-spi"])
        self.assertIn("node-name=%s" % self.eng.run.OVERLAY_NODE, joined)

    def test_usb_layout(self):
        cmd = _cmd(self.eng, self.sdir, micom_link="usb")
        self.assertIn("usb-serial,chardev=micom-spi,bus=usb-bus.0,port=2", " ".join(cmd))
        self.assertNotIn("opendh.micom=uart", cmd[cmd.index("-append") + 1])
        self.assertEqual(self.eng.run.channels_for("usb"), ["micom-uart", "lcd-front", "lcd-rear", "micom-spi"])
        self.assertEqual(self.eng.run.channels_for("uart"), ["micom-uart", "lcd-front", "micom-spi"])

    def test_smp_memory_and_audio(self):
        cmd = _cmd(self.eng, self.sdir, smp=2, memory=1024, audio="wav", audio_wav="/x/out.wav")
        self.assertEqual(cmd[cmd.index("-smp") + 1], "2")
        self.assertEqual(cmd[cmd.index("-m") + 1], "1024")
        joined = " ".join(cmd)
        self.assertIn("-audiodev wav,path=/x/out.wav,id=snd0", joined)
        self.assertIn("hda-output,audiodev=snd0", joined)

    def test_audio_modes_never_open_a_host_mic_by_default(self):
        self.eng.run.host_audio_backend = lambda: "pa"
        cmds = {m: " ".join(_cmd(self.eng, self.sdir, audio=m)) for m in self.eng.run.AUDIO_MODES}
        for m, c in cmds.items():
            self.assertEqual("intel-hda" in c, m != "off", m)
        self.assertIn("-audiodev none,", cmds["none"])
        self.assertIn("hda-output", cmds["host"])           # playback only
        self.assertEqual([m for m, c in cmds.items() if "-audiodev pa," in c and "hda-duplex" in c], ["host-mic"])

    def test_snapshot_refused_on_a_layout_qemu_cannot_save(self):
        json.dump({"machine": {"micom_link": "usb", "audio": "none"}}, open(os.path.join(self.sdir, "run.json"), "w"))
        self.eng.run.running_pid = lambda sdir: 4242   # pretend a guest runs
        with self.assertRaises(self.eng.run.GuestError):
            self.eng.run.snapshot_save(self.sdir, "x")

    def test_snapshot_load_refuses_other_machine_options(self):
        json.dump({"machine": {"micom_link": "uart", "audio": "none", "smp": 2}},
                  open(os.path.join(self.sdir, "run.json"), "w"))
        json.dump({"base": {"machine": {"micom_link": "uart", "audio": "none", "smp": 1}}},
                  open(os.path.join(self.sdir, "snapshots.json"), "w"))
        self.eng.run.running_pid = lambda sdir: 4242
        with self.assertRaises(self.eng.run.GuestError):
            self.eng.run.snapshot_load(self.sdir, "base")

    def test_overlay_is_nocow(self):
        import inspect
        self.assertIn("nocow=on", inspect.getsource(self.eng.prepare.make_overlay))


class KeyWordTest(unittest.TestCase):
    def test_next_is_a_key_not_ne_times_t(self):
        p = emulator.Engine().run.parse_key_word
        self.assertEqual(p("next"), ("next", 1))
        self.assertEqual(p("nextx2"), ("next", 2))
        self.assertEqual(p("cwx3"), ("cw", 3))
        self.assertEqual(p("ccw"), ("ccw", 1))
        self.assertEqual(p("mutex3"), ("mute", 3))
        self.assertEqual(p("bogusx2"), ("bogusx2", 1))   # unknown: cmd_key reports it


class BootGateTest(unittest.TestCase):
    def test_bridge_and_gate_start_before_uxlaunch(self):
        prep = emulator.Engine().prepare
        text = "id:5:initdefault:\nl5:5:once:/etc/rc.d/rc 5\nx:5:respawn:/usr/sbin/uxlaunch\nS9:x\n"
        text = prep.COMPAT_PATCHES["input-bridge"]["then"][1](text)
        text = prep.COMPAT_PATCHES["boot-gate"]["then"][1](text)
        lines = text.splitlines()
        ux = lines.index(prep.UXLAUNCH_LINE)
        self.assertLess(lines.index(prep.INPUT_BRIDGE_LINE), ux)
        self.assertLess(lines.index(prep.GATE_LINE), ux)
        self.assertTrue(prep.GATE_LINE.split(":")[2] == "wait")
        self.assertIn("boot-gate", prep.DEFAULT_COMPAT)

    def test_shell_on_the_first_serial_port_starts_after_the_gate(self):
        prep = emulator.Engine().prepare
        text = "id:5:initdefault:\nx:5:respawn:/usr/sbin/uxlaunch\n"
        for name in prep.DEFAULT_COMPAT:
            spec = prep.COMPAT_PATCHES[name]
            fn = spec["fn"] if spec.get("path") == "/etc/inittab" else \
                spec["then"][1] if spec.get("then", ("",))[0] == "/etc/inittab" else None
            text = fn(text) if fn else text
        lines = text.splitlines()
        self.assertLess(lines.index(prep.GATE_LINE), lines.index(prep.SERIAL_SHELL_LINE))

    def test_gate_waits_until_every_serial_port_is_the_final_one(self):
        gate = load("odh_qemu_gate", "guest", "opendh-qemu-gate.py")
        with tempfile.TemporaryDirectory() as d:
            pnp, tty = os.path.join(d, "pnp"), os.path.join(d, "tty")
            for name, ident in (("00:08", "PNP0501"), ("00:09", "PNP0501"), ("00:01", "PNP0103")):
                os.makedirs(os.path.join(pnp, name))
                with open(os.path.join(pnp, name, "id"), "w") as f:
                    f.write(ident + "\n")
            os.makedirs(os.path.join(d, "serial8250"))
            for n in ("ttyS0", "ttyS1"):
                os.makedirs(os.path.join(tty, n))
                os.symlink(os.path.join(d, "serial8250"), os.path.join(tty, n, "device"))
            real = gate.pnp_ports, gate.final_ports
            commands = []
            gate.pnp_ports, gate.final_ports = lambda: real[0](pnp), lambda: real[1](tty)
            with mock.patch.object(gate.os, "system", commands.append):
                self.assertEqual(gate.pnp_ports(), ["00:08", "00:09"])
                self.assertFalse(gate.wait_for_serial(0.2))
                self.assertFalse([c for c in commands if "settle" in c])
                for n, port in (("ttyS0", "00:08"), ("ttyS1", "00:09")):
                    self.assertFalse(gate.wait_for_serial(0))
                    os.unlink(os.path.join(tty, n, "device"))
                    os.symlink(os.path.join(pnp, port), os.path.join(tty, n, "device"))
                self.assertTrue(gate.wait_for_serial(0))
                self.assertIn("settle", commands[-1])

    def test_inittab_without_uxlaunch_is_an_error(self):
        prep = emulator.Engine().prepare
        with self.assertRaises(RuntimeError):
            prep._before_uxlaunch("id:5:initdefault:\n", "S7:5:wait:/bin/true")

    def test_uart_rule_routes_tty_s3_by_kernel_flag(self):
        rules = emulator.Engine().prepare.UART_RULES
        self.assertIn('PROGRAM=="/bin/grep -q opendh.micom=uart /proc/cmdline", SYMLINK+="micom"', rules)
        self.assertIn('KERNEL=="ttyUSB0", SYMLINK+="micom"', rules)


class ReadyTest(unittest.TestCase):
    HOME = ["UIStateManagerDaemon", "AppStandBy", "AppHomeMenu"]

    def ready(self, polls, window=None, seconds=30):
        """_wait_ready against a guest that answers with these polls, then repeats the last."""
        clock, left, asked = [0.0], list(polls), []

        def health(eng, sdir, timeout):
            clock[0] += 5
            answer = left.pop(0) if len(left) > 1 else left[0]
            if isinstance(answer, Exception):
                raise answer
            pid, apps, power = answer
            return {"uptime_s": clock[0], "uish_pid": pid, "apps": apps, "boot_power": power}

        def start_window(eng, sdir):
            asked.append(clock[0])
            return window
        fake = types.SimpleNamespace(time=lambda: clock[0], sleep=lambda s: None)
        with mock.patch.multiple(emulator, _guest_health=health, _start_window=start_window, time=fake,
                                 _sdir=lambda eng, args: "/x"):
            return emulator._wait_ready(None, None, seconds), asked

    def test_the_boot_power_status_is_enough(self):
        got, asked = self.ready([(None, [], None), (358, self.HOME, "Normal Power On")])
        self.assertTrue(got["ok"])
        self.assertIn("Normal Power On", got["summary"])
        self.assertEqual(asked, [])

    def test_without_it_a_start_window_counts_once_the_apps_have_settled(self):
        got, asked = self.ready([(306, self.HOME[:2], None), (306, self.HOME, None)], window="AppHomeMenu")
        self.assertTrue(got["ok"])
        self.assertEqual(asked, [15.0])          # not at the first sight of the HOME app
        self.assertIn("no boot power status", got["summary"])

    def test_a_black_screen_is_not_ready(self):
        self.assertFalse(self.ready([(306, self.HOME, None)])[0]["ok"])
        got, asked = self.ready([(599, ["dhxm"], None)], window="AppHomeMenu")
        self.assertFalse(got["ok"])
        self.assertEqual(asked, [])

    def test_a_lost_connection_is_not_ready_yet(self):
        lost = ConnectionResetError(104, "Connection reset by peer")
        self.assertTrue(self.ready([lost, (358, self.HOME, "Normal Power On")])[0]["ok"])
        got, _ = self.ready([lost])
        self.assertFalse(got["ok"])
        self.assertIn("Connection reset", got["reason"])

    def test_a_restarted_interface_has_to_settle_again(self):
        got, asked = self.ready([(275, self.HOME, None), (534, self.HOME, None)], window="AppStandBy")
        self.assertTrue(got["ok"])
        self.assertEqual(asked, [15.0])


class ScenarioTest(unittest.TestCase):
    def test_every_scenario_loads_names_its_origin_and_uses_hex(self):
        mod = load("stub", "stubs", "micom_stub.py")
        sdir = os.path.join(QEMU, "stubs", "scenarios")
        names = sorted(f[:-5] for f in os.listdir(sdir) if f.endswith(".json"))
        self.assertTrue(names)
        for n in names:
            sc = mod.load_scenario(n)
            self.assertEqual(sc["name"], n)
            self.assertIn(sc.get("label"), ("SIMULATED", "SIMULATED (inferred)"), n)
            self.assertTrue(sc.get("origin"), n)
            for r in sc.get("rules", []):
                int(r["on"], 16)
                for c, p in r["reply"]:
                    int(c, 16)
                    bytes.fromhex(p)
            for e in sc.get("events", []):
                int(e["cmd"], 16)
                bytes.fromhex(e.get("payload", ""))

    def test_scenario_name_is_checked_by_genesisctl(self):
        args = argparse.Namespace(scenario="no-such-scenario")
        with self.assertRaises(DevkitError):
            emulator._scenario_arg(emulator.Engine(), args)


class RunnerHelpersTest(unittest.TestCase):
    def test_ppm_round_trip_and_region_digest(self):
        d = tempfile.mkdtemp(prefix="emu-ppm-")
        w, h = 8, 4
        rgb = bytes((x * 30) % 256 for x in range(w * h * 3))
        open(os.path.join(d, "f.ppm"), "wb").write(b"P6\n%d %d\n255\n" % (w, h) + rgb)
        f = et.read_ppm(os.path.join(d, "f.ppm"))
        self.assertEqual(f, (w, h, rgb))
        self.assertEqual(et.region_digest(f, [0, 0, 8, 4]), et.region_digest(f, [0, 0, 8, 4]))
        self.assertNotEqual(et.region_digest(f, [0, 0, 4, 4]), et.region_digest(f, [4, 0, 4, 4]))
        et.write_png(os.path.join(d, "f.png"), w, h, rgb)
        self.assertEqual(open(os.path.join(d, "f.png"), "rb").read(8), b"\x89PNG\r\n\x1a\n")

    def test_xwininfo_parse(self):
        text = ('xwininfo: Window id: 0x3a00004 "OpenDH Hello"\n  Absolute upper-left X:  0\n'
                '  Absolute upper-left Y:  0\n  Width: 1280\n  Height: 720\n  Map State: IsViewable\n'
                '  Override Redirect State: yes\n')
        self.assertEqual(et._parse_xwininfo(text), {"id": "0x3a00004", "viewable": True, "override": True,
                                                    "geometry": [0, 0, 1280, 720]})

    def test_profiles_load_with_qemu_sections(self):
        found = et.profile_paths()
        self.assertIn("hello", found)
        hello = et.load_profile(found["hello"])
        self.assertEqual((hello["knob"], hello["touch"]), ("direction", "leaves"))
        for pid, path in found.items():
            p = et.load_profile(path)
            self.assertTrue(p["window"] or not p["runnable"], pid)
            if p["runnable"]:
                self.assertTrue(p["argv"], pid)
                self.assertIn(p["gl"], ("factory", "soft"), pid)

    def test_unknown_suite_and_app_are_usage_errors(self):
        with self.assertRaises(DevkitError):
            et.profile_paths(["no-such-app"])

    def test_launch_records_the_exit_status(self):
        prof = et.load_profile(et.profile_paths()["hello"])
        calls = []

        class G(object):
            def run(self, cmd, timeout=30):
                calls.append(cmd)
                return 0, ""

            def pids(self, name):
                return []

            def wait(self, fn, t, step=0.2):
                return fn(), 0
        et.App(G(), prof).launch()
        self.assertIn("echo $? >/tmp/odh-test/hello.rc", calls[-1])
        self.assertIn("setsid su meego -c", calls[-1])
        self.assertTrue(calls[-1].rstrip().endswith("& true"))   # never "& ;" (a shell syntax error)


class StubLiveTest(unittest.TestCase):
    """The MICOM stub against a fake guest socket: scenario events, the control
    socket's error handling and frame pacing."""

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="emu-stub-")
        self.sock = os.path.join(self.d, "g.sock")
        self.ctl = os.path.join(self.d, "g.ctl")
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(self.sock)
        self.srv.listen(1)
        self.proc = subprocess.Popen(
            [sys.executable, os.path.join(QEMU, "stubs", "micom_stub.py"), "--sock", self.sock,
             "--ctl", self.ctl, "--log", os.path.join(self.d, "log.jsonl"),
             "--scenario", "ignition-on", "--booted"])
        self.srv.settimeout(10)
        self.guest, _ = self.srv.accept()
        self.guest.settimeout(10)

    def tearDown(self):
        self.proc.terminate()
        self.proc.wait(5)
        self.guest.close()
        self.srv.close()

    def frames(self, n, timeout=20):
        buf, out, end = b"", [], time.time() + timeout
        while len(out) < n and time.time() < end:
            buf += self.guest.recv(4096)
            while len(buf) >= 4 and len(buf) >= 4 + (buf[2] << 8 | buf[3]):
                k = 4 + (buf[2] << 8 | buf[3])
                out.append(buf[:k].hex())
                buf = buf[k:]
        return out

    def ctl_send(self, text, close_write=True):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(6)
        s.connect(self.ctl)
        s.sendall(text.encode())
        if close_write:
            s.shutdown(socket.SHUT_WR)
        reply = s.recv(64).decode()
        s.close()
        return reply

    def test_booted_scenario_events_fire_from_attach_and_control_errors_do_not_kill_it(self):
        got = self.frames(2, timeout=8)        # ACC on at +1 s, IGN on at +3 s
        self.assertEqual(got, ["839000020001", "839000020901"])
        # a client that never closes its write side gets an error, the stub lives on
        self.assertTrue(self.ctl_send("8390 0d01\n", close_write=False).startswith("error"))
        self.assertIsNone(self.proc.poll())
        self.assertTrue(self.ctl_send("8390 zz\n").startswith("error"))   # bad hex
        self.assertEqual(self.ctl_send("8390 0b01\n8390 0c01\n"), "ok\n")
        rest = self.frames(4, timeout=15)
        self.assertIn("839000020b01", rest)
        self.assertIn("839000020c01", rest)
        self.assertIsNone(self.proc.poll())


class GuestAudioTest(unittest.TestCase):
    def _helper(self):
        return load("aud", "guest", "opendh-qemu-audio.py")

    def test_wav_becomes_loopback_pcm_and_analyses_to_its_frequency(self):
        d = tempfile.mkdtemp(prefix="emu-aud-")
        with wave.open(os.path.join(d, "a.wav"), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * 1000 * i / 16000)))
                                   for i in range(16000)))
        pcm = emulator.wav_to_guest_pcm(os.path.join(d, "a.wav"))
        self.assertEqual(len(pcm), 48000 * 4)
        # 0.3 s of silence each side must not change the measured pitch
        pad = b"\0" * (4 * 14400)
        open(os.path.join(d, "a.raw"), "wb").write(pad + pcm + pad)
        r = self._helper().analyse(os.path.join(d, "a.raw"))
        self.assertAlmostEqual(r["hz"], 1000, delta=10)
        self.assertAlmostEqual(r["first_sound_ms"], 300, delta=2)

    def test_a_non_wav_is_refused(self):
        with self.assertRaises(DevkitError):
            emulator.wav_to_guest_pcm(__file__)


class ResultsTest(unittest.TestCase):
    def test_an_observation_is_never_counted_as_a_pass(self):
        r = et.Results(tempfile.mkdtemp(prefix="emu-res-"))
        r.add("s", "x", "a", True, "L")
        r.observe("s", "x", "b", "L")
        r.skip("s", "x", "c", "why")
        s = r.summary()
        self.assertEqual((s["passed"], s["observations"], s["skipped"]), (1, 1, 1))


class SnapshotMetaTest(unittest.TestCase):
    def test_metadata_for_a_tag_the_overlay_lost_is_dropped(self):
        if not shutil.which("qemu-img"):
            self.skipTest("needs qemu-img (genesisctl doctor names its package)")
        eng = emulator.Engine()
        sdir = tempfile.mkdtemp(prefix="emu-snap-")
        ov = os.path.join(sdir, "run.qcow2")
        subprocess.check_call(["qemu-img", "create", "-q", "-f", "qcow2", ov, "16M"])
        subprocess.check_call(["qemu-img", "snapshot", "-c", "kept", ov])
        json.dump({"kept": {"machine": {}}, "gone": {"machine": {}}},
                  open(os.path.join(sdir, "snapshots.json"), "w"))
        self.assertEqual(sorted(eng.run.snapshot_list(sdir)), ["kept"])


class SequenceTest(unittest.TestCase):
    def test_steps_and_comments(self):
        steps = dx.parse_sequence("# start\nkey home\n\ntap 937 255  # HOME tile\nwait 0.5\nwindow OpenDH Hello\nshot a\n")
        self.assertEqual([s[1] for s in steps], ["key", "tap", "wait", "window", "shot"])
        self.assertEqual(steps[0][0], 2)
        self.assertEqual(steps[3][2], ["OpenDH", "Hello"])

    def test_bad_steps_name_the_line(self):
        for text in ("key home\nfly 1", "tap 1", "wait soon", "drag 1 2 3"):
            with self.assertRaises(DevkitError) as e:
                dx.parse_sequence(text)
            self.assertIn("line", str(e.exception.message))


class AppsTest(unittest.TestCase):
    def test_hello_is_listed_and_buildable(self):
        apps = {a["id"]: a for a in dx.app_list()}
        self.assertTrue(apps["hello"]["runnable"] and apps["hello"]["builds"])
        for a in apps.values():
            self.assertTrue(a["runnable"] or a["reason"], a["id"])

    def test_build_uses_this_checkout(self):
        cmd = dx.build_command(et.load_profile(et.profile_paths(["hello"])["hello"]), "/b", None)
        self.assertIn(os.path.join(os.path.dirname(QEMU), "opendh_kit", "hu"), cmd)

    def test_a_profile_that_stages_no_program_is_not_run(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "conformance.ini")
            with open(path, "w") as f:
                f.write("[app]\nid = empty\ntitle = Empty\nwindow = Empty\nargv = /x/empty\n"
                        "[qemu]\nrunnable = no\nreason = nothing to install\n")
            prof = et.load_profile(path)
            self.assertFalse(prof["runnable"])
            with self.assertRaises(LookupError):
                et.stage_pairs(prof, d, None)


class DiagTest(unittest.TestCase):
    def test_bundle_without_a_guest_has_logs_and_no_disks(self):
        with tempfile.TemporaryDirectory() as d:
            for name in ("serial.log", "run.json", "run.qcow2", "xfer.raw", "base.raw"):
                open(os.path.join(d, name), "w").write("x")
            eng = types.SimpleNamespace(run=types.SimpleNamespace(running_pid=lambda s: None))
            args = types.SimpleNamespace(output=os.path.join(d, "o.tar.gz"), profile="p")
            rep = dx.diag(eng, d, args, "/assets")
            with tarfile.open(rep["path"]) as t:
                names = {os.path.basename(n) for n in t.getnames()}
        self.assertLessEqual({"serial.log", "run.json", "about.json"}, names)
        self.assertFalse([n for n in names if n.endswith((".raw", ".qcow2"))])

    def test_text_in_the_bundle_names_neither_this_computer_nor_this_user(self):
        with tempfile.TemporaryDirectory() as d:
            text = "at %s/x on %s\n" % (os.path.expanduser("~"), socket.gethostname())
            with open(os.path.join(d, "serial.log"), "w") as f:
                f.write(text)
            dx._scrub(d)
            with open(os.path.join(d, "serial.log")) as f:
                got = f.read()
        self.assertNotIn(os.path.expanduser("~"), got)
        self.assertNotIn(socket.gethostname(), got)


@unittest.skipUnless(shutil.which("gcc"), "needs a host C compiler (gcc)")
class CoverRuleTest(unittest.TestCase):
    def test_what_counts_as_a_factory_takeover(self):
        cases = [((0, 0, 1280, 720), 1), ((0, 0, 1280, 1440), 1), ((0, 93, 1280, 627), 1), ((0, 0, 1280, 93), 0),
                 ((0, 627, 1280, 93), 0), ((240, 200, 800, 400), 0), ((0, 0, 1280, 600), 0), ((0, 720, 1280, 720), 0),
                 ((1, 94, 1278, 625), 1), ((-10, -10, 5, 5), 0)]
        with tempfile.TemporaryDirectory() as t:
            os.makedirs(os.path.join(t, "X11"))
            with open(os.path.join(t, "X11", "Xlib.h"), "w") as f:
                f.write("typedef struct { int x, y, width, height; } XWindowAttributes;\n")
            calls = "".join("{XWindowAttributes a={%d,%d,%d,%d};printf(\"%%d \",odh_front_takeover(&a));}" % c
                            for c, _ in cases)
            with open(os.path.join(t, "t.c"), "w") as f:
                f.write('#include <stdio.h>\n#include "odh_cover_rule.h"\nint main(void){%s return 0;}\n' % calls)
            hu = os.path.join(os.path.dirname(QEMU), "opendh_kit", "hu")
            subprocess.run(["gcc", "-Wall", "-I", t, "-I", hu, "-o", os.path.join(t, "t"), os.path.join(t, "t.c")],
                           check=True)
            out = subprocess.run([os.path.join(t, "t")], stdout=subprocess.PIPE, check=True, text=True).stdout
        self.assertEqual([int(x) for x in out.split()], [want for _, want in cases])


class AudioChannelRuleTest(unittest.TestCase):
    def test_audio_channel_request_is_echoed(self):
        sys.path.insert(0, os.path.join(emulator.QEMU_DIR, "stubs"))
        import micom_stub as ms
        args = types.SimpleNamespace(rules=os.path.join(emulator.QEMU_DIR, "stubs", "micom_rules.json"),
                                     scenario=None, log=os.devnull, raw=False, name="t")
        stub = ms.Stub(args)
        sent = []
        stub.send = lambda data, why: sent.append(bytes(data))
        stub.on_guest(ms.frame(0x0110, b"\x41\x00"))
        self.assertEqual(sent, [ms.frame(0x8110, b"\x41\x00")])


class ScaleTest(unittest.TestCase):
    def test_scale_reaches_only_soft_gl_apps(self):
        self.assertIn("OPENDH_EGL_SCALE=2", emulator._launch_cmd("/a/b", gl="soft", scale=2))
        self.assertNotIn("OPENDH_EGL_SCALE", emulator._launch_cmd("/a/b", gl="soft"))
        self.assertNotIn("OPENDH_EGL_SCALE", emulator._launch_cmd("/a/b", gl="factory", scale=2))

    def test_stats_line_format_matches_the_library(self):
        src = open(os.path.join(emulator.QEMU_DIR, "gles", "egl_glx.c")).read()
        self.assertIn('"[opendh-egl] stats fps=%.2f cpu=%.0f%% rss=%ldK\\n"', src)
        self.assertEqual(emulator_bench.STATS.findall("[opendh-egl] stats fps=4.10 cpu=97% rss=51200K"),
                         [("4.10", "97", "51200")])


if __name__ == "__main__":
    unittest.main()
