#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
"""Derive a disposable QEMU disk for a Genesis DH head unit from user-supplied images.

Reads the original images (never writes them), checks their SHA-256 against the
profile, and writes a sparse raw base disk plus a qcow2 run overlay under the
state directory (default ~/.local/share/opendh-qemu/<profile>/). Proprietary
inputs and generated disks stay outside the repository.

    python3 qemu/prepare.py --profile usa-sop-10.031
    python3 qemu/prepare.py --profile usa-sop-10.031 --check

Needs: sfdisk, mkfs.ext4, mkswap (util-linux, e2fsprogs) and qemu-img for the
overlay. No root privileges and no network.
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SECTOR = 512
MIB = 1024 * 1024


def sha256(path, bufsize=8 * MIB):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(bufsize)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def load_profile(name):
    """A profile by name (qemu/profiles/NAME.json) or by path (FILE.json)."""
    path = name if name.endswith(".json") else os.path.join(HERE, "profiles", name + ".json")
    with open(path) as f:
        prof = json.load(f)
    prof["_path"] = path
    return prof


def resolve_inputs(prof, asset_root):
    out = {}
    for key, spec in prof["inputs"].items():
        p = os.path.join(asset_root, spec["path"])
        out[key] = (p, spec["sha256"])
    return out


def accepted(prof, key):
    """Every SHA-256 the profile takes for an input: the pinned one, then known equivalents."""
    spec = prof["inputs"][key]
    return [spec["sha256"]] + sorted(spec.get("also_sha256", {}))


def state_dir(prof, override=None):
    if override:
        return override
    base = os.environ.get("OPENDH_QEMU_STATE") or os.path.join(
        os.path.expanduser("~"), ".local", "share", "opendh-qemu")
    return os.path.join(base, prof["name"])


def verify_inputs(prof, inputs):
    """Problems found. Records in ``inputs`` the hash each file really has."""
    bad = []
    for key, (p, want) in sorted(inputs.items()):
        if not os.path.isfile(p):
            bad.append("%s: missing %s" % (key, p))
            continue
        got = sha256(p)
        if got not in accepted(prof, key):
            bad.append("%s: mismatch: sha256 %s, but the profile needs %s (%s)" % (key, got, want, p))
        else:
            inputs[key] = (p, got)
            print("ok  %-8s %s" % (key, got[:16]))
    return bad


def layout(prof, inputs):
    """Return [(number, start_sector, size_sectors, type, fill)] and total sectors."""
    parts = []
    lba = 2048
    primary = [p for p in prof["partitions"] if p["number"] <= 3]
    logical = [p for p in prof["partitions"] if p["number"] >= 5]

    def size_of(p):
        if "image" in p:
            return os.path.getsize(inputs[p["image"]][0]) // SECTOR
        return p["mib"] * MIB // SECTOR

    for p in primary:
        n = size_of(p)
        parts.append((p["number"], lba, n, p["type"], p))
        lba += n
        lba = (lba + 2047) // 2048 * 2048
    ext_start = lba
    lba += 2048
    for p in logical:
        n = size_of(p)
        parts.append((p["number"], lba, n, p["type"], p))
        lba += n + 2048
        lba = (lba + 2047) // 2048 * 2048
    ext_size = lba - ext_start
    parts.append((4, ext_start, ext_size, "5", None))
    return sorted(parts, key=lambda x: x[0]), lba + 2048


def sfdisk_script(parts):
    lines = ["label: dos", "unit: sectors", ""]
    # sfdisk wants primaries, then the extended entry, then logicals in order.
    for num, start, size, ptype, _ in parts:
        lines.append("start=%d, size=%d, type=%s" % (start, size, ptype))
    return "\n".join(lines) + "\n"


def copy_into(src, dst, offset_bytes):
    with open(src, "rb") as fi, open(dst, "r+b") as fo:
        fo.seek(offset_bytes)
        while True:
            b = fi.read(8 * MIB)
            if not b:
                break
            if b.count(0) == len(b):
                fo.seek(len(b), 1)  # keep the image sparse
            else:
                fo.write(b)


def make_ext4(dst, offset_bytes, size_sectors, label, tmpdir):
    img = os.path.join(tmpdir, "part.ext4")
    if os.path.exists(img):
        os.unlink(img)
    with open(img, "wb") as f:
        f.truncate(size_sectors * SECTOR)
    # The 2.6.37 factory kernel predates metadata_csum, 64bit and orphan_file,
    # which current e2fsprogs enable by default; it would refuse to mount them.
    subprocess.check_call(["mkfs.ext4", "-q", "-F", "-L", label,
                           "-O", "^metadata_csum,^metadata_csum_seed,^64bit,^orphan_file",
                           "-E", "root_owner=0:0", img])
    copy_into(img, dst, offset_bytes)
    os.unlink(img)


def make_swap(dst, offset_bytes, size_sectors, tmpdir):
    img = os.path.join(tmpdir, "part.swap")
    with open(img, "wb") as f:
        f.truncate(size_sectors * SECTOR)
    subprocess.check_call(["mkswap", "-q", img], stdout=subprocess.DEVNULL)
    copy_into(img, dst, offset_bytes)
    os.unlink(img)


def build(prof, inputs, sdir):
    os.makedirs(sdir, exist_ok=True)
    tmp = os.path.join(sdir, "tmp")
    os.makedirs(tmp, exist_ok=True)
    base = os.path.join(sdir, "base.raw")
    parts, total = layout(prof, inputs)
    part_tmp = base + ".partial"
    with open(part_tmp, "wb") as f:
        f.truncate(total * SECTOR)
    script = sfdisk_script(parts)
    subprocess.run(["sfdisk", "-q", "--no-reread", "--no-tell-kernel", part_tmp],
                   input=script.encode(), check=True)
    for num, start, size, ptype, p in parts:
        if p is None:
            continue
        off = start * SECTOR
        if "image" in p:
            print("copy %-10s -> sda%d (%d MiB)" % (p["image"], num, size * SECTOR // MIB))
            copy_into(inputs[p["image"]][0], part_tmp, off)
        elif p.get("fs") == "swap":
            make_swap(part_tmp, off, size, tmp)
        elif p.get("fs") == "ext4":
            make_ext4(part_tmp, off, size, p.get("label", "sda%d" % num), tmp)
    os.replace(part_tmp, base)
    shutil.rmtree(tmp, ignore_errors=True)
    meta = {"profile": prof["name"], "inputs": {k: v[1] for k, v in inputs.items()},
            "layout": [[n, s, z, t] for n, s, z, t, _ in parts]}
    with open(os.path.join(sdir, "base.json"), "w") as f:
        json.dump(meta, f, indent=1, sort_keys=True)
    os.chmod(base, 0o444)
    print("wrote %s (%d MiB apparent)" % (base, total * SECTOR // MIB))
    return base


# Virtual compatibility modifications, applied to a copy of base.raw (compat.raw)
# so base.raw stays a pristine derivation of the factory images. Each patch is
# named, switchable and recorded in compat.json. Patches derive their content
# from the guest's own files at build time or add files written here; no OEM
# file content lives in Git.
SERIAL_SHELL_LINE = "S9:2345:respawn:/sbin/agetty -L -n -l /bin/sh 115200 ttyS0 vt100"
INPUT_BRIDGE_LINE = "S8:2345:respawn:/usr/bin/python /usr/sbin/opendh-qemu-input"
GATE_LINE = "S7:5:wait:/usr/bin/python /usr/sbin/opendh-qemu-gate --daemon"
UXLAUNCH_LINE = "x:5:respawn:/usr/sbin/uxlaunch"


def _before_uxlaunch(text, *lines):
    """Insert inittab lines just before the factory uxlaunch entry (init starts entries
    in file order, and a wait entry holds the ones after it)."""
    out = text.rstrip("\n").split("\n")
    if UXLAUNCH_LINE not in out:
        raise RuntimeError("inittab: no %r line" % UXLAUNCH_LINE)
    i = out.index(UXLAUNCH_LINE)
    return "\n".join(out[:i] + list(lines) + out[i:]) + "\n"

# The DIS has PCH UARTs named ttyAM*: ttyAM0/ttyAM3 front/rear LCD controller
# links and ttyAM4 the MICOM alive link (UIStateManagerDaemon strings). QEMU
# gives 16550s instead; run.py wires ttyS1-3 to host sockets, and this rule
# gives them the factory names. Without ttyAM4 UISH passes fd -1 to FD_SET and
# glibc's fortify check aborts it (0x081f0ef7). /dev/micom (SPI on the DIS) is
# an emulated FTDI port here; see run.py MICOM_SPI.
UART_RULES = """# opendh-qemu: name QEMU's extra 16550 ports like the DIS PCH UARTs
KERNEL=="ttyS1", SYMLINK+="ttyAM4", MODE="0666"
KERNEL=="ttyS2", SYMLINK+="ttyAM0", MODE="0666"
# run.py --micom-link uart (kernel argument opendh.micom=uart): ttyS3 carries the
# MICOM command channel and ttyAM3 is a pty (opendh-qemu-lcdpty); otherwise ttyS3 is
# the rear LCD link and the MICOM channel is the emulated FTDI port.
KERNEL=="ttyS3", PROGRAM=="/bin/grep -q opendh.micom=uart /proc/cmdline", SYMLINK+="micom", MODE="0666", RUN+="/bin/stty -F /dev/%k raw -echo", GOTO="opendh_uart_end"
KERNEL=="ttyS3", SYMLINK+="ttyAM3", MODE="0666"
# MICOM command channel (run.py's emulated FTDI port), raw so binary frames pass
KERNEL=="ttyUSB0", SYMLINK+="micom", MODE="0666", RUN+="/bin/stty -F /dev/%k raw -echo"
LABEL="opendh_uart_end"
"""


def _xorg_vesa(text):
    # EMGD needs the GMA 500 (US15W) hardware; QEMU offers a Bochs VBE adapter.
    out, n = [], 0
    for line in text.splitlines(True):
        if line.strip().startswith("Driver") and '"emgd"' in line:
            line = line.replace('"emgd"', '"vesa"')
            n += 1
        out.append(line)
    if n != 1:
        raise RuntimeError("xorg-vesa: expected one emgd Driver line, found %d" % n)
    return "".join(out)


COMPAT_PATCHES = {
    # Root shell on QEMU's first serial port (ttyS0 appears once udev loads
    # 8250.ko). The physical unit has its console on ttyPCH2 instead.
    "serial-shell": {"kind": "edit", "path": "/etc/inittab",
                     "fn": lambda t: t.rstrip("\n") + "\n" + SERIAL_SHELL_LINE + "\n"},
    "uart-map": {"kind": "add", "path": "/etc/udev/rules.d/99-opendh-qemu-uart.rules",
                 "content": UART_RULES},
    "xorg-vesa": {"kind": "edit", "path": "/etc/X11/xorg.conf.d/xorg.conf", "fn": _xorg_vesa},
    # First-boot state of /rw_data (sda7). The factory installer populates it;
    # the profile lists the minimum the boot needs (rw_seed).
    "rw-seed": {"kind": "seed"},
    # Touch: QEMU tablet -> uinput device with the MICOM touchscreen USB id,
    # so the factory is_micom/udev/mtev path takes over (guest/opendh-qemu-input.py).
    "input-bridge": {"kind": "add", "path": "/usr/sbin/opendh-qemu-input", "mode": 0o755,
                     "source": os.path.join(HERE, "guest", "opendh-qemu-input.py"),
                     "then": ("/etc/inittab", lambda t: _before_uxlaunch(t, INPUT_BRIDGE_LINE))},
    # Holds init before uxlaunch until the dial node exists, and gives ttyAM3 a pty
    # when ttyS3 carries the MICOM channel (run.py --micom-link uart, the
    # snapshot-capable layout; guest/opendh-qemu-gate.py). Needs input-bridge.
    "boot-gate": {"kind": "add", "path": "/usr/sbin/opendh-qemu-gate", "mode": 0o755,
                  "source": os.path.join(HERE, "guest", "opendh-qemu-gate.py"),
                  "then": ("/etc/inittab", lambda t: _before_uxlaunch(t, GATE_LINE))},
    # Deploy: installs a tar the host wrote to the transfer disk
    # (guest/opendh-qemu-recv.py; run only by guestshell.py push).
    "xfer-recv": {"kind": "add", "path": "/usr/sbin/opendh-qemu-recv", "mode": 0o755,
                  "source": os.path.join(HERE, "guest", "opendh-qemu-recv.py")},
}
DEFAULT_COMPAT = ["serial-shell", "uart-map", "xorg-vesa", "rw-seed", "input-bridge", "xfer-recv",
                  "boot-gate"]


def part_offset(disk, number):
    out = subprocess.check_output(["sfdisk", "-d", disk]).decode()
    for line in out.splitlines():
        name = line.split(":")[0].strip()
        if name.endswith(str(number)) and not name[:-len(str(number))].endswith(tuple("0123456789")):
            start = int(line.split("start=")[1].split(",")[0])
            return start * SECTOR
    raise RuntimeError("partition %d not found in %s" % (number, disk))


def debugfs(dev, *cmds, write=False):
    args = ["debugfs"] + (["-w"] if write else []) + ["-f", "-", dev]
    r = subprocess.run(args, input="\n".join(cmds).encode(), capture_output=True)
    err = [l for l in r.stderr.decode().splitlines()
           if l.strip() and not l.startswith("debugfs ")]
    if r.returncode != 0 or err:
        raise RuntimeError("debugfs: " + "; ".join(err or [str(r.returncode)]))
    return r.stdout.decode(errors="replace")


def _write_file(dev, sdir, path, data, mode, uid=0, gid=0):
    tmpf = os.path.join(sdir, "patch.tmp")
    with open(tmpf, "w") as f:
        f.write(data)
    exists = "Inode:" in subprocess.run(["debugfs", "-R", "stat %s" % path, dev],
                                         capture_output=True).stdout.decode()
    cmds = (["rm %s" % path] if exists else []) + [
        "write %s %s" % (tmpf, path), "sif %s mode 0100%03o" % (path, mode),
        "sif %s uid %d" % (path, uid), "sif %s gid %d" % (path, gid)]
    debugfs(dev, *cmds, write=True)
    os.unlink(tmpf)


def seed_rw(dev, seed):
    """Create the profile's rw_seed entries on an empty ext4 partition."""
    cmds = []
    for e in seed:
        path, uid, gid = e["path"], e.get("uid", 0), e.get("gid", 0)
        if "symlink" in e:
            cmds += ["symlink %s %s" % (path, e["symlink"])]
            continue
        mode = int(e.get("mode", "0755"), 8)
        cmds += ["mkdir %s" % path, "sif %s mode 0%o" % (path, 0o40000 | mode),
                 "sif %s uid %d" % (path, uid), "sif %s gid %d" % (path, gid)]
    debugfs(dev, *cmds, write=True)
    return len(seed)


