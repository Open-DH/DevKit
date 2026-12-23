#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-FileCopyrightText: 2025 lvalen91
# SPDX-License-Identifier: Apache-2.0 AND MIT
"""SIMULATED CarlinKit CPC200-CCPA adapter for the QEMU virtual head unit.

QEMU's usb-redir device connects to this process over a unix socket and the guest
sees a USB 2.0 device with the adapter's measured identity (1314:1520, one vendor
interface, bulk IN 0x81 / OUT 0x01), so the installed frontend's own libusb code
enumerates it, claims it and runs its real session protocol.

What stands behind it is a script, not a phone: after the host's Open message the
simulator reports a plugged phone, phases 7 and 8, then streams a synthetic H.264
clip and a tone. It records what the host sends (init sequence, heartbeats, touch,
commands, microphone uplink) as JSON lines. A touch release switches between two
clips, so a screenshot shows that touch made the round trip. On request it asks for the
microphone and plays a navigation prompt or a voice reply beside the media tone.

NOT modelled: iPhone, iAP2, Wi-Fi/Bluetooth, authentication, the adapter's second
(mass storage) interface, its re-enumeration after Open, real timing. A pass here
is never evidence about CarPlay with a phone. No adapter firmware is involved.

Sources: descriptors measured on one adapter; message numbers and layouts partly from
community documentation (THIRD_PARTY_NOTICES.md); usbredir protocol 0.7.
"""
import argparse
import json
import math
import os
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import time

VID, PID = 0x1314, 0x1520
EP_IN, EP_OUT = 0x81, 0x01
MPS = 512

# usbredir message types
HELLO, CONNECT, DISCONNECT, RESET, IF_INFO, EP_INFO = 0, 1, 2, 3, 4, 5
SET_CONFIG, GET_CONFIG, CONFIG_STATUS, SET_ALT, GET_ALT, ALT_STATUS = 6, 7, 8, 9, 10, 11
CANCEL, DISCONNECT_ACK, CONTROL, BULK = 21, 24, 100, 101
CAP_DEVICE_VERSION, CAP_EP_MPS, CAP_64BIT_IDS, CAP_32BIT_BULK = 1, 4, 5, 6
OUR_CAPS = 1 << CAP_DEVICE_VERSION | 1 << CAP_EP_MPS | 1 << CAP_64BIT_IDS | 1 << CAP_32BIT_BULK
OK, CANCELLED, STALL = 0, 1, 4

# adapter message types and commands
MAGIC = 0x55AA55AA
OPEN, PLUGGED, PHASE, UNPLUGGED, TOUCH, VIDEO, AUDIO, COMMAND = 1, 2, 3, 4, 5, 6, 7, 8
FRAME, MULTITOUCH, BOXSETTINGS, SENDFILE, HEARTBEAT, SOFTWAREVER = 0x0C, 0x17, 0x19, 0x99, 0xAA, 0xCC
NAMES = {OPEN: "open", TOUCH: "touch", AUDIO: "audio", COMMAND: "command", FRAME: "frame-request",
         MULTITOUCH: "multitouch", BOXSETTINGS: "boxsettings", SENDFILE: "sendfile",
         HEARTBEAT: "heartbeat"}
CMD_HOST_UI, CMD_KEYFRAME = 3, 12
#: audio sub-commands (an audio message whose payload is one byte), and formats
A_OUT_START, A_OUT_STOP, A_INPUT_CONFIG = 0x01, 0x02, 0x03
A_NAV_START, A_NAV_STOP, A_SIRI_START, A_SIRI_STOP = 0x06, 0x07, 0x08, 0x09
A_MEDIA_START, A_MEDIA_STOP = 0x0A, 0x0B
STEREO_48K, MONO_16K, MAIN, NAV = 4, 5, 1, 2
#: second streams beside the media tone: format, audio type, tone (Hz), start, stop
VOICES = {"nav": (STEREO_48K, NAV, 880, A_NAV_START, A_NAV_STOP),
          "voice": (MONO_16K, MAIN, 300, A_OUT_START, A_OUT_STOP)}
WIDTH, HEIGHT = 1280, 720
#: what an Open costs a real phone is not modelled; a short fixed wait keeps order visible
PLUG_DELAY = 0.3
MAX_QUEUE = 4 << 20

