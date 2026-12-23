#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
"""Host-side stand-in for the DIS MICOM, attached to a QEMU guest channel socket.

SIMULATED. It is not the MICOM firmware and knows nothing about its behaviour
beyond the rules it is given. It does three things, all observable:

* logs every byte the guest sends, as JSON lines (one per frame in frame mode);
* answers frames that match a rule in the rules file (frame mode only);
* injects frames or bytes sent to its control socket, for experiments.

Frame mode (the micom-spi channel) uses the [cmd16 len16 payload] big-endian
framing of the factory's controller process, learned by studying it. Raw mode
(the ttyAM UARTs) only logs and injects bytes.

    micom_stub.py --sock STATE/micom-spi.sock --log STATE/micom-spi.jsonl \\
                  --ctl STATE/micom-spi.ctl --rules rules.json
    micom_stub.py inject --ctl STATE/micom-spi.ctl 8101 0001

A rules file is {"rules": [{"on": "0101", "reply": [["8101", "00"]]}],
"defaults": [{"on": "0203", "reply": "8203", "len": 16}]}: hex command IDs and
payloads ("echo" sends the request's payload back); a default answers with len zero bytes. Explicit rules win. Without a
rules file the stub only listens.

"model": "na-2015" in the rules file (or --model NAME) turns on the stateful model
(micom_model.py): it answers what its firmware description covers, with the timing and
state changes described there, and the rules cover the rest. A scenario's rules beat both.
The log then has "model" lines that say what changed and why a request got no answer.
Control words for it: "state" writes its state to the log; "fault 8112 drop [TIMES]",
"fault 8112 delay TIMES SECONDS" and "fault 8112 truncate" spoil the next replies;
"reset" starts the model again (after a guest snapshot was loaded, say).
"""
import argparse
import binascii
import json
import os
import select
import socket
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import micom_model  # noqa: E402

SCENARIOS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scenarios")


def load_scenario(name):
    """A scenario by name (stubs/scenarios/NAME.json) or path."""
    path = name if os.path.sep in name or name.endswith(".json") else \
        os.path.join(SCENARIOS, name + ".json")
    with open(path) as f:
        return json.load(f)


def hexs(b):
    return binascii.hexlify(b).decode()


ECHO = object()   # a reply payload of "echo": the request's own payload comes back


def reply_list(rule):
    return [(int(c, 16), ECHO if p == "echo" else binascii.unhexlify(p)) for c, p in rule.get("reply", [])]


def frame(cmd, payload):
    return bytes([cmd >> 8, cmd & 0xFF, len(payload) >> 8, len(payload) & 0xFF]) + payload


def tokenize(buf):
    """Split complete [cmd16 len16 payload] frames off the front of buf."""
    out = []
    while len(buf) >= 4:
        n = (buf[2] << 8) | buf[3]
        if len(buf) < 4 + n:
            break
        out.append(((buf[0] << 8) | buf[1], bytes(buf[4:4 + n])))
        del buf[:4 + n]
    return out