def build_compat(sdir, names, prof):
    base = os.path.join(sdir, "base.raw")
    compat = os.path.join(sdir, "compat.raw")
    unknown = [n for n in names if n not in COMPAT_PATCHES]
    if unknown:
        raise SystemExit("unknown compat patch: %s" % ", ".join(unknown))
    if os.path.exists(compat):
        os.chmod(compat, 0o644)
        os.unlink(compat)
    work = compat + ".partial"
    subprocess.check_call(["cp", "--reflink=auto", "--sparse=always", base, work])
    os.chmod(work, 0o644)
    root = "%s?offset=%d" % (work, part_offset(work, 2))
    applied = []
    for name in names:
        spec = COMPAT_PATCHES[name]
        rec = {"patch": name}
        if spec["kind"] == "edit":
            path = spec["path"]
            cur = subprocess.run(["debugfs", "-R", "cat %s" % path, root],
                                 capture_output=True).stdout.decode()
            mode = int(debugfs(root, "stat %s" % path).split("Mode:")[1].split()[0], 8)
            _write_file(root, sdir, path, spec["fn"](cur), mode & 0o777)
            rec.update(file=path, sha256_before=hashlib.sha256(cur.encode()).hexdigest())
        elif spec["kind"] == "add":
            path = spec["path"]
            content = spec["content"] if "content" in spec else open(spec["source"]).read()
            _write_file(root, sdir, path, content, spec.get("mode", 0o644))
            rec.update(file=path, sha256=hashlib.sha256(content.encode()).hexdigest())
            if "then" in spec:
                tpath, fn = spec["then"]
                cur = subprocess.run(["debugfs", "-R", "cat %s" % tpath, root],
                                     capture_output=True).stdout.decode()
                mode = int(debugfs(root, "stat %s" % tpath).split("Mode:")[1].split()[0], 8)
                _write_file(root, sdir, tpath, fn(cur), mode & 0o777)
                rec["also"] = tpath
        elif spec["kind"] == "seed":
            part = prof.get("rw_seed_partition", 7)
            dev = "%s?offset=%d" % (work, part_offset(work, part))
            rec.update(partition=part, entries=seed_rw(dev, prof["rw_seed"]))
        applied.append(rec)
        print("compat %-13s %s" % (name, rec.get("file", "sda%s" % rec.get("partition", ""))))
    os.replace(work, compat)
    with open(os.path.join(sdir, "compat.json"), "w") as f:
        json.dump(applied, f, indent=1)
    return compat


