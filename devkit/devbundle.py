# SPDX-License-Identifier: Apache-2.0
"""Closed, two-file gdh-bundle/1 writer. No key import or enrollment."""
import hashlib
import io
import json
from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile

from .errors import DevkitError

# Direct libraries verified for the standalone X11 starter and System Monitor.
LIBS = {name: "/usr/lib/" + name for name in (
    "libXft.so.2", "libX11.so.6", "libXrender.so.1", "libfontconfig.so.1",
    "libfreetype.so.6", "libEGL.so.1", "libGLESv2.so.2")}
LIBS.update({name: "/lib/" + name for name in (
    "libc.so.6", "librt.so.1", "libdl.so.2", "libm.so.6", "libpthread.so.0")})


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(obj):
    return (json.dumps(obj, sort_keys=True, indent=2) + "\n").encode()


def checksums(members):
    return "".join("%s  %s\n" % (digest(data), name) for name, data in sorted(members.items())).encode()


# The one unit software this preview knows. The kernel release is the one docs/firmware.md names.
SOFTWARE = "DH.USA.SOP.10.031"
KERNEL = "2.6.37.6.10.8.DHAVN.7.65-1.1"


def unit_profiles(assets, profile):
    """The compatibility profile, read from the developer's own root image; nothing is shipped.

    Without an image the list is empty, and the installer refuses such a bundle on every unit."""
    image = Path(assets) / profile / "rootfs.raw" if assets else None
    if not image or not image.is_file():
        return []
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "version.txt"
        subprocess.run(["debugfs", "-R", 'dump /etc/version.txt "%s"' % out, str(image)],
                       check=True, capture_output=True)
        data = out.read_bytes() if out.is_file() else b""
    if SOFTWARE.encode() not in data:
        raise DevkitError("app_image", "%s is not a %s root image" % (image, SOFTWARE),
                          hint="See docs/firmware.md, or unset the image directory to package without one.")
    return [{"id": "dev_usa_sop_10_031", "label": "USA 10.031, development only", "region": "US",
             "software": SOFTWARE, "kernel_release": KERNEL, "vehicle_proven": False,
             "fingerprints": {"/etc/version.txt": digest(data)}}]


def verify(path, public, expected):
    """Validate output against the exact expected manifest and payload, before publishing locally."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.exceptions import InvalidSignature
    with tarfile.open(path, 'r:') as t:
        if sorted(t.getnames()) != sorted([*expected, "SHA256SUMS", "SHA256SUMS.sig"]):
            raise ValueError("unexpected bundle members")
        for entry in t:
            if not entry.isfile() or entry.size > 512 * 1024**2:
                raise ValueError("invalid member")
        sums = t.extractfile("SHA256SUMS").read()
        signature = json.load(t.extractfile("SHA256SUMS.sig"))
        if signature["alg"] != "ed25519" or signature["key_id"] != digest(public)[:16]:
            raise ValueError("wrong development key")
        try:
            Ed25519PublicKey.from_public_bytes(public).verify(bytes.fromhex(signature["sig"]), sums)
        except InvalidSignature:
            raise ValueError("invalid development signature")
        if sums != checksums(expected) or any(t.extractfile(k).read() != v for k, v in expected.items()):
            raise ValueError("archive differs from build")


def package(ident, version, abi, assets=None, unit="usa-sop-10.031"):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    unsupported = set(abi["needed"]) - LIBS.keys()
    if unsupported or abi["interpreter"] != "/lib/ld-linux.so.2":
        raise DevkitError("app_deps", "Unqualified loader or libraries: " + ", ".join(sorted(unsupported)),
                          hint="Use the starter link set. Additional libraries need reviewed destination paths.")
    # Reproducible metadata, independent of local path, time and disposable key.
    epoch = int(os.environ.get("SOURCE_DATE_EPOCH", "0"))
    created = datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    profiles = unit_profiles(assets, unit)
    files, members = [], {}
    dst = "/home/meego/opendh/apps/" + ident + "/"
    for source, mode in [(Path(abi["file"]), "0755"), (Path("app.manifest"), "0644")]:
        if source.is_symlink() or not source.is_file() or source.stat().st_size > 200 * 1024**2:
            raise ValueError("expected bounded regular file " + str(source))
        name = "payload/" + source.name
        data = members[name] = source.read_bytes()
        if mode == "0755" and digest(data) != abi["sha256"]:
            raise ValueError("executable changed after ABI check")
        files.append(dict(src=name, dst=dst + source.name, mode=mode, size=len(data),
                          sha256=digest(data), expect_old=["absent"]))
    deps = dict(exact=["/etc/version.txt"] if profiles else [], behaviour=[],
                present=[abi["interpreter"]] + sorted(LIBS[n] for n in abi["needed"]))
    component = dict(id=ident, version=version, deps=deps, files=files, flags=[], overlays=[], hooks=[])
    manifest = dict(format="gdh-bundle/1", id=ident, version=version, created=created,
                    min_installer="0.2.0", components=[component], profiles=profiles)
    members["bundle.json"] = encode(manifest)
    sums = checksums(members)
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    kid = digest(public)[:16]
    signature = encode(dict(alg="ed25519", key_id=kid, sig=private.sign(sums).hex()))
    dest = Path("out/dev")
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest) as tmp:
        path = Path(tmp) / (ident + ".gdhb")
        with tarfile.open(path, "w", format=tarfile.USTAR_FORMAT) as t:
            for name, data in sorted({**members, "SHA256SUMS": sums, "SHA256SUMS.sig": signature}.items()):
                entry = tarfile.TarInfo(name)
                entry.size = len(data)
                t.addfile(entry, io.BytesIO(data))
        verify(path, public, members)
        report = dict(development_only=True,
                      compatibility=(SOFTWARE + ", unproven" if profiles else "none: installs on no unit"),
                      bundle=str(dest / path.name), sha256=digest(path.read_bytes()),
                      manifest_sha256=digest(members["bundle.json"]), key_id=kid, abi=abi,
                      verified=["signature", "member list", "checksums", "manifest and payload equality"])
        (Path(tmp) / "dev.pub").write_text(public.hex() + "\n")
        (Path(tmp) / "bundle.json").write_bytes(members["bundle.json"])
        (Path(tmp) / "validation.json").write_bytes(encode(report))
        for item in Path(tmp).iterdir():
            item.replace(dest / item.name)
    return report
