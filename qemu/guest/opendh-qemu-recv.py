# -*- coding: utf-8 -*-
# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
"""Install a host-sent tar from the OpenDH QEMU transfer disk (guest side).

Python 2.6 (the factory interpreter). The host writes, from byte 0 of the
read-only transfer disk (IDE model "OPENDH XFER"):

    512-byte header: "OPENDHX1 <seq> <length> <sha256>\\n", zero padded
    <length> bytes:   an uncompressed tar

This script finds the disk by model, drops the block cache, reads and checks
the payload, then writes each regular file as PATH.opendh-new and renames it
over PATH, so a reader never sees half a file. It prints one JSON line per
file and a final summary. It never runs on its own: guestshell.py calls it.

    opendh-qemu-recv [--expect-seq N] [--device PATH] [--root DIR]

--device and --root exist for the host tests (a plain file, a scratch tree).
"""
import glob
import hashlib
import os
import subprocess
import sys
import tarfile

try:
    import json
except ImportError:  # pragma: no cover - 2.6 has json
    json = None

MODEL = "OPENDH XFER"


def find_disk():
    for path in glob.glob("/sys/block/sd*/device/model"):
        if open(path).read().strip() == MODEL:
            return "/dev/" + path.split("/")[3]
    raise SystemExit("opendh-qemu-recv: no transfer disk (model %r)" % MODEL)


def read_payload(dev):
    if dev.startswith("/dev/"):
        # The host rewrote the disk behind the guest: drop cached blocks.
        subprocess.call(["blockdev", "--flushbufs", dev])
    f = open(dev, "rb")
    head = f.read(512).split("\0")[0].split()
    if len(head) != 4 or head[0] != "OPENDHX1":
        raise SystemExit("opendh-qemu-recv: no payload header on %s" % dev)
    seq, length, digest = int(head[1]), int(head[2]), head[3]
    data = f.read(length)
    f.close()
    if len(data) != length or hashlib.sha256(data).hexdigest() != digest:
        raise SystemExit("opendh-qemu-recv: payload %d failed its checksum" % seq)
    return seq, data, digest


def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n")


def main(argv):
    def opt(name, default=None):
        if name in argv:
            return argv[argv.index(name) + 1]
        return default
    expect = opt("--expect-seq")
    expect = int(expect) if expect is not None else None
    root = opt("--root", "")
    dev = opt("--device") or find_disk()
    seq, data, digest = read_payload(dev)
    if expect is not None and seq != expect:
        raise SystemExit("opendh-qemu-recv: stale payload %d (expected %d)" % (seq, expect))
    import StringIO
    tar = tarfile.open(fileobj=StringIO.StringIO(data), mode="r:")
    n = 0
    for m in tar.getmembers():
        name = "/" + m.name.lstrip("/")
        if ".." in name.split("/"):
            raise SystemExit("opendh-qemu-recv: refusing path %s" % name)
        dest = root + name
        if m.isdir():
            if not os.path.isdir(dest):
                os.makedirs(dest)
            os.chmod(dest, m.mode)
            continue
        if not m.isfile():
            raise SystemExit("opendh-qemu-recv: only files and directories (%s)" % dest)
        parent = os.path.dirname(dest)
        if not os.path.isdir(parent):
            os.makedirs(parent)
        blob = tar.extractfile(m).read()
        tmp = dest + ".opendh-new"
        out = open(tmp, "wb")
        out.write(blob)
        out.close()
        os.chmod(tmp, m.mode)
        try:
            os.chown(tmp, m.uid, m.gid)
        except OSError:
            pass
        os.rename(tmp, dest)
        n += 1
        emit({"file": name, "bytes": len(blob), "mode": "%o" % m.mode,
              "sha256": hashlib.sha256(blob).hexdigest()})
    emit({"done": True, "seq": seq, "files": n, "payload_sha256": digest, "disk": dev})


if __name__ == "__main__":
    main(sys.argv[1:])
