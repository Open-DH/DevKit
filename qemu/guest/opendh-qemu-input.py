#!/usr/bin/python
# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
# opendh-qemu-input: QEMU virtual head unit only. Python 2.6 (the guest's).
#
# On the DIS the kernel micom driver turns MICOM SPI frames into input devices
# that /lib/udev/is_micom recognises by USB id 016e:0001 (touchscreen),
# 016e:0002 (hard keys) and 016e:0003 (rotary encoders); udev then tags them
# for Xorg's mtev/evdev drivers. QEMU has no MICOM, so this bridge stands in
# for it with three uinput devices carrying those ids:
#
#   touchscreen  QEMU's USB tablet, each click or drag re-emitted as a
#                single-contact multitouch report.
#   hard keys    QEMU's PS/2 keyboard (the window's keyboard, or QMP send-key
#                from `genesisctl emulator key`), translated by KEYMAP into the
#                MICOM key codes the hardware emits.
#   dial         the same keyboard's dial keys, as EV_REL REL_Y +-1 per detent.
#
# The hardware's codes: knob nudges 72/80/75/77, push 82, long push 69
# (sent by the hardware while 82 is held), HOME 37, rotation REL_Y on the dial
# node, face buttons MEDIA 27 / RADIO 26 / MAP 18 / MENU 38. Steering-wheel
# codes (opendh_kit/hu/odh_hardkeys.h): voice 59, mute 63, next 64, prev 65,
# volume 113-115. Everything from udev onwards is the factory path, unmodified.
#
# SIMULATED input: one touch contact, no pressure; key timing is the host's.
# The device names say OpenDH QEMU but keep the factory's "Hard Keys" and
# "Dial Encoders" words, which apps match on. Installed by prepare.py's
# input-bridge compat patch.
import os
import struct
import fcntl
import select
import time
import sys

EV_SYN, EV_KEY, EV_REL, EV_ABS = 0, 1, 2, 3
SYN_REPORT, SYN_MT_REPORT = 0, 2
BTN_LEFT, BTN_TOUCH = 0x110, 0x14a
ABS_X, ABS_Y = 0, 1
REL_X, REL_Y, REL_Z = 0, 1, 2
ABS_MT_TOUCH_MAJOR, ABS_MT_POSITION_X, ABS_MT_POSITION_Y = 0x30, 0x35, 0x36
ABS_CNT = 64
KEY_MAX_CODE = 0x2ff
UI_SET_EVBIT, UI_SET_KEYBIT, UI_SET_RELBIT, UI_SET_ABSBIT = (
    0x40045564, 0x40045565, 0x40045566, 0x40045567)
UI_DEV_CREATE = 0x5501
EVIOCGRAB = 0x40044590
EVENT = "llHHi"
EVENT_SIZE = struct.calcsize(EVENT)
BUS_VIRTUAL = 0x06
MICOM_VENDOR, MICOM_TOUCH, MICOM_KEYS, MICOM_DIAL = 0x016e, 0x0001, 0x0002, 0x0003
QEMU_ABS_MAX = 32767
LONG_PUSH = "long_push"
DIAL_CCW, DIAL_CW = "dial-", "dial+"

# Host keyboard (Linux key code as the guest's atkbd reports it) -> MICOM.
# A number is a MICOM key code, mirrored press for press; LONG_PUSH and the
# dial entries act on press only. Keep in step with run.py KEYS.
KEYMAP = {
    35: 37,          # h          HOME
    103: 72,         # Up         knob nudge up
    108: 80,         # Down       knob nudge down
    105: 75,         # Left       knob nudge left
    106: 77,         # Right      knob nudge right
    28: 82,          # Enter      knob push
    14: LONG_PUSH,   # Backspace  knob long push
    26: DIAL_CCW,    # [          knob turn counter-clockwise
    27: DIAL_CW,     # ]          knob turn clockwise
    104: DIAL_CCW,   # PageUp
    109: DIAL_CW,    # PageDown
    50: 27,          # m          MEDIA
    19: 26,          # r          RADIO
    49: 18,          # n          MAP
    22: 38,          # u          MENU
    47: 59,          # v          wheel voice
    11: 63,          # 0          wheel mute
    52: 64,          # .          wheel next
    51: 65,          # ,          wheel prev
    12: 114,         # -          volume down
    13: 115,         # =          volume up
}