def make_overlay(sdir, name="run.qcow2"):
    base = os.path.join(sdir, "compat.raw")
    if not os.path.exists(base):
        base = os.path.join(sdir, "base.raw")
    ov = os.path.join(sdir, name)
    for stale in (ov, os.path.join(sdir, "snapshots.json")):  # snapshots live in ov
        if os.path.exists(stale):
            os.unlink(stale)
    # nocow=on: on btrfs a copy-on-write qcow2 made every snapshot save crawl
    # (~18 MB/s with fsync storms); other filesystems ignore it.
    subprocess.check_call(["qemu-img", "create", "-q", "-f", "qcow2", "-F", "raw",
                           "-o", "nocow=on", "-b", base, ov])
    print("overlay %s over %s" % (ov, os.path.basename(base)))
    return ov


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--profile", default="usa-sop-10.031")
    ap.add_argument("--asset-root", default=os.environ.get("OPENDH_QEMU_ASSETS"),
                    help="read-only directory the profile's input paths are relative to")
    ap.add_argument("--state-dir")
    ap.add_argument("--check", action="store_true", help="verify input hashes only")
    ap.add_argument("--rebuild", action="store_true", help="rebuild base.raw even if present")
    ap.add_argument("--overlay-only", action="store_true", help="recreate the run overlay")
    ap.add_argument("--compat", default=None,
                    help="comma list of compatibility patches (%s), 'default' (%s), 'none', or 'list'"
                    % (",".join(COMPAT_PATCHES), ",".join(DEFAULT_COMPAT)))
    a = ap.parse_args(argv)
    if a.compat == "list":
        for name, c in COMPAT_PATCHES.items():
            print("%-13s %s" % (name, c.get("path", "directories on the writable partition")))
        return 0
    prof = load_profile(a.profile)
    if not a.asset_root:
        ap.error("set --asset-root or OPENDH_QEMU_ASSETS to the read-only image directory")
    inputs = resolve_inputs(prof, a.asset_root)
    sdir = state_dir(prof, a.state_dir)
    if a.overlay_only:
        make_overlay(sdir)
        return 0
    bad = verify_inputs(prof, inputs)
    if bad:
        print("\n".join(bad), file=sys.stderr)
        return 1
    if a.check:
        return 0
    if a.rebuild or not os.path.exists(os.path.join(sdir, "base.raw")):
        if os.path.exists(os.path.join(sdir, "base.raw")):
            os.chmod(os.path.join(sdir, "base.raw"), 0o644)
            os.unlink(os.path.join(sdir, "base.raw"))
        build(prof, inputs, sdir)
    if a.compat is not None:
        cpath = os.path.join(sdir, "compat.raw")
        if a.compat == "none":
            if os.path.exists(cpath):
                os.chmod(cpath, 0o644)
                os.unlink(cpath)
        else:
            names = DEFAULT_COMPAT if a.compat == "default" else [n for n in a.compat.split(",") if n]
            build_compat(sdir, names, prof)
    if shutil.which("qemu-img"):
        make_overlay(sdir)
    else:
        print("qemu-img not installed: overlay not created", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
