# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
"""genesisctl sdk: a reproducible compiler and sysroot for native head-unit apps.

    genesisctl sdk setup            fetch and unpack the pinned packages (about 43 MB)
    genesisctl sdk status           what is installed, and whether it can compile
    genesisctl sdk env              shell lines for other build systems
    genesisctl sdk check FILE...    does this binary fit the head unit's ABI?

The head unit runs 32-bit x86 (Atom) with glibc 2.15. Ubuntu 12.04 shipped the same
glibc, so its GCC 4.6 and its i386 -dev packages make a matching toolchain. sdk.lock.json
pins every package by SHA-256; the hashes come from Ubuntu's signed Release file. The
packages are downloaded by you from Ubuntu's archive and never redistributed here. No
factory file is needed to compile, and none is ever copied into the SDK.
"""
import hashlib
import io
import json
import os
import re
import shutil
import struct
import subprocess
import tarfile
import tempfile
import urllib.request

from .errors import DevkitError, EXIT_CONFIG, EXIT_GENERIC, EXIT_OK, EXIT_USAGE
from .output import emit_json

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCK = os.path.join(ROOT, "sdk", "sdk.lock.json")
TRIPLET = "i386-linux-gnu"
MAX_GLIBC = (2, 15)
INTERP = "/lib/ld-linux.so.2"
#: Libraries an app may name in DT_NEEDED: present in the factory userspace the SDK targets.
KNOWN_LIBS = frozenset("""libc.so.6 libm.so.6 libdl.so.2 libpthread.so.0 librt.so.1 libgcc_s.so.1 ld-linux.so.2
libX11.so.6 libXext.so.6 libXtst.so.6 libXi.so.6 libXfixes.so.3 libXdamage.so.1 libXrender.so.1 libXft.so.2
libxcb.so.1 libfontconfig.so.1 libfreetype.so.6 libexpat.so.1 libz.so.1 libGL.so.1 libEGL.so.1 libGLESv2.so.2
libasound.so.2 libusb-1.0.so.0 libdbus-1.so.3 libglib-2.0.so.0 libgobject-2.0.so.0 libgmodule-2.0.so.0
libgthread-2.0.so.0 libgstreamer-0.10.so.0 libgstbase-0.10.so.0 libgstapp-0.10.so.0
libgstinterfaces-0.10.so.0 libgstvideo-0.10.so.0 libgstaudio-0.10.so.0""".split())

CC_WRAPPER = r"""#!/bin/sh
# opendh-cc: GCC 4.6 for the head unit (i686, glibc 2.15). Written by `genesisctl sdk setup`.
R=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd) || exit 1
S=$R/sysroot
T=$R/tools
L=$S/usr/lib/i386-linux-gnu
unset GCC_EXEC_PREFIX COMPILER_PATH LIBRARY_PATH CPATH C_INCLUDE_PATH LD_RUN_PATH
export LC_ALL=C LD_LIBRARY_PATH="$T/usr/lib/x86_64-linux-gnu:$T/usr/lib:$T/lib/x86_64-linux-gnu"
exec "$T/usr/bin/gcc-4.6" -m32 --sysroot="$S" -B"$T/usr/bin/" -B"$L/" -L"$L" -L"$S/lib/i386-linux-gnu" \
  -isystem "$S/usr/include/i386-linux-gnu" -isystem "$S/usr/include/freetype2" -Wl,-rpath-link,"$L:$S/lib/i386-linux-gnu:$L/mesa:$L/mesa-egl" \
  -Wl,--hash-style=both -static-libgcc -fno-stack-protector -U_FORTIFY_SOURCE "$@"
"""


def lock():
    with open(LOCK) as f:
        return json.load(f)


def sdk_dir():
    base = os.environ.get("OPENDH_SDK")
    if base:
        return os.path.abspath(base)
    return os.path.join(os.path.expanduser("~"), ".local", "share", "opendh-sdk", lock()["id"])


def paths(d=None):
    d = d or sdk_dir()
    return {"dir": d, "cc": os.path.join(d, "bin", "opendh-cc"), "sysroot": os.path.join(d, "sysroot"),
            "stamp": os.path.join(d, "sdk.json")}