def log(msg):
    sys.stderr.write("opendh-qemu-input: %s\n" % msg)


def screen_size():
    # The panel mode the factory xorg.conf requests; the bridge reports in
    # screen pixels so mtev maps 1:1.
    return 1280, 720


def find_device(want):
    base = "/sys/class/input"
    for name in sorted(os.listdir(base)):
        if not name.startswith("event"):
            continue
        try:
            dev = open(os.path.join(base, name, "device", "name")).read().strip()
        except IOError:
            continue
        if want(dev):
            return "/dev/input/" + name
    return None


def usb_interface(node):
    """USB interface name (as 1-1:1.0) behind /dev/input/eventN, or None."""
    if node is None:
        return None
    path = os.path.realpath("/sys/class/input/%s/device" % os.path.basename(node))
    for part in reversed(path.split("/")):
        if ":" in part and "-" in part and part[0].isdigit():
            return part
    return None


def usb_bind(interface, what, seconds=10):
    # The tablet's node appears while usbhid is still loading; the driver's bind and
    # unbind files come only after that. Try until they are there.
    end = time.time() + seconds
    while True:
        try:
            f = open("/sys/bus/usb/drivers/usbhid/" + what, "w")
            f.write(interface)
            f.close()
            return True
        except IOError:
            if time.time() >= end:
                log("cannot %s %s" % (what, interface))
                return False
            time.sleep(0.05)


def is_tablet(name):
    return "QEMU" in name and "Tablet" in name


def is_keyboard(name):
    return name == "AT Translated Set 2 keyboard"


def load_keyboard():
    # The factory kernel ships i8042/atkbd as modules nothing loads; noaux
    # keeps the PS/2 mouse away from X (the tablet is the pointer).
    for args in (("i8042", "noaux=1"), ("atkbd",)):
        os.system("/sbin/modprobe %s >/dev/null 2>&1" % " ".join(args))


def uinput_device(name, product, keys=(), rels=(), absmax=None):
    fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
    evs = [EV_SYN]
    if keys:
        evs.append(EV_KEY)
    if rels:
        evs.append(EV_REL)
    if absmax:
        evs.append(EV_ABS)
    for ev in evs:
        fcntl.ioctl(fd, UI_SET_EVBIT, ev)
    for code in keys:
        fcntl.ioctl(fd, UI_SET_KEYBIT, code)
    for code in rels:
        fcntl.ioctl(fd, UI_SET_RELBIT, code)
    mx = [0] * ABS_CNT
    for code, value in (absmax or {}).items():
        fcntl.ioctl(fd, UI_SET_ABSBIT, code)
        mx[code] = value
    zeros = [0] * ABS_CNT
    dev = struct.pack("80sHHHHi", name, BUS_VIRTUAL, MICOM_VENDOR, product, 1, 0)
    dev += struct.pack("%di" % ABS_CNT, *mx) + struct.pack("%di" % ABS_CNT, *zeros) \
        + struct.pack("%di" % ABS_CNT, *zeros) + struct.pack("%di" % ABS_CNT, *zeros)
    os.write(fd, dev)
    fcntl.ioctl(fd, UI_DEV_CREATE)
    return fd


def make_touchscreen(w, h):
    return uinput_device("OpenDH QEMU MICOM touchscreen", MICOM_TOUCH, keys=(BTN_TOUCH,),
                         absmax={ABS_X: w - 1, ABS_Y: h - 1, ABS_MT_POSITION_X: w - 1,
                                 ABS_MT_POSITION_Y: h - 1, ABS_MT_TOUCH_MAJOR: 255})


def make_hardkeys():
    # The hardware's hard-key node declares every key (its bitmap is all ones).
    return uinput_device("OpenDH QEMU MICOM Hard Keys", MICOM_KEYS,
                         keys=range(1, KEY_MAX_CODE + 1))


def make_dial():
    # The hardware's dial node declares REL X/Y/Z and no keys.
    return uinput_device("OpenDH QEMU MICOM Dial Encoders", MICOM_DIAL,
                         rels=(REL_X, REL_Y, REL_Z))


def emit(fd, typ, code, value):
    t = time.time()
    os.write(fd, struct.pack(EVENT, int(t), int((t % 1) * 1e6), typ, code, value))


