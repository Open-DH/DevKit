# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
"""genesisctl without firmware: help, doctor, profiles, scaffolding and clear refusals."""
import contextlib
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from devkit import standalone
from devkit.errors import EXIT_CONFIG, EXIT_GENERIC, EXIT_USAGE

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CTL = os.path.join(ROOT, "genesisctl")


def ctl(*argv, **env):
    """genesisctl in its own process, with nothing inherited but PATH."""
    with tempfile.TemporaryDirectory() as home:
        r = subprocess.run([sys.executable, "-B", CTL] + list(argv), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           text=True, cwd=home, env=dict({"PATH": os.environ["PATH"], "HOME": home}, **env))
    return r.returncode, r.stdout, r.stderr


def quiet(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = standalone.main(list(argv))
    return code, out.getvalue()


class CommandLineTest(unittest.TestCase):
    def test_help_and_version(self):
        rc, out, _ = ctl("--help")
        self.assertEqual(rc, 0)
        for word in ("doctor", "profile", "sdk", "app", "emulator"):
            self.assertIn(word, out)
        self.assertEqual(ctl("--version")[0], 0)
        self.assertEqual(ctl()[0], EXIT_USAGE)

    def test_there_is_no_way_to_name_a_real_device(self):
        for flag in (["--live"], ["--target", "x"], ["--host", "x"]):
            self.assertEqual(ctl(*(flag + ["emulator", "status"]))[0], EXIT_USAGE, flag)
            self.assertEqual(ctl(*(["emulator"] + flag + ["status"]))[0], EXIT_USAGE, flag)

    def test_the_only_network_code_is_the_sdk_download(self):
        users = []
        for d, _s, names in os.walk(ROOT):
            if os.path.relpath(d, ROOT).split(os.sep)[0] in ("tests", ".git"):
                continue
            for n in names:
                if n.endswith(".py"):
                    with open(os.path.join(d, n)) as f:
                        if re.search(r"urllib|http\.client|AF_INET|create_connection|paramiko|telnetlib|ftplib",
                                     f.read()):
                            users.append(os.path.relpath(os.path.join(d, n), ROOT))
        self.assertEqual(users, [os.path.join("devkit", "sdk.py")])


class DoctorTest(unittest.TestCase):
    def test_reports_what_is_missing_and_how_to_fix_it(self):
        rc, out, _ = ctl("--json", "doctor")
        rep = json.loads(out)
        self.assertEqual(rc, EXIT_CONFIG)
        self.assertFalse(rep["ready"]["emulator"])
        by = {c["name"]: c for c in rep["checks"]}
        self.assertEqual(by["firmware images"]["state"], "missing")
        self.assertEqual(by["compiler"]["fix"], "genesisctl sdk setup")
        for c in rep["checks"]:
            self.assertTrue(c["state"] == "ok" or c["fix"], c)

    def test_a_missing_program_names_its_package_on_each_system(self):
        for family, want in (("debian", "sudo apt install qemu-utils"), ("fedora", "sudo dnf install qemu-img"),
                             (None, "Ubuntu call it qemu-utils")):
            with mock.patch.object(standalone.shutil, "which", return_value=None), \
                    mock.patch.object(standalone, "distro_family", return_value=family):
                by = {c["name"]: c for c in standalone.checks("usa-sop-10.031", None)}
            self.assertEqual(by["qemu-img"]["state"], "missing")
            self.assertIn(want, by["qemu-img"]["fix"])

    def test_the_system_is_read_from_os_release(self):
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "os-release")
            for text, want in (('NAME="Ubuntu"\nID=ubuntu\nID_LIKE=debian\n', "debian"), ("ID=debian\n", "debian"),
                               ("VERSION_ID=44\nID=fedora\n", "fedora"), ('ID="rocky"\nID_LIKE="rhel centos fedora"\n', "fedora"),
                               ("ID=arch\n", None)):
                with open(p, "w") as f:
                    f.write(text)
                self.assertEqual(standalone.distro_family(p), want, text)
            self.assertIsNone(standalone.distro_family(os.path.join(t, "absent")))

    def test_kvm_is_not_used_for_the_guest_on_another_processor(self):
        run = standalone.emulator._load("run")
        with mock.patch.object(run.os, "access", return_value=True):
            for machine, want in (("x86_64", True), ("aarch64", False)):
                with mock.patch.object(run.os, "uname", return_value=mock.Mock(machine=machine)):
                    self.assertEqual(run.kvm_usable(), want, machine)