STRINGS = {3: "Magic Communication Tec.", 4: "Auto Box", 5: "OPENDH-SIMULATED", 6: "", 7: "SIMULATED accessory"}


def device_descriptor():
    return struct.pack("<BBHBBBBHHHBBBB", 18, 1, 0x0200, 0, 0, 0, 64, VID, PID, 0x0409, 3, 4, 5, 1)


def config_descriptor():
    body = struct.pack("<BBBBBBBBB", 9, 4, 0, 0, 2, 0xFF, 0xF0, 0, 7)
    for ep in (EP_IN, EP_OUT):
        body += struct.pack("<BBBBHB", 7, 5, ep, 2, MPS, 0)
    return struct.pack("<BBHBBBBB", 9, 2, 9 + len(body), 1, 1, 6, 0xC0, 0) + body


def string_descriptor(index):
    if index == 0:
        return struct.pack("<BBH", 4, 3, 0x0409)
    if index not in STRINGS:
        return None
    s = STRINGS[index].encode("utf-16-le")
    return struct.pack("<BB", 2 + len(s), 3) + s


def message(typ, payload=b""):
    return struct.pack("<IIII", MAGIC, len(payload), typ, typ ^ 0xFFFFFFFF), payload


def split_access_units(data):
    """Annex-B stream -> [(bytes, is_idr)], one per picture (SPS/PPS stay with their IDR)."""
    starts, i = [], data.find(b"\0\0\1")
    while i >= 0:
        starts.append(i - 1 if i and data[i - 1] == 0 else i)
        i = data.find(b"\0\0\1", i + 3)
    starts.append(len(data))
    units, cur, idr = [], b"", False
    for a, b in zip(starts, starts[1:]):
        nal = data[a:b]
        kind = nal[nal.index(b"\1") + 1] & 0x1F
        cur += nal
        if kind == 5:
            idr = True
        if kind in (1, 5):       # one slice per picture (the encoder is told so)
            units.append((cur, idr))
            cur, idr = b"", False
    return units


def make_clip(path, source, fps):
    """A synthetic 2 s clip: constrained baseline, one slice per picture, IDR every second."""
    if not shutil.which("ffmpeg"):
        sys.exit("ffmpeg is not installed: the synthetic clips are encoded with it")
    for codec in (["libopenh264", "-profile:v", "constrained_baseline", "-slices", "1"],
                  ["libx264", "-profile:v", "baseline", "-x264-params", "slices=1:scenecut=0"]):
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
               "%s=size=%dx%d:rate=%d" % (source, WIDTH, HEIGHT, fps), "-t", "2", "-pix_fmt", "yuv420p",
               "-c:v"] + codec + ["-b:v", "2500k", "-g", str(fps), "-f", "h264", path + ".tmp"]
        if subprocess.run(cmd).returncode == 0:
            os.replace(path + ".tmp", path)
            return
    sys.exit("this ffmpeg cannot encode H.264: it needs libopenh264 or libx264")


def tone(hz, rate, channels, phase, n):
    """n S16LE samples of a sine; phase counts samples, so the tone is continuous."""
    return b"".join(struct.pack("<h", int(6000 * math.sin(2 * math.pi * hz * (phase + i) / float(rate)))) * channels
                    for i in range(n))


