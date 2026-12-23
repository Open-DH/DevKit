# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: MIT
"""An example suite file, and the test of the simulated adapter itself.

    ./genesisctl emulator test --suite-file examples/adapter-suite/suite.py

A small guest program (probe.py) plays the part of a phone-projection app: it talks to the
SIMULATED adapter through the factory kernel and libusb. No product code is involved.
"""
import json
import os

NAME = "adapter-example"
INTERFACE = 1
HERE = os.path.dirname(os.path.abspath(__file__))
PROBE, OUT = "/tmp/adapter-probe.py", "/tmp/adapter-probe.json"
FIND = "d=$(dirname $(grep -l 1314 /sys/bus/usb/devices/*/idVendor 2>/dev/null | head -1) 2>/dev/null); "


def run(ctx):
    ctx.label = "SIMULATED adapter and phone; factory kernel and libusb"
    ctx.push([(os.path.join(HERE, "probe.py"), PROBE, 0o755)])

    ctx.adapter.attach(fps=15)
    speed, seconds = ctx.wait(lambda: ctx.out(FIND + "cat $d/speed 2>/dev/null").strip(), 10)
    ctx.check("the factory kernel enumerates the adapter as a high-speed device", speed == "480",
              {"speed": speed, "seconds": seconds})

    ctx.run("python %s 40 >%s 2>&1 </dev/null &" % (PROBE, OUT))
    ctx.wait(lambda: ctx.adapter.status()["streaming"], 6)
    ctx.adapter.mic(True)
    ctx.adapter.voice("nav", True)
    ctx.adapter.voice("voice", True)
    status = ctx.adapter.status()
    ctx.check("the simulator reports the microphone request and both extra streams",
              status["mic"] and status["voices"] == ["nav", "voice"], status)
    ctx.wait(lambda: not ctx.out("pgrep -f %s; true" % PROBE).strip(), 50)
    text = ctx.out("cat %s" % OUT).strip()
    try:
        got = json.loads(text.splitlines()[-1])
    except (ValueError, IndexError):
        got = {"error": text[-500:]}
    ctx.check("a session opens in order: plugged, phases 7 and 8, then video",
              got.get("order", [])[:2] == [2, 3] and got.get("phases") == [7, 8] and "error" not in got, got)
    ctx.check("video and audio keep flowing", got.get("video", 0) >= 60 and got.get("audio", 0) >= 200,
              {"video": got.get("video"), "audio": got.get("audio"), "seconds": got.get("seconds")})
    if got.get("seconds"):
        ctx.measure("adapter_video_messages_per_s", round(got["video"] / got["seconds"], 1))
    ctx.check("three audio streams arrive: media, navigation, 16 kHz voice",
              sorted(got.get("streams", [])) == [[4, 1], [4, 2], [5, 1]], {"streams": got.get("streams")})
    ctx.check("the microphone request arrives: format, then start",
              [c for c in got.get("commands", []) if c in (3, 8)] == [3, 8], {"commands": got.get("commands")})

    points = [e["points"][0] for e in ctx.adapter.events() if e.get("msg") == "multitouch"]
    ctx.check("the simulator records the touch, and answers it with the other clip",
              [p["action"] for p in points] == [1, 0] and points[0]["x"] == 0.25 and points[0]["y"] == 0.75
              and ctx.adapter.status()["clip"] == 1, {"points": points})

    ctx.adapter.detach()
    gone, seconds = ctx.wait(lambda: ctx.out(FIND + "echo [$d]").strip() in ("[]", "[.]"), 10)
    ctx.check("unplugging removes the device from the guest", bool(gone), {"seconds": seconds})