class ProfileTest(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = t.name

    def put(self, rel, data):
        p = os.path.join(self.dir, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data)
        return p

    def test_list_and_show(self):
        self.assertIn("usa-sop-10.031", ctl("profile", "list")[1])
        p = json.loads(ctl("profile", "show")[1])
        self.assertEqual(sorted(p["inputs"]), ["boot", "kernel", "rootfs"])
        for v in p["inputs"].values():
            self.assertRegex(v["sha256"], r"^[0-9a-f]{64}$")

    def test_check_without_images_says_where_they_go(self):
        rc, _, err = ctl("profile", "check")
        self.assertEqual(rc, EXIT_USAGE)
        self.assertIn("OPENDH_QEMU_ASSETS", err)

    def test_missing_and_wrong_images_are_named_and_left_alone(self):
        wrong = self.put("usa-sop-10.031/rootfs.raw", b"not a rootfs")
        rc, out, _ = ctl("--json", "profile", "check", "--asset-root", self.dir)
        self.assertEqual(rc, EXIT_GENERIC)
        states = {r["input"]: r["state"] for r in json.loads(out)["inputs"]}
        self.assertEqual(states, {"boot": "missing", "kernel": "missing", "rootfs": "mismatch"})
        with open(wrong, "rb") as f:
            self.assertEqual(f.read(), b"not a rootfs")

    def test_prepare_refuses_missing_and_wrong_images_and_builds_nothing(self):
        for case in ("missing", "mismatch"):
            state = os.path.join(self.dir, "state-" + case)
            if case == "mismatch":
                for n in ("boot.raw", "rootfs.raw", "vmlinuz"):
                    self.put("usa-sop-10.031/" + n, b"wrong")
            rc, out, err = ctl("emulator", "--asset-root", self.dir, "--state-dir", state, "prepare")
            self.assertNotEqual(rc, 0, case)
            self.assertIn(case, (out + err).lower())
            self.assertNotIn("Traceback", err)
            left = os.listdir(state) if os.path.isdir(state) else []
            self.assertEqual([n for n in left if n.endswith((".raw", ".qcow2"))], [], case)

    def test_a_known_equivalent_image_is_accepted_and_others_are_not(self):
        h = lambda b: hashlib.sha256(b).hexdigest()   # noqa: E731
        prof = os.path.join(self.dir, "p.json")
        spec = {n: {"path": n, "sha256": h(n.encode())} for n in ("boot", "kernel", "rootfs")}
        spec["rootfs"]["also_sha256"] = {h(b"mounted once"): "why"}
        with open(prof, "w") as f:
            json.dump({"name": "p", "inputs": spec}, f)
        for n in ("boot", "kernel"):
            self.put(n, n.encode())
        for data, want in ((b"rootfs", 0), (b"mounted once", 0), (b"mounted twice", EXIT_GENERIC)):
            self.put("rootfs", data)
            self.assertEqual(quiet("profile", "check", prof, "--asset-root", self.dir)[0], want, data)

    def test_new_profile_has_real_hashes_and_is_unverified(self):
        for n in ("b", "r", "k"):
            self.put(n, n.encode())
        out = os.path.join(self.dir, "mine.json")
        j = lambda n: os.path.join(self.dir, n)   # noqa: E731
        args = ["profile", "new", "mine", "--boot", j("b"), "--rootfs", j("r"), "--kernel", j("k"),
                "--asset-root", self.dir, "-o", out]
        self.assertEqual(quiet(*args)[0], 0)
        with open(out) as f:
            p = json.load(f)
        self.assertEqual(p["status"], "UNVERIFIED")
        self.assertEqual(p["inputs"]["rootfs"], {"path": "r", "sha256": hashlib.sha256(b"r").hexdigest()})
        self.assertEqual(quiet("profile", "check", out, "--asset-root", self.dir)[0], 0)
        self.assertEqual(quiet(*args)[0], EXIT_USAGE)      # it does not overwrite

    def test_new_profile_refuses_images_outside_the_image_directory(self):
        for n in ("b", "r", "k"):
            self.put(n, n.encode())
        other = os.path.join(self.dir, "other")
        os.mkdir(other)
        j = lambda n: os.path.join(self.dir, n)   # noqa: E731
        rc, text = quiet("profile", "new", "mine", "--boot", j("b"), "--rootfs", j("r"), "--kernel", j("k"),
                         "--asset-root", other, "-o", j("x.json"))
        self.assertEqual(rc, EXIT_USAGE)
        self.assertIn("outside", text)


class ScaffoldTest(unittest.TestCase):
    def test_new_app_is_complete_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as t:
            d = os.path.join(t, "my-app")
            self.assertEqual(quiet("app", "new", "my-app", "--dir", d)[0], 0)
            found = {os.path.relpath(os.path.join(a, n), d) for a, _b, c in os.walk(d) for n in c}
            self.assertEqual(found, {"Makefile", "README.md", "app.manifest", "conformance.ini", "src/main.c"})
            for n in found:
                with open(os.path.join(d, n)) as f:
                    self.assertNotRegex(f.read(), r"@[A-Z]+@", n)
            self.assertEqual(quiet("app", "new", "my-app", "--dir", d)[0], EXIT_USAGE)

    def test_a_bad_id_is_refused(self):
        with tempfile.TemporaryDirectory() as t:
            for bad in ("../x", "A B", "x/y", ""):
                self.assertEqual(quiet("app", "new", bad, "--dir", os.path.join(t, "d"))[0], EXIT_USAGE, bad)
            self.assertEqual(os.listdir(t), [])

    def test_hello_is_what_the_template_makes(self):
        hello = os.path.join(ROOT, "opendh_apps", "hello")
        with tempfile.TemporaryDirectory(dir=os.path.join(ROOT, "opendh_apps")) as t:
            quiet("app", "new", "hello", "--dir", os.path.join(t, "..", os.path.basename(t)))
            for n in ("Makefile", "README.md", "app.manifest", "conformance.ini", "src/main.c"):
                with open(os.path.join(hello, n)) as a, open(os.path.join(t, n)) as b:
                    self.assertEqual(a.read(), b.read(), n)


if __name__ == "__main__":
    unittest.main()