class Session:
    """The adapter's side of the message protocol."""

    def __init__(self, clips, fps, audio, log, idr_delay=0.0):
        self.clips, self.fps, self.audio, self.log = clips, fps, audio, log
        self.idr_delay = idr_delay   # how long the phone takes to answer a keyframe request
        self.counts, self.rx = {}, b""
        self.reset()

    def reset(self):
        self.out = []            # segments: a header or a payload, never merged
        self.queued = 0
        self.streaming = False
        self.plug_at = None
        self.clip = self.index = 0
        self.want_idr = True
        self.idr_at = None
        self.next_video = self.next_audio = self.t0 = 0.0
        self.audio_phase = 0
        self.voices = {}         # name -> [next time, samples sent]
        self.mic_on = False
        self.rx = b""
        self.dropped = 0

    def send(self, typ, payload=b""):
        for seg in message(typ, payload):
            if seg:
                self.out.append(seg)
                self.queued += len(seg)

    def take(self, n):
        """Bytes for one IN transfer. A header and its payload are separate transfers."""
        if not self.out:
            return None
        seg = self.out[0]
        if len(seg) <= n:
            self.out.pop(0)
        else:
            self.out[0] = seg[n:]
            seg = seg[:n]
        self.queued -= len(seg)
        return seg

    def host_bytes(self, data):
        self.rx += data
        while len(self.rx) >= 16:
            magic, length, typ, check = struct.unpack("<IIII", self.rx[:16])
            if magic != MAGIC or check != typ ^ 0xFFFFFFFF:
                self.log("host-bad-header", bytes=self.rx[:16].hex())
                self.rx = b""
                return
            if len(self.rx) < 16 + length:
                return
            payload, self.rx = self.rx[16:16 + length], self.rx[16 + length:]
            self.host_message(typ, payload)

    def host_message(self, typ, p):
        name = NAMES.get(typ, "0x%02x" % typ)
        self.counts[name] = self.counts.get(name, 0) + 1
        info = {}
        if typ == OPEN and len(p) >= 28:
            info = dict(zip(("width", "height", "fps", "format", "packet_max", "box_version", "phone_mode"),
                            struct.unpack("<7I", p[:28])))
            self.plug_at = time.monotonic() + PLUG_DELAY
        elif typ == COMMAND and len(p) >= 4:
            info = {"command": struct.unpack("<I", p[:4])[0]}
            if info["command"] == CMD_KEYFRAME:
                self.keyframe()
        elif typ == FRAME:
            self.keyframe()
        elif typ == MULTITOUCH and len(p) >= 16:
            pts = [struct.unpack("<ffII", p[i:i + 16]) for i in range(0, len(p) - 15, 16)]
            info = {"points": [{"x": round(x, 4), "y": round(y, 4), "action": a, "id": i}
                               for x, y, a, i in pts]}
            if pts[0][2] == 0:
                self.toggle()
        elif typ == TOUCH and len(p) >= 16:
            info = dict(zip(("action", "x", "y"), struct.unpack("<III", p[:12])))
            if info["action"] == 16:
                self.toggle()
        elif typ == SENDFILE and len(p) >= 4:
            n = struct.unpack("<I", p[:4])[0]
            info = {"path": p[4:4 + n].decode("latin1")}
        elif typ == AUDIO and len(p) > 12:
            info = {"bytes": len(p) - 12, "audio_type": struct.unpack("<I", p[8:12])[0]}
        if typ in (HEARTBEAT, AUDIO) and self.counts[name] > 3:
            return                       # counted, not logged each time
        self.log("host", msg=name, **info)

    def keyframe(self):
        if not self.idr_delay:
            self.want_idr = True
        elif self.idr_at is None:
            self.idr_at = time.monotonic() + self.idr_delay

    def toggle(self):
        self.clip = (self.clip + 1) % len(self.clips)
        self.index, self.want_idr = 0, True
        self.log("clip", index=self.clip)

    def phone(self, present):
        if present:
            self.send(PLUGGED, struct.pack("<II", 3, 1))
            self.send(PHASE, struct.pack("<I", 7))
            self.send(PHASE, struct.pack("<I", 8))
            self.streaming, self.want_idr = True, True
            now = time.monotonic()
            self.t0 = self.next_video = self.next_audio = now
            if self.audio:
                self.audio_command(A_MEDIA_START)
        else:
            if self.streaming and self.audio:
                self.audio_command(A_MEDIA_STOP)
            self.streaming, self.mic_on, self.voices = False, False, {}
            self.send(PHASE, struct.pack("<I", 0))
            self.send(UNPLUGGED)
        self.log("phone", present=present)

    def audio_command(self, code, fmt=STEREO_48K, kind=MAIN):
        self.send(AUDIO, struct.pack("<IfIB", fmt, 0.0, kind, code))

    def mic(self, on):
        """The phone asks for the microphone (as its assistant does), or gives it back."""
        if on:
            self.audio_command(A_INPUT_CONFIG, MONO_16K)
        self.audio_command(A_SIRI_START if on else A_SIRI_STOP, MONO_16K)
        self.mic_on = on
        self.log("mic", on=on)

    def voice(self, name, on):
        """Start or stop a second audio stream beside the media tone."""
        fmt, kind, _hz, start, stop = VOICES[name]
        self.audio_command(start if on else stop, fmt, kind)
        if on:
            self.voices[name] = [time.monotonic(), 0]
        else:
            self.voices.pop(name, None)
        self.log("voice", name=name, on=on)

    def tick(self, now):
        if self.plug_at is not None and now >= self.plug_at:
            self.plug_at = None
            self.phone(True)
        if not self.streaming:
            return
        if self.queued > MAX_QUEUE:      # the host stopped reading: drop, as a live source would
            self.next_video = self.next_audio = now
            self.want_idr = True
            self.dropped += 1
            return
        if self.idr_at is not None and now >= self.idr_at:
            self.idr_at, self.want_idr = None, True
        while now >= self.next_video:
            units = self.clips[self.clip]
            if self.want_idr:
                while not units[self.index][1]:
                    self.index = (self.index + 1) % len(units)
                self.want_idr = False
            data, _ = units[self.index]
            self.index = (self.index + 1) % len(units)
            self.send(VIDEO, struct.pack("<IIIII", WIDTH, HEIGHT, 1, int((now - self.t0) * 1000), 0) + data)
            self.counts["video-sent"] = self.counts.get("video-sent", 0) + 1
            self.next_video += 1.0 / self.fps
        while self.audio and now >= self.next_audio:
            n = 960                      # 20 ms of 48 kHz stereo
            self.send(AUDIO, struct.pack("<IfI", STEREO_48K, 0.0, MAIN) + tone(440, 48000, 2, self.audio_phase, n))
            self.audio_phase = (self.audio_phase + n) % 48000
            self.next_audio += n / 48000.0
        for name, state in self.voices.items():
            fmt, kind, hz, _a, _b = VOICES[name]
            rate, channels = (48000, 2) if fmt == STEREO_48K else (16000, 1)
            while now >= state[0]:
                n = rate // 50
                self.send(AUDIO, struct.pack("<IfI", fmt, 0.0, kind) + tone(hz, rate, channels, state[1], n))
                state[1] = (state[1] + n) % rate
                state[0] += 0.02

    def next_deadline(self, now):
        if self.plug_at is not None:
            return max(0.0, self.plug_at - now)
        if not self.streaming:
            return 1.0
        due = [self.next_video] + ([self.next_audio] if self.audio else []) + [v[0] for v in self.voices.values()]
        return min(1.0, max(0.001, min(due) - now))