def installed(d=None):
    """The stamp of a complete install that matches the lock, or None."""
    p = paths(d)
    try:
        with open(p["stamp"]) as f:
            st = json.load(f)
    except (OSError, ValueError):
        return None
    return st if st.get("lock_sha256") == _sha(LOCK) and os.access(p["cc"], os.X_OK) else None


def require():
    if not installed():
        raise DevkitError("sdk_missing", "the head-unit compiler is not installed in %s" % sdk_dir(),
                          hint="run: genesisctl sdk setup", exit_code=EXIT_CONFIG)
    return paths()


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


# ---------------------------------------------------------------- unpacking

def deb_data(path):
    """The data.tar member of a .deb (an ar archive), as bytes."""
    with open(path, "rb") as f:
        if f.read(8) != b"!<arch>\n":
            raise DevkitError("sdk_package", "%s is not a .deb" % path, exit_code=EXIT_GENERIC)
        while True:
            h = f.read(60)
            if len(h) < 60:
                raise DevkitError("sdk_package", "%s has no data.tar" % path, exit_code=EXIT_GENERIC)
            name, size = h[:16].decode("ascii").strip().rstrip("/"), int(h[48:58])
            if name.startswith("data.tar"):
                return f.read(size)
            f.seek(size + (size & 1), 1)


def _inside(root, rel):
    """ROOT/rel, refusing a path that leaves ROOT (also through a symlinked directory)."""
    rel = os.path.normpath(rel.lstrip("/"))
    if rel == ".." or rel.startswith("../"):
        raise DevkitError("sdk_package", "unsafe path in a package: %s" % rel, exit_code=EXIT_GENERIC)
    full = os.path.join(root, rel)
    real_root = os.path.realpath(root)
    parent = os.path.realpath(os.path.dirname(full))
    if parent != real_root and not parent.startswith(real_root + os.sep):
        raise DevkitError("sdk_package", "package path escapes the SDK: %s" % rel, exit_code=EXIT_GENERIC)
    return full


