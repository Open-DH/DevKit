# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
"""genesisctl firmware check, on made-up packages."""
import binascii
import contextlib
import hashlib
import io
import json
import os
import shutil
import tempfile
import unittest

from devkit import standalone, update
from devkit.errors import DevkitError, EXIT_GENERIC, EXIT_USAGE

XML = ('<?xml version="1.0" encoding="utf-8"?>\n<dhavn><build-date>2025-01-02</build-date>'
       "<essentials>%s</essentials><version>%s</version></dhavn>")


def make(root, version="DH.USA.SOP.10.031", table=True, folder="PKG"):
    """A small package with the structure of a real one and none of its contents."""
    base = os.path.join(root, folder)
    data = {"HU/images/boot.img": b"boot", "HU/images/NP/rootfs.img": b"rootfs", "essentials": b"tools",
            "Data/map.haf": b"map", ".lge.upgrade.xml": (XML % (hashlib.md5(b"tools").hexdigest(), version)).encode()}
    rows = ["+|1|DH15MY.USA.SOP.xx.031|HM|PKG|5|1"]
    for i, (rel, content) in enumerate(data.items()):
        put(base, rel, content)
        c = binascii.crc32(content)
        d, _, n = rel.rpartition("/")
        rows.append("|".join(["\\".join(["PKG"] + ([d.replace("/", "\\")] if d else [])), n, str(i),
                              str(c - (1 << 32) if c >> 31 else c), str(len(content)), "1"]))
    if table:
        put(base, "PKG.ver", ("\r\n".join(rows) + "\r\n").encode())
    return base


def put(base, rel, content):
    p = os.path.join(base, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(content)


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = standalone.main(["firmware"] + list(argv))
    return code, out.getvalue()


class PackageTest(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = t.name

    def problems(self, full=True):
        return {w["file"]: w["problem"] for w in update.check(self.dir, full=full)["wrong"]}

    def test_a_complete_package_is_named(self):
        make(self.dir, folder="a/b/PKG")
        rc, out = run("--json", "check", "--full", self.dir)
        rep = json.loads(out)
        self.assertEqual((rc, rep["ok"], rep["wrong"]), (0, True, []))
        self.assertEqual((rep["version"], rep["region"], rep["country"], rep["profile"], rep["files"]),
                         ("DH.USA.SOP.10.031", "North America", 1, "usa-sop-10.031", 5))
        rc, out = run("check", self.dir)
        self.assertEqual(rc, 0)
        self.assertIn("--full", out)

    def test_nothing_is_written(self):
        base = make(self.dir)

        def state():
            return sorted((p, os.stat(p).st_mtime_ns) for d, _s, n in os.walk(base) for p in
                          [d] + [os.path.join(d, x) for x in n])
        before = state()
        run("check", "--full", self.dir)
        self.assertEqual(state(), before)

    def test_every_profile_is_found_by_its_version(self):
        for profile, version in (("usa-sop-10.031", "DH.USA.SOP.10.031"), ("kr-sop-10.065", "DH.KOR.SOP.10.065"),
                                 ("gcc-sop-014", "DH.MES.SOP.10.014")):
            self.assertEqual(update.matching_profile(version, [standalone._profile(profile)]), profile)
            self.assertIsNone(update.matching_profile(version[:-1], [standalone._profile(profile)]))
        self.assertIsNone(update.matching_profile(None, [standalone._profile("usa-sop-10.031")]))

    def test_a_version_without_a_profile_is_complete_too(self):
        make(self.dir, version="DH.EUR.SOP.10.099")
        rc, out = run("check", self.dir)
        self.assertEqual(rc, 0)
        self.assertIn("Europe (country code 5)", out)
        self.assertIn("none yet", out)

    def test_names_match_in_any_case(self):
        base = make(self.dir)
        os.rename(os.path.join(base, "HU"), os.path.join(base, "hu"))
        os.rename(os.path.join(base, "Data"), os.path.join(base, "DATA"))
        self.assertEqual(self.problems(), {})

    def test_missing_short_and_damaged_files_are_named(self):
        base = make(self.dir)
        put(base, "Data/map.haf", b"mop")              # the same size
        self.assertEqual(self.problems(full=False), {})
        os.unlink(os.path.join(base, "HU/images/NP/rootfs.img"))
        put(base, "HU/images/boot.img", b"bo")
        got = self.problems()
        self.assertEqual(sorted(got), ["Data/map.haf", "HU/images/NP/rootfs.img", "HU/images/boot.img"])
        self.assertEqual(got["HU/images/NP/rootfs.img"], "missing")
        self.assertIn("size 2, should be 4", got["HU/images/boot.img"])
        self.assertIn("CRC-32", got["Data/map.haf"])
        rc, out = run("check", self.dir)
        self.assertEqual(rc, EXIT_GENERIC)
        self.assertIn("PROBLEM", out)

    def test_changed_tools_are_seen_without_full(self):
        put(make(self.dir), "essentials", b"other")
        self.assertIn("MD5", self.problems(full=False)["essentials"])

    def test_a_map_only_package_and_one_without_a_table_are_not_ok(self):
        base = make(self.dir, table=False)
        rc, out = run("check", self.dir)
        self.assertEqual(rc, EXIT_GENERIC)
        self.assertIn("no .ver table", out)
        shutil.rmtree(os.path.join(base, "HU"))
        self.assertEqual(sorted(self.problems()), ["HU/images/NP/rootfs.img", "HU/images/boot.img"])

    def test_other_folders_are_refused_with_a_reason(self):
        self.assertEqual(run("check", self.dir)[0], EXIT_USAGE)
        self.assertIn("hidden files", run("check", self.dir)[1])
        self.assertIn("not a folder", run("check", os.path.join(self.dir, "absent"))[1])
        make(self.dir, folder="one")
        make(self.dir, folder="two")
        rc, out = run("check", self.dir)
        self.assertEqual(rc, EXIT_USAGE)
        self.assertIn("more than one", out)
        self.assertEqual(run()[0], EXIT_USAGE)

    def test_unreadable_descriptions_are_refused(self):
        base = make(self.dir)
        put(base, "PKG.ver", b"something else\r\n")
        with self.assertRaisesRegex(DevkitError, "file table"):
            update.check(self.dir)
        put(base, ".lge.upgrade.xml", b"<dhavn>")
        with self.assertRaisesRegex(DevkitError, "cannot be read"):
            update.check(self.dir)


if __name__ == "__main__":
    unittest.main()
