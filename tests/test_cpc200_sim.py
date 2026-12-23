# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-FileCopyrightText: 2025 lvalen91
# SPDX-License-Identifier: Apache-2.0 AND MIT
"""The simulated CPC200-CCPA adapter (qemu/stubs/cpc200_sim.py), without QEMU.

A small usbredir client plays QEMU's part. OFFLINE; nothing here is about a phone.
"""
import importlib.util
import os
import struct
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
QEMU = os.path.join(os.path.dirname(HERE), "qemu")


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sim = load("cpc200_sim", os.path.join(QEMU, "stubs", "cpc200_sim.py"))
shim = load("qemu_gst_launch", os.path.join(QEMU, "guest", "opendh-qemu-gst-launch.py"))

SPS, PPS = b"\0\0\0\1\x67AAAA", b"\0\0\0\1\x68BB"
IDR, P = b"\0\0\0\1\x65CCCC", b"\0\0\0\1\x41DD"
CLIP = SPS + PPS + IDR + P + P + SPS + PPS + IDR + P


class FakeSock(object):
    def __init__(self):
        self.data = b""

    def sendall(self, b):
        self.data += b


class SimCase(unittest.TestCase):
    def setUp(self):
        self.events = []
        clips = [sim.split_access_units(CLIP), sim.split_access_units(CLIP)]
        self.s = sim.Session(clips, 10, False, lambda e, **k: self.events.append((e, k)))
        self.sock = FakeSock()
        self.r = sim.Redir(self.sock, self.s, lambda e, **k: self.events.append((e, k)))
        self.wide = False
        self.r.feed(struct.pack("<III", sim.HELLO, 68, 0) + b"qemu".ljust(64, b"\0")
                    + struct.pack("<I", sim.OUR_CAPS))
        self.first = self.packets()

    def packets(self):
        out = []
        while self.sock.data:
            fmt = "<IIQ" if self.wide else "<III"
            n = struct.calcsize(fmt)
            typ, length, ident = struct.unpack(fmt, self.sock.data[:n])
            out.append((typ, ident, self.sock.data[n:n + length]))
            self.sock.data = self.sock.data[n + length:]
            self.wide = True             # everything after the hello has 64-bit ids
        return out

    def guest(self, typ, ident, body):
        self.r.feed(struct.pack("<IIQ", typ, len(body), ident) + body)
        return self.packets()

    def out(self, typ, payload=b""):
        head, body = sim.message(typ, payload)
        for part in (head + body,):
            self.guest(sim.BULK, 1, struct.pack("<BBHIH", sim.EP_OUT, 0, len(part), 0, 0) + part)

    def read(self, n, ident=9):
        return self.guest(sim.BULK, ident, struct.pack("<BBHIH", sim.EP_IN, 0, n, 0, 0))

    def read_message(self):
        head = self.read(16)[0][2][10:]
        magic, length, typ, check = struct.unpack("<IIII", head)
        self.assertEqual((magic, check), (sim.MAGIC, typ ^ 0xFFFFFFFF))
        return typ, self.read(length)[0][2][10:] if length else b""

    def test_announces_the_measured_identity(self):
        self.assertEqual([p[0] for p in self.first], [sim.HELLO, sim.IF_INFO, sim.EP_INFO, sim.CONNECT])
        self.assertEqual(struct.unpack("<BBBBHHH", self.first[3][2]), (2, 0, 0, 0, 0x1314, 0x1520, 0x0409))
        ep = self.first[2][2]
        self.assertEqual([i for i in range(32) if ep[i] == 2], [1, 17])      # OUT 0x01, IN 0x81
        self.assertEqual(len(ep), 96 + 64)

    def test_descriptors(self):
        cfg = sim.config_descriptor()
        self.assertEqual(struct.unpack("<H", cfg[2:4])[0], len(cfg))
        self.assertEqual((cfg[14], cfg[15]), (0xFF, 0xF0))
        self.assertEqual(len(sim.device_descriptor()), 18)
        req = struct.pack("<BBBBHHH", 0x80, 6, 0x80, 0, 0x0200, 0, 9)
        typ, _, body = self.guest(sim.CONTROL, 5, req)[0]
        self.assertEqual((typ, body[10:]), (sim.CONTROL, cfg[:9]))
        bad = struct.pack("<BBBBHHH", 0x80, 6, 0x80, 0, 0x0600, 0, 10)
        self.assertEqual(self.guest(sim.CONTROL, 6, bad)[0][2][3], sim.STALL)

    def test_open_brings_plug_phases_and_an_idr_first(self):
        self.out(sim.OPEN, struct.pack("<7I", 1280, 720, 60, 5, 49152, 2, 2))
        self.assertIsNotNone(self.s.plug_at)
        self.s.tick(self.s.plug_at)
        self.assertEqual(self.read_message(), (sim.PLUGGED, struct.pack("<II", 3, 1)))
        self.assertEqual(self.read_message(), (sim.PHASE, struct.pack("<I", 7)))
        self.assertEqual(self.read_message(), (sim.PHASE, struct.pack("<I", 8)))
        self.s.tick(self.s.next_video)
        typ, body = self.read_message()
        self.assertEqual((typ, struct.unpack("<II", body[:8])), (sim.VIDEO, (1280, 720)))
        self.assertEqual(body[20:], SPS + PPS + IDR)

    def test_header_and_payload_are_separate_transfers(self):
        self.s.send(sim.PHASE, b"\7\0\0\0")
        self.assertEqual(len(self.read(512)[0][2]) - 10, 16)
        self.assertEqual(self.read(512)[0][2][10:], b"\7\0\0\0")

    def test_a_read_waits_for_data_and_can_be_cancelled(self):
        self.assertEqual(self.read(16, ident=40), [])
        reply = self.guest(sim.CANCEL, 40, b"")
        self.assertEqual((reply[0][0], reply[0][1], reply[0][2][1]), (sim.BULK, 40, sim.CANCELLED))
        self.assertEqual(self.r.pending, [])

    def test_touch_release_switches_the_clip_and_is_recorded(self):
        self.out(sim.MULTITOUCH, struct.pack("<ffII", 0.5, 0.25, 1, 0))
        self.assertEqual(self.s.clip, 0)
        self.out(sim.MULTITOUCH, struct.pack("<ffII", 0.5, 0.25, 0, 0))
        self.assertEqual(self.s.clip, 1)
        self.assertEqual(self.s.counts["multitouch"], 2)

    def test_split_messages_and_a_bad_header(self):
        head, body = sim.message(sim.COMMAND, struct.pack("<I", 1002))
        self.s.host_bytes(head[:7])
        self.s.host_bytes(head[7:] + body)
        self.assertIn(("host", {"msg": "command", "command": 1002}), self.events)
        self.s.host_bytes(b"x" * 16)
        self.assertEqual(self.events[-1][0], "host-bad-header")

    def test_unplug_ends_the_session(self):
        self.s.phone(False)
        self.assertEqual(self.read_message(), (sim.PHASE, struct.pack("<I", 0)))
        self.assertEqual(self.read_message(), (sim.UNPLUGGED, b""))

    def test_microphone_request_and_second_streams(self):
        self.s.streaming = True
        self.s.next_video = self.s.next_audio = 1e12
        self.s.mic(True)
        self.assertEqual(self.read_message()[1], struct.pack("<IfIB", sim.MONO_16K, 0.0, sim.MAIN, sim.A_INPUT_CONFIG))
        self.assertEqual(self.read_message()[1][-1], sim.A_SIRI_START)
        for name, fmt, kind, size in (("nav", sim.STEREO_48K, sim.NAV, 3840), ("voice", sim.MONO_16K, sim.MAIN, 640)):
            self.s.voice(name, True)
            self.read_message()
            self.s.tick(self.s.voices[name][0])
            typ, body = self.read_message()
            self.assertEqual((typ, struct.unpack("<IfI", body[:12]), len(body) - 12),
                             (sim.AUDIO, (fmt, 0.0, kind), size))
            self.s.voice(name, False)
            self.read_message()
        self.assertEqual(self.s.voices, {})
        for word, level in (("duck", 0.1), ("unduck", 1.0)):      # a volume message has no sound data
            sim.CONTROLS[word](self.s)
            typ, body = self.read_message()
            self.assertEqual((typ, body), (sim.AUDIO, struct.pack("<IfIf", sim.STEREO_48K, level, sim.MAIN, 0.5)))

    def test_access_units(self):
        self.assertEqual([i for _, i in sim.split_access_units(CLIP)], [True, False, False, True, False])
        self.assertEqual(b"".join(u for u, _ in sim.split_access_units(CLIP)), CLIP)


class ShimCase(unittest.TestCase):
    def test_only_the_hardware_pipeline_is_translated(self):
        argv = "fdsrc fd=0 ! h264parse ! MixVideoDecoderH264 ! MixVideoSink WID=4194305".split()
        text, wid = shim.translate(argv)
        self.assertEqual(wid, 4194305)
        self.assertIn("h264parse ! ffdec_h264 ! ffmpegcolorspace ! videoscale ! ximagesink", text)
        self.assertNotIn("Mix", text)
        self.assertIsNone(shim.translate("audiotestsrc ! alsasink".split()))


if __name__ == "__main__":
    unittest.main()
