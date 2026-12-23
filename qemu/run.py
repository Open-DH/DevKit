#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
"""Start, inspect and stop the QEMU virtual Genesis DH head unit.

The guest has no network device at all. Its only host links are Unix sockets
in the state directory: the serial console, three UARTs named like the DIS's
PCH UARTs (MICOM alive link, front and rear LCD links) for the stubs, and the
QEMU monitor. Nothing here scans for, connects to or falls back to a physical
head unit.

    python3 qemu/run.py start [--headless] [--stage NAME]
    python3 qemu/run.py status
    python3 qemu/run.py screenshot OUT.png
    python3 qemu/run.py stop
    python3 qemu/run.py reset        # discard the run overlay
    python3 qemu/run.py start --dry-run   # print the command only
"""
import argparse
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ppm  # noqa: E402
import prepare  # noqa: E402

# Guest UARTs after ttyS0 (the console), in QEMU -serial order. The uart-map
# compat patch gives ttyS1-3 their factory names inside the guest.
UARTS = [("micom-uart", "ttyS1", "ttyAM4"), ("lcd-front", "ttyS2", "ttyAM0"),
         ("lcd-rear", "ttyS3", "ttyAM3")]
# The MICOM command channel. On the DIS it is SPI behind the kernel micom
# driver's /dev/micom; here it is an emulated FTDI USB serial port (the factory
# kernel ships ftdi_sio) that the uart-map patch names /dev/micom, carrying the
# same [cmd16 len16 payload] stream micommanager_userspace tokenizes.
MICOM_SPI = "micom-spi"
CHANNELS = [n for n, _, _ in UARTS] + [MICOM_SPI]
# MICOM command-channel layouts. "usb" puts it on the emulated
# FTDI port, which QEMU marks non-migratable, so no snapshot can be taken. "uart"
# puts it on the fourth 16550 (ttyS3) and gives the rear LCD link, which never
# carries data in the guest, a pty (guest/opendh-qemu-gate.py): every device is
# then migratable and `emulator snapshot` works. Both feed the same stub.
MICOM_LINKS = ("uart", "usb")
DEFAULT_MICOM_LINK = "uart"


def uarts_for(link):
    """[(channel, guest tty, factory name)] after the console, in -serial order."""
    if link == "uart":
        return UARTS[:2] + [(MICOM_SPI, "ttyS3", "micom")]
    return list(UARTS)


def channels_for(link):
    return [n for n, _, _ in uarts_for(link)] + ([] if link == "uart" else [MICOM_SPI])


# Audio (--audio). The hardware has two ALSA cards: 0 = Intel HDA with a Cirrus codec
# and 1 = the ML7213 I2S. The factory kernel has snd-hda-intel built
# in, so every mode except "off" adds QEMU's Intel HDA controller and the guest
# gets the factory card numbering: card 0 HDA (a QEMU codec, not the Cirrus one),
# card 1 ML7213. The ML7213 has no DMA in QEMU: a playback to card 1 blocks in
# the kernel for good, so tests never touch it.
#   none      HDA with a null backend (the default): opens, plays, captures silence
#   host      HDA line-out to the host's sound server; no capture
#   host-mic  as host, plus line-in from the host's default microphone (explicit only)
#   wav       HDA line-out recorded to a WAV file on the host
#   off       no sound device (ML7213 becomes card 0)
# In-guest deterministic capture (a prerecorded "microphone") uses snd-aloop,
# which the factory kernel ships as a module: genesisctl emulator audio.
AUDIO_MODES = ("none", "host", "host-mic", "wav", "off")
#: Bumped when the fixed devices change: an older snapshot then does not load.
MACHINE_LAYOUT = 2
#: The guest vmstate/disk node every snapshot goes to (the run overlay).
OVERLAY_NODE = "opendh-run"
STUB = os.path.join(HERE, "stubs", "micom_stub.py")
DEFAULT_RULES = os.path.join(HERE, "stubs", "micom_rules.json")


#: Stateful controller models by country, for rules that use one ("model" in the file).
REGION_MODELS = {0: "kor-2015", 1: "na-2015", 4: "mes-2015"}


