# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
"""`genesisctl firmware check`: is a navigation update package the right one, and complete?

It only reads. The package brings a table with the size and CRC-32 of each of its files,
and that table is what the files are compared with.
"""
import binascii
import hashlib
import os
import re
import xml.etree.ElementTree as ET

from .errors import DevkitError, EXIT_GENERIC, EXIT_OK, EXIT_USAGE
from .output import emit_json

MANIFEST = ".lge.upgrade.xml"
#: The files that hold the software the emulator boots.
SYSTEM = ("HU/images/boot.img", "HU/images/NP/rootfs.img", "essentials")
#: Region tag in a version -> (country code, name). The names are those of the factory interface.
REGIONS = {"KOR": (0, "Korea"), "USA": (1, "North America"), "CHN": (2, "China"), "GEN": (3, "general"),
           "MES": (4, "Middle East"), "EUR": (5, "Europe"), "CAN": (6, "Canada"), "RUS": (7, "Russia")}
DEPTH = 3
SHOWN = 10


def _refuse(message, hint="docs/import.md"):
    raise DevkitError("usage", message, hint=hint, exit_code=EXIT_USAGE)


def find(path):
    """The package folder: ``path`` or a folder at most DEPTH levels below it."""
    path = os.path.abspath(path)
    if not os.path.isdir(path):
        _refuse("%s is not a folder; give the folder that the update was downloaded to" % path)
    found = []
    for d, dirs, names in os.walk(path):
        if MANIFEST in (n.lower() for n in names):
            found.append(d)
            dirs[:] = []
        elif len(os.path.relpath(d, path).split(os.sep)) >= DEPTH and d != path:
            dirs[:] = []
        dirs.sort()
    if not found:
        _refuse("no %s in %s: this is not an update for the 9.2-inch unit, or the hidden files "
                "were not copied" % (MANIFEST, path))
    if len(found) > 1:
        _refuse("%s holds more than one package; name one of: %s" % (path, ", ".join(found)))
    return found[0]


def listing(root):
    """{lower-case relative name: path}. FAT and exFAT drives do not keep upper and lower case apart."""
    out = {}
    for d, _dirs, names in os.walk(root):
        for n in names:
            p = os.path.join(d, n)
            if os.path.isfile(p) and not os.path.islink(p):
                out[os.path.relpath(p, root).replace(os.sep, "/").lower()] = p
    return out


def crc32(path):
    c = 0
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(4 << 20), b""):
            c = binascii.crc32(chunk, c)
    return c & 0xFFFFFFFF


def read_manifest(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            root = ET.fromstring(f.read().strip())
    except ET.ParseError as err:
        _refuse("%s cannot be read: %s" % (path, err))

    def text(tag):
        return (root.findtext(tag) or "").strip() or None
    return {"version": text("version"), "build_date": text("build-date"), "essentials_md5": text("essentials")}


def read_table(path):
    """[(relative name, CRC-32, size)] from the package's .ver file: folder|name|id|crc|size|flag."""
    with open(path, encoding="utf-8", errors="replace") as f:
        lines = [x.strip() for x in f if x.strip()]
    rows = []
    try:
        if not lines[0].startswith("+|"):
            raise ValueError("no header")
        for line in lines[1:]:
            folder, name, _id, crc, size = line.split("|")[:5]
            rel = "/".join(folder.split("\\")[1:] + [name])
            rows.append((rel, int(crc) & 0xFFFFFFFF, int(size)))
    except (ValueError, IndexError):
        _refuse("%s is not a file table this program knows" % path)
    return rows


def region(version):
    m = re.match(r"DH\w*\.([A-Z]{3})\.", version or "")
    return REGIONS.get(m.group(1)) if m else None


def matching_profile(version, profiles):
    """The name of the profile that is for this version, or None."""
    for p in profiles:
        if version and re.search(re.escape(version) + r"(?![\w.]*\w)", p.get("description", "")):
            return p["name"]
    return None


def check(folder, profiles=(), full=False):
    """The report that `firmware check` prints."""
    root = find(folder)
    files = listing(root)
    man = read_manifest(files[MANIFEST])
    where = region(man["version"])
    wrong = []       # [{"file", "problem"}]

    def bad(name, problem):
        wrong.append({"file": name, "problem": problem})
    for name in SYSTEM:
        if name.lower() not in files:
            bad(name, "missing")
    tables = sorted(n for n in files if n.endswith(".ver") and "/" not in n)
    rows = read_table(files[tables[0]]) if tables else []
    for name, crc, size in rows:
        path = files.get(name.lower())
        if path is None:
            if name not in SYSTEM:
                bad(name, "missing")
        elif os.path.getsize(path) != size:
            bad(name, "size %d, should be %d" % (os.path.getsize(path), size))
        elif full and crc32(path) != crc:
            bad(name, "damaged: wrong CRC-32")
    if "essentials" in files and man["essentials_md5"]:
        with open(files["essentials"], "rb") as f:
            if hashlib.md5(f.read()).hexdigest() != man["essentials_md5"].lower() \
                    and not any(w["file"] == "essentials" for w in wrong):
                bad("essentials", "damaged: wrong MD5")
    return {"ok": bool(rows and not wrong), "folder": root, "version": man["version"],
            "build_date": man["build_date"], "country": where[0] if where else None,
            "region": where[1] if where else None, "profile": matching_profile(man["version"], profiles),
            "files": len(rows), "checked": "size and CRC-32" if full else "size", "wrong": wrong}


def show(rep):
    print("folder    %s" % rep["folder"])
    print("version   %s, built %s" % (rep["version"], rep["build_date"]))
    print("region    %s" % ("%s (country code %d)" % (rep["region"], rep["country"]) if rep["region"]
                            else "unknown"))
    print("profile   %s" % (rep["profile"] or "none yet for this version: docs/regions.md"))
    print("files     %s" % ("%d in the package's table, compared by %s" % (rep["files"], rep["checked"])
                            if rep["files"] else "the package has no .ver table to compare with"))
    for w in rep["wrong"][:SHOWN]:
        print("PROBLEM   %s: %s" % (w["file"], w["problem"]))
    if len(rep["wrong"]) > SHOWN:
        print("          and %d more" % (len(rep["wrong"]) - SHOWN))
    if not rep["ok"]:
        print("This package cannot be used as it is: see docs/import.md")
    elif rep["checked"] == "size":
        print("The package is complete. Add --full to compare the contents of every file too.")
    else:
        print("The package is complete and undamaged.")


def cmd_check(args, profiles):
    js = getattr(args, "json", False)
    try:
        rep = check(args.folder, profiles, args.full)
    except OSError as err:
        raise DevkitError("unreadable", "cannot read the package: %s" % err, hint="docs/import.md")
    if js:
        emit_json(rep)
    else:
        show(rep)
    return EXIT_OK if rep["ok"] else EXIT_GENERIC


def add_parser(sub, common):
    p = sub.add_parser("firmware", parents=[common], help="check FOLDER: is an official update package complete?")
    s = p.add_subparsers(dest="firmware_command")
    a = s.add_parser("check", parents=[common], help="name the version and region, compare every file with the "
                     "package's own table (read-only)")
    a.add_argument("folder", metavar="FOLDER")
    a.add_argument("--full", action="store_true", help="also compute the CRC-32 of every file (up to some minutes)")
    return p