def report(fd, x, y, down):
    if down:
        emit(fd, EV_ABS, ABS_MT_TOUCH_MAJOR, 10)
        emit(fd, EV_ABS, ABS_MT_POSITION_X, x)
        emit(fd, EV_ABS, ABS_MT_POSITION_Y, y)
        emit(fd, EV_SYN, SYN_MT_REPORT, 0)
        emit(fd, EV_ABS, ABS_X, x)
        emit(fd, EV_ABS, ABS_Y, y)
    else:
        emit(fd, EV_SYN, SYN_MT_REPORT, 0)
    emit(fd, EV_KEY, BTN_TOUCH, 1 if down else 0)
    emit(fd, EV_SYN, SYN_REPORT, 0)


def translate(code, value):
    """One host key event -> [(device, type, code, value)], device 'keys' or 'dial'.

    value is 1 press, 0 release, 2 autorepeat (ignored: MICOM sends no repeats)."""
    action = KEYMAP.get(code)
    if action is None or value == 2:
        return []
    if isinstance(action, int):
        return [("keys", EV_KEY, action, value)]
    if value != 1:
        return []
    if action == LONG_PUSH:  # the hardware sends 69 while 82 is held
        return [("keys", EV_KEY, 82, 1), ("keys", EV_KEY, 69, 1),
                ("keys", EV_KEY, 69, 0), ("keys", EV_KEY, 82, 0)]
    return [("dial", EV_REL, REL_Y, 1 if action == DIAL_CW else -1)]


def grab(path, what):
    src = os.open(path, os.O_RDONLY)
    fcntl.ioctl(src, EVIOCGRAB, 1)  # X must see only the MICOM devices
    log("%s %s" % (what, path))
    return src


def events(fd):
    data = os.read(fd, EVENT_SIZE * 64)
    for i in range(0, len(data) - EVENT_SIZE + 1, EVENT_SIZE):
        yield struct.unpack(EVENT, data[i:i + EVENT_SIZE])[2:]


def main():
    w, h = screen_size()
    # Node numbers matter: on the hardware the touchscreen is event0, the hard keys event1
    # and the dial event2, and apps open those paths. The kernel hands out the lowest
    # free number, so the USB tablet (already event0) lets go of it, ours are created
    # in the hardware's order, and only then the tablet and the PS/2 keyboard come (back).
    end = time.time() + 20
    while find_device(is_tablet) is None and time.time() < end:
        time.sleep(0.05)
    usb = usb_interface(find_device(is_tablet))
    if usb:
        usb_bind(usb, "unbind")
    touch = make_touchscreen(w, h)
    out = {"keys": make_hardkeys(), "dial": make_dial()}
    if usb:
        usb_bind(usb, "bind")
    load_keyboard()
    path = None
    end = time.time() + 5
    while path is None and time.time() < end:  # atkbd probes asynchronously
        path = find_device(is_keyboard)
        if path is None:
            time.sleep(0.05)
    kbd = grab(path, "keyboard") if path else None
    if kbd is None:
        log("no PS/2 keyboard: hard keys and dial get no input")
    path = None
    while path is None:
        path = find_device(is_tablet)
        if path is None:
            time.sleep(1)
    tablet = grab(path, "tablet")
    log("bridging -> uinput %04x:%04x/%04x/%04x %dx%d"
        % (MICOM_VENDOR, MICOM_TOUCH, MICOM_KEYS, MICOM_DIAL, w, h))
    x = y = 0
    down = moved = changed = False
    sources = [s for s in (tablet, kbd) if s is not None]
    while True:
        ready = select.select(sources, [], [])[0]
        if kbd is not None and kbd in ready:
            for typ, code, value in events(kbd):
                if typ != EV_KEY:
                    continue
                for dev, t, c, v in translate(code, value):
                    emit(out[dev], t, c, v)
                    emit(out[dev], EV_SYN, SYN_REPORT, 0)
        if tablet in ready:
            for typ, code, value in events(tablet):
                if typ == EV_ABS and code == ABS_X:
                    x = value * w // (QEMU_ABS_MAX + 1)
                    moved = True
                elif typ == EV_ABS and code == ABS_Y:
                    y = value * h // (QEMU_ABS_MAX + 1)
                    moved = True
                elif typ == EV_KEY and code == BTN_LEFT:
                    down = value != 0
                    changed = True
                elif typ == EV_SYN and code == SYN_REPORT:
                    if changed or (moved and down):
                        report(touch, x, y, down)
                    moved = changed = False


if __name__ == "__main__":
    main()
