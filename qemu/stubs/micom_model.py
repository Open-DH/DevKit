#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
"""A stateful model of the head unit's MICOM, for the QEMU stub and for host tests.

SIMULATED. It answers requests the way a firmware description says (stubs/micom/NAME.json): which
requests exist, what a reply contains, what a request changes, how long audio switching takes.
This file knows how to run such a description; every firmware fact lives in the JSON next to its
evidence. It moves no audio, power or vehicle signal: the microphone gate, the mutes and the
selected source are values to look at.

    model = MicomModel(load_firmware("na-2015"))
    model.request(0x0112, b"\\x01\\x01", now)      # now: any steadily growing clock, in seconds
    for cmd, payload, why in model.due(now + 0.2): ...
    model.state()                                  # what the MICOM believes
    model.trace                                    # why it did what it did, or did nothing

Deterministic: no clock, thread or random number of its own.
"""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
FIRMWARE = os.path.join(HERE, "micom")


def load_firmware(name):
    """A firmware description by name (stubs/micom/NAME.json) or path; "extends" is merged in."""
    path = name if os.path.sep in name or name.endswith(".json") else os.path.join(FIRMWARE, name + ".json")
    with open(path) as f:
        fw = json.load(f)
    if fw.get("extends"):
        base = load_firmware(fw["extends"])
        for key in ("commands", "registers"):
            base[key].update(fw.get(key, {}))
        fw = dict(base, **{k: v for k, v in fw.items() if k not in ("commands", "registers")})
    return fw


