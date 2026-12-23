#!/usr/bin/python
# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
# opendh-qemu-gate: QEMU virtual head unit only. Python 2.6 (the guest's).
#
# An inittab "wait" entry just before uxlaunch, so UISH starts only once the
# virtual devices it opens once at start-up exist:
#
# 1. the input bridge's "Dial Encoders" node (at most 5 s): UISH opens the dial
#    when it starts, so a bridge that came up late left the factory UI without
#    the knob until the next boot (both are started by init in parallel);
# 2. /dev/ttyAM3 in the snapshot-capable MICOM layout (below).
#
# The DIS has a rear-LCD controller link on the PCH UART ttyAM3. UISH and the
# apps it starts open it, but in the QEMU guest nothing ever crosses it (every
# boot logged zero bytes). When run.py uses the snapshot-capable
# "uart" MICOM link (kernel argument opendh.micom=uart), QEMU's fourth 16550
# carries the MICOM command channel instead, so this holder gives /dev/ttyAM3 a
# pseudo-terminal: a tty that opens, configures and selects like the UART and
# never has data. Without opendh.micom=uart it does nothing (the usb layout
# keeps ttyAM3 on ttyS3).
#
# With --daemon it also appends BOOT_MARK to the factory log, so host tools can
# tell this boot's lines from earlier boots' (the run overlay keeps
# /log_data/log/log.log across boots), then forks the holder, waits until the
# link exists, and exits. Installed by prepare.py's boot-gate compat patch.
import os
import sys
import time
import tty

LINK = "/dev/ttyAM3"
LOG = "/log_data/log/log.log"
BOOT_MARK = "opendh-qemu-gate: boot"
FLAG = "opendh.micom=uart"


def wanted():
    try:
        return FLAG in open("/proc/cmdline").read().split()
    except IOError:
        return False


def hold():
    master, slave = os.openpty()
    tty.setraw(slave)
    name = os.ttyname(slave)
    os.chmod(name, 438)                     # 0666, as the udev UART rule gives
    tmp = LINK + ".opendh"
    try:
        os.unlink(tmp)
    except OSError:
        pass
    os.symlink(name, tmp)
    os.rename(tmp, LINK)
    # Keep our own slave fd open: the master never sees a hangup when UISH
    # closes and reopens the link. Drain anything written, like the stub would.
    while True:
        try:
            if not os.read(master, 4096):
                time.sleep(1)
        except OSError:
            time.sleep(1)


def wait_for_dial(seconds=5.0):
    end = time.time() + seconds
    while time.time() < end:
        try:
            if "Dial Encoders" in open("/proc/bus/input/devices").read():
                return True
        except IOError:
            pass
        time.sleep(0.1)
    return False


def mark_boot():
    try:
        f = open(LOG, "a")
        f.write("%s %s uptime %s\n" % (time.strftime("%b %d %H:%M:%S"), BOOT_MARK,
                                       open("/proc/uptime").read().split()[0]))
        f.close()
    except (IOError, OSError):
        pass


def main():
    if "--daemon" in sys.argv:
        mark_boot()
        wait_for_dial()
    if not wanted():
        return 0
    if "--daemon" in sys.argv:
        pid = os.fork()
        if pid == 0:
            os.setsid()
            devnull = os.open("/dev/null", os.O_RDWR)
            for fd in (0, 1, 2):
                os.dup2(devnull, fd)
            hold()
            os._exit(0)
        end = time.time() + 5
        while time.time() < end and not os.path.exists(LINK):
            time.sleep(0.05)
        return 0 if os.path.exists(LINK) else 1
    hold()
    return 0


if __name__ == "__main__":
    sys.exit(main())
