# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
"""The SDK installer's safety: pinned packages, contained unpacking, honest ABI checks. Offline."""
import hashlib
import io
import os
import struct
import tarfile
import tempfile
import unittest

from devkit import sdk
from devkit.errors import DevkitError


def tar(*members):
    """(name, kind, value): file bytes, or a sym/hard link target."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as t:
        for name, kind, value in members:
            m = tarfile.TarInfo(name)
            if kind == "file":
                m.size = len(value)
                t.addfile(m, io.BytesIO(value))
            else:
                m.type = tarfile.SYMTYPE if kind == "sym" else tarfile.LNKTYPE
                m.linkname = value
                t.addfile(m)
    return out.getvalue()


class LockTest(unittest.TestCase):
    def test_every_package_is_pinned(self):
        lk = sdk.lock()
        self.assertTrue(lk["packages"])
        for p in lk["packages"]:
            self.assertRegex(p["sha256"], r"^[0-9a-f]{64}$")
            self.assertIn(p["role"], ("tools", "sysroot"))
            self.assertNotIn("..", p["path"])
            self.assertFalse(p["path"].startswith("/"))
        for u in lk["base_urls"]:
            self.assertRegex(u, r"^https?://[a-z.-]+\.ubuntu\.com/")


class FetchTest(unittest.TestCase):
    def test_a_package_with_another_hash_is_not_used(self):
        with tempfile.TemporaryDirectory() as t:
            src, cache = os.path.join(t, "s"), os.path.join(t, "c")
            os.mkdir(src)
            os.mkdir(cache)
            with open(os.path.join(src, "a.deb"), "wb") as f:
                f.write(b"tampered")
            pkg = {"path": "pool/a.deb", "sha256": hashlib.sha256(b"original").hexdigest()}
            with self.assertRaises(DevkitError):
                sdk.fetch(pkg, [], cache, src)
            self.assertEqual(os.listdir(cache), [])

    def test_a_package_missing_from_the_offline_directory_is_an_error(self):
        with tempfile.TemporaryDirectory() as t:
            with self.assertRaises(DevkitError):
                sdk.fetch({"path": "pool/a.deb", "sha256": "0" * 64}, [], t, t)


class UnpackTest(unittest.TestCase):
    def refused(self, *members):
        with tempfile.TemporaryDirectory() as t:
            root = os.path.join(t, "root")
            with self.assertRaises(DevkitError):
                sdk.unpack(tar(*members), root)
            self.assertEqual(os.listdir(t), ["root"])

    def test_paths_and_links_that_leave_the_root_are_refused(self):
        self.refused(("../evil", "file", b"x"))
        self.refused(("a/../../evil", "file", b"x"))
        self.refused(("a", "sym", "../.."))
        self.refused(("a", "link", "../../etc/passwd"))

    def test_absolute_names_and_links_stay_inside(self):
        with tempfile.TemporaryDirectory() as t:
            sdk.unpack(tar(("/usr/lib/a", "file", b"x"), ("usr/lib/b", "sym", "/usr/lib/a")), t)
            with open(os.path.join(t, "usr/lib/b"), "rb") as f:
                self.assertEqual(f.read(), b"x")
            self.assertFalse(os.path.isabs(os.readlink(os.path.join(t, "usr/lib/b"))))


class AbiTest(unittest.TestCase):
    def test_a_64_bit_binary_is_reported(self):
        head = b"\x7fELF\x02\x01\x01" + b"\0" * 9 + struct.pack("<HH", 2, 62) + b"\0" * 44
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "x")
            with open(p, "wb") as f:
                f.write(head)
            self.assertTrue(sdk.abi(p)["problems"])

    def test_a_text_file_is_an_error(self):
        with self.assertRaises(DevkitError):
            sdk.abi(__file__)


if __name__ == "__main__":
    unittest.main()
