# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
"""Suite files (devkit/emulator_suite.py) and the simulated adapter's host side, without a guest."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

from devkit import emulator, emulator_suite as es, emulator_test as et
from devkit.errors import DevkitError
from devkit.paths import QEMU_DIR, ROOT


class Loading(unittest.TestCase):
    def setUp(self):
        self.top = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.top)

    def load(self, text):
        path = os.path.join(self.top, "s.py")
        with open(path, "w") as f:
            f.write(text)
        return es.load(path)

    def test_a_good_file_loads(self):
        name, mod = self.load("NAME = 'x'\nINTERFACE = 1\ndef run(ctx):\n    pass\n")
        self.assertEqual((name, callable(mod.run)), ("x", True))

    def test_bad_files_say_what_is_wrong(self):
        for text, want in (("NAME = 'x'\n", "run"), ("def run(ctx):\n    pass\n", "NAME"), ("1 +\n", "SyntaxError"),
                           ("NAME = 'x'\nINTERFACE = 99\ndef run(ctx):\n    pass\n", "99")):
            with self.assertRaises(DevkitError) as e:
                self.load(text)
            self.assertIn(want, str(e.exception))
        with self.assertRaises(DevkitError):
            es.load(os.path.join(self.top, "absent.py"))

    def test_the_example_loads(self):
        self.assertEqual(es.load(os.path.join(ROOT, "examples", "adapter-suite", "suite.py"))[0], "adapter-example")


class FakeGuest(object):
    def __init__(self):
        self.pushed, self.ran = [], []

    def push(self, files):
        self.pushed += files
        return {"files": [{"file": f[1], "sha256": "s"} for f in files]}

    def run(self, command, timeout=30):
        self.ran.append(command)
        return 0, ""


class Running(unittest.TestCase):
    def setUp(self):
        self.top = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.top)
        runner = et.Runner.__new__(et.Runner)
        runner.r, runner.g, runner.sdir = et.Results(self.top), FakeGuest(), self.top
        runner.args = types.SimpleNamespace(no_bundle=True)
        runner.emit, runner.restore = (lambda text: None), mock.Mock()
        self.detached = mock.Mock()
        runner.eng = types.SimpleNamespace(run=types.SimpleNamespace(attached=lambda s: {"id": "x"},
                                                                     detach=self.detached))
        self.runner = runner

    def run_suite(self, fn):
        es.run_file(self.runner, "mine", types.SimpleNamespace(run=fn), None)
        return self.runner.r.summary()

    def test_results_are_counted_like_the_built_in_suites(self):
        def suite(ctx):
            ctx.check("good", True)
            ctx.check("known", False, expected=True)
            ctx.skip("other", "not here")
            ctx.observe("seen", {"x": 1})
        s = self.run_suite(suite)
        self.assertEqual((s["passed"], s["failed"], s["skipped"], s["known_defects"], s["observations"], s["ok"]),
                         (1, 0, 1, 1, 1, True))
        self.runner.restore.assert_called_once_with()

    def test_an_exception_fails_the_run_and_unplugs_the_adapter(self):
        def suite(ctx):
            raise ValueError("boom")
        s = self.run_suite(suite)
        self.assertEqual((s["failed"], s["ok"]), (1, False))
        self.assertIn("boom", json.dumps(self.runner.r.checks))
        self.assertEqual(self.detached.call_count, 2)

    def test_a_fixed_defect_fails_the_run(self):
        self.assertFalse(self.run_suite(lambda ctx: ctx.check("known", True, expected=True))["ok"])

    def test_no_base_state_is_saved_unless_home_is_in_front(self):
        r, saved = self.runner, mock.Mock()
        r.eng.run._machine_of = lambda s: {"micom_link": "uart"}
        r.eng.run.snapshot_list, r.eng.run.snapshot_save = (lambda s: {}), saved
        r.args = types.SimpleNamespace(no_snapshot=False, fresh_base=False)
        r.g.close = mock.Mock()
        r.ensure_home = lambda: "AppStandBy"
        with self.assertRaises(DevkitError):
            r.prepare_isolation()
        saved.assert_not_called()
        r.ensure_home = lambda: et.HOME_WINDOWS[0]
        r.prepare_isolation()
        self.assertEqual((saved.call_count, r.snapshots), (1, True))

    def test_push_and_the_media_stand_ins(self):
        ctx = es.Context(self.runner, "mine")
        self.assertEqual(ctx.push([("a", "/b", 0o644)]), {"/b": "s"})
        self.assertEqual(ctx.install_media_shims(), es.SHIM_DIR)
        for src, _dest, _mode in self.runner.g.pushed[1:]:
            self.assertTrue(os.path.isfile(src), src)

    def test_the_documented_names_exist(self):
        with open(os.path.join(ROOT, "docs", "suites.md")) as f:
            text = f.read()
        ctx = es.Context(self.runner, "mine", ".")
        rows = text.split("## ctx")[1].split("## The simulated phone")[0]
        cells = " ".join(line.split("|")[1] for line in rows.splitlines() if line.startswith("| `"))
        names = set(re.findall(r"`(\w+)", cells))
        self.assertGreater(len(names), 20)
        self.assertEqual([n for n in sorted(names) if not hasattr(ctx, n)], [])
        for name in ("attach", "detach", "plug", "unplug", "host_ui", "mic", "voice", "duck", "status", "events"):
            self.assertIn(name, text)
            self.assertTrue(callable(getattr(es.Adapter, name)))


class Simulator(unittest.TestCase):
    def test_the_process_answers_on_its_control_socket(self):
        top = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, top)
        for name in ("clip-a-15.h264", "clip-b-15.h264"):
            with open(os.path.join(top, name), "wb") as f:
                f.write(b"\0\0\0\1\x67A\0\0\0\1\x68B\0\0\0\1\x65C")
        adapter = emulator._load("adapter")
        p = adapter.adapter_paths(top)
        proc = subprocess.Popen([sys.executable, os.path.join(QEMU_DIR, "stubs", "cpc200_sim.py"), "--sock", p["sock"],
                                 "--ctl", p["ctl"], "--log", p["jsonl"], "--clips", top])
        self.addCleanup(proc.wait)
        self.addCleanup(proc.terminate)
        end = time.time() + 10
        while not os.path.exists(p["ctl"]) and time.time() < end:
            time.sleep(0.05)
        with mock.patch.object(adapter.run, "attached", return_value={"kind": "sim"}):
            status = adapter.adapter_ctl(top, "status")
            self.assertEqual((status["ok"], status["attached"], status["clip"], status["voices"]), (True, False, 0, []))
            self.assertFalse(adapter.adapter_ctl(top, "mic-on")["ok"])        # no phone yet
            self.assertFalse(adapter.adapter_ctl(top, "nonsense")["ok"])
            for word in adapter.CONTROLS:
                self.assertIn(word, emulator.ADAPTER_ACTIONS)
        self.assertEqual(adapter.adapter_events(top)[0]["event"], "ready")


if __name__ == "__main__":
    unittest.main()
