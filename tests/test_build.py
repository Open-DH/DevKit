# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
"""Builds with the installed SDK (tests/run.py --sdk). Fails, not skips, when it is absent."""
import os
import shutil
import subprocess
import tempfile
import unittest

from devkit import sdk

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class BuildTest(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = os.path.join(t.name, "src")
        shutil.copytree(ROOT, self.dir, ignore=shutil.ignore_patterns(".git", "out", "build", "__pycache__"))
        self.env = {"PATH": "/usr/bin:/bin", "OPENDH_CC": sdk.build_env()["OPENDH_CC"]}

    def make(self, rel, ok=True):
        r = subprocess.run(["make", "-C", os.path.join(self.dir, rel)], env=self.env, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, text=True)
        self.assertEqual(r.returncode == 0, ok, r.stdout[-3000:])
        return r.stdout

    def fits(self, rel, *libs):
        rep = sdk.abi(os.path.join(self.dir, rel), libs)
        self.assertEqual(rep["problems"], [], rel)

    def test_hello_builds_from_clean_source_twice_the_same(self):
        self.make("opendh_apps/hello")
        exe = "opendh_apps/hello/out/hello"
        self.fits(exe)
        with open(os.path.join(self.dir, exe), "rb") as f:
            first = f.read()
        self.assertTrue(first.startswith(b"\x7fELF"))
        shutil.rmtree(os.path.join(self.dir, "opendh_apps/hello/out"))
        self.make("opendh_apps/hello")
        with open(os.path.join(self.dir, exe), "rb") as f:
            self.assertEqual(f.read(), first)

    def test_an_edit_changes_the_program(self):
        src = os.path.join(self.dir, "opendh_apps/hello/src/main.c")
        with open(src) as f:
            text = f.read()
        with open(src, "w") as f:
            f.write(text.replace('"Hello"', '"Edited"'))
        self.make("opendh_apps/hello")
        with open(os.path.join(self.dir, "opendh_apps/hello/out/hello"), "rb") as f:
            self.assertIn(b"Edited", f.read())

    def test_software_gl_and_kit_selftest_build(self):
        self.make("qemu/gles")
        self.fits("qemu/gles/out/libEGL.so.1")
        self.fits("qemu/gles/out/libGLESv2.so.2")
        self.make("opendh_kit")
        self.fits("opendh_kit/build/hu_selftest")

    def test_without_the_sdk_make_says_what_to_do(self):
        del self.env["OPENDH_CC"]
        self.assertIn("genesisctl sdk env", self.make("opendh_apps/hello", ok=False))


if __name__ == "__main__":
    unittest.main()