def _volume(level, seconds):
    """The adapter's volume message for the media stream: 16 bytes, no sound data."""
    def send(s):
        s.send(AUDIO, struct.pack("<IfIf", STEREO_48K, level, MAIN, seconds))
        s.log("volume", level=level, seconds=seconds)
    return send


CONTROLS = {"mic-on": lambda s: s.mic(True), "mic-off": lambda s: s.mic(False),
            "duck": _volume(0.1, 0.5), "unduck": _volume(1.0, 0.5)}
for _name in VOICES:
    CONTROLS[_name + "-on"] = lambda s, n=_name: s.voice(n, True)
    CONTROLS[_name + "-off"] = lambda s, n=_name: s.voice(n, False)


class Redir:
    """The usbredir peer: turns guest transfers into Session calls."""

    def __init__(self, sock, session, log):
        self.sock, self.s, self.log = sock, session, log
        self.buf, self.caps, self.ready = b"", 0, False
        self.pending = []                # waiting bulk IN requests: (id, stream, length)
        self.configuration = 1
        self.send(HELLO, 0, b"opendh cpc200 sim".ljust(64, b"\0") + struct.pack("<I", OUR_CAPS), hello=True)

    def has(self, cap):
        return bool(self.caps & OUR_CAPS & (1 << cap))

    def send(self, typ, ident, body, hello=False):
        fmt = "<IIQ" if not hello and self.has(CAP_64BIT_IDS) else "<III"
        self.sock.sendall(struct.pack(fmt, typ, len(body), ident) + body)

    def feed(self, data):
        self.buf += data
        while True:
            wide = self.ready and self.has(CAP_64BIT_IDS)
            head = 16 if wide else 12
            if len(self.buf) < head:
                return
            typ, length, ident = struct.unpack("<IIQ" if wide else "<III", self.buf[:head])
            if len(self.buf) < head + length:
                return
            body, self.buf = self.buf[head:head + length], self.buf[head + length:]
            self.handle(typ, ident, body)

    def announce(self):
        def table(fmt, values, default=0):
            return struct.pack("<32" + fmt, *[values.get(i, default) for i in range(32)])
        self.send(IF_INFO, 0, struct.pack("<I", 1) + table("B", {}) + table("B", {0: 0xFF})
                  + table("B", {0: 0xF0}) + table("B", {}))
        slots = {0x00: 0, 0x10: 0, EP_OUT & 0x0F: 2, 0x10 | EP_IN & 0x0F: 2}
        ep = table("B", slots, 255) + table("B", {}) + table("B", {})
        if self.has(CAP_EP_MPS):
            ep += table("H", {k: (64 if v == 0 else MPS) for k, v in slots.items()})
        self.send(EP_INFO, 0, ep)
        body = struct.pack("<BBBBHH", 2, 0, 0, 0, VID, PID)      # 2 = high speed
        if self.has(CAP_DEVICE_VERSION):
            body += struct.pack("<H", 0x0409)
        self.send(CONNECT, 0, body)

    def handle(self, typ, ident, body):
        if typ == HELLO:
            self.caps = struct.unpack("<I", body[64:68])[0] if len(body) >= 68 else 0
            self.ready = True
            self.announce()
            self.log("usb-attached", peer=body[:64].rstrip(b"\0").decode("latin1"))
        elif typ == CONTROL:
            self.control(ident, body)
        elif typ == BULK:
            self.bulk(ident, body)
        elif typ == CANCEL:
            for p in self.pending:
                if p[0] == ident:
                    self.pending.remove(p)
                    self.bulk_reply(ident, EP_IN, CANCELLED, 0, p[1], b"")
                    break
        elif typ == RESET:
            self.pending = []
            self.s.reset()
            self.log("usb-reset")
        elif typ == SET_CONFIG:
            self.configuration = body[0]
            self.send(CONFIG_STATUS, ident, struct.pack("<BB", OK, self.configuration))
        elif typ == GET_CONFIG:
            self.send(CONFIG_STATUS, ident, struct.pack("<BB", OK, self.configuration))
        elif typ in (SET_ALT, GET_ALT):
            self.send(ALT_STATUS, ident, struct.pack("<BBB", OK, body[0], 0))

    def control(self, ident, body):
        ep, req, rtype, _st, value, index, length = struct.unpack("<BBBBHHH", body[:10])
        data, status = b"", OK
        if rtype == 0x80 and req == 6:                 # GET_DESCRIPTOR
            kind, n = value >> 8, value & 0xFF
            found = {1: device_descriptor, 2: config_descriptor}.get(kind)
            data = found() if found else string_descriptor(n) if kind == 3 else None
            if kind == 6 or data is None:
                data, status = b"", STALL
        elif rtype & 0x80 and req == 0:                # GET_STATUS
            data = b"\1\0" if rtype == 0x80 else b"\0\0"
        elif rtype & 0x60:                             # class/vendor requests: none exist
            status = STALL
        data = data[:length]
        size = len(data) if ep & 0x80 else (0 if status else length)
        self.send(CONTROL, ident, struct.pack("<BBBBHHH", ep, req, rtype, status, value, index, size) + data)

    def bulk(self, ident, body):
        ep, _st, length, stream = struct.unpack("<BBHI", body[:8])
        off = 8
        if self.has(CAP_32BIT_BULK):
            length |= struct.unpack("<H", body[8:10])[0] << 16
            off = 10
        if ep & 0x80:
            self.pending.append((ident, stream, length))
            self.pump()
        else:
            self.bulk_reply(ident, ep, OK, length, stream, b"")
            self.s.host_bytes(body[off:off + length])

    def bulk_reply(self, ident, ep, status, length, stream, data):
        head = struct.pack("<BBHI", ep, status, length & 0xFFFF, stream)
        if self.has(CAP_32BIT_BULK):
            head += struct.pack("<H", length >> 16)
        self.send(BULK, ident, head + data)

    def pump(self):
        while self.pending:
            data = self.s.take(self.pending[0][2])
            if data is None:
                return
            ident, stream, _ = self.pending.pop(0)
            self.bulk_reply(ident, EP_IN, OK, len(data), stream, data)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sock", required=True, help="unix socket QEMU's usb-redir chardev connects to")
    ap.add_argument("--ctl", required=True, help="unix socket for plug, unplug, host-ui, mic-on, mic-off, nav-on, nav-off, "
                    "voice-on, voice-off, duck, unduck, status")
    ap.add_argument("--log", required=True, help="JSON lines of everything the host sent")
    ap.add_argument("--clips", required=True, help="directory for the generated clips")
    ap.add_argument("--fps", type=int, default=15)
    ap.add_argument("--no-audio", action="store_true")
    ap.add_argument("--idr-delay", type=float, default=0.0,
                    help="seconds before a keyframe request is answered; the clip's own IDRs come every "
                         "second either way")
    args = ap.parse_args(argv)

    out = open(args.log, "a", buffering=1)
    t0 = time.monotonic()

    def log(event, **kw):
        out.write(json.dumps(dict(t=round(time.monotonic() - t0, 3), event=event, **kw)) + "\n")

    os.makedirs(args.clips, exist_ok=True)
    clips = []
    for name, source in (("a", "testsrc2"), ("b", "smptebars")):
        path = os.path.join(args.clips, "clip-%s-%d.h264" % (name, args.fps))
        if not os.path.exists(path):
            make_clip(path, source, args.fps)
        clips.append(split_access_units(open(path, "rb").read()))
    session = Session(clips, args.fps, not args.no_audio, log, args.idr_delay)

    def listen(path):
        if os.path.exists(path):
            os.unlink(path)
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(path)
        os.chmod(path, 0o600)
        s.listen(1)
        return s

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    data_srv, ctl_srv = listen(args.sock), listen(args.ctl)
    log("ready", simulated=True, fps=args.fps, frames=[len(c) for c in clips])
    peer = None
    try:
        while True:
            now = time.monotonic()
            socks = [data_srv, ctl_srv] + ([peer.sock] if peer else [])
            ready = select.select(socks, [], [], session.next_deadline(now) if peer else 1.0)[0]
            try:
                if data_srv in ready:
                    if peer:
                        peer.sock.close()
                    session.reset()
                    peer = Redir(data_srv.accept()[0], session, log)
                elif peer and peer.sock in ready:
                    data = peer.sock.recv(1 << 18)
                    if not data:
                        raise ConnectionError
                    peer.feed(data)
                if peer:
                    session.tick(time.monotonic())
                    peer.pump()
            except (ConnectionError, BrokenPipeError):
                log("usb-detached")
                peer.sock.close()
                peer = None
            if ctl_srv in ready:
                c, _ = ctl_srv.accept()
                with c:
                    c.settimeout(2)
                    word = c.recv(64).decode("ascii", "replace").strip()
                    reply = {"ok": True}
                    if word == "plug":
                        session.phone(True)
                    elif word == "unplug":
                        session.phone(False)
                    elif word == "host-ui":
                        session.send(COMMAND, struct.pack("<I", CMD_HOST_UI))
                    elif word in CONTROLS:
                        if session.streaming:
                            CONTROLS[word](session)
                        else:
                            reply = {"ok": False, "error": "no phone is connected"}
                    elif word != "status":
                        reply = {"ok": False, "error": "unknown command %r" % word}
                    reply.update(attached=bool(peer), streaming=session.streaming, clip=session.clip,
                                 mic=session.mic_on, voices=sorted(session.voices),
                                 counts=session.counts, queued=session.queued, dropped=session.dropped)
                    c.sendall(json.dumps(reply).encode() + b"\n")
    finally:
        for path in (args.sock, args.ctl):
            if os.path.exists(path):
                os.unlink(path)


if __name__ == "__main__":
    sys.exit(main())