def region_rules(prof, sdir, rules):
    """The controller's reply rules for this profile's region.

    The stock rules answer the variant request (0204) with country 1. For a profile of another
    country a copy with that code is written to the state directory. If the rules name a model,
    the copy names that region's, or none when there is none. Your own --rules are used as they are.
    """
    country = prof.get("micom_params", {}).get("country", 1)
    if rules != DEFAULT_RULES or country == 1:
        return rules
    with open(rules) as f:
        doc = json.load(f)
    for rule in doc["rules"]:
        if rule["on"] == "0204":
            for reply in rule["reply"]:
                reply[1] = reply[1][:2] + "%02x" % country + reply[1][4:]
            rule["meaning"] = "byte 1 is the country (%d, from the profile)" % country
    if "model" in doc:                  # a model answers before the rules, so it must match
        doc["model"] = REGION_MODELS.get(country)
    out = os.path.join(sdir, "micom_rules.json")
    with open(out, "w") as f:
        json.dump(doc, f, indent=1)
    return out


def start_stubs(sdir, names, rules, scenario=None, booted=False):
    """Attach a host stub to each named channel. SIMULATED peers, logged as JSONL."""
    p = paths(sdir)
    pids = {}
    for name in names:
        cmd = [sys.executable, STUB, "--sock", p["uart-" + name], "--name", name,
               "--log", os.path.join(sdir, name + ".jsonl"),
               "--ctl", os.path.join(sdir, name + ".ctl")]
        if name == MICOM_SPI:
            if rules:
                cmd += ["--rules", rules]
            if scenario:
                cmd += ["--scenario", scenario]
            if booted:
                cmd += ["--booted"]
        else:
            cmd += ["--raw"]
        log = open(os.path.join(sdir, name + ".stub.stderr"), "w")
        pids[name] = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT,
                                      start_new_session=True).pid
    return pids


def stop_stubs(sdir):
    try:
        st = json.load(open(paths(sdir)["state"]))
    except (OSError, ValueError):
        return
    for name, pid in st.get("stubs", {}).items():
        try:
            cmdline = open("/proc/%d/cmdline" % pid, "rb").read()
        except OSError:
            continue
        if b"micom_stub.py" in cmdline:
            os.kill(pid, signal.SIGTERM)
    kill_helper(st.get("attached"))

# Kernel command-line stages. Each one changes only what it names, so a boot
# that stops can be attributed. "factory" is the extlinux default unchanged.
STAGES = {
    "factory": [],
    "verbose": ["-quiet", "+loglevel=7", "+ignore_loglevel"],
    "single": ["-quiet", "+loglevel=7", "+single"],
    "shell": ["-quiet", "+loglevel=7", "+init=/bin/sh"],
}


class GuestError(RuntimeError):
    pass


def cmdline(prof, stage, extra=()):
    # QEMU's direct-kernel loader rejects "vga=current", which only syslinux
    # understands. Direct boot keeps QEMU's text
    # mode instead, so every -kernel stage drops it; record this as a deviation.
    # "lpj=" is the speed of the head unit's own 1.3 GHz processor. The guest runs on another
    # one: on a 4.5 GHz host the kernel's delays were too short and the boot stopped at
    # "IO-APIC + timer doesn't work!". Without it the kernel measures the speed itself.
    words = [w for w in prof["factory_cmdline"].split()
             if w != "vga=current" and not w.startswith("lpj=")]
    # Values the MICOM would have given the kernel micom driver (profile).
    words += ["micom.%s=%s" % kv for kv in sorted(prof.get("micom_params", {}).items())]
    for op in STAGES[stage] + list(extra):
        if op.startswith("-"):
            words = [w for w in words if w.split("=")[0] != op[1:]]
        else:
            words.append(op.lstrip("+"))
    return " ".join(words)


def paths(sdir):
    return {
        "overlay": os.path.join(sdir, "run.qcow2"),
        "base": os.path.join(sdir, "base.raw"),
        "pid": os.path.join(sdir, "qemu.pid"),
        "monitor": os.path.join(sdir, "monitor.sock"),
        "qmp": os.path.join(sdir, "qmp.sock"),
        "serial": os.path.join(sdir, "serial.log"),
        "serialsock": os.path.join(sdir, "serial.sock"),
        "debugcon": os.path.join(sdir, "debugcon.log"),
        "state": os.path.join(sdir, "run.json"),
        "vnc": os.path.join(sdir, "vnc.sock"),
        "xfer": os.path.join(sdir, "xfer.raw"),
        **{"uart-" + n: os.path.join(sdir, "%s.sock" % n) for n in CHANNELS},
        **{"uartlog-" + n: os.path.join(sdir, "%s.log" % n) for n in CHANNELS},
    }


def qemu_binary():
    for b in ("qemu-system-i386", "qemu-system-x86_64"):
        p = shutil.which(b)
        if p:
            return p
    return None


def kvm_usable():
    # An ARM computer can have /dev/kvm too, but not for an x86 guest.
    return os.uname().machine in ("x86_64", "i686") and os.access("/dev/kvm", os.R_OK | os.W_OK)