class MicomModel:
    def __init__(self, fw, state=None):
        self.fw = fw
        self.audio = fw["audio"]
        self.reg = {k: bytearray.fromhex(v["value"]) for k, v in fw["registers"].items()}
        self.channel = {int(c, 16): 0 for c in self.audio["channels"]}
        self.source, self.mic, self.mix_muted, self.main_muted = 0, 0, 1, 0
        self.audio_ready = True
        self.memory = {}                    # user EEPROM: address -> byte
        self.watchdog = None                # time of the last feed
        self.overridden = set()             # requests a scenario rule answers instead
        self.unanswered = {}                # command -> times a request got no reply
        self.trace = []
        self._out = []                      # (due, order, cmd, payload, why)
        self._order = 0
        self._queue = []                    # audio requests waiting for the one in progress
        self._free_at = 0.0
        self._faults = []
        self.configure(state or {})

    # ---- setup ------------------------------------------------------------------------------
    def configure(self, state):
        """Scenario state: {"registers": {name: hex}, "audio_ready": bool, "source": hex,
        "channels": {ch: 0|1}, "faults": [...]}."""
        known = {"registers", "audio_ready", "source", "channels", "faults"}
        if set(state) - known:
            raise ValueError("unknown state: %s" % ", ".join(sorted(set(state) - known)))
        for name, value in state.get("registers", {}).items():
            new = bytearray.fromhex(value)
            if len(new) != len(self.reg[name]):
                raise ValueError("%s holds %d bytes" % (name, len(self.reg[name])))
            self.reg[name] = new
        self.audio_ready = bool(state.get("audio_ready", self.audio_ready))
        if "source" in state:
            self.source = int(state["source"], 16)
        for ch, on in state.get("channels", {}).items():
            self._apply_channel(int(ch, 16), int(on))
        for f in state.get("faults", []):
            self.fault(**f)

    def fault(self, cmd, kind, times=1, seconds=0.0):
        """Make the next `times` replies to `cmd` go wrong: kind drop, delay (by `seconds`) or
        truncate (one byte short)."""
        if kind not in ("drop", "delay", "truncate"):
            raise ValueError("unknown fault %s" % kind)
        self._faults.append({"cmd": int(cmd, 16), "kind": kind, "times": int(times), "seconds": float(seconds)})

    # ---- running ----------------------------------------------------------------------------
    def request(self, cmd, payload, now):
        """One request from the head unit."""
        self._advance(now)
        name = "%04x" % cmd
        spec = self.fw["commands"].get(name)
        if spec is None:
            if name in self.fw["handled_not_modelled"]:
                return self._ignore(name, now, "the firmware handles this, the model does not")
            if name[:2] not in ("01", "02"):
                return self._ignore(name, now, "outside the command groups described here")
            return self._ignore(name, now, "no handler in this firmware")
        if len(payload) < spec.get("min", 0):
            self._note(name, now, "short payload: %d bytes, the factory sends %d" % (len(payload), spec["min"]))
            payload = bytes(payload) + bytes(spec["min"] - len(payload))
        kind = spec["kind"]
        if kind == "none":
            return self._ignore(name, now, spec["what"])
        if kind == "audio":
            if not self.audio_ready:
                return self._ignore(name, now, "audio is not ready: dropped without an answer")
            if len(self._queue) >= self.audio["queue"]:
                return self._ignore(name, now, "audio queue full")
            self._queue.append((cmd, bytes(payload), now))
            return self._advance(now)
        if "max" in spec and payload[0] > spec["max"]:
            return self._ignore(name, now, "value %02x is above %02x" % (payload[0], spec["max"]))
        for reg, (start, end, at) in spec.get("store", {}).items():
            before = bytes(self.reg[reg])
            self.reg[reg][at:at + end - start] = bytes(min(b, spec.get("limit", 255)) for b in payload[start:end])
            if bytes(self.reg[reg]) != before:
                self._note(name, now, "%s = %s" % (reg, self.reg[reg].hex()))
        for reg, value in spec.get("fill", {}).items():
            self.reg[reg][:] = bytes([value]) * len(self.reg[reg])
        if "memory" in spec:
            at, size = payload[0] << 8 | payload[1], payload[2]
            if spec["memory"] == "write":
                self.memory.update(enumerate(payload[3:3 + size], at))
                return self._note(name, now, "%d bytes stored at %04x" % (len(payload[3:3 + size]), at))
            data = bytes(self.memory.get(i, 0) for i in range(at, at + size))
            return self._send(0x8294, bytes(payload[:3]) + data, now + spec["ms"] / 1000.0, name)
        if spec.get("feeds_watchdog"):
            self.watchdog = now
        if "mic_from_byte" in spec:
            self._gate(int(payload[spec["mic_from_byte"]] == 1), name, now)
        reply = spec.get("reply")
        if "reply_by_first_byte" in spec:
            reply = spec["reply_by_first_byte"].get(payload[:1].hex())
            if reply is None:
                return self._ignore(name, now, "request %s has no answer in this firmware" % payload[:1].hex())
        if reply:
            rcmd, fields = reply
            self._send(int(rcmd, 16), self._fill(fields, payload), now + spec.get("ms", 10) / 1000.0, name)

    def due(self, now):
        """Replies that are due, oldest first: [(cmd, payload, why)]."""
        self._advance(now)
        ready = sorted(x for x in self._out if x[0] <= now + 1e-9)
        self._out = [x for x in self._out if x[0] > now + 1e-9]
        return [(cmd, payload, why) for _, _, cmd, payload, why in ready]

    def next_due(self):
        """When due() next has something to do, or None."""
        times = [x[0] for x in self._out] + ([self._free_at] if self._queue else [])
        return min(times) if times else None

    def state(self):
        return {"firmware": self.fw["name"], "audio_ready": self.audio_ready,
                "source": "%02x" % self.source, "mic_open": bool(self.mic),
                "main_muted": bool(self.main_muted), "mix_muted": bool(self.mix_muted),
                "channels_open": ["%02x" % c for c in sorted(self.channel) if self.channel[c]],
                "audio_queued": len(self._queue), "unanswered": dict(sorted(self.unanswered.items())),
                "registers": {k: bytes(v).hex() for k, v in sorted(self.reg.items())}}

    # ---- audio ------------------------------------------------------------------------------
    def _advance(self, now):
        while self._queue and self._free_at <= now + 1e-9:
            cmd, payload, asked = self._queue.pop(0)
            start = max(asked, self._free_at)
            self._free_at = start + {0x0110: self._select, 0x0112: self._mix, 0x0114: self._setup,
                                     0x0116: self._mute}.get(cmd, self._quiet)(cmd, payload, start) / 1000.0

    def _any(self, names):
        return any(self.channel[int(c, 16)] for c in names)

    def _select(self, cmd, p, start):
        t = self.audio["ms"]["source"]
        old, self.source = self.source, p[0]
        if self._any(self.audio["hold_source"]):
            # A voice channel is open: the new source is only noted, microphone and mutes stay.
            ack = t["ack_held"]
            self._note("0110", start, "source %02x -> %02x, voice channel open: microphone kept" % (old, p[0]))
            busy = ack
        else:
            ack, busy = t["ack"], t["busy"]
            self._note("0110", start, "source %02x -> %02x, music muted for about %d ms" % (old, p[0], busy))
            self._gate(0, "0110", start)
            self.main_muted = int(p[1] == 1)
        self._send(0x8110, bytes(p[:2]), start + ack / 1000.0, "0110")
        return busy

    def _mix(self, cmd, p, start):
        ch, on = p[0], int(p[1] == 1)
        spec = self.audio["channels"].get("%02x" % ch)
        if spec is None:
            self._ignore("0112", start, "channel %02x is not supported: no answer, nothing changed" % ch)
            return 0
        t = self.audio["ms"][spec["ms"]]
        ack, busy = (t["on"], t["on_busy"]) if on else (t["off"], t["off_busy"])
        if not on and self._any(spec.get("off_only_answers_while", [])):
            self.channel[ch] = 0
            self._note("0112", start, "channel %02x off while another call channel is open: answered, nothing else" % ch)
            ack = busy = 10
        else:
            self._apply_channel(ch, on, start)
        self._send(0x8112, bytes([ch, p[1]]), start + ack / 1000.0, "0112")
        return busy

    def _apply_channel(self, ch, on, now=0.0):
        spec = self.audio["channels"]["%02x" % ch]
        self.channel[ch] = on
        dropped = [c for c in spec.get("clears", []) if self.channel[int(c, 16)]]
        for c in dropped:
            self.channel[int(c, 16)] = 0
        self._note("0112", now, "channel %02x %s" % (ch, "on" if on else "off")
                   + ("; dropped without notice: %s" % ", ".join(dropped) if dropped else ""))
        gate = spec["mic"]["on" if on else "off"]
        if gate is not None:
            self._gate(gate, "0112", now)
        if on:
            self.mix_muted = int(not spec["mix_input"])
            self.main_muted = int(spec["mutes_main"]) or self.main_muted
        elif spec["mix_input"]:
            self.mix_muted = 1

    def _setup(self, cmd, p, start):
        limit = self.audio["setup_limits"].get("%02x" % p[0])
        if limit is None or p[1] > limit:
            self._ignore("0114", start, "setting %02x = %02x is not accepted" % (p[0], p[1]))
            return 0
        self.reg["audio_setup"][p[0]] = p[1]
        self._note("0114", start, "setting %02x = %02x" % (p[0], p[1]))
        if "%02x" % p[0] in self.audio["setup_events"]:
            self._send(0x8314, bytes(self.reg["audio_setup"]), start + 0.01, "0114")
        return 10

    def _mute(self, cmd, p, start):
        ms = self.audio["mute_targets"].get("%02x" % p[0])
        if ms is None:
            self._ignore("0116", start, "mute target %02x is not supported" % p[0])
            return 0
        self._send(0x8116, bytes(p[:2]), start + ms / 1000.0, "0116")
        return ms

    def _quiet(self, cmd, p, start):
        self._note("%04x" % cmd, start, "accepted, no answer expected")
        return 10

    # ---- helpers ----------------------------------------------------------------------------
    def _gate(self, on, name, now):
        if self.mic != on:
            self._note(name, now, "microphone gate %s" % ("opens" if on else "closes"))
        self.mic = on

    def _fill(self, fields, payload):
        out = b""
        for f in fields:
            if f.startswith("$"):
                out += bytes(self.reg[f[1:]])
            elif f.startswith("request"):
                start, end = f[8:-1].split(":")
                out += bytes(payload[int(start):int(end)])
            else:
                out += bytes.fromhex(f)
        return out

    def _send(self, cmd, payload, when, name):
        if name in self.overridden:
            return self._note(name, when, "answer %04x left to the scenario's rule" % cmd)
        for f in self._faults:
            if f["cmd"] == cmd and f["times"] > 0:
                f["times"] -= 1
                self._note(name, when, "fault: %s reply %04x" % (f["kind"], cmd))
                if f["kind"] == "drop":
                    return
                if f["kind"] == "delay":
                    when += f["seconds"]
                else:
                    payload = payload[:-1]
                break
        self._order += 1
        self._out.append((when, self._order, cmd, payload, "model %s" % name))

    def _note(self, name, now, what):
        self.trace.append({"cmd": name, "at": round(now, 3), "what": what})

    def _ignore(self, name, now, why):
        self.unanswered[name] = self.unanswered.get(name, 0) + 1
        self.trace.append({"cmd": name, "at": round(now, 3), "what": why, "unanswered": True})
