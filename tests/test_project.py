# SPDX-License-Identifier: Apache-2.0
"""Standalone project workflow tests. Run with the pinned SDK and cryptography."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from devkit import sdk, devbundle, standalone


class Workflow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cwd = Path(temp.name)
        self.sdk = sdk.require()["dir"]
        self.env = {"HOME": str(self.cwd), "PATH": os.environ["PATH"], "OPENDH_SDK": self.sdk}
        self.cli("create", "demo", "--name", "OpenDH Demo")
        self.cwd /= "demo"

    def cli(self, *args, code=0):
        p = subprocess.run([sys.executable, str(ROOT / "genesisctl"), "app", *args, "--json"],
                           cwd=self.cwd, env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, code, p.stderr + p.stdout)
        return json.loads(p.stdout)

    def test_relocation_identity_and_legacy(self):
        self.assertNotIn(str(ROOT), (self.cwd/"Makefile").read_text())
        self.assertIn("window = OpenDH Demo\n", (self.cwd/"conformance.ini").read_text())
        self.cli("create", "demo", "--dir", ".", code=3)
        self.cli("create", "../bad", code=3)
        self.cli("new", "legacy", "--dir", "legacy")
        self.cwd = self.cwd.rename(self.cwd.parent / "new location")
        self.assertEqual(self.cli("build")["problems"], [])

    def test_diagnostics_and_overrides(self):
        del self.env["OPENDH_SDK"]
        self.assertIn("sdk setup", self.cli("build", code=3)["error"]["hint"])
        (self.cwd/"local.ini").write_text("[paths]\nsdk = " + self.sdk + "\n")
        self.cli("build")
        self.env["OPENDH_SDK"] = "/nonexistent"
        self.cli("build", code=3)
        self.cli("build", "--sdk", self.sdk)
        (self.cwd/"project.ini").write_text("[project]\nsdk = incompatible\n")
        self.assertIn("pin", self.cli("build", "--sdk", self.sdk, code=3)["error"]["hint"])

    def test_wrong_target_and_missing_tools(self):
        fake = self.cwd/"fake"
        (fake/"bin").mkdir(parents=True)
        (fake/"sysroot").mkdir()
        shutil.copy(Path(self.sdk)/"sdk.json", fake)
        (fake/"bin/opendh-cc").symlink_to(shutil.which("gcc"))
        self.assertIn("ELF32", self.cli("build", "--sdk", str(fake), code=3)["error"]["hint"])

    def test_missing_tool_is_named_with_a_fix(self):
        which = shutil.which
        with mock.patch.object(shutil, "which", lambda name, *a, **k: None if name == "make" else which(name, *a, **k)):
            rows = standalone.checks("usa-sop-10.031", None, None)
        self.assertTrue(any(c["name"] == "make" and c["state"] == "missing" and c["fix"] for c in rows))

    def test_inconsistent_metadata(self):
        p = self.cwd/"app.manifest"
        p.write_text(p.read_text().replace("home=0", "home=1"))
        self.cli("package", code=3)

    def test_determinism_and_tamper(self):
        first = self.cli("package")
        second = self.cli("package")
        self.assertEqual(first["manifest_sha256"], second["manifest_sha256"])
        self.assertNotEqual(first["key_id"], second["key_id"])
        folder = self.cwd/"out/dev"
        self.assertEqual({p.name for p in folder.iterdir()},
                         {"demo.gdhb", "dev.pub", "bundle.json", "validation.json"})
        manifest = json.loads((folder/"bundle.json").read_text())
        self.assertEqual(manifest["profiles"], [])  # no root image: installs nowhere
        self.assertEqual(second["compatibility"], "none: installs on no unit")
        comp, = manifest["components"]
        self.assertEqual(comp["overlays"] + comp["hooks"] + comp["flags"], [])
        path = folder/"demo.gdhb"
        with tarfile.open(path) as bundle:
            expected = {m.name: bundle.extractfile(m).read() for m in bundle
                        if not m.name.startswith("SHA256SUMS")}
            offset = bundle.getmember("payload/demo").offset_data
        public = bytes.fromhex((folder/"dev.pub").read_text())
        devbundle.verify(path, public, expected)
        data = bytearray(path.read_bytes())
        data[offset] ^= 1
        path.write_bytes(data)
        with self.assertRaises(ValueError):
            devbundle.verify(path, public, expected)


class Profile(unittest.TestCase):
    """The profile comes from the developer's image. A tiny invented ext4 image stands for it."""

    def image(self, text):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / "src/etc").mkdir(parents=True)
        (root / "src/etc/version.txt").write_text(text)
        (root / "usa").mkdir()
        subprocess.run(["mkfs.ext4", "-q", "-d", str(root / "src"), str(root / "usa/rootfs.raw"), "4M"],
                       check=True, capture_output=True)
        return root

    def test_profile_from_image(self):
        text = "EXAMPLE\n" + devbundle.SOFTWARE + "\n"
        (profile,) = devbundle.unit_profiles(self.image(text), "usa")
        self.assertEqual(profile["fingerprints"], {"/etc/version.txt": devbundle.digest(text.encode())})
        self.assertFalse(profile["vehicle_proven"])

    def test_other_software_and_no_image(self):
        with self.assertRaises(devbundle.DevkitError):
            devbundle.unit_profiles(self.image("something else\n"), "usa")
        self.assertEqual(devbundle.unit_profiles(None, "usa"), [])


if __name__ == "__main__":
    unittest.main()
