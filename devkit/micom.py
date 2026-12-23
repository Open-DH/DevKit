# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
"""The simulated vehicle controller (MICOM) as a suite sees it: its log, its state, factory requests.

    from devkit.micom import Micom
    m = Micom(ctx)
    at = m.mark()
    m.audio(274, 1, 1)                       # what a factory app sends to open mixing channel 1
    m.answered(at, "8112", "0101")
    m.state()["mic_open"]

SIMULATED: qemu/stubs/micom_model.py says what the controller would do. No sound is switched.
"""
import json
import os
import socket

BUS = ("export DBUS_SESSION_BUS_ADDRESS=$(for p in /proc/[0-9]*/environ; do tr '\\0' '\\n' <$p 2>/dev/null"
       " | sed -n 's/^DBUS_SESSION_BUS_ADDRESS=//p' | head -1 | grep . && break; done); ")


class Micom(object):
    """The stub's log and control socket, on the host."""
    def __init__(self, ctx):
        self.ctx, self.dir = ctx, ctx._r.sdir
        self.path = os.path.join(self.dir, "micom-spi.jsonl")

    def control(self, line):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(5)
        s.connect(os.path.join(self.dir, "micom-spi.ctl"))
        s.sendall((line + "\n").encode())
        s.shutdown(socket.SHUT_WR)
        reply = s.recv(200).decode().strip()
        s.close()
        if reply != "ok":
            raise RuntimeError("%s: %s" % (line, reply))

    def region_model(self):
        """The model the profile's country should get, or None when that country has none."""
        eng = self.ctx._r.eng
        prof = eng.prepare.load_profile(self.ctx._r.g.profile)
        return eng.run.REGION_MODELS.get(prof.get("micom_params", {}).get("country", 1))

    def mark(self):
        return os.path.getsize(self.path)

    def lines(self, since=0):
        with open(self.path) as f:
            f.seek(since)
            return [json.loads(x) for x in f if x.endswith("}\n")]

    def frames(self, since, direction, *cmds):
        """[(time, cmd, payload)]"""
        return [(x["t"], x["cmd"], x["payload"]) for x in self.lines(since)
                if x["dir"] == direction and x.get("cmd") in cmds]

    def state(self):
        at = self.mark()
        self.control("state")
        got = self.ctx.wait(lambda: [x["state"] for x in self.lines(at) if x["dir"] == "state"], 3)[0]
        return got[-1]

    def audio(self, cmd, a, b):
        """The factory's own audio request, sent the way factory apps send it."""
        return self.ctx.run(BUS + "su meego -c \"DBUS_SESSION_BUS_ADDRESS='$DBUS_SESSION_BUS_ADDRESS' dbus-send "
                            "--session --type=method_call --dest=com.lge.car.micom / "
                            "com.lge.car.micom.audioif.ProcessAudioControlMessage int32:%d int32:%d int32:%d\""
                            % (cmd, a, b), 15)

    def answered(self, since, cmd, payload, timeout=4):
        return self.ctx.wait(lambda: [f for f in self.frames(since, "to-guest", cmd) if f[2] == payload], timeout)[0]
