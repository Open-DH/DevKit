#!/usr/bin/python
# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: MIT
# Runs in the guest (Python 2.6): opens the simulated adapter through the factory libusb,
# starts a session and prints one JSON line with what arrived. It stops when it has seen
# enough of everything, or after SECONDS. usage: probe.py SECONDS
import ctypes
import json
import struct
import sys
import time

MAGIC = 0x55AA55AA
OPEN, PLUGGED, PHASE, VIDEO, AUDIO, MULTITOUCH = 1, 2, 3, 6, 7, 0x17


def main(seconds):
    usb = ctypes.CDLL("libusb-1.0.so.0")
    usb.libusb_open_device_with_vid_pid.restype = ctypes.c_void_p
    ctx = ctypes.c_void_p()
    usb.libusb_init(ctypes.byref(ctx))
    dev = usb.libusb_open_device_with_vid_pid(ctx, 0x1314, 0x1520)
    if not dev:
        print(json.dumps({"error": "adapter not found"}))
        return 1
    dev = ctypes.c_void_p(dev)
    rc = usb.libusb_claim_interface(dev, 0)
    if rc:
        print(json.dumps({"error": "claim failed: %d" % rc}))
        return 1
    done = ctypes.c_int()

    def write(kind, payload):
        for part in (struct.pack("<IIII", MAGIC, len(payload), kind, kind ^ 0xFFFFFFFF), payload):
            buf = ctypes.create_string_buffer(part, len(part))
            usb.libusb_bulk_transfer(dev, ctypes.c_ubyte(0x01), buf, len(part), ctypes.byref(done), 2000)

    def read(n):
        data, buf = "", ctypes.create_string_buffer(n)
        while len(data) < n:
            rc = usb.libusb_bulk_transfer(dev, ctypes.c_ubyte(0x81), buf, n - len(data), ctypes.byref(done), 2000)
            data += buf.raw[:done.value]
            if rc:
                return None
        return data

    write(OPEN, struct.pack("<7I", 1280, 720, 15, 5, 49152, 2, 2))
    got = {"order": [], "phases": [], "video": 0, "video_bytes": 0, "audio": 0, "streams": [], "commands": []}
    begin, touched = time.time(), False
    while time.time() < begin + seconds:
        if got["video"] >= 60 and got["audio"] >= 200 and len(got["streams"]) >= 3:
            break
        head = read(16)
        if head is None:
            break
        magic, length, kind, check = struct.unpack("<IIII", head)
        if magic != MAGIC or check != kind ^ 0xFFFFFFFF:
            got["error"] = "bad header"
            break
        body = read(length) if length else ""
        if body is None:
            break
        if kind not in got["order"]:
            got["order"].append(kind)
        if kind == PHASE:
            got["phases"].append(struct.unpack("<I", body)[0])
        elif kind == VIDEO:
            got["video"] += 1
            got["video_bytes"] += length - 20
            if not touched and got["video"] >= 5:
                touched = True
                for action in (1, 0):
                    write(MULTITOUCH, struct.pack("<ffII", 0.25, 0.75, action, 0))
        elif kind == AUDIO and length == 13:
            got["commands"].append(ord(body[12]))
        elif kind == AUDIO:
            got["audio"] += 1
            stream = [struct.unpack("<I", body[:4])[0], struct.unpack("<I", body[8:12])[0]]
            if stream not in got["streams"]:
                got["streams"].append(stream)
    got["seconds"] = round(time.time() - begin, 1)
    usb.libusb_release_interface(dev, 0)
    usb.libusb_close(dev)
    print(json.dumps(got))
    return 0


if __name__ == "__main__":
    sys.exit(main(float(sys.argv[1])))