class Stub:
    def __init__(self, a):
        self.a = a
        self.rules = {}
        if a.rules:
            spec = json.load(open(a.rules))
            for r in spec.get("defaults", []):
                if not r.get("enabled", True):
                    continue
                self.rules[int(r["on"], 16)] = [(int(r["reply"], 16), bytes(r["len"]))]
            for r in spec.get("rules", []):  # explicit rules override defaults
                self.rules[int(r["on"], 16)] = reply_list(r)
        # A scenario (stubs/scenarios/NAME.json) overrides rules and schedules
        # events: {"at": seconds after attach, "cmd": "8390", "payload": "0001"}, or
        # {"after": "0191", "at": seconds after the guest first sends that command}.
        self.scenario = load_scenario(a.scenario) if getattr(a, "scenario", None) else None
        self.model = None
        if getattr(a, "model", None) and not a.raw:
            self.reset_model()
        if self.scenario:
            for r in self.scenario.get("rules", []):
                self.rules[int(r["on"], 16)] = reply_list(r)
        self.waiting = {}  # guest command -> events armed by its first arrival
        self.pending = []  # (due time, event)
        for e in (self.scenario or {}).get("events", []):
            if e.get("after") and not getattr(a, "booted", False):
                self.waiting.setdefault(int(e["after"], 16), []).append(e)
        self.log = open(a.log, "a", buffering=1) if a.log else sys.stdout
        self.guest = None
        self.last_send = 0.0
        self.buf = bytearray()

    def record(self, **kw):
        kw["t"] = round(time.time(), 3)
        kw["channel"] = self.a.name
        self.log.write(json.dumps(kw, sort_keys=True) + "\n")

    def send(self, data, why):
        if self.guest is None:
            self.record(dir="drop", data=hexs(data), why=why)
            return
        # One frame at a time, as the MICOM's SPI transfers are: the guest's
        # micommanager dropped the second of two frames that arrived together.
        gap = 0.1 - (time.time() - self.last_send)
        if gap > 0:
            time.sleep(gap)
        self.guest.sendall(data)
        self.last_send = time.time()
        if self.a.raw:
            self.record(dir="to-guest", data=hexs(data), why=why)
        else:
            for cmd, p in tokenize(bytearray(data)):
                self.record(dir="to-guest", cmd="%04x" % cmd, payload=hexs(p), why=why)

    def on_guest(self, data):
        if self.a.raw:
            self.record(dir="from-guest", data=hexs(data))
            return
        self.buf += data
        for cmd, p in tokenize(self.buf):
            self.record(dir="from-guest", cmd="%04x" % cmd, payload=hexs(p))
            for e in self.waiting.pop(cmd, []):
                self.pending.append((time.time() + float(e.get("at", 0)), e))
            self.pending.sort(key=lambda x: x[0])
            if self.model:
                name = "%04x" % cmd
                self.model.request(cmd, p, time.monotonic())
                self.model_step()
                if name in self.model.fw["commands"] and name not in self.model.overridden:
                    continue
            for rcmd, rp in self.rules.get(cmd, []):
                self.send(frame(rcmd, bytes(p) if rp is ECHO else rp), "rule %04x" % cmd)

    def reset_model(self):
        scenario = self.scenario or {}
        self.model = micom_model.MicomModel(micom_model.load_firmware(self.a.model),
                                            scenario.get("micom"))
        self.model.overridden = {"%04x" % int(r["on"], 16) for r in scenario.get("rules", [])}
        self.traced = 0

    def model_step(self):
        """Send what the model has due, then log what it did."""
        for cmd, p, why in self.model.due(time.monotonic()):
            self.send(frame(cmd, p), why)
        for t in self.model.trace[self.traced:]:
            self.record(dir="model", **{k: v for k, v in t.items() if k != "at"})
        self.traced = len(self.model.trace)

    def on_ctl(self, line):
        words = line.split()
        if not words:
            return
        if words[0] in ("state", "fault", "reset"):
            if not self.model:
                raise ValueError("no MICOM model is running")
            if words[0] == "state":
                self.record(dir="state", state=self.model.state())
            elif words[0] == "reset":
                self.reset_model()
            else:
                self.model.fault(words[1], words[2], *words[3:])
            return
        if self.a.raw:
            self.send(binascii.unhexlify("".join(words)), "inject")
        else:
            self.send(frame(int(words[0], 16), binascii.unhexlify("".join(words[1:]))), "inject")

    def connect(self):
        deadline = time.time() + self.a.wait
        while True:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                s.connect(self.a.sock)
                return s
            except OSError:
                s.close()
                if time.time() > deadline:
                    raise
                time.sleep(0.2)

    def run(self):
        ctl = None
        if self.a.ctl:
            if os.path.exists(self.a.ctl):
                os.unlink(self.a.ctl)
            ctl = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            ctl.bind(self.a.ctl)
            ctl.listen(4)
        self.guest = self.connect()
        self.record(dir="event", what="attached", rules=len(self.rules),
                    scenario=(self.scenario or {}).get("name"),
                    model=self.model.fw["name"] if self.model else None)
        t0 = time.time()
        self.pending = sorted([(t0 + float(e.get("at", 0)), e) for e in
                               (self.scenario or {}).get("events", [])
                               if not e.get("after") or getattr(self.a, "booted", False)]
                              + self.pending, key=lambda x: x[0])
        socks = [self.guest] + ([ctl] if ctl else [])
        while True:
            while self.pending and time.time() >= self.pending[0][0]:
                _, e = self.pending.pop(0)
                self.send(frame(int(e["cmd"], 16), binascii.unhexlify(e.get("payload", ""))),
                          "scenario %s" % e.get("what", e["cmd"]))
            wait = 1.0 if not self.pending else max(0.01, min(1.0, self.pending[0][0] - time.time()))
            if self.model:
                self.model_step()
                due = self.model.next_due()
                if due is not None:
                    wait = max(0.0, min(wait, due - time.monotonic()))
            r, _, _ = select.select(socks, [], [], wait)
            for s in r:
                if s is self.guest:
                    data = s.recv(65536)
                    if not data:
                        self.record(dir="event", what="guest closed")
                        return 0
                    self.on_guest(data)
                elif s is ctl:
                    c, _ = ctl.accept()
                    c.settimeout(2)
                    # A slow or broken control client must never take the stub (and with
                    # it the guest's MICOM link) down: report the error to that client.
                    with c:
                        try:
                            for line in c.makefile("r"):
                                self.on_ctl(line)
                            reply = b"ok\n"
                        except (OSError, ValueError, binascii.Error, IndexError) as e:
                            self.record(dir="event", what="control error", error=str(e))
                            reply = ("error %s\n" % e).encode()
                        try:
                            c.sendall(reply)
                        except OSError:
                            pass


def inject(a):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(a.ctl)
    s.sendall((" ".join(a.words) + "\n").encode())
    s.shutdown(socket.SHUT_WR)
    print(s.recv(16).decode().strip())
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "inject":
        ap = argparse.ArgumentParser(prog="micom_stub.py inject")
        ap.add_argument("--ctl", required=True)
        ap.add_argument("words", nargs="+", help="frame mode: CMD PAYLOAD; raw mode: BYTES")
        return inject(ap.parse_args(argv[1:]))
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sock", required=True, help="the QEMU chardev socket")
    ap.add_argument("--name", default="micom-spi")
    ap.add_argument("--log", help="JSON-lines log (default stdout)")
    ap.add_argument("--ctl", help="control socket for inject")
    ap.add_argument("--rules", help="JSON rules file (frame mode)")
    ap.add_argument("--model", help="firmware description for the stateful model, or 'none' "
                    "(default: the rules file's \"model\")")
    ap.add_argument("--scenario", help="vehicle scenario name or JSON path (frame mode)")
    ap.add_argument("--booted", action="store_true",
                    help="the guest is already up: run 'after' events from attach")
    ap.add_argument("--raw", action="store_true", help="byte stream, no framing")
    ap.add_argument("--wait", type=float, default=30, help="seconds to wait for the socket")
    a = ap.parse_args(argv)
    if a.model is None and a.rules:
        with open(a.rules) as f:
            a.model = json.load(f).get("model")
    if a.model == "none":
        a.model = None
    return Stub(a).run()


if __name__ == "__main__":
    sys.exit(main())