def unpack(data, root):
    """Unpack files and links under ROOT. Absolute links are kept inside ROOT."""
    n = 0
    os.makedirs(root, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as t:
        for m in t:
            rel = os.path.normpath(m.name)
            if rel == ".":
                continue
            if rel.startswith("usr/share/") and not rel.endswith("/copyright"):
                continue      # locale data, man pages; licence texts are kept
            out = _inside(root, rel)
            if m.isdir():
                os.makedirs(out, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(out), exist_ok=True)
            if os.path.lexists(out) and not os.path.isdir(out):
                os.unlink(out)
            if m.issym():
                target = m.linkname
                if target.startswith("/"):
                    target = os.path.relpath(target.lstrip("/"), os.path.dirname(rel) or ".")
                _inside(root, os.path.join(os.path.dirname(rel), target))
                os.symlink(target, out)
            elif m.islnk():
                shutil.copy2(_inside(root, m.linkname), out)
            elif m.isfile():
                with open(out, "wb") as f:
                    shutil.copyfileobj(t.extractfile(m), f)
                os.chmod(out, 0o755 if m.mode & 0o111 else 0o644)
            else:
                continue      # no device nodes or fifos
            n += 1
    return n


def fetch(pkg, bases, cache, source=None):
    """The verified local path of one package."""
    name = os.path.basename(pkg["path"])
    out = os.path.join(cache, name)
    if source:
        src = os.path.join(source, name)
        if not os.path.isfile(src):
            raise DevkitError("sdk_package", "%s is not in %s" % (name, source), exit_code=EXIT_CONFIG)
        shutil.copyfile(src, out)
    elif not (os.path.isfile(out) and _sha(out) == pkg["sha256"]):
        err = None
        for base in bases:
            try:
                with urllib.request.urlopen(base + pkg["path"], timeout=60) as r, open(out + ".part", "wb") as f:
                    shutil.copyfileobj(r, f)
                os.replace(out + ".part", out)
                err = None
                break
            except OSError as e:
                err = e
        if err:
            raise DevkitError("sdk_download", "could not download %s: %s" % (name, err),
                              hint="check the network, or pass --from DIR with the packages", exit_code=EXIT_GENERIC)
    if _sha(out) != pkg["sha256"]:
        os.unlink(out)
        raise DevkitError("sdk_package", "%s does not have its pinned SHA-256; it was not used" % name,
                          exit_code=EXIT_GENERIC)
    return out


def setup(source=None, force=False, log=print):
    lk, d = lock(), sdk_dir()
    if installed(d) and not force:
        log("already installed: %s" % d)
        return paths(d)
    if os.path.exists(d) and os.listdir(d) and not os.path.isfile(os.path.join(d, "sdk.json")):
        raise DevkitError("usage", "%s exists and is not an OpenDH SDK" % d,
                          hint="set OPENDH_SDK to an empty directory", exit_code=EXIT_USAGE)
    parent = os.path.dirname(d)
    os.makedirs(parent, exist_ok=True)
    cache = os.path.join(parent, "packages")
    os.makedirs(cache, exist_ok=True)
    work = tempfile.mkdtemp(prefix=".sdk-", dir=parent)
    try:
        total = sum(p["size"] for p in lk["packages"]) >> 20
        log("%d packages, %d MB, from %s" % (len(lk["packages"]), total, source or lk["base_urls"][0]))
        for i, pkg in enumerate(lk["packages"], 1):
            deb = fetch(pkg, lk["base_urls"], cache, source)
            unpack(deb_data(deb), os.path.join(work, pkg["role"]))
            if i % 20 == 0:
                log("  %d/%d" % (i, len(lk["packages"])))
        _finish(work)
        os.makedirs(os.path.join(work, "bin"))
        cc = os.path.join(work, "bin", "opendh-cc")
        with open(cc, "w") as f:
            f.write(CC_WRAPPER)
        os.chmod(cc, 0o755)
        with open(os.path.join(work, "sdk.json"), "w") as f:
            json.dump({"id": lk["id"], "lock_sha256": _sha(LOCK), "packages": len(lk["packages"])}, f, indent=1)
        probe(cc)
        if os.path.exists(d):
            shutil.rmtree(d)
        os.rename(work, d)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    log("installed: %s" % d)
    return paths(d)


def _finish(work):
    """Make the sysroot movable: relative linker scripts, and the links Debian's
    alternatives system would have made for Mesa."""
    lib = os.path.join(work, "sysroot", "usr", "lib", TRIPLET)
    # Ubuntu's ld was built without sysroot support, so it takes the absolute paths in
    # these two scripts literally. Bare names are found through -L.
    for n in ("libc.so", "libpthread.so"):
        with open(os.path.join(lib, n)) as f:
            text = f.read()
        with open(os.path.join(lib, n), "w") as f:
            f.write(re.sub(r"/(?:usr/)?lib/i386-linux-gnu/", "", text))
    for sub, names in (("mesa", ("libGL.so", "libGL.so.1")), ("mesa-egl", ("libEGL.so.1", "libGLESv2.so.2"))):
        for n in names:
            src, dst = os.path.join(lib, sub, n), os.path.join(lib, n)
            if os.path.lexists(src) and not os.path.exists(dst):
                if os.path.lexists(dst):
                    os.unlink(dst)
                os.symlink(os.path.join(sub, n), dst)


PROBE_C = "#include <stdio.h>\n#include <X11/Xft/Xft.h>\nint main(void){return printf(\"%p\",(void*)XOpenDisplay(0))<0;}\n"


def probe(cc):
    """Compile and link a one-line X11 program; its ABI report. Raises if it does not fit."""
    with tempfile.TemporaryDirectory(prefix="odh-sdk-") as t:
        src, exe = os.path.join(t, "p.c"), os.path.join(t, "p")
        with open(src, "w") as f:
            f.write(PROBE_C)
        r = subprocess.run([cc, "-std=gnu99", "-O2", "-Wall", "-Werror", "-o", exe, src, "-lX11"],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if r.returncode:
            raise DevkitError("sdk_broken", "the compiler does not work:\n%s" % r.stdout[-1500:],
                              exit_code=EXIT_GENERIC)
        rep = abi(exe)
        if rep["problems"]:
            raise DevkitError("sdk_broken", "; ".join(rep["problems"]), exit_code=EXIT_GENERIC)
        return rep


# ---------------------------------------------------------------- ELF

class Elf32(object):
    """Just enough of ELF32 little-endian: header, interpreter, dynamic section, symbol versions."""

    def __init__(self, data, name="?"):
        self.d, self.name = data, name
        if data[:4] != b"\x7fELF":
            raise DevkitError("usage", "%s is not an ELF file" % name, exit_code=EXIT_USAGE)
        self.klass, self.order = data[4], data[5]
        self.interp, self.needed, self.soname = None, [], None
        self.versions, self.rpath, self._syms = {}, None, None
        self.machine = struct.unpack_from("<H", data, 18)[0]
        self.type = struct.unpack_from("<H", data, 16)[0]
        if self.klass == 1 and self.order == 1:
            self._parse()

    def _str(self, off):
        return self.d[off:self.d.index(b"\0", off)].decode("latin1")

    def _off(self, va):
        for v, o, n in self.loads:
            if v <= va < v + n:
                return va - v + o
        raise DevkitError("usage", "%s: damaged ELF (address 0x%x)" % (self.name, va), exit_code=EXIT_USAGE)

    def _parse(self):
        d = self.d
        phoff, = struct.unpack_from("<I", d, 28)
        phsz, phn = struct.unpack_from("<HH", d, 42)
        self.loads, dyn = [], None
        for i in range(phn):
            t, off, va, _pa, fsz, _m, _f, _a = struct.unpack_from("<8I", d, phoff + i * phsz)
            if t == 1:
                self.loads.append((va, off, fsz))
            elif t == 2:
                dyn = (off, fsz)
            elif t == 3:
                self.interp = self._str(off)
        self.tags = {}
        if not dyn:
            return
        need = []
        for o in range(dyn[0], dyn[0] + dyn[1], 8):
            tag, val = struct.unpack_from("<iI", d, o)
            if tag == 0:
                break
            if tag == 1:
                need.append(val)
            else:
                self.tags[tag & 0xffffffff] = val
        st = self.stroff = self._off(self.tags[5])
        self.needed = [self._str(st + n) for n in need]
        self.soname = self._str(st + self.tags[14]) if 14 in self.tags else None
        for t in (15, 29):
            if t in self.tags:
                self.rpath = self._str(st + self.tags[t])
        self.vernames = {}
        if 0x6ffffffe in self.tags:                     # DT_VERNEED
            o = self._off(self.tags[0x6ffffffe])
            for _ in range(self.tags.get(0x6fffffff, 0)):
                _v, cnt, f, aux, nxt = struct.unpack_from("<HHIII", d, o)
                a = o + aux
                for _ in range(cnt):
                    _h, _fl, other, nm, an = struct.unpack_from("<IHHII", d, a)
                    self.versions.setdefault(self._str(st + f), []).append(self._str(st + nm))
                    self.vernames[other & 0x7fff] = self._str(st + nm)
                    a += an
                o += nxt
        if 0x6ffffffc in self.tags:                     # DT_VERDEF
            o = self._off(self.tags[0x6ffffffc])
            for _ in range(self.tags.get(0x6ffffffd, 0)):
                _v, _f, ndx, _c, _h, aux, nxt = struct.unpack_from("<HHHHIII", d, o)
                self.vernames[ndx & 0x7fff] = self._str(st + struct.unpack_from("<I", d, o + aux)[0])
                o += nxt

    def symbols(self):
        """(undefined, defined): sets of (name, version or None); weak undefined ones are left out."""
        if self._syms:
            return self._syms
        d, und, dfn = self.d, set(), set()
        n = self._nsyms()
        so = self._off(self.tags[6])
        vs = self._off(self.tags[0x6ffffff0]) if 0x6ffffff0 in self.tags else None
        for i in range(1, n):
            nm, _val, _sz, info, _o, shn = struct.unpack_from("<IIIBBH", d, so + 16 * i)
            if not nm:
                continue
            v = struct.unpack_from("<H", d, vs + 2 * i)[0] & 0x7fff if vs is not None else 0
            key = (self._str(self.stroff + nm), self.vernames.get(v))
            if shn:
                dfn.add(key)
            elif info >> 4 != 2:
                und.add(key)
        self._syms = und, dfn
        return self._syms

    def _nsyms(self):
        if 4 in self.tags:                              # DT_HASH: nchain
            return struct.unpack_from("<I", self.d, self._off(self.tags[4]) + 4)[0]
        # DT_GNU_HASH: the highest chained symbol
        o = self._off(self.tags[0x6ffffef5])
        nb, symoff, bl, _s = struct.unpack_from("<4I", self.d, o)
        b = o + 16 + 4 * bl
        top = max(struct.unpack_from("<%dI" % nb, self.d, b))
        if top < symoff:
            return symoff
        c = b + 4 * nb
        while not struct.unpack_from("<I", self.d, c + 4 * (top - symoff))[0] & 1:
            top += 1
        return top + 1


def read_elf(path):
    with open(path, "rb") as f:
        return Elf32(f.read(), os.path.basename(path))


def _ver(text):
    m = re.match(r"GLIBC_(\d+)\.(\d+)", text)
    return (int(m.group(1)), int(m.group(2))) if m else None


def abi(path, extra_libs=()):
    """Static ABI facts of a binary and what would stop it on the head unit."""
    e = read_elf(path)
    bad = []
    if e.klass != 1 or e.order != 1 or e.machine != 3:
        return {"file": path, "problems": ["not a 32-bit x86 ELF file"], "sha256": _sha(path)}
    if e.interp and e.interp != INTERP:
        bad.append("its loader is %s, the head unit has %s" % (e.interp, INTERP))
    glibc = [v for vs in e.versions.values() for v in map(_ver, vs) if v]
    top = max(glibc) if glibc else None
    if top and top > MAX_GLIBC:
        bad.append("it needs GLIBC_%d.%d, the head unit has 2.15" % top)
    if e.rpath:
        bad.append("it has a run path (%s)" % e.rpath)
    unknown = [n for n in e.needed if n not in KNOWN_LIBS and n not in extra_libs]
    if unknown:
        bad.append("it needs libraries the SDK does not know on the head unit: %s" % ", ".join(unknown))
    return {"file": path, "sha256": _sha(path), "interpreter": e.interp, "needed": e.needed,
            "max_glibc": "%d.%d" % top if top else None, "problems": bad}


LIB_DIRS = ("/lib", "/usr/lib")


class Rootfs(object):
    """Read-only access to an ext rootfs image with debugfs (never mounted, never written)."""

    def __init__(self, image, work):
        self.image, self.work, self.cache = image, work, {}

    def lib(self, name):
        if name in self.cache:
            return self.cache[name]
        out, elf = os.path.join(self.work, name), None
        for d in LIB_DIRS:
            subprocess.run(["debugfs", "-R", "dump %s/%s %s" % (d, name, out), self.image],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if not (os.path.isfile(out) and os.path.getsize(out)):
                tgt = self._link("%s/%s" % (d, name))
                if tgt:
                    subprocess.run(["debugfs", "-R", "dump %s %s" % (tgt, out), self.image],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if os.path.isfile(out) and os.path.getsize(out):
                elf = read_elf(out)
                break
        self.cache[name] = elf
        return elf

    def _link(self, path, depth=0):
        """The regular file a symlink in the image leads to."""
        text = subprocess.run(["debugfs", "-R", "stat %s" % path, self.image], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL).stdout.decode("latin1")
        m = re.search(r'Fast link dest: "([^"]+)"', text)
        if not m:
            return path if "Type: regular" in text and depth else None
        tgt = os.path.normpath(os.path.join(os.path.dirname(path), m.group(1)))
        return self._link(tgt, depth + 1) if depth < 8 else None


def against_rootfs(path, image):
    """Every needed library and every (symbol, version) looked up in the developer's own rootfs."""
    if not shutil.which("debugfs"):
        raise DevkitError("sdk_check", "debugfs is not installed", hint="install the package e2fsprogs",
                          exit_code=EXIT_CONFIG)
    e, bad = read_elf(path), []
    with tempfile.TemporaryDirectory(prefix="odh-abi-") as t:
        fs = Rootfs(image, t)
        todo, seen, have, plain = list(e.needed), set(), set(), set()
        while todo:
            n = todo.pop(0)
            if n in seen:
                continue
            seen.add(n)
            lib = fs.lib(n)
            if not lib:
                bad.append("%s is not in the rootfs image" % n)
                continue
            _u, dfn = lib.symbols()
            have |= dfn
            plain |= set(s for s, _v in dfn)
            todo += lib.needed
        und, own = e.symbols()
        for s, v in sorted(und, key=str):
            if (s, v) not in have and not (v is None and s in plain):
                bad.append("symbol %s%s is not provided by the rootfs" % (s, "@" + v if v else ""))
    return {"image": image, "libraries": sorted(seen), "symbols": len(und), "problems": bad}


# ---------------------------------------------------------------- CLI

def build_env():
    """The environment an app Makefile needs: OPENDH_CC and friends."""
    p = require()
    return {"OPENDH_SDK": p["dir"], "OPENDH_CC": p["cc"], "OPENDH_SYSROOT": p["sysroot"]}


def env_lines():
    return ["export %s=%s" % (k, _q(v)) for k, v in build_env().items()]


def _q(s):
    return "'" + s.replace("'", "'\\''") + "'"


def cmd_sdk(args):
    act, js = args.sdk_command, getattr(args, "json", False)
    if act == "setup":
        p = setup(args.source and os.path.abspath(args.source), args.force, log=(lambda m: None) if js else print)
        if js:
            emit_json(dict(p, ok=True))
        return EXIT_OK
    if act == "status":
        st, p = installed(), paths()
        rep = {"installed": bool(st), "dir": p["dir"], "lock": lock()["id"]}
        if st:
            rep["probe"] = probe(p["cc"])["max_glibc"]
        if js:
            emit_json(rep)
        else:
            print("%s: %s" % (rep["lock"], "%s, compiles and links (max GLIBC_%s)" % (p["dir"], rep["probe"]) if st
                              else "not installed; run: genesisctl sdk setup"))
        return EXIT_OK if st else EXIT_CONFIG
    if act == "env":
        print("\n".join(env_lines()))
        return EXIT_OK
    if act == "check":
        reps = []
        for f in args.files:
            if not os.path.isfile(f):
                raise DevkitError("usage", "no such file %s" % f, exit_code=EXIT_USAGE)
            rep = abi(f, args.allow_lib or ())
            if args.rootfs:
                if not os.path.isfile(args.rootfs):
                    raise DevkitError("usage", "no such rootfs image %s" % args.rootfs, exit_code=EXIT_USAGE)
                rep["rootfs"] = against_rootfs(f, args.rootfs)
                rep["problems"] = rep["problems"] + rep["rootfs"]["problems"]
            reps.append(rep)
        ok = not any(r["problems"] for r in reps)
        if js:
            emit_json({"ok": ok, "files": reps})
        else:
            for r in reps:
                print("%s  %s  max GLIBC_%s  needs %s" % ("ok  " if not r["problems"] else "FAIL", r["file"],
                                                          r.get("max_glibc"), " ".join(r.get("needed", [])) or "-"))
                if "rootfs" in r and not r["rootfs"]["problems"]:
                    print("      %d symbols found in %d libraries of the rootfs image"
                          % (r["rootfs"]["symbols"], len(r["rootfs"]["libraries"])))
                for b in r["problems"]:
                    print("      " + b)
        return EXIT_OK if ok else EXIT_GENERIC
    raise DevkitError("usage", "genesisctl sdk {setup,status,env,check}", exit_code=EXIT_USAGE)


def add_parser(sub, common):
    p = sub.add_parser("sdk", parents=[common], help="the compiler and sysroot for native head-unit apps")
    s = p.add_subparsers(dest="sdk_command")
    a = s.add_parser("setup", parents=[common], help="download the pinned packages from Ubuntu's archive and unpack them")
    a.add_argument("--from", dest="source", metavar="DIR", default=None, help="use .deb files already in DIR (offline)")
    a.add_argument("--force", action="store_true", help="install again over an existing SDK")
    s.add_parser("status", parents=[common], help="is it installed, and does it compile")
    s.add_parser("env", parents=[common], help="export lines for other build systems")
    a = s.add_parser("check", parents=[common], help="does a binary fit the head unit (i686, glibc 2.15, known libraries)")
    a.add_argument("files", nargs="+")
    a.add_argument("--rootfs", metavar="IMAGE", default=None,
                   help="also look up every symbol in your own rootfs image (read-only)")
    a.add_argument("--allow-lib", action="append", metavar="SONAME", default=None)
    return p