def build_command(prof, inputs, sdir, stage="verbose", headless=False, accel=None,
                  extra_append=(), memory=2048, smp=1, micom_link=DEFAULT_MICOM_LINK,
                  audio="none", audio_wav=None):
    p = paths(sdir)
    accel = accel or ("kvm" if kvm_usable() else "tcg")
    cmd = [qemu_binary() or "qemu-system-i386",
           "-name", "opendh-%s" % prof["name"],
           "-machine", "pc,accel=%s" % accel,
           # n270 is QEMU's Atom (Bonnell) model, the E660's core family.
           "-cpu", "n270" if accel == "tcg" else "host,-x2apic",
           "-smp", str(smp),
           "-m", str(memory),
           "-drive", "file=%s,if=ide,index=0,media=disk,format=qcow2,cache=writeback,node-name=%s"
           % (p["overlay"], OVERLAY_NODE),
           "-kernel", inputs["kernel"][0],
           "-append", cmdline(prof, stage, list(extra_append) +
                              (["+opendh.micom=uart"] if micom_link == "uart" else [])),
           # Bochs VBE adapter whose EDID advertises the 1280x720 panel mode the
           # factory xorg.conf asks for; without it VESA picks 1920x1200.
           "-vga", "none", "-device", "VGA,edid=on,xres=1280,yres=720",
           # USB 2.0 (the hardware's ports are EHCI too): the tablet, and a free port
           # that stays empty unless an add-on plugs a device in. The tablet must sit here:
           # with an EHCI bus present the factory kernel refuses a USB 2.0 device
           # on the UHCI one ("not running at top speed"). UHCI is
           # left for the "usb" MICOM link.
           "-usb", "-device", "usb-ehci,id=ehci0,addr=0x9",
           "-device", "usb-tablet,bus=ehci0.0,port=1",
           # No network device: the factory kernel has no driver for any NIC
           # QEMU emulates, and none is needed to boot. The host link is the
           # serial port and the transfer disk below.
           "-nic", "none",
           # Transfer disk, written by guestshell.py push (header + tar from
           # byte 0, no filesystem, so the factory automounter leaves it
           # alone); the guest only reads it. ide-hd cannot be read-only and a
           # CD would show the factory a disc. Second IDE channel: sda stays sda.
           "-drive", "file=%s,if=none,id=xfer,format=raw,cache=none" % p["xfer"],
           "-device", "ide-hd,drive=xfer,bus=ide.1,unit=0,model=OPENDH XFER",
           "-chardev", "socket,id=ser0,path=%s,server=on,wait=off,logfile=%s"
           % (p["serialsock"], p["serial"]),
           "-serial", "chardev:ser0",
           ]
    for name, _, _ in uarts_for(micom_link):
        # wait=off: the guest runs whether or not a stub is attached; bytes
        # the guest writes are always logged.
        cmd += ["-chardev", "socket,id=%s,path=%s,server=on,wait=off,logfile=%s"
                % (name, p["uart-" + name], p["uartlog-" + name]),
                "-serial", "chardev:%s" % name]
    if micom_link == "usb":
        cmd += ["-chardev", "socket,id=%s,path=%s,server=on,wait=off,logfile=%s"
                % (MICOM_SPI, p["uart-" + MICOM_SPI], p["uartlog-" + MICOM_SPI]),
                "-device", "usb-serial,chardev=%s,bus=usb-bus.0,port=2" % MICOM_SPI]
    if audio != "off":
        if audio == "wav":
            backend = "wav,path=%s" % (audio_wav or os.path.join(sdir, "audio-out.wav"))
        elif audio in ("host", "host-mic"):
            backend = host_audio_backend()
        else:
            backend = "none"
        # hda-output has no input at all; only host-mic gets a line-in.
        codec = "hda-duplex" if audio in ("host-mic", "none") else "hda-output"
        cmd += ["-audiodev", "%s,id=snd0" % backend,
                "-device", "intel-hda,id=hda0,addr=0x8",
                "-device", "%s,audiodev=snd0,bus=hda0.0" % codec]
    cmd += [
           "-monitor", "unix:%s,server,nowait" % p["monitor"],
           "-qmp", "unix:%s,server,nowait" % p["qmp"],
           "-pidfile", p["pid"],
           "-no-reboot"]
    if headless:
        cmd += ["-display", "none", "-vnc", "unix:%s" % p["vnc"]]
    else:
        cmd += ["-display", "gtk,zoom-to-fit=off"]
    return cmd


