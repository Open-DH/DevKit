#!/usr/bin/python
# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
# opendh-qemu-cover: QEMU virtual head unit only. Python 2.6 (the guest's), ctypes Xlib.
#
# A SIMULATED factory takeover: maps one override-redirect window with a factory
# window's name over the panel and keeps it raised, as the factory's reverse
# camera is (AppCamera is a bypass-WM window above every app). A plain client
# such as xmessage will not do: dhavn_wm restacks it below the app under test.
#
#   opendh-qemu-cover NAME [SECONDS]
import ctypes
import sys
import time


class Attrs(ctypes.Structure):  # XSetWindowAttributes
    _fields_ = [("background_pixmap", ctypes.c_ulong), ("background_pixel", ctypes.c_ulong),
                ("border_pixmap", ctypes.c_ulong), ("border_pixel", ctypes.c_ulong),
                ("bit_gravity", ctypes.c_int), ("win_gravity", ctypes.c_int),
                ("backing_store", ctypes.c_int), ("backing_planes", ctypes.c_ulong),
                ("backing_pixel", ctypes.c_ulong), ("save_under", ctypes.c_int),
                ("event_mask", ctypes.c_long), ("do_not_propagate_mask", ctypes.c_long),
                ("override_redirect", ctypes.c_int), ("colormap", ctypes.c_ulong),
                ("cursor", ctypes.c_ulong)]


def main(argv):
    if not argv:
        sys.stderr.write("usage: opendh-qemu-cover NAME [SECONDS]\n")
        return 2
    x = ctypes.CDLL("libX11.so.6")
    x.XOpenDisplay.restype = ctypes.c_void_p
    x.XDefaultRootWindow.restype = ctypes.c_ulong
    x.XCreateWindow.restype = ctypes.c_ulong
    d = x.XOpenDisplay(None)
    if not d:
        return 1
    d = ctypes.c_void_p(d)
    at = Attrs()
    at.background_pixel = 0x203040
    at.override_redirect = 1
    w = ctypes.c_ulong(x.XCreateWindow(d, ctypes.c_ulong(x.XDefaultRootWindow(d)), 0, 0, 1280, 720, 0,
                                       0, 1, None, ctypes.c_ulong((1 << 1) | (1 << 9)), ctypes.byref(at)))
    x.XStoreName(d, w, argv[0])
    x.XMapRaised(d, w)
    end = time.time() + (len(argv) > 1 and float(argv[1]) or 10)
    while time.time() < end:
        x.XRaiseWindow(d, w)
        x.XSync(d, 0)
        time.sleep(0.2)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
