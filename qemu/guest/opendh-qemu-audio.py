#!/usr/bin/python
# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
# opendh-qemu-audio: QEMU virtual head unit only. Python 2.6 (the guest's).
#
# Deterministic audio checks and a prerecorded "microphone" for the QEMU guest.
# Everything here is SIMULATED: QEMU's Intel HDA (card 0) stands in for the
# hardware's HDA/Cirrus card and snd-aloop stands in for a microphone. The ML7213 (card 1)
# is never opened: it has no DMA in QEMU and a stream on it blocks for good.
#
#   opendh-qemu-audio tone OUT.raw [HZ] [SECONDS]    48 kHz S16LE stereo sine
#   opendh-qemu-audio analyse FILE.raw               rms, peak, Hz, first sound
#   opendh-qemu-audio loop-load                      modprobe snd-aloop (card 5)
#   opendh-qemu-audio roundtrip FILE.raw OUT.raw     capture FILE back from the loopback
#   opendh-qemu-audio streams FILE.raw               two loopback streams at once
#   opendh-qemu-audio mic FILE.raw [RATE]            play FILE into the loopback, looped;
#                                                    capture it from hw:OpenDHLoop,1
#
# Pushed by genesisctl emulator test --suite audio and genesisctl emulator audio.
import math
import os
import struct
import subprocess
import sys
import time

RATE = 48000
LOOP_ID = "OpenDHLoop"
LOOP_INDEX = 5


def tone(path, hz=440.0, seconds=1.0, amp=8000):
    f = open(path, "wb")
    n = int(RATE * seconds)
    step = 2 * math.pi * hz / RATE
    chunk = []
    for i in range(n):
        v = int(amp * math.sin(step * i))
        chunk.append(struct.pack("<hh", v, v))
        if len(chunk) >= 4800:
            f.write("".join(chunk))
            chunk = []
    f.write("".join(chunk))
    f.close()


def analyse(path, rate=RATE):
    data = open(path, "rb").read()
    n = len(data) // 4
    left = struct.unpack("<%dh" % (2 * n), data[:4 * n])[0::2]
    if not left:
        return {"frames": 0}
    sq = 0
    peak = 0
    first = None
    crossings = 0
    prev = 0
    last = 0
    for i, v in enumerate(left):
        sq += v * v
        a = abs(v)
        if a > peak:
            peak = a
        if a > 200:
            if first is None:
                first = i
            last = i
        if prev < 0 <= v:
            crossings += 1
        prev = v
    sounding = 0
    if first is not None:
        sounding = last - first + 1
    return {"frames": n, "rms": int(math.sqrt(sq / float(n))), "peak": peak,
            "first_sound_ms": None if first is None else int(first * 1000.0 / rate),
            "hz": int(round(crossings * float(rate) / sounding)) if sounding else 0}


def loop_card():
    try:
        for line in open("/proc/asound/cards"):
            if "[%s" % LOOP_ID in line:
                return int(line.split()[0])
    except IOError:
        pass
    return None


def loop_load():
    if loop_card() is None:
        subprocess.call(["modprobe", "snd-aloop", "pcm_substreams=2",
                         "index=%d" % LOOP_INDEX, "id=%s" % LOOP_ID])
    return loop_card()


def pcm(tool, dev, path, *extra):
    # Never the terminal: a background aplay/arecord that touches the serial tty is
    # stopped by the shell's job control and a wait on it never returns.
    null = open("/dev/null", "r+")
    return subprocess.Popen([tool, "-q", "-D", dev, "-f", "S16_LE", "-c2", "-r", str(RATE),
                             "-t", "raw"] + list(extra) + [path], stdin=null)


def show(r):
    print(" ".join(["%s=%s" % kv for kv in sorted(r.items())]))


def roundtrip(card, src, out):
    """Capture starts 0.3 s before playback; both must end by themselves."""
    rec = pcm("arecord", "hw:%d,1,0" % card, out, "-d", "2")
    time.sleep(0.3)
    t0 = time.time()
    rc_play = pcm("aplay", "hw:%d,0,0" % card, src).wait()
    played = time.time() - t0
    rc_rec = rec.wait()
    r = analyse(out)
    r.update({"rc_play": rc_play, "rc_rec": rc_rec, "play_ms": int(played * 1000)})
    show(r)
    return rc_play or rc_rec


def streams(card, src):
    t0 = time.time()
    procs = [pcm("aplay", "hw:%d,0,%d" % (card, n), src) for n in (0, 1)]
    rcs = [p.wait() for p in procs]
    show({"rcs": ",".join([str(x) for x in rcs]), "ms": int((time.time() - t0) * 1000)})
    return max(rcs)


def main(argv):
    if not argv:
        sys.stderr.write("usage: opendh-qemu-audio tone|analyse|loop-load|mic ...\n")
        return 2
    cmd = argv[0]
    if cmd == "tone":
        tone(argv[1], float(argv[2]) if len(argv) > 2 else 440.0,
             float(argv[3]) if len(argv) > 3 else 1.0)
        return 0
    if cmd == "analyse":
        show(analyse(argv[1]))
        return 0
    if cmd == "loop-load":
        c = loop_load()
        print("loop_card=%s" % c)
        return 0 if c is not None else 1
    if cmd in ("mic", "roundtrip", "streams"):
        c = loop_load()
        if c is None:
            return 1
        if cmd == "roundtrip":
            return roundtrip(c, argv[1], argv[2])
        if cmd == "streams":
            return streams(c, argv[1])
        # One endless stream (reopening the device per loop left gaps), in its own
        # process group and off our stdout, so the caller returns at once.
        null = open("/dev/null", "r+")
        p = subprocess.Popen("while cat '%s'; do :; done | aplay -q -D hw:%d,0,0 -f S16_LE -c2 -r %d -t raw"
                             % (argv[1], c, int(argv[2]) if len(argv) > 2 else RATE), shell=True, stdin=null, stdout=null, stderr=null,
                             preexec_fn=os.setsid)
        print("mic pid=%d capture=hw:%d,1,0" % (p.pid, c))
        return 0
    sys.stderr.write("unknown command %s\n" % cmd)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
