# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
"""genesisctl for the emulator-only DevKit: doctor, firmware, profile, sdk, app, emulator.

Everything runs on this computer. There is no transport to a head unit in this program,
so no option can select one.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys

from . import __version__, emulator, sdk, update
from .errors import DevkitError, EXIT_CONFIG, EXIT_GENERIC, EXIT_OK, EXIT_USAGE
from .output import emit_json, write
from .paths import KIT, QEMU_DIR, ROOT

PROFILES = os.path.join(QEMU_DIR, "profiles")
DEFAULT_PROFILE = "usa-sop-10.031"
#: (program, what needs it, needed without firmware, its package per family of INSTALL)
TOOLS = [
    ("make", "building apps", True, {"debian": "make", "fedora": "make"}),
    ("qemu-system-i386", "the emulator", False, {"debian": "qemu-system-x86", "fedora": "qemu-system-x86-core"}),
    ("qemu-img", "the guest disk and snapshots", False, {"debian": "qemu-utils", "fedora": "qemu-img"}),
    ("sfdisk", "the guest disk", False, {"debian": "fdisk", "fedora": "util-linux"}),
    ("mkswap", "the guest disk", False, {"debian": "util-linux", "fedora": "util-linux"}),
    ("mkfs.ext4", "the guest disk", False, {"debian": "e2fsprogs", "fedora": "e2fsprogs"}),
    ("debugfs", "the guest disk", False, {"debian": "e2fsprogs", "fedora": "e2fsprogs"}),
]
PHONE = {"debian": "qemu-system-x86 ffmpeg", "fedora": "qemu-device-usb-redirect ffmpeg-free openh264"}
INSTALL = {"debian": "sudo apt install", "fedora": "sudo dnf install"}
X86_LOADER = "/lib64/ld-linux-x86-64.so.2"
FREE_GB = 12


# ---------------------------------------------------------------- doctor

def _version(tool):
    try:
        r = subprocess.run([tool, "--version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                           timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"\d+\.\d+(?:\.\d+)?", r.stdout)
    return m.group(0) if m else None


def distro_family(path="/etc/os-release"):
    """"debian" (Ubuntu too), "fedora", or None: whose package names to show."""
    try:
        with open(path) as f:
            text = f.read()
    except OSError:
        return None
    words = " ".join(re.findall(r'^ID(?:_LIKE)?="?([^"\n]*)', text, re.M)).split()
    return next((w for w in words if w in INSTALL), None)


def install_hint(packages, family):
    """The command for this system, or the package names elsewhere."""
    if family:
        return "%s %s" % (INSTALL[family], packages[family])
    return "install the package that has it (Debian and Ubuntu call it %s, Fedora %s)" % (
        packages["debian"], packages["fedora"])


def runs_x86_64():
    """Can this computer start x86-64 programs, by itself or through an installed emulation?"""
    if os.uname().machine == "x86_64":
        return True
    try:
        return subprocess.run([X86_LOADER, "--version"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _mem_available_gb():
    try:
        with open("/proc/meminfo") as f:
            m = re.search(r"MemAvailable:\s+(\d+)", f.read())
        return round(int(m.group(1)) / 1048576.0, 1) if m else None
    except OSError:
        return None


def phone_simulator_lacks():
    """What `emulator adapter sim` needs and this computer does not have."""
    def output(*cmd):
        try:
            return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=20).stdout
        except (OSError, subprocess.SubprocessError):
            return ""
    out = []
    if "usb-redir" not in output("qemu-system-i386", "-device", "help"):
        out.append("QEMU's usb-redir device")
    if not re.search(r"libopenh264|libx264", output("ffmpeg", "-hide_banner", "-encoders")):
        out.append("an ffmpeg that encodes H.264")
    return out


def checks(profile, asset_root, state_dir=None):
    """[{"name", "state": ok|missing|warn, "detail", "fix", "for"}]: "for" is host, sdk or emulator."""
    out = []

    def add(name, state, detail, fix="", group="emulator"):
        out.append({"name": name, "state": state, "detail": detail, "fix": fix, "for": group})
    family = distro_family()
    v = sys.version_info
    add("python", "ok" if v >= (3, 9) else "missing", "%d.%d.%d" % v[:3], "Python 3.9 or newer", "host")
    for tool, why, host, packages in TOOLS:
        path = shutil.which(tool)
        detail = (_version(tool) or "found") if path else "not found; %s needs it" % why
        add(tool, "ok" if path else "missing", detail, install_hint(packages, family), "sdk" if host else "emulator")
    machine = os.uname().machine
    add("computer", "ok" if runs_x86_64() else "missing", machine,
        "the compiler is an x86-64 program: install x86-64 emulation (docs/getting-started.md, Apple silicon)", "sdk")
    kvm = emulator._load("run").kvm_usable()
    add("kvm", "ok" if kvm else "warn", "usable" if kvm else "not usable; the guest runs in slower software emulation",
        "enable virtualization and join the kvm group (docs/getting-started.md)" if machine == "x86_64" else
        "KVM speeds up this guest on x86-64 computers only; give the start more time: --wait 1800")
    mem = _mem_available_gb()
    add("memory", "ok" if mem is None or mem >= 2.5 else "warn", "%s GB available" % mem,
        "the guest takes 2 GB: close something, or start with --memory 1024")
    lacks = phone_simulator_lacks()
    add("phone simulator", "warn" if lacks else "ok", "optional; lacks " + " and ".join(lacks) if lacks else "ready",
        install_hint(PHONE, family) + " (only for `emulator adapter`)")
    prof = emulator._load("prepare").load_profile(profile)
    sdir = emulator._load("prepare").state_dir(prof, state_dir)
    probe = sdir
    while not os.path.isdir(probe):
        probe = os.path.dirname(probe)
    free = shutil.disk_usage(probe).free // 10**9
    add("disk space", "ok" if free >= FREE_GB else "warn", "%d GB free for %s" % (free, sdir),
        "keep about %d GB free, or set OPENDH_QEMU_STATE to another disk" % FREE_GB)
    have = sdk.installed()
    add("compiler", "ok" if have else "missing", sdk.sdk_dir() if have else "not installed",
        "genesisctl sdk setup", "sdk")
    if not asset_root:
        add("firmware images", "missing", "no image directory given",
            "put your own images in a directory and set OPENDH_QEMU_ASSETS (docs/firmware.md)")
    else:
        for key, (path, _sha) in sorted(emulator._load("prepare").resolve_inputs(prof, asset_root).items()):
            ok = os.path.isfile(path)
            add("image: " + key, "ok" if ok else "missing", path,
                "" if ok else "see docs/firmware.md, then: genesisctl profile check")
    return out


def cmd_doctor(args):
    root = args.asset_root or os.environ.get("OPENDH_QEMU_ASSETS")
    rep = checks(args.profile, root)
    ready = {g: not any(c["state"] == "missing" for c in rep if c["for"] in need) for g, need in
             (("tests", ("host",)), ("build", ("host", "sdk")), ("emulator", ("host", "emulator")))}
    if getattr(args, "json", False):
        emit_json({"ok": ready["tests"], "ready": ready, "checks": rep})
    else:
        for c in rep:
            print("%-8s %-18s %s" % (c["state"], c["name"], c["detail"]))
            if c["state"] != "ok" and c["fix"]:
                print("%-8s %-18s fix: %s" % ("", "", c["fix"]))
        print("\nhost tests: %s    build apps: %s    run the emulator: %s" % tuple(
            "ready" if ready[g] else "not ready" for g in ("tests", "build", "emulator")))
    return EXIT_OK if all(ready.values()) else EXIT_CONFIG


# ---------------------------------------------------------------- profiles

def _profile(name):
    try:
        return emulator._load("prepare").load_profile(name)
    except (OSError, ValueError) as err:
        raise DevkitError("usage", "cannot read profile %r: %s" % (name, err),
                          hint="genesisctl profile list", exit_code=EXIT_USAGE)


def cmd_profile(args):
    js, act = getattr(args, "json", False), args.profile_command
    prep = emulator._load("prepare")
    if act == "list":
        rows = [_profile(f[:-5]) for f in sorted(os.listdir(PROFILES)) if f.endswith(".json")]
        if js:
            emit_json({"profiles": [{"name": p["name"], "status": p.get("status"), "description": p["description"]}
                                    for p in rows]})
        else:
            for p in rows:
                print("%-18s %-10s %s" % (p["name"], p.get("status", ""), p["description"]))
        return EXIT_OK
    if act == "show":
        p = _profile(args.name)
        p.pop("_path")
        emit_json(p)
        return EXIT_OK
    if act == "check":
        root = args.asset_root or os.environ.get("OPENDH_QEMU_ASSETS")
        if not root:
            raise DevkitError("usage", "say where your images are: --asset-root DIR or OPENDH_QEMU_ASSETS",
                              hint="docs/firmware.md lists the files", exit_code=EXIT_USAGE)
        prof = _profile(args.name)
        rows = []
        for key, (path, want) in sorted(prep.resolve_inputs(prof, root).items()):
            got = prep.sha256(path) if os.path.isfile(path) else None
            rows.append({"input": key, "path": path, "expected": want, "sha256": got,
                         "state": "missing" if got is None else "ok" if got in prep.accepted(prof, key) else "mismatch"})
        ok = all(r["state"] == "ok" for r in rows)
        if js:
            emit_json({"ok": ok, "profile": prof["name"], "inputs": rows})
        else:
            for r in rows:
                print("%-9s %-7s %s" % (r["state"], r["input"], r["path"]))
                if r["state"] == "mismatch":
                    print("%-17s expected %s\n%-17s found    %s" % ("", r["expected"], "", r["sha256"]))
            print("all inputs match %s" % prof["name"] if ok else
                  "these images are not the ones %s describes; nothing was changed" % prof["name"])
        return EXIT_OK if ok else EXIT_GENERIC
    if act == "new":
        return profile_new(args, prep, js)
    raise DevkitError("usage", "genesisctl profile {list,show,check,new}", exit_code=EXIT_USAGE)


def profile_new(args, prep, js):
    """A profile for images nobody has tested yet: the template, plus the hashes of your files."""
    if not re.match(r"^[a-z0-9][a-z0-9.-]{0,40}$", args.name):
        raise DevkitError("usage", "a profile name is lowercase letters, digits, '.' and '-'", exit_code=EXIT_USAGE)
    out = os.path.abspath(args.output or args.name + ".json")
    if os.path.exists(out):
        raise DevkitError("usage", "%s exists" % out, exit_code=EXIT_USAGE)
    root = os.path.abspath(args.asset_root or os.environ.get("OPENDH_QEMU_ASSETS") or ".")
    with open(os.path.join(PROFILES, "template.json.example")) as f:
        prof = json.load(f)
    prof["name"], prof["status"] = args.name, "UNVERIFIED"
    prof["description"] = args.description or "unverified local images"
    prof["micom_params"]["country"] = args.country
    for key in ("boot", "rootfs", "kernel"):
        path = os.path.abspath(getattr(args, key))
        if not os.path.isfile(path):
            raise DevkitError("usage", "no such file %s" % path, exit_code=EXIT_USAGE)
        rel = os.path.relpath(path, root)
        if rel.startswith(".."):
            raise DevkitError("usage", "%s is outside the image directory %s" % (path, root), exit_code=EXIT_USAGE)
        prof["inputs"][key] = {"path": rel, "sha256": prep.sha256(path)}
    with open(out, "w") as f:
        json.dump(prof, f, indent=1)
        f.write("\n")
    if js:
        emit_json({"ok": True, "path": out})
    else:
        print("wrote %s (UNVERIFIED)\nuse it: genesisctl emulator --profile %s prepare" % (out, out))
    return EXIT_OK


def cmd_firmware(args):
    if args.firmware_command != "check":
        raise DevkitError("usage", "genesisctl firmware check FOLDER", hint="docs/import.md", exit_code=EXIT_USAGE)
    return update.cmd_check(args, [_profile(f[:-5]) for f in sorted(os.listdir(PROFILES)) if f.endswith(".json")])


# ---------------------------------------------------------------- apps

def cmd_app(args):
    if args.app_command != "new":
        raise DevkitError("usage", "genesisctl app new ID", exit_code=EXIT_USAGE)
    sys.path.insert(0, os.path.join(KIT, "tools"))
    import new_app
    try:
        dest = str(new_app.generate(args.app_id, args.name, args.dir))
    except SystemExit as err:
        raise DevkitError("usage", str(err), exit_code=EXIT_USAGE)
    ini = os.path.join(os.path.relpath(dest), "conformance.ini")
    if getattr(args, "json", False):
        emit_json({"ok": True, "app": args.app_id, "dir": dest})
    else:
        print("created %s\nbuild, install and start it:  genesisctl emulator run %s\n"
              "test it:                      genesisctl emulator test --app %s" % (dest, ini, ini))
    return EXIT_OK


# ---------------------------------------------------------------- parser

def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="structured JSON output")
    ap = argparse.ArgumentParser(prog="genesisctl", description="OpenDH DevKit: build and test apps for the 2015-2016 "
                                 "Genesis DH 9.2-inch head unit in an emulator on this computer.", parents=[common])
    ap.add_argument("--version", action="version", version="OpenDH DevKit " + __version__)
    sub = ap.add_subparsers(dest="command", metavar="COMMAND")
    p = sub.add_parser("doctor", parents=[common], help="what is installed, what is missing and how to fix it")
    p.add_argument("--profile", default=DEFAULT_PROFILE)
    p.add_argument("--asset-root", default=None)
    p.set_defaults(run=cmd_doctor)
    update.add_parser(sub, common).set_defaults(run=cmd_firmware)
    p = sub.add_parser("profile", parents=[common], help="firmware profiles: list, show, check your images, new")
    p.set_defaults(run=cmd_profile)
    s = p.add_subparsers(dest="profile_command")
    s.add_parser("list", parents=[common], help="the profiles this DevKit knows")
    a = s.add_parser("show", parents=[common], help="one profile as JSON")
    a.add_argument("name", nargs="?", default=DEFAULT_PROFILE)
    a = s.add_parser("check", parents=[common], help="do your images match a profile? (read-only)")
    a.add_argument("name", nargs="?", default=DEFAULT_PROFILE)
    a.add_argument("--asset-root", default=None, metavar="DIR")
    a = s.add_parser("new", parents=[common], help="write an UNVERIFIED profile for other images")
    a.add_argument("name")
    for key in ("boot", "rootfs", "kernel"):
        a.add_argument("--" + key, required=True, metavar="FILE")
    a.add_argument("--country", type=int, default=0, help="country code the vehicle controller would report "
                   "(1 = North America)")
    a.add_argument("--description", default=None)
    a.add_argument("--asset-root", default=None, metavar="DIR")
    a.add_argument("-o", "--output", default=None, metavar="FILE.json")
    p = sub.add_parser("app", parents=[common], help="create, diagnose, build, run, test and package apps")
    p.set_defaults(run=cmd_app)
    s = p.add_subparsers(dest="app_command")
    a = s.add_parser("new", parents=[common], help="write a small working app to opendh_apps/ID")
    a.add_argument("app_id", metavar="ID")
    a.add_argument("--name", default=None)
    a.add_argument("--dir", default=None)
    from . import project
    project.add_commands(s, common)
    sdk.add_parser(sub, common).set_defaults(run=sdk.cmd_sdk)
    es = argparse.ArgumentParser(add_help=False, parents=[common])
    es.add_argument("--scenario", default=argparse.SUPPRESS, help="simulated vehicle state (emulator scenario list)")
    emulator.add_parser(sub, es)
    sub.choices["emulator"].set_defaults(run=emulator.dispatch)
    return ap


def main(argv=None):
    # Debian keeps sfdisk, mkswap and debugfs in directories that are not on a user's PATH.
    have = os.environ.get("PATH", os.defpath).split(os.pathsep)
    os.environ["PATH"] = os.pathsep.join(have + [d for d in ("/usr/sbin", "/sbin") if d not in have])
    ap = build_parser()
    args = ap.parse_args(argv)
    if not args.command:
        ap.print_help()
        return EXIT_USAGE
    try:
        return args.run(args)
    except DevkitError as err:
        if getattr(args, "json", False):
            emit_json({"ok": False, "error": err.to_dict()})
        else:
            write(sys.stderr, "genesisctl: [%s] %s\n" % (err.code, err.message))
            if err.hint:
                write(sys.stderr, "  hint: %s\n" % err.hint)
        return err.exit_code


if __name__ == "__main__":
    sys.path.insert(0, ROOT)
    sys.exit(main())