def host_audio_backend():
    """QEMU audiodev for the host's sound server: PipeWire, then PulseAudio, then ALSA."""
    run_dir = os.environ.get("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())
    if os.path.exists(os.path.join(run_dir, "pipewire-0")):
        return "pipewire"
    if os.path.exists(os.path.join(run_dir, "pulse", "native")):
        return "pa"
    return "alsa"


def running_pid(sdir):
    p = paths(sdir)["pid"]
    try:
        pid = int(open(p).read().strip())
    except (OSError, ValueError):
        return None
    try:
        os.kill(pid, 0)
    except OSError:
        return None
    try:
        exe = os.readlink("/proc/%d/exe" % pid)
    except OSError:
        return None
    return pid if "qemu-system" in os.path.basename(exe) else None


def monitor(sdir, command, timeout=5.0):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect(paths(sdir)["monitor"])
    buf = b""
    while b"(qemu)" not in buf:
        buf += s.recv(4096)
    s.sendall(command.encode() + b"\n")
    buf = b""
    end = time.time() + timeout
    while time.time() < end:
        try:
            chunk = s.recv(65536)
        except socket.timeout:
            break
        if not chunk:
            break
        buf += chunk
        if buf.rstrip().endswith(b"(qemu)"):
            break
    s.close()
    return buf.decode(errors="replace")


def qmp(sdir, commands, timeout=5.0):
    """Run QMP commands [(name, arguments)] in one session; return their replies."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect(paths(sdir)["qmp"])
    f = s.makefile("rw")
    json.loads(f.readline())  # greeting

    def call(name, arguments=None):
        msg = {"execute": name}
        if arguments:
            msg["arguments"] = arguments
        f.write(json.dumps(msg) + "\n")
        f.flush()
        while True:
            r = json.loads(f.readline())
            if "return" in r or "error" in r:
                return r
    call("qmp_capabilities")
    out = [call(n, a) for n, a in commands]
    s.close()
    return out


def selected(args):
    prof = prepare.load_profile(args.profile)
    sdir = prepare.state_dir(prof, args.state_dir)
    if not os.path.isfile(paths(sdir)["base"]):
        raise GuestError("no prepared guest for profile %s in %s: run prepare.py first"
                         % (prof["name"], sdir))
    asset_root = args.asset_root
    if not asset_root:
        meta = os.path.join(sdir, "run.json")
        if os.path.exists(meta):
            asset_root = json.load(open(meta)).get("asset_root")
    if not asset_root:
        raise GuestError("set --asset-root or OPENDH_QEMU_ASSETS to your image directory")
    return prof, sdir, prepare.resolve_inputs(prof, asset_root), asset_root


def machine_options(args):
    """The machine settings a start uses (also what a snapshot must match)."""
    return {"smp": int(getattr(args, "smp", None) or 1),
            "memory": int(getattr(args, "memory", None) or 2048),
            "micom_link": getattr(args, "micom_link", None) or DEFAULT_MICOM_LINK,
            "audio": getattr(args, "audio", None) or "none", "layout": MACHINE_LAYOUT}


def cmd_start(args):
    prof, sdir, inputs, asset_root = selected(args)
    p = paths(sdir)
    opts = machine_options(args)
    if opts["micom_link"] not in MICOM_LINKS:
        raise GuestError("--micom-link is one of %s" % ", ".join(MICOM_LINKS))
    if opts["audio"] not in AUDIO_MODES:
        raise GuestError("--audio is one of %s" % ", ".join(AUDIO_MODES))
    cmd = build_command(prof, inputs, sdir, stage=args.stage, headless=args.headless,
                        accel=args.accel, extra_append=args.append or (),
                        memory=opts["memory"], smp=opts["smp"], micom_link=opts["micom_link"],
                        audio=opts["audio"], audio_wav=getattr(args, "audio_wav", None))
    if args.dry_run:
        print(" ".join(cmd))
        return 0
    if running_pid(sdir):
        raise GuestError("guest already running (pid %d)" % running_pid(sdir))
    if not qemu_binary():
        raise GuestError("qemu-system-i386 is not installed "
                         "(Debian, Ubuntu: qemu-system-x86 qemu-utils; Fedora: qemu-system-x86 qemu-img)")
    if not os.path.exists(p["overlay"]):
        prepare.make_overlay(sdir)
    if not os.path.exists(p["xfer"]):
        with open(p["xfer"], "wb") as f:
            f.truncate(XFER_BYTES)
    for k in ["serial", "serialsock", "monitor", "qmp", "vnc"] + \
            ["uart-" + n for n in CHANNELS] + ["uartlog-" + n for n in CHANNELS]:
        if os.path.exists(p[k]):
            os.unlink(p[k])
    log = open(os.path.join(sdir, "qemu.stderr"), "w")
    subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    for _ in range(50):
        if running_pid(sdir):
            break
        time.sleep(0.1)
    pid = running_pid(sdir)
    if not pid:
        raise GuestError("qemu exited at once; see %s" % os.path.join(sdir, "qemu.stderr"))
    have = channels_for(opts["micom_link"])
    stubs = [] if args.stubs == "none" else \
        (have if args.stubs == "all" else args.stubs.split(","))
    bad = [n for n in stubs if n not in have]
    if bad:
        raise GuestError("unknown stub channel %s (have %s)" % (",".join(bad), ",".join(have)))
    scenario = getattr(args, "scenario", None)
    rules = region_rules(prof, sdir, args.rules)
    stub_pids = start_stubs(sdir, stubs, None if rules == "none" else rules,
                            scenario=scenario)
    json.dump({"pid": pid, "stage": args.stage, "headless": args.headless,
               "asset_root": asset_root, "stubs": stub_pids, "rules": rules,
               "scenario": scenario, "machine": opts,
               "started": time.time(), "cmd": cmd}, open(p["state"], "w"), indent=1)
    print("started pid %d (stage %s, %d vCPU, %d MiB, MICOM link %s, audio %s%s); serial log %s"
          % (pid, args.stage, opts["smp"], opts["memory"], opts["micom_link"], opts["audio"],
             ", scenario %s" % scenario if scenario else "", p["serial"]))
    for name, spid in sorted(stub_pids.items()):
        print("stub %-10s pid %d log %s" % (name, spid, os.path.join(sdir, name + ".jsonl")))
    return 0


def _stub_pid_alive(pid):
    try:
        return b"micom_stub.py" in open("/proc/%d/cmdline" % pid, "rb").read()
    except OSError:
        return False


def restart_stubs(sdir, names=None, scenario=False):
    """Restart host stubs on a running guest: the named ones, or every dead one.

    QEMU's chardev sockets are servers, so a new stub reattaches without touching the
    guest. scenario=False keeps the recorded scenario; None clears it; a name sets
    it (its rules apply from now, its events fire relative to the reattach).
    Returns {name: pid} of the stubs started.
    """
    p = paths(sdir)
    st = json.load(open(p["state"]))
    have = st.get("stubs", {})
    if scenario is not False:
        st["scenario"] = scenario
        names = sorted(set(names or []) | {MICOM_SPI})
    if names is None:
        names = [n for n, pid in have.items() if not _stub_pid_alive(pid)]
    unknown = [n for n in names if n not in channels_for(st.get("machine", {}).get(
        "micom_link", "usb"))]
    if unknown:
        raise GuestError("unknown stub channel %s" % ",".join(unknown))
    for n in names:
        pid = have.get(n)
        if pid and _stub_pid_alive(pid):
            os.kill(pid, signal.SIGTERM)
            for _ in range(30):
                if not _stub_pid_alive(pid):
                    break
                time.sleep(0.1)
    rules = st.get("rules")
    started = start_stubs(sdir, names, None if rules == "none" else rules,
                          scenario=st.get("scenario"), booted=True)
    have.update(started)
    st["stubs"] = have
    json.dump(st, open(p["state"], "w"), indent=1)
    return started


# ------------------------------------------------------------ hot-plugged USB device
#
# The free EHCI port can take one device at run time. An add-on module plugs it in and
# records it in run.json as "attached": {"id": qdev id, "chardev": bool, "pid": helper
# process, "match": word in that helper's command line}. The base emulator only knows
# how to take it away again: on detach, on stop and before a snapshot loads.

def attached(sdir):
    try:
        return json.load(open(paths(sdir)["state"])).get("attached")
    except (OSError, ValueError):
        return None


def set_attached(sdir, value):
    f = paths(sdir)["state"]
    st = json.load(open(f))
    st["attached"] = value
    json.dump(st, open(f, "w"), indent=1)


def kill_helper(state):
    pid, match = (state or {}).get("pid"), (state or {}).get("match")
    try:
        if pid and match and match.encode() in open("/proc/%d/cmdline" % pid, "rb").read():
            os.kill(pid, signal.SIGTERM)
    except OSError:
        pass


def qmp_ok(sdir, name, arguments):
    r = qmp(sdir, [(name, arguments)])[0]
    if "error" in r:
        raise GuestError("qmp %s: %s" % (name, r["error"].get("desc")))


def detach(sdir):
    state = attached(sdir)
    if not state:
        return False
    if running_pid(sdir):
        qmp(sdir, [("device_del", {"id": state["id"]})])
        if state.get("chardev"):
            for _ in range(20):         # the chardev is busy until the device is gone
                if "error" not in qmp(sdir, [("chardev-remove", {"id": state["id"]})])[0]:
                    break
                time.sleep(0.1)
    kill_helper(state)
    set_attached(sdir, None)
    return True


# ------------------------------------------------------------ snapshots
#
# Internal qcow2 snapshots of the run overlay plus the whole VM state. Only the
# overlay node is snapshotted (the transfer disk is stateless). The guest must use
# the "uart" MICOM link: QEMU refuses to save a VM with the usb-serial or usb-audio
# device. A snapshot only loads into a guest started with the same machine options
# (recorded in snapshots.json), and every snapshot lives in run.qcow2, so `reset`
# deletes them with the overlay.

def _image_snapshots(sdir):
    """Tags the run overlay really holds (qemu-img, shared read: works while running)."""
    try:
        out = subprocess.run(["qemu-img", "snapshot", "-l", "-U", paths(sdir)["overlay"]],
                             capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    tags = set()
    for line in out.splitlines()[2:]:
        parts = line.split()
        if len(parts) >= 2 and parts[0].isdigit():
            tags.add(parts[1])
    return tags


def _snapmeta(sdir):
    """snapshots.json, less any tag the overlay no longer holds (prepare or reset
    recreate it)."""
    f = os.path.join(sdir, "snapshots.json")
    try:
        meta = json.load(open(f))
    except (OSError, ValueError):
        return {}
    real = _image_snapshots(sdir)
    if real is not None:
        meta = {t: m for t, m in meta.items() if t in real}
    return meta


def _qmp_job(sdir, command, arguments, timeout=180.0):
    job = "%s-%d" % (command, int(time.time() * 1000))
    arguments = dict(arguments, **{"job-id": job})
    r = qmp(sdir, [(command, arguments)], timeout=timeout)[0]
    if "error" in r:
        raise GuestError("qmp %s: %s" % (command, r["error"].get("desc")))
    end = time.time() + timeout
    while time.time() < end:
        jobs = qmp(sdir, [("query-jobs", None)], timeout=timeout)[0].get("return", [])
        mine = [j for j in jobs if j["id"] == job]
        if mine and mine[0]["status"] == "concluded":
            qmp(sdir, [("job-dismiss", {"id": job})])
            if mine[0].get("error"):
                raise GuestError("%s: %s" % (command, mine[0]["error"]))
            return
        time.sleep(0.2)
    raise GuestError("%s did not finish in %.0f s" % (command, timeout))


def _machine_of(sdir):
    try:
        return json.load(open(paths(sdir)["state"])).get("machine", {})
    except (OSError, ValueError):
        return {}


def snapshot_save(sdir, tag, note=""):
    if not running_pid(sdir):
        raise GuestError("guest not running")
    machine = _machine_of(sdir)
    if attached(sdir):
        raise GuestError("detach the USB device before saving a snapshot")
    if machine.get("micom_link", "usb") != "uart":
        raise GuestError("snapshots need --micom-link uart (QEMU cannot save the usb-serial device)")
    meta = _snapmeta(sdir)
    if tag in meta:
        snapshot_delete(sdir, tag)
        meta = _snapmeta(sdir)
    t0 = time.time()
    _qmp_job(sdir, "snapshot-save", {"tag": tag, "vmstate": OVERLAY_NODE, "devices": [OVERLAY_NODE]})
    meta[tag] = {"machine": machine, "saved": time.time(), "note": note,
                 "seconds": round(time.time() - t0, 2)}
    json.dump(meta, open(os.path.join(sdir, "snapshots.json"), "w"), indent=1)
    return meta[tag]


def snapshot_load(sdir, tag):
    if not running_pid(sdir):
        raise GuestError("guest not running")
    meta = _snapmeta(sdir)
    if tag not in meta:
        raise GuestError("no snapshot %r (have %s)" % (tag, ", ".join(sorted(meta)) or "none"))
    if meta[tag]["machine"] != _machine_of(sdir):
        raise GuestError("snapshot %r was saved with %s; this guest runs %s"
                         % (tag, meta[tag]["machine"], _machine_of(sdir)))
    detach(sdir)                # snapshots never hold it
    t0 = time.time()
    try:
        _qmp_job(sdir, "snapshot-load", {"tag": tag, "vmstate": OVERLAY_NODE, "devices": [OVERLAY_NODE]})
    finally:
        # QEMU pauses the VM (restore-vm) before it loads, and leaves it paused when
        # the load fails: never leave a guest frozen behind an error.
        qmp(sdir, [("cont", None)])
    return round(time.time() - t0, 2)


def snapshot_delete(sdir, tag):
    meta = _snapmeta(sdir)
    if running_pid(sdir):
        _qmp_job(sdir, "snapshot-delete", {"tag": tag, "devices": [OVERLAY_NODE]})
    meta.pop(tag, None)
    json.dump(meta, open(os.path.join(sdir, "snapshots.json"), "w"), indent=1)


def snapshot_list(sdir):
    return _snapmeta(sdir)


def cmd_status(args):
    prof, sdir, inputs, _ = selected(args)
    pid = running_pid(sdir)
    st = {"profile": prof["name"], "state_dir": sdir, "running": bool(pid), "pid": pid}
    if pid:
        st["qemu_status"] = monitor(sdir, "info status").splitlines()[1:2]
    print(json.dumps(st, indent=1))
    return 0 if pid else 3


def cmd_screenshot(args):
    prof, sdir, inputs, _ = selected(args)
    if not running_pid(sdir):
        raise GuestError("guest not running")
    out = os.path.abspath(args.out)
    tmp = out + ".ppm"
    monitor(sdir, "screendump %s" % tmp)
    for _ in range(30):
        if os.path.exists(tmp) and os.path.getsize(tmp) >= PANEL[0] * PANEL[1] * 3:
            break
        time.sleep(0.1)
    if out.endswith(".png"):
        ppm.write_png(out, *ppm.read_ppm(tmp))
        os.unlink(tmp)
    else:
        os.replace(tmp, out)
    print(out)
    return 0


XFER_BYTES = 512 << 20  # sparse; the largest single push

PANEL = (1280, 720)
TABLET_MAX = 0x7FFF


def cmd_tap(args):
    """Touch the panel at screen pixel (x, y): QEMU tablet -> guest input bridge."""
    prof, sdir, inputs, _ = selected(args)
    if not running_pid(sdir):
        raise GuestError("guest not running")
    pts = [(args.x, args.y)] + ([(args.to_x, args.to_y)] if args.to_x is not None else [])
    for x, y in pts:
        if not (0 <= x < PANEL[0] and 0 <= y < PANEL[1]):
            raise GuestError("(%d, %d) is outside the %dx%d panel" % (x, y, PANEL[0], PANEL[1]))

    def ev(*events):
        r = qmp(sdir, [("input-send-event", {"events": list(events)})])[0]
        if "error" in r:
            raise GuestError("qmp: %s" % r["error"].get("desc"))

    def abs_(x, y):
        return [{"type": "abs", "data": {"axis": "x", "value": x * (TABLET_MAX + 1) // PANEL[0]}},
                {"type": "abs", "data": {"axis": "y", "value": y * (TABLET_MAX + 1) // PANEL[1]}}]

    def button(down):
        return {"type": "btn", "data": {"down": down, "button": "left"}}

    def move(x, y):
        ev(*abs_(x, y))
    ev(*abs_(*pts[0]))
    time.sleep(0.05)
    ev(button(True))
    if len(pts) > 1:  # a straight drag in ten steps
        (x0, y0), (x1, y1) = pts
        for i in range(1, 11):
            time.sleep(args.hold / 10)
            move(x0 + (x1 - x0) * i // 10, y0 + (y1 - y0) * i // 10)
    else:
        time.sleep(args.hold)
    ev(button(False))
    print("tap %s" % " -> ".join("(%d,%d)" % p for p in pts))
    return 0


# Hard keys and knob: a name -> the QEMU key (qcode) the guest input bridge
# translates into that MICOM code (guest/opendh-qemu-input.py KEYMAP; keep in
# step). The same keys work in the QEMU window.
KEYS = {
    "home": "h", "up": "up", "down": "down", "left": "left", "right": "right",
    "push": "ret", "long-push": "backspace", "ccw": "bracket_left", "cw": "bracket_right",
    "media": "m", "radio": "r", "map": "n", "menu": "u",
    "voice": "v", "mute": "0", "next": "dot", "prev": "comma",
    "vol-down": "minus", "vol-up": "equal",
}


def parse_key_word(word):
    """NAME or NAMExN (cwx3). Only a trailing x<digits> is a count: "next" is a key name."""
    import re
    m = re.match(r"^(.+?)x(\d+)$", word)
    if m and m.group(1) in KEYS:
        return m.group(1), int(m.group(2))
    return word, 1


def cmd_key(args):
    """Press hard keys / turn the knob: NAME[xN] ... (cw x3 = three detents clockwise)."""
    prof, sdir, inputs, _ = selected(args)
    if not running_pid(sdir):
        raise GuestError("guest not running")
    presses = []
    for word in args.names:
        name, count = parse_key_word(word)
        if name not in KEYS:
            raise GuestError("unknown key %r; known: %s" % (word, " ".join(sorted(KEYS))))
        presses += [name] * count
    for i, name in enumerate(presses):
        r = qmp(sdir, [("send-key", {"keys": [{"type": "qcode", "data": KEYS[name]}],
                                     "hold-time": int(args.hold * 1000)})])[0]
        if "error" in r:
            raise GuestError("qmp: %s" % r["error"].get("desc"))
        if i + 1 < len(presses):
            time.sleep(args.hold + args.gap)
    print("key %s" % " ".join(presses))
    return 0


def cmd_stop(args):
    prof, sdir, inputs, _ = selected(args)
    pid = running_pid(sdir)
    if not pid:
        stop_stubs(sdir)
        print("not running")
        return 0
    if not args.force:
        try:
            monitor(sdir, "system_powerdown")
        except OSError:
            pass
        for _ in range(int(args.timeout * 10)):
            if not running_pid(sdir):
                stop_stubs(sdir)
                print("stopped (powerdown)")
                return 0
            time.sleep(0.1)
    try:
        monitor(sdir, "quit")
    except OSError:
        os.kill(pid, signal.SIGTERM)
    for _ in range(50):
        if not running_pid(sdir):
            break
        time.sleep(0.1)
    stop_stubs(sdir)
    print("stopped (quit)")
    return 0


def cmd_reset(args):
    prof, sdir, inputs, _ = selected(args)
    if running_pid(sdir):
        raise GuestError("stop the guest before reset")
    p = paths(sdir)
    if os.path.exists(p["overlay"]):
        os.unlink(p["overlay"])
    if os.path.exists(os.path.join(sdir, "snapshots.json")):
        os.unlink(os.path.join(sdir, "snapshots.json"))   # they lived in the overlay
    ov = prepare.make_overlay(sdir)
    print("reset: %s is a new empty overlay; every guest write is gone" % ov)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--profile", default="usa-sop-10.031")
    ap.add_argument("--state-dir")
    ap.add_argument("--asset-root", default=os.environ.get("OPENDH_QEMU_ASSETS"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start")
    s.add_argument("--headless", action="store_true")
    s.add_argument("--stage", choices=sorted(STAGES), default="verbose")
    s.add_argument("--accel", choices=["kvm", "tcg"])
    s.add_argument("--append", action="append", help="+word to add, -key to drop")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--stubs", default="all",
                   help="host stubs to attach: all, none, or a comma list of %s" % ",".join(CHANNELS))
    s.add_argument("--rules", default=DEFAULT_RULES,
                   help="MICOM stub reply rules (JSON), or 'none' to only listen")
    s.add_argument("--scenario", default=None, help="virtual vehicle scenario (stubs/scenarios)")
    s.add_argument("--smp", type=int, default=1)
    s.add_argument("--memory", type=int, default=2048, help="MiB")
    s.add_argument("--micom-link", choices=MICOM_LINKS, default=DEFAULT_MICOM_LINK)
    s.add_argument("--audio", choices=AUDIO_MODES, default="none")
    s.add_argument("--audio-wav", default=None, help="--audio wav: output file")
    sub.add_parser("status")
    sc = sub.add_parser("screenshot")
    sc.add_argument("out")
    st = sub.add_parser("stop")
    st.add_argument("--force", action="store_true")
    st.add_argument("--timeout", type=float, default=20)
    sub.add_parser("reset")
    t = sub.add_parser("tap", help="touch the panel at screen pixels; --to drags")
    t.add_argument("x", type=int)
    t.add_argument("y", type=int)
    t.add_argument("--to", nargs=2, type=int, metavar=("X", "Y"))
    t.add_argument("--hold", type=float, default=0.15, help="seconds held down")
    k = sub.add_parser("key", help="press hard keys or turn the knob: %s" % " ".join(sorted(KEYS)))
    k.add_argument("names", nargs="+", metavar="NAME[xN]")
    k.add_argument("--hold", type=float, default=0.1, help="seconds each key is held")
    k.add_argument("--gap", type=float, default=0.25, help="seconds between presses")
    a = ap.parse_args(argv)
    if a.cmd == "tap":
        a.to_x, a.to_y = a.to if a.to else (None, None)
    try:
        return {"start": cmd_start, "status": cmd_status, "screenshot": cmd_screenshot,
                "stop": cmd_stop, "reset": cmd_reset, "tap": cmd_tap,
                "key": cmd_key}[a.cmd](a)
    except GuestError as e:
        print("error: %s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
